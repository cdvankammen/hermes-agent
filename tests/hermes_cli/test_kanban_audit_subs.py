"""Tests for the read-only subscription coverage audit engine."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli.kanban_audit_subs import run_audit, format_human_summary, LIVE_STATUSES


@pytest.fixture
def audit_conn(tmp_path, monkeypatch):
    """Create an isolated kanban DB for audit tests."""
    db_path = tmp_path / "kanban_test.db"
    monkeypatch.setenv("HERMES_KANBAN_DB", str(db_path))
    # Clear any cached init state so we get a fresh DB
    kb._INITIALIZED_PATHS.discard(str(db_path.resolve()))
    conn = kb.connect(db_path=db_path)
    yield conn
    conn.close()


def _create_task(conn, task_id: str, title: str, status: str = "todo"):
    """Insert a task row directly for testing."""
    conn.execute(
        "INSERT OR REPLACE INTO tasks (id, title, status, created_at, workspace_kind) "
        "VALUES (?, ?, ?, ?, 'scratch')",
        (task_id, title, status, int(time.time())),
    )
    conn.commit()


def _add_sub(conn, task_id: str, platform: str, chat_id: str, thread_id: str = ""):
    """Insert a notify sub row directly for testing."""
    conn.execute(
        "INSERT OR REPLACE INTO kanban_notify_subs "
        "(task_id, platform, chat_id, thread_id, created_at, last_event_id, delivery_mode) "
        "VALUES (?, ?, ?, ?, ?, 0, 'notify')",
        (task_id, platform, chat_id, thread_id, int(time.time())),
    )
    conn.commit()


class TestRunAudit:
    def test_valid_subscription(self, audit_conn):
        _create_task(audit_conn, "t_valid", "Valid card", "todo")
        _add_sub(audit_conn, "t_valid", "discord", "1512401115608518707", "1538224761245536266")

        result = run_audit(audit_conn, board="test-board")

        assert result["summary"]["live_cards_total"] == 1
        assert result["summary"]["fully_subscribed"] == 1
        assert result["summary"]["missing_canonical"] == 0
        assert result["summary"]["invalid_canonical"] == 0
        assert result["summary"]["coverage_pct"] == 100.0
        assert result["missing"] == []
        assert result["invalid"] == []

    def test_missing_subscription(self, audit_conn):
        _create_task(audit_conn, "t_missing", "Missing card", "todo")

        result = run_audit(audit_conn, board="test-board")

        assert result["summary"]["missing_canonical"] == 1
        assert len(result["missing"]) == 1
        assert result["missing"][0]["task_id"] == "t_missing"
        assert result["missing"][0]["status"] == "todo"
        assert result["summary"]["coverage_pct"] == 0.0

    def test_invalid_subscription(self, audit_conn):
        _create_task(audit_conn, "t_invalid", "Invalid card", "ready")
        _add_sub(audit_conn, "t_invalid", "discord", "1512401115608518707", "wrong-thread")

        result = run_audit(audit_conn, board="test-board")

        assert result["summary"]["invalid_canonical"] == 1
        assert len(result["invalid"]) == 1
        assert result["invalid"][0]["task_id"] == "t_invalid"
        assert result["invalid"][0]["current_subscriptions"][0]["thread_id"] == "wrong-thread"

    def test_non_live_card_ignored(self, audit_conn):
        _create_task(audit_conn, "t_done", "Done card", "done")
        _create_task(audit_conn, "t_archived", "Archived card", "archived")
        _create_task(audit_conn, "t_live", "Live card", "todo")

        result = run_audit(audit_conn, board="test-board")

        assert result["summary"]["live_cards_total"] == 1
        assert result["summary"]["missing_canonical"] == 1
        assert result["missing"][0]["task_id"] == "t_live"

    def test_empty_board(self, audit_conn):
        result = run_audit(audit_conn, board="test-board")

        assert result["summary"]["live_cards_total"] == 0
        assert result["summary"]["coverage_pct"] == 100.0
        assert result["missing"] == []
        assert result["invalid"] == []

    def test_extra_non_canonical_subs_are_valid(self, audit_conn):
        _create_task(audit_conn, "t_extra", "Extra subs card", "running")
        _add_sub(audit_conn, "t_extra", "discord", "1512401115608518707", "1538224761245536266")
        _add_sub(audit_conn, "t_extra", "telegram", "-100123", "456")

        result = run_audit(audit_conn, board="test-board")

        assert result["summary"]["fully_subscribed"] == 1
        assert result["summary"]["missing_canonical"] == 0

    def test_worst_offenders_by_status(self, audit_conn):
        _create_task(audit_conn, "t_todo1", "Todo missing 1", "todo")
        _create_task(audit_conn, "t_todo2", "Todo missing 2", "todo")
        _create_task(audit_conn, "t_ready1", "Ready missing", "ready")

        result = run_audit(audit_conn, board="test-board")

        assert result["worst_offenders"]["by_status"]["todo"] == 2
        assert result["worst_offenders"]["by_status"]["ready"] == 1
        assert result["worst_offenders"]["by_status"]["running"] == 0

    def test_read_only_no_mutations(self, audit_conn):
        _create_task(audit_conn, "t_ro", "Read-only test", "todo")
        _add_sub(audit_conn, "t_ro", "discord", "1512401115608518707", "1538224761245536266")

        before_tasks = audit_conn.execute(
            "SELECT COUNT(*), SUM(LENGTH(id) + LENGTH(title) + LENGTH(status))"
            " FROM tasks WHERE status IN ('triage','todo','ready','running','blocked')"
        ).fetchone()
        before_subs = audit_conn.execute(
            "SELECT COUNT(*), SUM(LENGTH(task_id) + LENGTH(platform))"
            " FROM kanban_notify_subs"
        ).fetchone()

        run_audit(audit_conn, board="test-board")

        after_tasks = audit_conn.execute(
            "SELECT COUNT(*), SUM(LENGTH(id) + LENGTH(title) + LENGTH(status))"
            " FROM tasks WHERE status IN ('triage','todo','ready','running','blocked')"
        ).fetchone()
        after_subs = audit_conn.execute(
            "SELECT COUNT(*), SUM(LENGTH(task_id) + LENGTH(platform))"
            " FROM kanban_notify_subs"
        ).fetchone()

        assert before_tasks == after_tasks, "tasks table mutated by read-only audit"
        assert before_subs == after_subs, "kanban_notify_subs table mutated by read-only audit"


class TestFormatHumanSummary:
    def test_clean_board(self, audit_conn):
        _create_task(audit_conn, "t_ok", "OK card", "todo")
        _add_sub(audit_conn, "t_ok", "discord", "1512401115608518707", "1538224761245536266")

        result = run_audit(audit_conn, board="test-board")
        text = format_human_summary(result)

        assert "All subscribed" in text
        assert "100.00%" in text

    def test_gaps_reported(self, audit_conn):
        _create_task(audit_conn, "t_gap", "Gap card", "blocked")

        result = run_audit(audit_conn, board="test-board")
        text = format_human_summary(result)

        assert "Missing (1)" in text
        assert "t_gap" in text
        assert "--fix" in text
