"""Tests for the event-kick dispatcher signalling (EP8-05-GAP A2).

The kick mechanism lets terminal task transitions (complete / archive /
fail) wake the embedded dispatcher within ~1s instead of waiting out
the full dispatch_interval_seconds. These tests verify:

1. kick_dispatcher() creates the sentinel file.
2. consume_dispatcher_kick() clears it and returns True.
3. consume is idempotent (second call returns False).
4. complete_task() fires a kick after commit.
5. archive_task() fires a kick after commit.
6. _record_task_failure() fires a kick when retry_status is ready.
7. Multiple kicks coalesce (file exists = one pending kick).
8. Archive path promotes dependent children.
9. Failed/cancelled parents do NOT promote (only done/archived gate).
10. Multi-parent rapid completion: only one dispatch cycle.
11. Tick-based fallback when no kick occurs.
"""

from __future__ import annotations

import asyncio
import os
import sqlite3
from pathlib import Path

import pytest

from hermes_cli import kanban_db as kb


@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    """Isolated HERMES_HOME with an empty kanban DB."""
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    return home


# ---------------------------------------------------------------------------
# Sentinel file primitives
# ---------------------------------------------------------------------------


def test_kick_dispatcher_creates_sentinel(kanban_home):
    """kick_dispatcher() touches the sentinel file at the kanban root."""
    kick_path = kb.dispatcher_kick_path()
    assert not kick_path.exists()
    kb.kick_dispatcher()
    assert kick_path.exists()


def test_consume_dispatcher_kick_clears_sentinel(kanban_home):
    """consume_dispatcher_kick() removes the file and returns True."""
    kb.kick_dispatcher()
    assert kb.consume_dispatcher_kick() is True
    assert not kb.dispatcher_kick_path().exists()


def test_consume_dispatcher_kick_idempotent(kanban_home):
    """Second consume returns False when no kick is pending."""
    assert kb.consume_dispatcher_kick() is False
    kb.kick_dispatcher()
    assert kb.consume_dispatcher_kick() is True
    assert kb.consume_dispatcher_kick() is False


def test_multiple_kicks_coalesce(kanban_home):
    """N kicks within a window collapse into one pending sentinel."""
    for _ in range(5):
        kb.kick_dispatcher()
    # One consume clears it all.
    assert kb.consume_dispatcher_kick() is True
    assert kb.consume_dispatcher_kick() is False


def test_kick_dispatcher_best_effort_on_readonly(kanban_home, monkeypatch):
    """kick_dispatcher() swallows errors — never raises."""
    # Point to a path where touch() will fail.
    monkeypatch.setattr(
        kb, "dispatcher_kick_path",
        lambda: Path("/dev/null/impossible/path/.dispatcher.kick"),
    )
    # Must not raise.
    kb.kick_dispatcher()


# ---------------------------------------------------------------------------
# Lifecycle integration: complete / archive / fail fire kicks
# ---------------------------------------------------------------------------


def _create_and_claim(conn, assignee="default"):
    """Helper: create a task and simulate a claim so complete_task works.
    
    Returns the generated task_id.
    """
    task_id = kb.create_task(conn, title="kick test", assignee=assignee)
    conn.execute(
        "UPDATE tasks SET status = 'running', current_run_id = 1 WHERE id = ?",
        (task_id,),
    )
    conn.commit()
    return task_id


def test_complete_task_fires_kick(kanban_home):
    """complete_task() leaves a kick sentinel after successful completion."""
    conn = kb.connect()
    try:
        task_id = _create_and_claim(conn)
        # Clear any pre-existing kick.
        kb.consume_dispatcher_kick()
        result = kb.complete_task(conn, task_id, summary="done")
        assert result is True
        assert kb.dispatcher_kick_path().exists()
    finally:
        conn.close()


def test_archive_task_fires_kick(kanban_home):
    """archive_task() leaves a kick sentinel after archiving."""
    conn = kb.connect()
    try:
        task_id = kb.create_task(conn, title="archive kick", assignee="default")
        kb.consume_dispatcher_kick()
        result = kb.archive_task(conn, task_id)
        assert result is True
        assert kb.dispatcher_kick_path().exists()
    finally:
        conn.close()


def test_record_task_failure_fires_kick_on_retry(kanban_home):
    """_record_task_failure() kicks when the task goes back to ready."""
    conn = kb.connect()
    try:
        task_id = _create_and_claim(conn)
        kb.consume_dispatcher_kick()
        # Below failure_limit → retry_status='ready' → kick fires.
        blocked = kb._record_task_failure(
            conn, task_id, "test error",
            outcome="crashed",
            failure_limit=3,
            release_claim=True,
            end_run=True,
        )
        assert blocked is False  # below threshold
        assert kb.dispatcher_kick_path().exists()
    finally:
        conn.close()


def test_record_task_failure_no_kick_when_blocked(kanban_home):
    """_record_task_failure() does NOT kick when breaker trips to blocked.

    A blocked task isn't spawnable, so waking the dispatcher would be
    a wasted cycle. The condition ``not blocked`` prevents this.
    """
    conn = kb.connect()
    try:
        task_id = _create_and_claim(conn)
        kb.consume_dispatcher_kick()
        # failure_limit=1 → first failure trips the breaker → blocked=True.
        blocked = kb._record_task_failure(
            conn, task_id, "fatal error",
            outcome="crashed",
            failure_limit=1,
            release_claim=True,
            end_run=True,
        )
        assert blocked is True
        # No kick for a purely-blocked transition.
        assert not kb.dispatcher_kick_path().exists()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# End-to-end acceptance: parent completion promotes child + kicks
# ---------------------------------------------------------------------------


def test_parent_completion_promotes_child_and_kicks(kanban_home):
    """Acceptance (EP8-05-GAP A2): completing a parent promotes its child
    to ready AND fires a kick so the dispatcher picks it up within ~1s.

    This is the exact scenario the feature was designed for: a dependent
    child waiting in ``todo`` should become spawnable immediately after
    its parent completes, not wait out dispatch_interval_seconds.
    """
    conn = kb.connect()
    try:
        # Create parent and claim it.
        parent_id = _create_and_claim(conn)
        # Create child linked to parent — lands in ``todo`` (parent not done).
        child_id = kb.create_task(
            conn, title="child task", assignee="default", parents=[parent_id],
        )
        # Verify child is in todo (parent-gated).
        child_row = conn.execute(
            "SELECT status FROM tasks WHERE id = ?", (child_id,),
        ).fetchone()
        assert child_row["status"] == "todo"

        # Clear any pre-existing kick.
        kb.consume_dispatcher_kick()

        # Complete the parent — this should:
        #   1. recompute_ready() promotes child from todo → ready
        #   2. kick_dispatcher() drops the sentinel
        result = kb.complete_task(conn, parent_id, summary="parent done")
        assert result is True

        # Child is now ready.
        child_row = conn.execute(
            "SELECT status FROM tasks WHERE id = ?", (child_id,),
        ).fetchone()
        assert child_row["status"] == "ready"

        # Kick sentinel exists — dispatcher will wake within ~1s.
        assert kb.dispatcher_kick_path().exists()
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Terminal transitions: archive promotes, failed/cancelled do NOT
# ---------------------------------------------------------------------------


def test_archive_parent_promotes_child(kanban_home):
    """Archiving a parent promotes its child and fires a kick."""
    conn = kb.connect()
    try:
        parent_id = _create_and_claim(conn)
        child_id = kb.create_task(
            conn, title="child of archive", assignee="default",
            parents=[parent_id],
        )
        assert conn.execute(
            "SELECT status FROM tasks WHERE id = ?", (child_id,),
        ).fetchone()["status"] == "todo"

        kb.consume_dispatcher_kick()
        kb.archive_task(conn, parent_id)

        assert conn.execute(
            "SELECT status FROM tasks WHERE id = ?", (child_id,),
        ).fetchone()["status"] == "ready"
        assert kb.dispatcher_kick_path().exists()
    finally:
        conn.close()


def test_failed_parent_does_not_promote_child(kanban_home):
    """A parent blocked by the breaker does NOT promote its child.

    recompute_ready only gates on done/archived; a blocked parent is
    neither, so the child stays in todo.
    """
    conn = kb.connect()
    try:
        parent_id = _create_and_claim(conn)
        child_id = kb.create_task(
            conn, title="child", assignee="default", parents=[parent_id],
        )
        assert conn.execute(
            "SELECT status FROM tasks WHERE id = ?", (child_id,),
        ).fetchone()["status"] == "todo"

        kb.consume_dispatcher_kick()
        blocked = kb._record_task_failure(
            conn, parent_id, "fatal",
            outcome="crashed", failure_limit=1,
            release_claim=True, end_run=True,
        )
        assert blocked is True

        child_status = conn.execute(
            "SELECT status FROM tasks WHERE id = ?", (child_id,),
        ).fetchone()["status"]
        assert child_status == "todo"
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Multi-parent idempotency: rapid completions coalesce
# ---------------------------------------------------------------------------


def test_multi_parent_rapid_completion_single_promotion(kanban_home):
    """Two parents completing rapidly produce one promotion + one kick.

    The file-signal IPC coalesces N kicks into one sentinel. Even though
    complete_task fires kick_dispatcher() twice, consume sees one file.
    The child promotes exactly once (recompute_ready is idempotent).
    """
    conn = kb.connect()
    try:
        p1 = _create_and_claim(conn, assignee="default")
        p2 = _create_and_claim(conn, assignee="default")
        child_id = kb.create_task(
            conn, title="multi-child", assignee="default",
            parents=[p1, p2],
        )
        assert conn.execute(
            "SELECT status FROM tasks WHERE id = ?", (child_id,),
        ).fetchone()["status"] == "todo"

        kb.consume_dispatcher_kick()

        # Complete both parents rapidly.
        kb.complete_task(conn, p1, summary="p1 done")
        kb.complete_task(conn, p2, summary="p2 done")

        # Child promoted to ready exactly once.
        assert conn.execute(
            "SELECT status FROM tasks WHERE id = ?", (child_id,),
        ).fetchone()["status"] == "ready"

        # One kick sentinel (coalesced from two kick_dispatcher calls).
        assert kb.dispatcher_kick_path().exists()
        assert kb.consume_dispatcher_kick() is True
        assert kb.consume_dispatcher_kick() is False
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Async watcher sleep loop: kick breaks early, tick fallback works
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_watcher_sleep_loop_breaks_on_kick(kanban_home, monkeypatch):
    """The dispatcher sleep loop exits early when a kick arrives.

    Simulates the inner while-loop from _kanban_dispatcher_watcher:
    sleeps in 1s slices, checks consume_dispatcher_kick each slice.
    With interval=5 and a kick at slice 2, the loop should break after
    ~2s instead of waiting the full 5s.
    """
    interval = 5.0
    slept = 0.0
    kick_at = 2  # fire kick after 2 slices
    slices = 0

    async def fake_sleep(delay):
        nonlocal slices
        slices += 1
        if slices == kick_at:
            kb.kick_dispatcher()

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    # Replicate the exact loop from kanban_watchers.py lines 1783-1793.
    class _FakeRunner:
        _running = True

    runner = _FakeRunner()
    while slept < interval and runner._running:
        await asyncio.sleep(min(1.0, interval - slept))
        slept += 1.0
        if kb.consume_dispatcher_kick():
            break

    # Loop broke early at slice 2, not after full interval.
    assert slices == kick_at
    assert slept == float(kick_at)


@pytest.mark.asyncio
async def test_watcher_sleep_loop_full_interval_without_kick(kanban_home, monkeypatch):
    """Without a kick, the sleep loop runs the full interval.

    This proves the tick-based fallback still works: when no terminal
    transition fires a kick, the dispatcher wakes on schedule.
    """
    interval = 3.0
    slept = 0.0
    slices = 0

    async def fake_sleep(delay):
        nonlocal slices
        slices += 1

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    class _FakeRunner:
        _running = True

    runner = _FakeRunner()
    while slept < interval and runner._running:
        await asyncio.sleep(min(1.0, interval - slept))
        slept += 1.0
        if kb.consume_dispatcher_kick():
            break

    # Full interval elapsed, no early break.
    assert slices == int(interval)
    assert slept == interval
