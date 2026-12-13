import logging
from datetime import datetime, timezone
from functools import partial
from typing import Optional

from livekit.agents import Agent
from livekit.agents.llm import ChatContext, ChatMessage

from runtime.engine.context import SessionContext
from runtime.providers.stt import create_stt
from runtime.providers.llm import create_llm
from runtime.providers.tts import create_tts
from runtime.tools.registry import get_tools_for_agent

logger = logging.getLogger(__name__)


def build_system_prompt(config: dict) -> str:
    """Assemble the production system prompt and tool-boundary instructions from agent config."""
    system_prompt: str = (
        config.get("system_prompt")
        or config.get("instructions")
        or "You are a helpful voice assistant."
    )

    today_str = datetime.now(timezone.utc).strftime("%A, %Y-%m-%d")
    tool_rules = [f"- CURRENT DATE (UTC): {today_str}."]
    tools_cfg = config.get("tools_config", {})
    enabled_tools_list = config.get("tools", []) or config.get("enabled_tools", [])

    # Booking rules
    b_cfg = tools_cfg.get("book_appointment", {})
    if "book_appointment" in enabled_tools_list or b_cfg.get("enabled"):
        w_days = ", ".join(b_cfg.get("working_days", ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]))
        s_time = b_cfg.get("start_time", "09:00")
        e_time = b_cfg.get("end_time", "17:00")
        tz = b_cfg.get("timezone", "UTC")
        services = ", ".join(b_cfg.get("services", ["Consultation", "Product Demo"]))
        tool_rules.append(
            f"- APPOINTMENT BOOKING: You can only book appointments on {w_days} between {s_time} and {e_time} ({tz}). "
            f"Available services: {services}. Collect customer's name, preferred date, and time. "
            "Never agree to times or days explicitly outside this window; politely explain availability. "
            "As soon as the caller provides their name, date, and time within the allowed window (or if you need the system to verify weekday/slot availability), immediately call book_appointment_tool."
        )

    # Knowledge search rules
    if "knowledge_search" in enabled_tools_list:
        tool_rules.append(
            "- KNOWLEDGE BASE: You have access to the company's uploaded documents and knowledge base via knowledge_search_tool. "
            "Whenever the caller asks any question about products, services, company data, documentation, pricing, or procedures, "
            "you MUST immediately call knowledge_search_tool to retrieve accurate information before answering. "
            "Answer concisely based on the retrieved information and never invent facts."
        )

    # Support ticket rules
    t_cfg = tools_cfg.get("create_ticket", {})
    if "create_ticket" in enabled_tools_list or t_cfg.get("enabled"):
        depts = ", ".join(t_cfg.get("departments", ["Technical Support", "Billing", "General"]))
        tool_rules.append(
            f"- SUPPORT TICKETS: You can file support tickets for departments: {depts}. "
            "Once the caller describes their issue and asks for a ticket (or reports a technical/billing error), "
            "immediately call create_support_ticket_tool with a clear subject, description, and priority, then share the ticket reference."
        )

    # Callback rules
    c_cfg = tools_cfg.get("request_callback", {})
    if "request_callback" in enabled_tools_list or c_cfg.get("enabled"):
        tool_rules.append(
            "- CALLBACKS: When a caller requests a callback or human escalation and provides their phone number, "
            "immediately call request_callback_tool and confirm the request."
        )

    # Custom webhook tools rules
    custom_tools = config.get("custom_tools", [])
    for ct in custom_tools:
        if isinstance(ct, dict) and ct.get("name"):
            c_name = ct.get("name")
            c_desc = ct.get("description", "")
            tool_rules.append(f"- CUSTOM ACTION '{c_name}': {c_desc}")

    if tool_rules:
        system_prompt += "\n\n### Operational Rules & Tool Boundaries\n" + "\n".join(tool_rules)

    return system_prompt


class DynamicVoiceAgent:
    """
    Builds a LiveKit Agent dynamically from a stored agent config.

    Config shape (JSONB from agent_versions.config):
    {
        "system_prompt": "You are ...",
        "stt": {"provider": "deepgram", "model": "nova-2"},
        "llm": {"provider": "openai", "model": "gpt-4o-mini"},
        "tts": {"provider": "cartesia", "voice": "sonic-english"},
        "enabled_tools": ["knowledge_search", "book_appointment"],
        "first_message": "Hello! How can I help you today?"
    }
    """

    def __init__(self, config: dict, session_ctx: SessionContext) -> None:
        self.config = config
        self.session_ctx = session_ctx

    def build_agent(self) -> Agent:
        """Assemble and return a configured LiveKit Agent."""
        stt = create_stt(self.config.get("stt", {}))
        llm = create_llm(self.config.get("llm", {}))
        tts = create_tts(self.config.get("tts", {}))

        tools = get_tools_for_agent(self.config, self.session_ctx)
        system_prompt = build_system_prompt(self.config)

        first_message: Optional[str] = (
            self.config.get("first_message")
            or self.config.get("greeting")
        )

        # Build the initial chat context with the system prompt
        initial_ctx = ChatContext()
        initial_ctx.add_message(
            role="system",
            content=system_prompt,
        )

        agent = Agent(
            instructions=system_prompt,
            stt=stt,
            llm=llm,
            tts=tts,
            tools=tools,
            chat_ctx=initial_ctx,
        )

        logger.info(
            "Built agent for tenant=%s agent=%s version=%s tools=%s",
            self.session_ctx.tenant_id,
            self.session_ctx.agent_id,
            self.session_ctx.version_id,
            [t.__name__ if hasattr(t, "__name__") else str(t) for t in tools],
        )

        return agent
