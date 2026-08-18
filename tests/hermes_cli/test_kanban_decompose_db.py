"""Tests for kb.decompose_triage_task — the DB-layer atomic fan-out
from the triage column. LLM-free by design.
"""

from __future__ import annotations

from pathlib import Path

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


def _create_triage(conn, title="rough idea", body=None, assignee=None, tenant=None):
    return kb.create_task(
        conn,
        title=title,
        body=body,
        assignee=assignee,
        tenant=tenant,
        triage=True,
    )


def test_decompose_creates_children_and_promotes_root(kanban_home):
    with kb.connect() as conn:
        tid = _create_triage(conn, title="ship a feature")
        assert kb.get_task(conn, tid).status == "triage"

    children = [
        {"title": "research", "body": "look at prior art", "assignee": "researcher", "parents": []},
        {"title": "build it", "body": "write code", "assignee": "engineer", "parents": [0]},
    ]
    with kb.connect() as conn:
        child_ids = kb.decompose_triage_task(
            conn,
            tid,
            root_assignee="orchestrator",
            children=children,
            author="decomposer",
        )
    assert child_ids is not None
    assert len(child_ids) == 2

    with kb.connect() as conn:
        root = kb.get_task(conn, tid)
        c0 = kb.get_task(conn, child_ids[0])
        c1 = kb.get_task(conn, child_ids[1])

    # Root flipped to todo with orchestrator assignee, gated by children.
    assert root.status == "todo"
    assert root.assignee == "orchestrator"
    # First child has no internal parents → ready on recompute_ready.
    assert c0.status == "ready"
    assert c0.assignee == "researcher"
    # Second child has parents=[0] → stays in todo until c0 completes.
    assert c1.status == "todo"
    assert c1.assignee == "engineer"


def test_decompose_records_audit_comment_and_event(kanban_home):
    with kb.connect() as conn:
        tid = _create_triage(conn)
        child_ids = kb.decompose_triage_task(
            conn,
            tid,
            root_assignee="orch",
            children=[{"title": "task A", "assignee": "researcher"}],
            author="alice",
        )
    assert child_ids is not None

    with kb.connect() as conn:
        comments = kb.list_comments(conn, tid)
        events = kb.list_events(conn, tid)

    assert any("Decomposed into" in (c.body or "") for c in comments)
    assert any(ev.kind == "decomposed" for ev in events)


def test_decompose_depth_guard_rejects_over_cap(kanban_home, monkeypatch):
    """decompose_triage_task rejects children that would exceed max_depth."""
    from hermes_cli import config as cfg_mod

    monkeypatch.setattr(
        cfg_mod, "load_config_readonly",
        lambda: {"kanban": {"max_depth": 3}},
    )
    with kb.connect() as conn:
        # Build a chain: root -> c1 -> c2 (c2 is at depth 3).
        root = kb.create_task(conn, title="root", assignee="ops")
        c1 = kb.create_task(conn, title="c1", assignee="ops", parents=[root])
        c2 = kb.create_task(conn, title="c2", assignee="ops", parents=[c1])
        # Now put c2 into triage so we can try to decompose it.
        conn.execute("UPDATE tasks SET status='triage' WHERE id=?", (c2,))

    # Decomposing c2 (depth 3) would create children at depth 4 > cap 3.
    children = [{"title": "sub", "assignee": "ops", "parents": []}]
    with kb.connect() as conn:
        with pytest.raises(ValueError, match="depth 4.*max_depth is 3"):
            kb.decompose_triage_task(
                conn, c2,
                root_assignee="ops",
                children=children,
                author="decomposer",
            )


def test_decompose_depth_guard_allows_within_cap(kanban_home, monkeypatch):
    """decompose_triage_task succeeds when children stay within max_depth."""
    from hermes_cli import config as cfg_mod

    monkeypatch.setattr(
        cfg_mod, "load_config_readonly",
        lambda: {"kanban": {"max_depth": 5}},
    )
    with kb.connect() as conn:
        tid = _create_triage(conn, title="shallow root")

    children = [
        {"title": "a", "assignee": "ops", "parents": []},
        {"title": "b", "assignee": "ops", "parents": [0]},
    ]
    with kb.connect() as conn:
        child_ids = kb.decompose_triage_task(
            conn, tid,
            root_assignee="ops",
            children=children,
            author="decomposer",
        )
    assert child_ids is not None
    assert len(child_ids) == 2


def test_decompose_depth_guard_rejects_out_of_order_sibling_parents(kanban_home, monkeypatch):
    """Sibling parents declared at a LATER index must not under-count depth.

    Regression for the list-order depth pass: a child whose parent index
    appears later in the children array used to read a stale zero and
    slip a tree past kanban.max_depth. Depths are now resolved via
    memoized DFS, so this graph must be rejected identically to the
    in-order declaration of the same graph.
    """
    from hermes_cli import config as cfg_mod

    monkeypatch.setattr(
        cfg_mod, "load_config_readonly",
        lambda: {"kanban": {"max_depth": 5}},
    )
    with kb.connect() as conn:
        root = kb.create_task(conn, title="root", assignee="ops")
        c1 = kb.create_task(conn, title="c1", assignee="ops", parents=[root])
        c2 = kb.create_task(conn, title="c2", assignee="ops", parents=[c1])
        # c2 is at depth 3; decompose it.
        conn.execute("UPDATE tasks SET status='triage' WHERE id=?", (c2,))

    # 4-deep sibling chain declared with parents AFTER their children:
    # n0 <- n1 <- n2 <- n3 <- n4. Deepest child sits at sibling depth 4,
    # i.e. 3 + 4 + 1 = 8 > cap 5 — must be rejected.
    children = [
        {"title": "n0", "assignee": "ops", "parents": [1]},
        {"title": "n1", "assignee": "ops", "parents": [2]},
        {"title": "n2", "assignee": "ops", "parents": [3]},
        {"title": "n3", "assignee": "ops", "parents": [4]},
        {"title": "n4", "assignee": "ops", "parents": []},
    ]
    with kb.connect() as conn:
        with pytest.raises(ValueError, match="depth 8.*max_depth is 5"):
            kb.decompose_triage_task(
                conn, c2,
                root_assignee="ops",
                children=children,
                author="decomposer",
            )




