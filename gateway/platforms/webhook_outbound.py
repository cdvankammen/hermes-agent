"""Outbound webhook platform adapter.

Delivers kanban terminal-event notifications by POSTing a JSON payload to a
user-configured URL. This is the OUTBOUND counterpart of the inbound
``gateway.platforms.webhook`` adapter: it does not listen on any port, does not
validate inbound HMAC signatures, and never touches the inbound webhook path.

Subscriptions are registered via ``hermes kanban notify-subscribe
--deliver-webhook-url <URL>``, which stores a subscription with
``platform='webhook_outbound'`` and the URL in ``delivery_metadata`` under
``webhook_url``. When the kanban notifier claims a terminal event for the
subscription it calls ``adapter.send(chat_id, content, metadata=...)``:

  * ``chat_id`` is the subscription's ``chat_id`` (a stable per-subscription
    key, e.g. the task id or the URL itself).
  * ``content`` is the human-readable notification line (matching the
    Slack/Discord/Telegram message text).
  * ``metadata`` carries the structured event fields: ``event_type``,
    ``task_id``, ``state``, ``timestamp``, ``board``, ``summary``/``error``,
    and the delivery-mode flags.

The adapter POSTs a JSON body:

    {
      "event_type": "completed",          # kanban_task_completed semantics
      "task_id": "t_abc123",
      "state": "done",
      "timestamp": 1787030000,
      "board": "kanban-autonomous-board-actions",
      "message": "...human readable line...",
      ... extra metadata ...
    }

Non-2xx responses and network errors are reported as
``SendResult(success=False, error=...)`` so the kanban notifier counts them as
delivery failures (it does NOT raise — the notifier treats a raised exception
the same way, but a structured result keeps the failure visible in logs with
the exact status code). The notifier's per-subscription failure counter
(MAX_SEND_FAILURES) then drops the subscription only after sustained failure.
Other adapters are never affected: the notifier isolates per-subscription
failures.

Security:
  * Only http/https URLs are accepted at subscription time (validated by the
    CLI/DB layer before the row is written).
  * POST body is JSON with a bounded size.
  * No secrets are stored in the payload; the URL itself may contain a token
    (user-managed, stored in delivery_metadata like any other credential the
    operator explicitly provides).
"""

from __future__ import annotations

import json
import logging
import time
from typing import TYPE_CHECKING, Any, Dict, Optional

try:
    import aiohttp

    AIOHTTP_AVAILABLE = True
except ImportError:  # pragma: no cover
    AIOHTTP_AVAILABLE = False
    aiohttp = None  # type: ignore[assignment]

if TYPE_CHECKING:
    import aiohttp as aiohttp_t  # noqa: F811 — for Pyright only

from gateway.config import PlatformConfig
from gateway.platforms.base import BasePlatformAdapter, SendResult

logger = logging.getLogger(__name__)

# Matches aiohttp.ClientTimeout defaults used elsewhere in the gateway.
_REQUEST_TIMEOUT_SECONDS = 15.0
_MAX_PAYLOAD_BYTES = 256 * 1024


class OutboundWebhookAdapter(BasePlatformAdapter):
    """Push-only adapter that POSTs JSON to a configured webhook URL.

    Intentionally minimal: no inbound listener, no inbound route table, no
    HMAC validation (nothing is received). ``supports_async_delivery`` is
    True because ``send()`` performs real network I/O and reports a
    structured ``SendResult``.
    """

    # The gateway asks ``supports_async_delivery`` when deciding whether a
    # text-send can succeed. This adapter can always deliver (network
    # permitting), unlike the API-server adapter which has no push channel.
    supports_async_delivery = True
    # Present so the notifier's wake path treats this as a push-capable
    # platform (same semantics as Slack/Discord/Telegram).
    is_push = True

    def __init__(self, config: Optional[PlatformConfig] = None) -> None:
        self.config = config
        self._session: Optional[aiohttp.ClientSession] = None

    async def connect(self, is_reconnect: bool = False) -> bool:
        """No persistent connection needed; sessions are created lazily."""
        return True

    async def disconnect(self) -> None:
        await self.close_session()

    async def get_chat_info(self, chat_id: str) -> Dict[str, Any]:
        """Outbound-only adapter has no chat directory. Return minimal stub."""
        return {"chat_id": chat_id, "type": "webhook"}

    async def _get_session(self) -> "aiohttp_t.ClientSession":
        if not AIOHTTP_AVAILABLE or aiohttp is None:
            raise RuntimeError("webhook_outbound: aiohttp is not available")
        if self._session is None or self._session.closed:
            timeout = aiohttp.ClientTimeout(total=_REQUEST_TIMEOUT_SECONDS)
            self._session = aiohttp.ClientSession(timeout=timeout)
        return self._session

    async def close_session(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
            self._session = None

    def _webhook_url(self, metadata: Optional[Dict[str, Any]]) -> Optional[str]:
        """Resolve the target URL from subscription metadata.

        ``delivery_metadata.webhook_url`` is the primary key; a
        ``webhook_url``-style key in plain metadata is accepted too. The
        notifier passes ``metadata`` built from the sub's delivery_metadata
        (see kanban_watchers), so the URL lands here.
        """
        if not isinstance(metadata, dict):
            return None
        url = metadata.get("webhook_url")
        if not url:
            url = metadata.get("deliver_webhook_url")
        if not url:
            return None
        return str(url).strip()

    @staticmethod
    def _build_payload(
        chat_id: str,
        content: str,
        metadata: Optional[Dict[str, Any]],
    ) -> dict[str, Any]:
        """Assemble the JSON payload for a kanban terminal event.

        Mirrors the ``kanban_task_completed`` hook semantics used by the
        legacy discord hooks file: ``event_type``, ``task_id``, ``state``,
        ``timestamp``, ``board``, plus the human ``message`` line.
        """
        meta = dict(metadata or {})
        event_type = str(meta.pop("event_type", "kanban_event") or "kanban_event")
        # Normalize legacy event names to the completed-hook convention.
        if event_type == "completed":
            event_type = "kanban_task_completed"
        task_id = str(meta.pop("task_id", "") or "")
        state = str(meta.pop("state", "") or "")
        ts = meta.pop("timestamp", None)
        try:
            timestamp = int(ts) if ts is not None else int(time.time())
        except (TypeError, ValueError):
            timestamp = int(time.time())
        board = str(meta.pop("board", "") or "")
        payload: dict[str, Any] = {
            "event_type": event_type,
            "task_id": task_id,
            "state": state,
            "timestamp": timestamp,
            "board": board,
        }
        if content:
            payload["message"] = str(content)[:4000]
        # Extra structured metadata (assignee, status, run_id, error, ...).
        extra = {
            str(k): (v if isinstance(v, (str, int, float, bool)) else str(v))
            for k, v in meta.items()
            if k not in {"chat_id", "thread_id", "user_id", "chat_type"}
            and v is not None
        }
        if extra:
            payload["metadata"] = extra
        if chat_id:
            payload["chat_id"] = chat_id
        return payload

    async def send(
        self,
        chat_id: str,
        content: str,
        reply_to: Optional[str] = None,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> SendResult:
        url = self._webhook_url(metadata)
        if not url:
            return SendResult(
                success=False,
                error="webhook_outbound: no webhook_url in delivery_metadata",
            )
        if not url.startswith(("http://", "https://")):
            return SendResult(
                success=False,
                error=f"webhook_outbound: unsupported URL scheme for {url!r}",
            )
        try:
            payload = self._build_payload(chat_id, content, metadata)
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            if len(body) > _MAX_PAYLOAD_BYTES:
                return SendResult(
                    success=False,
                    error=f"webhook_outbound: payload too large ({len(body)} bytes)",
                )
            headers = {"Content-Type": "application/json"}
            session = await self._get_session()
            async with session.post(url, data=body, headers=headers) as resp:
                status = resp.status
                if 200 <= status < 300:
                    return SendResult(success=True, message_id=str(status))
                text = ""
                try:
                    text = (await resp.text())[:300]
                except Exception:
                    pass
                return SendResult(
                    success=False,
                    error=f"webhook_outbound: POST {url} -> HTTP {status}: {text}",
                )
        except Exception as exc:
            logger.debug("webhook_outbound: POST %s failed: %s", url, exc)
            return SendResult(
                success=False,
                error=f"webhook_outbound: POST {url} failed: {exc}",
            )


def check_webhook_outbound_requirements() -> bool:
    """aiohttp is required for outbound POSTs (same dep as inbound webhook)."""
    return AIOHTTP_AVAILABLE


def validate_webhook_outbound_config(config: Optional[PlatformConfig]) -> bool:
    """The adapter needs no static config; per-subscription URLs are
    delivered through metadata. Always valid when aiohttp is present."""
    return AIOHTTP_AVAILABLE
