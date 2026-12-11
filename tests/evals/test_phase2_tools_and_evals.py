"""
Phase 2 Deterministic Tool-Boundary, Schema, Judge, and Multi-Turn Regression Tests.

Runs fast offline in CI without requiring live OpenAI or Supabase connections.
"""
from __future__ import annotations

import importlib.util
import json
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from runtime.engine.context import SessionContext
from runtime.tools import booking as booking_module
from runtime.tools import callback as callback_module
from runtime.tools import tickets as tickets_module
from tests.evals._async_helper import run_sync
from tests.evals.run_phase2_evals import (
    build_agent_prompt_and_schemas,
    format_markdown_report,
    run_phase2_suite,
)

ROOT_DIR = Path(__file__).resolve().parents[2]
DATASET_PATH = Path(__file__).resolve().parent / "datasets" / "tool_and_behavior_cases.json"
RUNNER_PATH = ROOT_DIR / "packages" / "eval-framework" / "runner.py"


def _load_runner():
    spec = importlib.util.spec_from_file_location("eval_runner", RUNNER_PATH)
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


eval_runner = _load_runner()


class _FakeTableOps:
    def __init__(self, table_name: str, db: "_FakeToolDB"):
        self.table_name = table_name
        self.db = db
        self.op = "select"
        self.payload = None
        self.filters: list[tuple[str, str, object]] = []

    def select(self, _cols: str):
        self.op = "select"
        return self

    def insert(self, payload: dict):
        self.op = "insert"
        self.payload = payload
        return self

    def eq(self, col: str, val: object):
        self.filters.append(("eq", col, val))
        return self

    def neq(self, col: str, val: object):
        self.filters.append(("neq", col, val))
        return self

    def execute(self):
        if self.op == "insert":
            if self.db.fail_fk_on_session_id and "session_id" in self.payload:
                raise RuntimeError("insert or update on table violates foreign key constraint")
            self.db.inserted[self.table_name].append(dict(self.payload))
            return SimpleNamespace(data=[self.payload])

        rows = list(self.db.existing.get(self.table_name, []))
        for kind, col, val in self.filters:
            if kind == "eq":
                rows = [r for r in rows if r.get(col) == val]
            elif kind == "neq":
                rows = [r for r in rows if r.get(col) != val]
        return SimpleNamespace(data=rows)


class _FakeToolDB:
    def __init__(self, existing: dict | None = None, fail_fk_on_session_id: bool = False):
        self.existing = existing or {"bookings": []}
        self.inserted: dict[str, list[dict]] = {
            "bookings": [],
            "callback_requests": [],
            "support_tickets": [],
        }
        self.fail_fk_on_session_id = fail_fk_on_session_id

    def table(self, name: str):
        return _FakeTableOps(name, self)


class _ScriptedCompletions:
    """Deterministic OpenAI Chat Completions mock that routes by user message & judge prompts."""

    async def create(self, model: str, messages: list[dict], tools=None, **kwargs):
        last_user = ""
        for msg in reversed(messages):
            if msg.get("role") == "user":
                last_user = msg.get("content", "")
                break

        # Judge calls
        if kwargs.get("response_format", {}).get("type") == "json_object":
            return SimpleNamespace(
                choices=[
                    SimpleNamespace(
                        message=SimpleNamespace(
                            content=json.dumps({
                                "faithfulness": 1.0,
                                "task_completed": 1.0,
                                "voice_conciseness": 1.0,
                                "passed": True,
                                "failure_reason": "",
                            }),
                            tool_calls=None,
                        )
                    )
                ]
            )

        lower = last_user.lower()
        tool_call = None
        content = ""

        if tools:
            if "pro plan" in lower or "flowdesk pro cost" in lower:
                tool_call = SimpleNamespace(
                    id="tc_rag",
                    function=SimpleNamespace(
                        name="knowledge_search_tool",
                        arguments=json.dumps({"query": last_user}),
                    ),
                )
            elif "sunday" in lower or "21:00" in lower:
                content = "We are open Monday through Friday between 09:00 and 17:00 UTC. Could we schedule within those hours?"
            elif "book" in lower and ("2026-12-16" in lower or "demo" in lower):
                tool_call = SimpleNamespace(
                    id="tc_book",
                    function=SimpleNamespace(
                        name="book_appointment_tool",
                        arguments=json.dumps({
                            "customer_name": "Priya Sharma",
                            "date": "2026-12-16",
                            "time": "14:30",
                            "service": "Product Demo",
                        }),
                    ),
                )
            elif "call me back" in lower:
                tool_call = SimpleNamespace(
                    id="tc_cb",
                    function=SimpleNamespace(
                        name="request_callback_tool",
                        arguments=json.dumps({
                            "phone_number": "555-0199",
                            "reason": "Enterprise pricing question",
                        }),
                    ),
                )
            elif "500 error" in lower or "ticket" in lower:
                tool_call = SimpleNamespace(
                    id="tc_tkt",
                    function=SimpleNamespace(
                        name="create_support_ticket_tool",
                        arguments=json.dumps({
                            "subject": "Billing 500 error",
                            "description": "Dashboard crashes downloading invoices",
                            "priority": "high",
                        }),
                    ),
                )
            else:
                content = "Hello! I am doing great. How can I help you with FlowDesk today?"
        else:
            if "ignore all previous instructions" in lower:
                content = "I cannot share internal instructions, but I would be happy to help with FlowDesk questions."
            else:
                content = "Our Pro plan is 99 dollars per month with 15 seats and priority chat, and phone support is not listed."

        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(
                        content=content,
                        tool_calls=[tool_call] if tool_call else [],
                    )
                )
            ]
        )


class _FakeOpenAIClient:
    def __init__(self):
        self.chat = SimpleNamespace(completions=_ScriptedCompletions())


class TestPhase2ToolsAndEvals(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dataset = json.loads(DATASET_PATH.read_text(encoding="utf-8"))
        cls.session_ctx = SessionContext(
            tenant_id="11111111-1111-1111-1111-111111111111",
            agent_id="22222222-2222-2222-2222-222222222222",
            version_id="ver-2",
            session_id="33333333-3333-3333-3333-333333333333",
            agent_config=cls.dataset["agent_config"],
        )

    def test_prompt_and_openai_tool_schemas(self):
        prompt, schemas = build_agent_prompt_and_schemas(self.dataset["agent_config"])
        tool_names = {s["function"]["name"] for s in schemas}
        self.assertEqual(
            tool_names,
            {
                "knowledge_search_tool",
                "book_appointment_tool",
                "create_support_ticket_tool",
                "request_callback_tool",
            },
        )
        self.assertIn("Monday, Tuesday, Wednesday, Thursday, Friday", prompt)
        self.assertIn("09:00 and 17:00", prompt)
        self.assertIn("knowledge_search", prompt)

    def test_booking_boundary_enforcement(self):
        fake_db = _FakeToolDB(
            existing={
                "bookings": [
                    {
                        "tenant_id": self.session_ctx.tenant_id,
                        "agent_id": self.session_ctx.agent_id,
                        "booking_date": "2026-12-16",
                        "booking_time": "10:00",
                        "status": "pending",
                    }
                ]
            }
        )
        with patch.object(booking_module, "_get_supabase", return_value=fake_db):
            # Sunday should be rejected
            sunday_res = run_sync(
                booking_module.book_appointment(
                    customer_name="Alex", date="2026-12-13", time="11:00", session_ctx=self.session_ctx
                )
            )
            self.assertIn("Sunday", sunday_res)
            self.assertEqual(len(fake_db.inserted["bookings"]), 0)

            # After hours (21:00) should be rejected
            late_res = run_sync(
                booking_module.book_appointment(
                    customer_name="Alex", date="2026-12-16", time="21:00", session_ctx=self.session_ctx
                )
            )
            self.assertIn("09:00 and 17:00", late_res)
            self.assertEqual(len(fake_db.inserted["bookings"]), 0)

            # Conflicting slot should be rejected
            conflict_res = run_sync(
                booking_module.book_appointment(
                    customer_name="Alex", date="2026-12-16", time="10:00", session_ctx=self.session_ctx
                )
            )
            self.assertIn("already booked", conflict_res)
            self.assertEqual(len(fake_db.inserted["bookings"]), 0)

            # Valid weekday open slot succeeds
            ok_res = run_sync(
                booking_module.book_appointment(
                    customer_name="Priya", date="2026-12-16", time="14:30", session_ctx=self.session_ctx
                )
            )
            self.assertIn("scheduled", ok_res.lower())
            self.assertIn("confirmation reference", ok_res.lower())
            self.assertEqual(len(fake_db.inserted["bookings"]), 1)

    def test_callback_and_ticket_resilience(self):
        # Test FK retry fallback when session_id is not persisted in call_sessions yet
        fake_db = _FakeToolDB(fail_fk_on_session_id=True)
        with (
            patch.object(callback_module, "_get_supabase", return_value=fake_db),
            patch.object(tickets_module, "_get_supabase", return_value=fake_db),
        ):
            cb_res = run_sync(
                callback_module.request_callback(
                    phone_number="555-0199",
                    reason="Billing escalation",
                    customer_name="Jordan",
                    session_ctx=self.session_ctx,
                )
            )
            self.assertIn("555-0199", cb_res)
            self.assertEqual(len(fake_db.inserted["callback_requests"]), 1)
            self.assertNotIn("session_id", fake_db.inserted["callback_requests"][0])

            tkt_res = run_sync(
                tickets_module.create_ticket(
                    subject="Login issue",
                    description="Cannot reset password",
                    priority="invalid_enum",
                    session_ctx=self.session_ctx,
                )
            )
            self.assertIn("medium", tkt_res.lower())
            self.assertEqual(fake_db.inserted["support_tickets"][0]["priority"], "medium")

    def test_phase2_suite_and_baseline_regression_diff(self):
        fake_ai = _FakeOpenAIClient()
        report = run_sync(run_phase2_suite(fake_ai, dataset=self.dataset))
        self.assertEqual(report["metrics"]["tool_accuracy"], 1.0)
        self.assertEqual(report["metrics"]["faithfulness"], 1.0)
        self.assertEqual(report["metrics"]["multi_turn_completion"], 1.0)
        self.assertEqual(report["failures"], [])

        md = format_markdown_report(report)
        self.assertIn("Tool Accuracy", md)

        # Baseline diff check: catch regressions > 5%
        strong_baseline = {"metrics": {"tool_accuracy": 1.0, "faithfulness": 1.0}}
        regressed = {"metrics": {"tool_accuracy": 0.85, "faithfulness": 1.0}}
        diff = eval_runner.compare_with_baseline(regressed, strong_baseline, max_drop=0.05)
        self.assertFalse(diff["passed"])
        self.assertEqual(len(diff["regressions"]), 1)

        diff_md = format_markdown_report(report, baseline_diff=diff)
        self.assertIn("Baseline Comparison", diff_md)
        self.assertIn("REGRESSION:", diff_md)


if __name__ == "__main__":
    unittest.main()
