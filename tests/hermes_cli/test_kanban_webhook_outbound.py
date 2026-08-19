"""Tests for the outbound webhook adapter and notify-subscribe --deliver-webhook-url."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch, MagicMock

import pytest


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    from hermes_cli import kanban_db as kb
    kb.init_db()
    return home


# ---------------------------------------------------------------------------
# OutboundWebhookAdapter tests
# ---------------------------------------------------------------------------

class TestOutboundWebhookAdapter:
    """Unit tests for OutboundWebhookAdapter.send() and payload building."""

    def _make_adapter(self):
        from gateway.platforms.webhook_outbound import OutboundWebhookAdapter
        return OutboundWebhookAdapter()

    def test_build_payload_completed_event(self):
        from gateway.platforms.webhook_outbound import OutboundWebhookAdapter
        payload = OutboundWebhookAdapter._build_payload(
            chat_id="t_abc123",
            content="✔ Kanban t_abc123 done — Test task",
            metadata={
                "event_type": "completed",
                "task_id": "t_abc123",
                "state": "done",
                "timestamp": 1787030000,
                "board": "kanban-autonomous-board-actions",
                "summary": "Did the work",
                "assignee": "default",
            },
        )
        assert payload["event_type"] == "kanban_task_completed"
        assert payload["task_id"] == "t_abc123"
        assert payload["state"] == "done"
        assert payload["timestamp"] == 1787030000
        assert payload["board"] == "kanban-autonomous-board-actions"
        assert payload["message"] == "✔ Kanban t_abc123 done — Test task"
        assert payload["metadata"]["summary"] == "Did the work"
        assert payload["metadata"]["assignee"] == "default"
        assert "chat_id" not in payload["metadata"]  # excluded from extra

    def test_build_payload_generic_event(self):
        from gateway.platforms.webhook_outbound import OutboundWebhookAdapter
        payload = OutboundWebhookAdapter._build_payload(
            chat_id="webhook:t_x",
            content="⏸ Kanban t_x blocked",
            metadata={"event_type": "blocked"},
        )
        # "blocked" is not "completed" so stays as-is
        assert payload["event_type"] == "blocked"

    def test_build_payload_no_timestamp(self):
        from gateway.platforms.webhook_outbound import OutboundWebhookAdapter
        payload = OutboundWebhookAdapter._build_payload(
            chat_id="t_x",
            content="test",
            metadata=None,
        )
        assert isinstance(payload["timestamp"], int)
        # Should be within 5 seconds of now
        assert abs(payload["timestamp"] - int(time.time())) < 5

    def test_build_payload_metadata_excludes_noise_keys(self):
        from gateway.platforms.webhook_outbound import OutboundWebhookAdapter
        payload = OutboundWebhookAdapter._build_payload(
            chat_id="t_x",
            content="test",
            metadata={
                "chat_id": "should-be-excluded",
                "thread_id": "also-excluded",
                "user_id": "excluded",
                "chat_type": "excluded",
                "actual_key": "kept",
            },
        )
        assert "metadata" in payload
        assert "actual_key" in payload["metadata"]
        assert "chat_id" not in payload["metadata"]
        assert "thread_id" not in payload["metadata"]

    def test_webhook_url_from_delivery_metadata(self):
        adapter = self._make_adapter()
        url = adapter._webhook_url({"webhook_url": "https://example.com/hook"})
        assert url == "https://example.com/hook"

    def test_webhook_url_from_fallback_key(self):
        adapter = self._make_adapter()
        url = adapter._webhook_url({"deliver_webhook_url": "https://fallback.com"})
        assert url == "https://fallback.com"

    def test_webhook_url_none_when_missing(self):
        adapter = self._make_adapter()
        assert adapter._webhook_url({}) is None
        assert adapter._webhook_url(None) is None

    @pytest.mark.asyncio
    async def test_send_no_url_returns_failure(self):
        adapter = self._make_adapter()
        result = await adapter.send("t_x", "msg", metadata={})
        assert result.success is False
        assert "no webhook_url" in result.error

    @pytest.mark.asyncio
    async def test_send_bad_scheme_returns_failure(self):
        adapter = self._make_adapter()
        result = await adapter.send("t_x", "msg", metadata={"webhook_url": "ftp://bad"})
        assert result.success is False
        assert "unsupported URL scheme" in result.error

    @pytest.mark.asyncio
    async def test_send_success(self):
        """Mock aiohttp to verify POST is made with correct payload."""
        adapter = self._make_adapter()
        url = "https://example.com/hook"
        # aiohttp's session.post() is a REGULAR method returning an async
        # context manager — an AsyncMock would make post() itself a coroutine
        # and break `async with`. So: session is a MagicMock, post() a normal
        # method, and the response object carries __aenter__/__aexit__.
        mock_resp = MagicMock()
        mock_resp.status = 200
        mock_resp.__aenter__ = AsyncMock(return_value=mock_resp)
        mock_resp.__aexit__ = AsyncMock(return_value=False)
        mock_session = MagicMock()
        mock_session.post.return_value = mock_resp
        mock_session.closed = False

        adapter._session = mock_session

        result = await adapter.send(
            "t_abc123",
            "✔ Kanban t_abc123 done — Test",
            metadata={"webhook_url": url, "event_type": "completed", "task_id": "t_abc123"},
        )
        assert result.success is True
        mock_session.post.assert_called_once()
        call_args = mock_session.post.call_args
        assert call_args[0][0] == url
        body = json.loads(call_args[1]["data"])
        assert body["event_type"] == "kanban_task_completed"
        assert body["task_id"] == "t_abc123"
        assert body["chat_id"] == "t_abc123"

    @pytest.mark.asyncio
    async def test_send_non_2xx_returns_failure(self):
        adapter = self._make_adapter()
        mock_resp = MagicMock()
        mock_resp.status = 500
        mock_resp.text = AsyncMock(return_value="Internal Server Error")
        mock_resp.__aenter__ = AsyncMock(return_value=mock_resp)
        mock_resp.__aexit__ = AsyncMock(return_value=False)
        mock_session = MagicMock()
        mock_session.post.return_value = mock_resp
        mock_session.closed = False
        adapter._session = mock_session

        result = await adapter.send(
            "t_x", "msg",
            metadata={"webhook_url": "https://example.com/fail"},
        )
        assert result.success is False
        assert "HTTP 500" in result.error


# ---------------------------------------------------------------------------
# CLI notify-subscribe --deliver-webhook-url tests
# ---------------------------------------------------------------------------

class TestCLIDeliverWebhookUrl:
    """Test the CLI integration for --deliver-webhook-url."""

    def test_subscribe_webhook_url(self, kanban_home):
        from hermes_cli import kanban_db as kb
        conn = kb.connect()
        try:
            tid = kb.create_task(conn, title="webhook test", assignee="w1")
            # Simulate CLI args
            args = SimpleNamespace(
                task_id=tid,
                platform=None,
                chat_id=None,
                thread_id=None,
                user_id=None,
                user_id_alt=None,
                chat_type=None,
                notifier_profile="default",
                delivery_mode=None,
                deliver_webhook_url="https://example.com/events",
            )
            from hermes_cli.kanban import _cmd_notify_subscribe
            rc = _cmd_notify_subscribe(args)
            assert rc == 0
            subs = kb.list_notify_subs(conn, tid)
            assert len(subs) == 1
            assert subs[0]["platform"] == "webhook_outbound"
            assert subs[0]["chat_id"] == f"webhook:{tid}"
            meta = kb._decode_notify_delivery_metadata(subs[0].get("delivery_metadata"))
            assert meta["webhook_url"] == "https://example.com/events"
        finally:
            conn.close()

    def test_subscribe_bad_url_rejected(self, kanban_home):
        from hermes_cli import kanban_db as kb
        from hermes_cli.kanban import _cmd_notify_subscribe
        tid = "t_invalid"
        args = SimpleNamespace(
            task_id="t_x", platform=None, chat_id=None,
            thread_id=None, user_id=None, user_id_alt=None,
            chat_type=None, notifier_profile="default",
            delivery_mode=None,
            deliver_webhook_url="ftp://bad.com",
        )
        rc = _cmd_notify_subscribe(args)
        assert rc == 1

    def test_subscribe_no_platform_no_url_rejected(self, kanban_home):
        from hermes_cli.kanban import _cmd_notify_subscribe
        args = SimpleNamespace(
            task_id="t_x", platform=None, chat_id=None,
            thread_id=None, user_id=None, user_id_alt=None,
            chat_type=None, notifier_profile="default",
            delivery_mode=None,
            deliver_webhook_url=None,
        )
        rc = _cmd_notify_subscribe(args)
        assert rc == 1

    def test_subscribe_platform_and_chatid_still_work(self, kanban_home):
        """Traditional --platform --chat-id path is unaffected."""
        from hermes_cli import kanban_db as kb
        conn = kb.connect()
        try:
            tid = kb.create_task(conn, title="normal sub", assignee="w1")
            args = SimpleNamespace(
                task_id=tid, platform="telegram", chat_id="12345",
                thread_id=None, user_id=None, user_id_alt=None,
                chat_type=None, notifier_profile="default",
                delivery_mode=None,
                deliver_webhook_url=None,
            )
            from hermes_cli.kanban import _cmd_notify_subscribe
            rc = _cmd_notify_subscribe(args)
            assert rc == 0
            subs = kb.list_notify_subs(conn, tid)
            assert len(subs) == 1
            assert subs[0]["platform"] == "telegram"
            assert subs[0]["chat_id"] == "12345"
        finally:
            conn.close()

    def test_subscribe_nonexistent_task(self, kanban_home):
        from hermes_cli.kanban import _cmd_notify_subscribe
        args = SimpleNamespace(
            task_id="t_nonexistent", platform="telegram", chat_id="123",
            thread_id=None, user_id=None, user_id_alt=None,
            chat_type=None, notifier_profile="default",
            delivery_mode=None,
            deliver_webhook_url=None,
        )
        rc = _cmd_notify_subscribe(args)
        assert rc == 1


# ---------------------------------------------------------------------------
# Platform enum test
# ---------------------------------------------------------------------------

class TestPlatformEnum:
    def test_webhook_outbound_exists(self):
        from gateway.config import Platform
        plat = Platform("webhook_outbound")
        assert plat is Platform.WEBHOOK_OUTBOUND

    def test_webhook_still_works(self):
        from gateway.config import Platform
        plat = Platform("webhook")
        assert plat is Platform.WEBHOOK
        assert plat is not Platform.WEBHOOK_OUTBOUND
