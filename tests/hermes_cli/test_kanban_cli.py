"""Tests for the kanban CLI surface (hermes_cli.kanban)."""

from __future__ import annotations

import argparse
import json
import os
import threading
from pathlib import Path

import pytest

from hermes_cli import kanban as kc
from hermes_cli import kanban_db as kb


def _create_via_cli(kanban_home, title: str, *extra_args: str) -> int:
    """Invoke `kanban create <title> <extra_args>` through the real CLI
    entry point and return the integer exit code. ``kanban_home`` is the
    pytest fixture that sets HERMES_KANBAN_HOME; we accept it as a
    positional so callers can't forget to request the fixture.

    Captured output (stdout/stderr) flows through pytest's capsys, so
    assertions on ``capsys.readouterr()`` see exactly what the CLI
    printed — including the depth-cap error path's stderr message.
    """
    import argparse
    _wrap = argparse.ArgumentParser(prog="/kanban-wrap", add_help=False)
    _top_sub = _wrap.add_subparsers(dest="_top")
    kanban_parser = kc.build_parser(_top_sub)
    kanban_parser.prog = "/kanban"
    tokens = ["create", title, *extra_args]
    args = kanban_parser.parse_args(tokens)
    return kc.kanban_command(args)


@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    return home


# ---------------------------------------------------------------------------
# Workspace flag parsing
# ---------------------------------------------------------------------------







# ---------------------------------------------------------------------------
# run_slash smoke tests (end-to-end via the same entry both CLI and gateway use)
# ---------------------------------------------------------------------------



def test_kanban_list_json_includes_session_id(kanban_home):
    """JSON output exposes `session_id` so external clients (Scarf, web
    dashboards) don't need a side query to filter by chat session."""
    from hermes_cli import kanban_db as kb
    with kb.connect() as conn:
        kb.create_task(
            conn, title="acp task", assignee="alice", session_id="acp-x"
        )
    raw = kc.run_slash("list --json")
    payload = json.loads(raw)
    assert any(
        row.get("title") == "acp task"
        and row.get("session_id") == "acp-x"
        for row in payload
    )


def test_kanban_show_text_renders_graph_with_open_connection(kanban_home):
    with kb.connect_closing() as conn:
        parent_id = kb.create_task(conn, title="parent task")
        child_id = kb.create_task(conn, title="child task")
        kb.link_tasks(conn, parent_id=parent_id, child_id=child_id)

    output = kc.run_slash(f"show {child_id}")

    assert f"Task {child_id}: child task" in output
    assert f"parents:   {parent_id}" in output
    assert "Cannot operate on a closed database" not in output


def test_board_override_is_isolated_per_concurrent_call(kanban_home, monkeypatch):
    kb.create_board("alpha")
    kb.create_board("beta")

    parser = argparse.ArgumentParser(prog="hermes", add_help=False)
    sub = parser.add_subparsers(dest="command")
    kc.build_parser(sub)

    barrier = threading.Barrier(2)
    original_init_db = kb.init_db

    def slow_init_db(*args, **kwargs):
        try:
            barrier.wait(timeout=5)
        except threading.BrokenBarrierError:
            pass
        return original_init_db(*args, **kwargs)

    monkeypatch.setattr(kb, "init_db", slow_init_db)

    failures: list[str] = []

    def worker(board: str, title: str) -> None:
        args = parser.parse_args(["kanban", "--board", board, "create", title])
        rc = kc.kanban_command(args)
        if rc != 0:
            failures.append(f"{board}:{rc}")

    t1 = threading.Thread(target=worker, args=("alpha", "alpha-task"))
    t2 = threading.Thread(target=worker, args=("beta", "beta-task"))
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert failures == []

    with kb.connect_closing(board="alpha") as conn:
        alpha_titles = [row.title for row in kb.list_tasks(conn, limit=100)]
    with kb.connect_closing(board="beta") as conn:
        beta_titles = [row.title for row in kb.list_tasks(conn, limit=100)]

    assert alpha_titles == ["alpha-task"]
    assert beta_titles == ["beta-task"]


# ---------------------------------------------------------------------------
# Integration with the COMMAND_REGISTRY
# ---------------------------------------------------------------------------






# ---------------------------------------------------------------------------
# reclaim + reassign CLI smoke tests
# ---------------------------------------------------------------------------

def test_run_slash_reclaim_running_task(kanban_home):
    import re
    import time
    import secrets
    from hermes_cli import kanban_db as kb

    out1 = kc.run_slash("create 'stuck worker task' --assignee broken-model")
    m = re.search(r"(t_[a-f0-9]+)", out1)
    assert m
    tid = m.group(1)

    # Simulate a running claim outside TTL.
    conn = kb.connect()
    try:
        lock = secrets.token_hex(4)
        conn.execute(
            "UPDATE tasks SET status='running', claim_lock=?, claim_expires=?, "
            "worker_pid=? WHERE id=?",
            (lock, int(time.time()) + 3600, 4242, tid),
        )
        conn.execute(
            "INSERT INTO task_runs (task_id, status, claim_lock, claim_expires, "
            "worker_pid, started_at) VALUES (?, 'running', ?, ?, ?, ?)",
            (tid, lock, int(time.time()) + 3600, 4242, int(time.time())),
        )
        rid = conn.execute("SELECT last_insert_rowid()").fetchone()[0]
        conn.execute("UPDATE tasks SET current_run_id=? WHERE id=?", (rid, tid))
        conn.commit()
    finally:
        conn.close()

    out = kc.run_slash(f"reclaim {tid} --reason 'test'")
    assert "Reclaimed" in out, out
    # Status back to ready.
    out2 = kc.run_slash(f"show {tid}")
    assert "ready" in out2.lower()




# ---------------------------------------------------------------------------
# /kanban specify — slash surface (same entry point CLI + gateway use)
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# /kanban help / no-args / unknown-action UX (issue #21794)
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# kanban_create CLI: kanban.max_depth cap surfacing
# ---------------------------------------------------------------------------


def _set_kanban_config(monkeypatch, config: dict) -> None:
    """Point load_config_readonly at a canned config dict (the depth guard
    reads it via a local import, so patching the module attribute works)."""
    from hermes_cli import config as cfg_mod

    monkeypatch.setattr(cfg_mod, "load_config_readonly", lambda: config)


def test_cli_create_reports_depth_cap_on_stderr(kanban_home, monkeypatch, capsys):
    """CLI create beyond kanban.max_depth fails: stderr names the limit,
    exit code is non-zero, and no task is created."""
    _set_kanban_config(monkeypatch, {"kanban": {"max_depth": 3}})
    with kb.connect_closing() as conn:
        root = kb.create_task(conn, title="root", assignee="ops")
        c1 = kb.create_task(conn, title="c1", assignee="ops", parents=[root])
        c2 = kb.create_task(conn, title="c2", assignee="ops", parents=[c1])
        before = [t.id for t in kb.list_tasks(conn, limit=100)]

    rc = _create_via_cli(kanban_home, "too deep", "--parent", c2, "--assignee", "ops")

    captured = capsys.readouterr()
    assert rc == 1
    assert "kanban: cannot create child at depth 4" in captured.err
    assert "kanban.max_depth is 3" in captured.err
    assert not captured.out
    with kb.connect_closing() as conn:
        after = [t.id for t in kb.list_tasks(conn, limit=100)]
    assert after == before  # rejected create wrote nothing


def test_cli_create_within_cap_still_succeeds(kanban_home, monkeypatch, capsys):
    """A normal CLI create (within the cap) still succeeds with exit 0."""
    _set_kanban_config(monkeypatch, {"kanban": {"max_depth": 3}})
    with kb.connect_closing() as conn:
        root = kb.create_task(conn, title="root", assignee="ops")
        c1 = kb.create_task(conn, title="c1", assignee="ops", parents=[root])

    rc = _create_via_cli(kanban_home, "within cap", "--parent", c1, "--assignee", "ops")

    captured = capsys.readouterr()
    assert rc == 0
    assert "Created " in captured.out
    assert "cannot create child" not in captured.out
    assert "cannot create child" not in captured.err
    with kb.connect_closing() as conn:
        ids = [t.id for t in kb.list_tasks(conn, limit=100)]
    assert len(ids) == 3  # root, c1, the new within-cap child


def test_cli_create_default_cap_when_config_absent(kanban_home, capsys):
    """No kanban.max_depth config -> the default cap (5) applies, so a
    depth-6 child created via the CLI fails naming 5."""
    with kb.connect_closing() as conn:
        prev: str = ""
        for i in range(5):  # depths 1..5 — exactly at the default cap
            prev = kb.create_task(
                conn, title=f"t{i}", parents=[prev] if prev else []
            )

    rc = _create_via_cli(kanban_home, "depth six", "--parent", prev, "--assignee", "ops")

    captured = capsys.readouterr()
    assert rc == 1
    assert "cannot create child at depth 6" in captured.err
    assert "kanban.max_depth is 5" in captured.err


def test_cli_create_custom_cap_10_respected(kanban_home, monkeypatch, capsys):
    """A custom kanban.max_depth of 10 is honored end-to-end: a chain of
    exactly 10 succeeds, and the CLI rejects depth 11 with a non-zero exit
    and an error naming the configured limit."""
    _set_kanban_config(monkeypatch, {"kanban": {"max_depth": 10}})
    with kb.connect_closing() as conn:
        prev: str = ""
        for i in range(10):  # depths 1..10 — exactly at the custom cap
            prev = kb.create_task(
                conn, title=f"t{i}", parents=[prev] if prev else []
            )
        before = [t.id for t in kb.list_tasks(conn, limit=100)]

    rc = _create_via_cli(kanban_home, "depth eleven", "--parent", prev, "--assignee", "ops")

    captured = capsys.readouterr()
    assert rc == 1
    assert "kanban: cannot create child at depth 11" in captured.err
    assert "kanban.max_depth is 10" in captured.err
    assert not captured.out
    with kb.connect_closing() as conn:
        after = [t.id for t in kb.list_tasks(conn, limit=100)]
    assert after == before  # rejected create wrote nothing


def test_cli_create_help_mentions_depth_cap():
    """`kanban create --help` documents the cap so usage text does not
    contradict the enforced behavior."""
    help_text = kc.run_slash("create -h")
    assert "kanban.max_depth" in help_text
    assert "default 5" in help_text


