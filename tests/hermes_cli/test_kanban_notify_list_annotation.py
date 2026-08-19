"""Tests for notify-list adapter-disconnected annotation.

Covers _adapter_health_for_subs() and the annotation logic in _cmd_notify_list.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from hermes_cli import kanban_db as kb


@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    return home


def _make_sub(task_id="t_abc", platform="slack", chat_id="C123",
              notifier_profile="default"):
    return {
        "task_id": task_id,
        "platform": platform,
        "chat_id": chat_id,
        "thread_id": None,
        "notifier_profile": notifier_profile,
        "delivery_mode": "notify",
        "chat_type": "dm",
        "user_id_alt": None,
        "last_event_id": 0,
        "delivery_metadata": {},
    }


# ---------------------------------------------------------------------------
# _adapter_health_for_subs unit tests
# ---------------------------------------------------------------------------

class TestAdapterHealthForSubs:
    def test_connected_adapter_not_in_result(self, tmp_path, monkeypatch):
        """Connected adapters are omitted from the health dict (healthy = no entry)."""
        from hermes_cli.kanban import _adapter_health_for_subs
        root = tmp_path / ".hermes"
        root.mkdir(exist_ok=True)
        state = {"platforms": {"slack": {"state": "connected"}}}
        (root / "gateway_state.json").write_text(json.dumps(state))
        monkeypatch.setenv("HERMES_HOME", str(root))

        subs = [_make_sub(platform="slack")]
        health = _adapter_health_for_subs(subs)
        # Connected adapters should NOT appear in health dict
        assert ("default", "slack") not in health or health.get(("default", "slack")) == "connected"

    def test_retrying_adapter_in_health(self, tmp_path, monkeypatch):
        from hermes_cli.kanban import _adapter_health_for_subs
        root = tmp_path / ".hermes"
        root.mkdir(exist_ok=True)
        state = {"platforms": {"telegram": {"state": "retrying"}}}
        (root / "gateway_state.json").write_text(json.dumps(state))
        monkeypatch.setenv("HERMES_HOME", str(root))

        subs = [_make_sub(platform="telegram")]
        health = _adapter_health_for_subs(subs)
        assert health[("default", "telegram")] == "retrying"

    def test_fatal_adapter_in_health(self, tmp_path, monkeypatch):
        from hermes_cli.kanban import _adapter_health_for_subs
        root = tmp_path / ".hermes"
        root.mkdir(exist_ok=True)
        state = {"platforms": {"discord": {"state": "fatal"}}}
        (root / "gateway_state.json").write_text(json.dumps(state))
        monkeypatch.setenv("HERMES_HOME", str(root))

        subs = [_make_sub(platform="discord")]
        health = _adapter_health_for_subs(subs)
        assert health[("default", "discord")] == "fatal"

    def test_missing_state_file_returns_empty(self, tmp_path, monkeypatch):
        from hermes_cli.kanban import _adapter_health_for_subs
        root = tmp_path / ".hermes"
        root.mkdir(exist_ok=True)
        # No gateway_state.json written
        monkeypatch.setenv("HERMES_HOME", str(root))

        subs = [_make_sub(platform="slack")]
        health = _adapter_health_for_subs(subs)
        assert health == {}

    def test_multiplexed_keys_skipped(self, tmp_path, monkeypatch):
        """Keys like 'profile:slack' should be skipped."""
        from hermes_cli.kanban import _adapter_health_for_subs
        root = tmp_path / ".hermes"
        root.mkdir(exist_ok=True)
        state = {"platforms": {
            "slack": {"state": "connected"},
            "work:slack": {"state": "fatal"},
        }}
        (root / "gateway_state.json").write_text(json.dumps(state))
        monkeypatch.setenv("HERMES_HOME", str(root))

        subs = [_make_sub(platform="slack")]
        health = _adapter_health_for_subs(subs)
        # Only bare key should appear
        assert ("default", "slack") in health or len(health) == 0  # connected may be included or omitted
        assert ("default", "work:slack") not in health

    def test_profile_subdirectory_scanned(self, tmp_path, monkeypatch):
        """Profiles under ~/.hermes/profiles/<name>/ are scanned."""
        from hermes_cli.kanban import _adapter_health_for_subs
        root = tmp_path / ".hermes"
        root.mkdir(exist_ok=True)
        prof_dir = root / "profiles" / "work"
        prof_dir.mkdir(parents=True)
        (prof_dir / "config.yaml").write_text("model: test\n")
        state = {"platforms": {"telegram": {"state": "retrying"}}}
        (prof_dir / "gateway_state.json").write_text(json.dumps(state))
        monkeypatch.setenv("HERMES_HOME", str(root))

        subs = [_make_sub(platform="telegram", notifier_profile="work")]
        health = _adapter_health_for_subs(subs)
        assert health[("work", "telegram")] == "retrying"


# ---------------------------------------------------------------------------
# _cmd_notify_list annotation integration tests
# ---------------------------------------------------------------------------

class TestNotifyListAnnotation:
    def test_healthy_adapter_no_annotation(self, kanban_home, tmp_path, monkeypatch, capsys):
        """When adapter is connected, no annotation appears."""
        from hermes_cli.kanban import _cmd_notify_list
        conn = kb.connect()
        try:
            tid = kb.create_task(conn, title="test", assignee="w1")
            kb.add_notify_sub(
                conn, task_id=tid, platform="slack", chat_id="C123",
                notifier_profile="default",
            )
        finally:
            conn.close()

        # Write a healthy gateway state
        state = {"platforms": {"slack": {"state": "connected"}}}
        (kanban_home / "gateway_state.json").write_text(json.dumps(state))
        monkeypatch.setenv("HERMES_HOME", str(kanban_home))

        args = SimpleNamespace(task_id=tid, json=False)
        rc = _cmd_notify_list(args)
        assert rc == 0
        out = capsys.readouterr().out
        assert "adapter disconnected" not in out

    def test_disconnected_adapter_annotated_text(self, kanban_home, tmp_path, monkeypatch, capsys):
        """When adapter state is missing, annotation appears in text output."""
        from hermes_cli.kanban import _cmd_notify_list
        conn = kb.connect()
        try:
            tid = kb.create_task(conn, title="test", assignee="w1")
            kb.add_notify_sub(
                conn, task_id=tid, platform="telegram", chat_id="999",
                notifier_profile="default",
            )
        finally:
            conn.close()

        # No gateway_state.json → adapter unknown → annotated
        monkeypatch.setenv("HERMES_HOME", str(kanban_home))

        args = SimpleNamespace(task_id=tid, json=False)
        rc = _cmd_notify_list(args)
        assert rc == 0
        out = capsys.readouterr().out
        assert "adapter disconnected" in out

    def test_retrying_adapter_annotated_with_state(self, kanban_home, tmp_path, monkeypatch, capsys):
        """Retrying state produces 'adapter disconnected (retrying)' annotation."""
        from hermes_cli.kanban import _cmd_notify_list
        conn = kb.connect()
        try:
            tid = kb.create_task(conn, title="test", assignee="w1")
            kb.add_notify_sub(
                conn, task_id=tid, platform="discord", chat_id="ch1",
                notifier_profile="default",
            )
        finally:
            conn.close()

        state = {"platforms": {"discord": {"state": "retrying"}}}
        (kanban_home / "gateway_state.json").write_text(json.dumps(state))
        monkeypatch.setenv("HERMES_HOME", str(kanban_home))

        args = SimpleNamespace(task_id=tid, json=False)
        rc = _cmd_notify_list(args)
        assert rc == 0
        out = capsys.readouterr().out
        assert "adapter disconnected (retrying)" in out

    def test_json_output_includes_adapter_health(self, kanban_home, tmp_path, monkeypatch, capsys):
        """JSON output includes adapter_health field when disconnected."""
        from hermes_cli.kanban import _cmd_notify_list
        conn = kb.connect()
        try:
            tid = kb.create_task(conn, title="test", assignee="w1")
            kb.add_notify_sub(
                conn, task_id=tid, platform="telegram", chat_id="999",
                notifier_profile="default",
            )
        finally:
            conn.close()

        # No state file → disconnected
        monkeypatch.setenv("HERMES_HOME", str(kanban_home))

        args = SimpleNamespace(task_id=tid, json=True)
        rc = _cmd_notify_list(args)
        assert rc == 0
        out = capsys.readouterr().out
        data = json.loads(out)
        assert len(data) == 1
        assert "adapter_health" in data[0]
        assert "adapter disconnected" in data[0]["adapter_health"]

    def test_json_output_no_adapter_health_when_connected(self, kanban_home, tmp_path, monkeypatch, capsys):
        """JSON output omits adapter_health when adapter is connected."""
        from hermes_cli.kanban import _cmd_notify_list
        conn = kb.connect()
        try:
            tid = kb.create_task(conn, title="test", assignee="w1")
            kb.add_notify_sub(
                conn, task_id=tid, platform="slack", chat_id="C1",
                notifier_profile="default",
            )
        finally:
            conn.close()

        state = {"platforms": {"slack": {"state": "connected"}}}
        (kanban_home / "gateway_state.json").write_text(json.dumps(state))
        monkeypatch.setenv("HERMES_HOME", str(kanban_home))

        args = SimpleNamespace(task_id=tid, json=True)
        rc = _cmd_notify_list(args)
        assert rc == 0
        out = capsys.readouterr().out
        data = json.loads(out)
        assert len(data) == 1
        # Connected → no adapter_health key
        assert "adapter_health" not in data[0]

    def test_existing_platforms_unaffected(self, kanban_home, tmp_path, monkeypatch, capsys):
        """Existing Slack/Discord/Telegram delivery paths still work with annotation."""
        from hermes_cli.kanban import _cmd_notify_list
        conn = kb.connect()
        try:
            tid = kb.create_task(conn, title="test", assignee="w1")
            # Subscribe on multiple platforms
            for plat, cid in [("slack", "C1"), ("discord", "ch1"), ("telegram", "999")]:
                kb.add_notify_sub(
                    conn, task_id=tid, platform=plat, chat_id=cid,
                    notifier_profile="default",
                )
        finally:
            conn.close()

        # All connected
        state = {"platforms": {
            "slack": {"state": "connected"},
            "discord": {"state": "connected"},
            "telegram": {"state": "connected"},
        }}
        (kanban_home / "gateway_state.json").write_text(json.dumps(state))
        monkeypatch.setenv("HERMES_HOME", str(kanban_home))

        args = SimpleNamespace(task_id=tid, json=False)
        rc = _cmd_notify_list(args)
        assert rc == 0
        out = capsys.readouterr().out
        assert "slack:C1" in out
        assert "discord:ch1" in out
        assert "telegram:999" in out
        assert "adapter disconnected" not in out
