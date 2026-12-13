"""Tests verifying Redis telemetry and event_publisher contracts across runtime and API."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

_ROOT = Path(__file__).resolve().parents[1]
for _p in (_ROOT, _ROOT / "runtime", _ROOT / "apps" / "api"):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from app.services import event_publisher
from app.workers import events_worker
from runtime.telemetry import events as runtime_events
from tests.evals._async_helper import run_sync


class _FakeRedis:
    def __init__(self):
        self.published: list[tuple[str, str]] = []
        self.streams: list[tuple[str, dict]] = []

    async def publish(self, channel: str, message: str):
        self.published.append((channel, message))
        return 1

    async def xadd(self, stream: str, message: dict, maxlen: int = 100000):
        self.streams.append((stream, message))
        return "1-0"


class TestRedisTelemetryFlow(unittest.TestCase):
    def test_runtime_publish_session_event_matches_monitoring_contract(self):
        fake_redis = _FakeRedis()
        with patch.object(runtime_events, "_get_redis", return_value=fake_redis):
            run_sync(
                runtime_events.publish_session_event(
                    "tool_called",
                    {"tool_name": "knowledge_search", "session_id": "sess-1"},
                    "org-123",
                )
            )

        self.assertEqual(len(fake_redis.published), 1)
        channel, raw_payload = fake_redis.published[0]
        self.assertEqual(channel, "voicedesk:events:org-123")
        payload = json.loads(raw_payload)
        self.assertEqual(payload["event_type"], "tool_called")
        self.assertEqual(payload["tenant_id"], "org-123")
        self.assertEqual(payload["data"]["tool_name"], "knowledge_search")

    def test_api_event_publisher_stream_and_pubsub(self):
        fake_redis = _FakeRedis()

        async def _fake_conn():
            return fake_redis

        with patch.object(event_publisher, "get_redis_connection", side_effect=_fake_conn):
            msg_id = run_sync(
                event_publisher.publish_session_event(
                    "sess-99",
                    {"event_type": "session_started", "data": {"room_name": "room-1"}},
                )
            )

        self.assertEqual(msg_id, "1-0")
        self.assertEqual(fake_redis.streams[0][0], event_publisher.STREAM_SESSIONS)
        self.assertEqual(fake_redis.published[0][0], "voicedesk:live:sess-99")

    def test_events_worker_publishes_harmonized_payload(self):
        fake_redis = _FakeRedis()

        async def _fake_conn():
            return fake_redis

        with patch.object(event_publisher, "get_redis_connection", side_effect=_fake_conn):
            run_sync(
                events_worker.process_webhook_event(
                    "participant_joined",
                    {"room": {"name": "room-1"}, "participant": {"identity": "user-1", "kind": "standard"}},
                    tenant_id="org-123",
                )
            )

        channel, raw_payload = fake_redis.published[0]
        self.assertEqual(channel, "voicedesk:events:org-123")
        payload = json.loads(raw_payload)
        self.assertEqual(payload["event_type"], "participant_joined")
        self.assertEqual(payload["tenant_id"], "org-123")
        self.assertEqual(payload["data"]["room"]["name"], "room-1")


if __name__ == "__main__":
    unittest.main()
