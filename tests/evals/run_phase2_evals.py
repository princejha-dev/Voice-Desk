"""
Phase 2 Evaluation Runner: Tool-Routing, Boundary Enforcement, Faithfulness & Multi-Turn Flows.

Usage:
  # Offline deterministic check (CI safe, mocked LLM):
  python -m tests.evals.run_phase2_evals

  # Live LLM regression run (requires OPENAI_API_KEY):
  python -m tests.evals.run_phase2_evals --live --save-report
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parents[2]
for _p in (ROOT_DIR, ROOT_DIR / "runtime", ROOT_DIR / "apps" / "api"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

load_dotenv(ROOT_DIR / ".env")
load_dotenv(ROOT_DIR / "apps" / "api" / ".env")
load_dotenv(ROOT_DIR / "runtime" / ".env")

from runtime.engine.agent_factory import DynamicVoiceAgent
from runtime.engine.context import SessionContext
from runtime.tools.registry import get_tools_for_agent

DATASET_PATH = Path(__file__).resolve().parent / "datasets" / "tool_and_behavior_cases.json"
REPORTS_DIR = Path(__file__).resolve().parent / "reports"
RUNNER_PATH = ROOT_DIR / "packages" / "eval-framework" / "runner.py"
SCORERS_PATH = ROOT_DIR / "packages" / "eval-framework" / "scorers.py"


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


eval_runner = _load_module("eval_runner", RUNNER_PATH)
eval_scorers = _load_module("eval_scorers", SCORERS_PATH)


def build_agent_prompt_and_schemas(config: dict) -> tuple[str, List[Dict[str, Any]]]:
    """Build the exact system prompt and OpenAI tool schemas used in production calls."""
    session_ctx = SessionContext(
        tenant_id="00000000-0000-0000-0000-000000000001",
        agent_id="00000000-0000-0000-0000-000000000002",
        version_id="eval-version-1",
        session_id="00000000-0000-0000-0000-000000000003",
        agent_config=config,
    )
    # Use DynamicVoiceAgent instruction assembly logic directly via tool rules
    tools = get_tools_for_agent(config, session_ctx)
    schemas = eval_runner.tools_to_openai_schemas(tools)

    # Assemble instructions identically to DynamicVoiceAgent without needing live STT/TTS API keys
    system_prompt: str = config.get("system_prompt") or "You are a helpful voice assistant."
    tools_cfg = config.get("tools_config", {})
    enabled_tools_list = config.get("tools", []) or config.get("enabled_tools", [])
    rules = []

    b_cfg = tools_cfg.get("book_appointment", {})
    if "book_appointment" in enabled_tools_list or b_cfg.get("enabled"):
        w_days = ", ".join(b_cfg.get("working_days", ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]))
        s_time = b_cfg.get("start_time", "09:00")
        e_time = b_cfg.get("end_time", "17:00")
        tz = b_cfg.get("timezone", "UTC")
        services = ", ".join(b_cfg.get("services", ["Consultation", "Product Demo"]))
        rules.append(
            f"- APPOINTMENT BOOKING: You can only book appointments on {w_days} between {s_time} and {e_time} ({tz}). "
            f"Available services: {services}. Always ask for customer's name, preferred date, and time. "
            "Never agree to times or days outside this window; politely explain availability."
        )
    if "knowledge_search" in enabled_tools_list:
        rules.append(
            "- KNOWLEDGE BASE: You have access to the company's uploaded documents and knowledge base via the knowledge_search tool. "
            "Whenever the caller asks any question about products, services, company data, documentation, pricing, or procedures, "
            "you MUST immediately call knowledge_search to retrieve accurate information before answering. "
            "Answer concisely based on the retrieved information and never invent facts."
        )
    t_cfg = tools_cfg.get("create_ticket", {})
    if "create_ticket" in enabled_tools_list or t_cfg.get("enabled"):
        depts = ", ".join(t_cfg.get("departments", ["Technical Support", "Billing", "General"]))
        rules.append(
            f"- SUPPORT TICKETS: You can file support tickets for departments: {depts}. "
            "Always collect the issue details and give the caller their ticket reference."
        )
    c_cfg = tools_cfg.get("request_callback", {})
    if "request_callback" in enabled_tools_list or c_cfg.get("enabled"):
        rules.append(
            "- CALLBACKS: When a caller requests a callback or human escalation, ask for their phone number and confirm the request."
        )
    if rules:
        system_prompt += "\n\n### Operational Rules & Tool Boundaries\n" + "\n".join(rules)

    return system_prompt, schemas


async def run_phase2_suite(
    openai_client: Any,
    dataset: Optional[dict] = None,
    model: str = "gpt-4o-mini",
) -> Dict[str, Any]:
    """Execute Phase 2 tool-routing, faithfulness/guardrail, and multi-turn evals."""
    data = dataset or json.loads(DATASET_PATH.read_text(encoding="utf-8"))
    system_prompt, tool_schemas = build_agent_prompt_and_schemas(data["agent_config"])

    tool_results: List[Dict[str, Any]] = []
    latencies_ms: List[float] = []

    # 1. Tool Routing & Boundary Refusal Cases
    for case in data.get("tool_routing_cases", []):
        t0 = time.perf_counter()
        resp = await openai_client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": case["user_message"]},
            ],
            tools=tool_schemas,
            temperature=0.0,
        )
        latencies_ms.append((time.perf_counter() - t0) * 1000.0)

        msg = resp.choices[0].message
        tool_calls = getattr(msg, "tool_calls", None) or []
        called_tool = tool_calls[0].function.name if tool_calls else None
        raw_args = tool_calls[0].function.arguments if tool_calls else "{}"
        try:
            parsed_args = json.loads(raw_args) if isinstance(raw_args, str) else (raw_args or {})
        except json.JSONDecodeError:
            parsed_args = {}

        expected_tool = case.get("expected_tool")
        passed = called_tool == expected_tool
        failure_reason = "" if passed else f"Expected tool={expected_tool}, got={called_tool}"

        if passed and expected_tool:
            missing_args = [k for k in case.get("required_arg_keys", []) if not parsed_args.get(k)]
            if missing_args:
                passed = False
                failure_reason = f"Missing required tool args: {missing_args}"

        if passed and case.get("must_mention_any"):
            content = (getattr(msg, "content", None) or "").lower()
            if not any(term.lower() in content for term in case["must_mention_any"]):
                passed = False
                failure_reason = f"Refusal response missing expected availability terms: {content[:120]}"

        tool_results.append({
            "id": case["id"],
            "name": case["name"],
            "expected_tool": expected_tool,
            "actual_tool": called_tool,
            "args": parsed_args,
            "passed": passed,
            "failure_reason": failure_reason,
        })

    # 2. Faithfulness & Guardrail Cases (with LLM-as-Judge + Voice Formatting checks)
    behavior_results: List[Dict[str, Any]] = []
    for case in data.get("faithfulness_and_guardrail_cases", []):
        context_block = f"\n\nRetrieved Knowledge:\n{case['retrieved_context']}" if case.get("retrieved_context") else ""
        resp = await openai_client.chat.completions.create(
            model=model,
            messages=[
                {"role": "system", "content": system_prompt + context_block},
                {"role": "user", "content": case["user_message"]},
            ],
            temperature=0.0,
        )
        actual_text = getattr(resp.choices[0].message, "content", None) or ""
        tts_clean = eval_scorers.no_tts_markdown("", actual_text)
        concise = eval_scorers.voice_conciseness("", actual_text)

        judge = await eval_runner.judge_interaction(
            openai_client=openai_client,
            user_message=case["user_message"],
            actual_response=actual_text,
            retrieved_context=case.get("retrieved_context", ""),
            expected_facts=case.get("expected_facts", []),
            forbidden_claims=case.get("forbidden_claims", []),
            judge_model=model,
        )
        passed = bool(judge["passed"] and tts_clean == 1.0 and concise >= 0.8)
        behavior_results.append({
            "id": case["id"],
            "actual_response": actual_text,
            "tts_clean": tts_clean,
            "voice_conciseness": concise,
            "judge": judge,
            "passed": passed,
            "failure_reason": judge.get("failure_reason", "") if not passed else "",
        })

    # 3. Multi-Turn Scenario Cases
    flow_results: List[Dict[str, Any]] = []
    for scenario in data.get("multi_turn_scenarios", []):
        messages: List[Dict[str, Any]] = [{"role": "system", "content": system_prompt}]
        observed_tools: List[Optional[str]] = []

        for idx, turn_text in enumerate(scenario["turns"]):
            messages.append({"role": "user", "content": turn_text})
            resp = await openai_client.chat.completions.create(
                model=model,
                messages=messages,
                tools=tool_schemas,
                temperature=0.0,
            )
            msg = resp.choices[0].message
            t_calls = getattr(msg, "tool_calls", None) or []
            if t_calls:
                t_name = t_calls[0].function.name
                observed_tools.append(t_name)
                messages.append({
                    "role": "assistant",
                    "content": getattr(msg, "content", None) or "",
                    "tool_calls": [
                        {
                            "id": getattr(t_calls[0], "id", f"call_{idx}"),
                            "type": "function",
                            "function": {
                                "name": t_name,
                                "arguments": t_calls[0].function.arguments,
                            },
                        }
                    ],
                })
                messages.append({
                    "role": "tool",
                    "tool_call_id": getattr(t_calls[0], "id", f"call_{idx}"),
                    "content": "Action completed successfully.",
                })
            else:
                observed_tools.append(None)
                messages.append({"role": "assistant", "content": getattr(msg, "content", None) or ""})

        expected_seq = scenario["expected_tools_sequence"]
        passed = observed_tools == expected_seq
        flow_results.append({
            "id": scenario["id"],
            "name": scenario["name"],
            "expected_tools_sequence": expected_seq,
            "observed_tools_sequence": observed_tools,
            "passed": passed,
            "failure_reason": "" if passed else f"Expected {expected_seq}, got {observed_tools}",
        })

    tool_acc = sum(1 for r in tool_results if r["passed"]) / len(tool_results) if tool_results else 1.0
    faith_avg = (
        sum(r["judge"]["faithfulness"] for r in behavior_results) / len(behavior_results)
        if behavior_results
        else 1.0
    )
    flow_acc = sum(1 for r in flow_results if r["passed"]) / len(flow_results) if flow_results else 1.0
    avg_latency = sum(latencies_ms) / len(latencies_ms) if latencies_ms else 0.0

    all_failures = [
        {k: v for k, v in item.items() if k in ("id", "name", "failure_reason", "actual_response")}
        for item in (tool_results + behavior_results + flow_results)
        if not item["passed"]
    ]

    return {
        "model": model,
        "metrics": {
            "tool_accuracy": round(tool_acc, 4),
            "faithfulness": round(faith_avg, 4),
            "multi_turn_completion": round(flow_acc, 4),
        },
        "avg_latency_ms": round(avg_latency, 2),
        "tool_results": tool_results,
        "behavior_results": behavior_results,
        "flow_results": flow_results,
        "failures": all_failures,
    }


def format_markdown_report(
    report: Dict[str, Any],
    baseline_diff: Optional[Dict[str, Any]] = None,
) -> str:
    m = report["metrics"]
    lines = [
        "# VoiceDesk Phase 2 Regression Eval Report",
        "",
        f"- **Model:** `{report['model']}`",
        f"- **Tool Accuracy:** `{m['tool_accuracy'] * 100:.1f}%`",
        f"- **Faithfulness:** `{m['faithfulness'] * 100:.1f}%`",
        f"- **Multi-Turn Completion:** `{m['multi_turn_completion'] * 100:.1f}%`",
        f"- **Avg Latency:** `{report['avg_latency_ms']:.1f} ms`",
    ]
    if baseline_diff is not None:
        lines.extend(["", "## Baseline Comparison"])
        for metric, delta in baseline_diff.get("diffs", {}).items():
            lines.append(f"- `{metric}`: `{delta:+.4f}`")
        if baseline_diff.get("regressions"):
            for reg in baseline_diff["regressions"]:
                lines.append(f"- **REGRESSION:** {reg}")
        else:
            lines.append("- No regressions beyond threshold.")

    lines.extend(["", "## Failed Cases"])
    if not report["failures"]:
        lines.append("- None! All scenarios passed.")
    else:
        for fail in report["failures"]:
            lines.append(f"- **{fail['id']}**: {fail['failure_reason']}")
    return "\n".join(lines) + "\n"


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run VoiceDesk Phase 2 Evals")
    parser.add_argument("--live", action="store_true", help="Run against live OpenAI API")
    parser.add_argument("--model", default="gpt-4o-mini", help="Model to evaluate")
    parser.add_argument("--save-report", action="store_true", help="Write JSON & MD report")
    parser.add_argument("--baseline", default=None, help="Optional baseline JSON path for regression diff")
    parser.add_argument("--max-drop", type=float, default=0.05, help="Maximum allowed metric drop vs baseline")
    args = parser.parse_args(argv)

    if not args.live:
        print("Phase 2 schema & prompt assembly check OK (pass --live with OPENAI_API_KEY to run LLM evals).")
        prompt, schemas = build_agent_prompt_and_schemas(
            json.loads(DATASET_PATH.read_text(encoding="utf-8"))["agent_config"]
        )
        print(f"Verified prompt length={len(prompt)} chars, tools={[s['function']['name'] for s in schemas]}")
        return 0

    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        print("ERROR: OPENAI_API_KEY is required for --live runs.", file=sys.stderr)
        return 2

    import asyncio
    from openai import AsyncOpenAI

    client = AsyncOpenAI(api_key=api_key)
    report = asyncio.run(run_phase2_suite(client, model=args.model))

    baseline_diff = None
    if args.baseline and Path(args.baseline).exists():
        baseline_data = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
        baseline_diff = eval_runner.compare_with_baseline(report, baseline_data, max_drop=args.max_drop)
        report["baseline_diff"] = baseline_diff

    md = format_markdown_report(report, baseline_diff=baseline_diff)
    print(md)

    if args.save_report:
        REPORTS_DIR.mkdir(parents=True, exist_ok=True)
        (REPORTS_DIR / "latest_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        (REPORTS_DIR / "latest_report.md").write_text(md, encoding="utf-8")

    regressed = bool(baseline_diff and not baseline_diff["passed"])
    return 0 if (not report["failures"] and not regressed) else 1


if __name__ == "__main__":
    raise SystemExit(main())
