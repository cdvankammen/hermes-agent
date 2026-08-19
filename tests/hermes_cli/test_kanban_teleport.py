"""Unit + integration tests for cross-board task teleportation.

Covers:
  - successful teleportation with comments/attachments/events/runs preserved
  - source-board archiving (status done + marker comment + archival run)
  - failure rollback (checksum mismatch aborts with no destination changes;
    running-task refusal without --force)
  - one-task-at-a-time rule (missing/duplicate --task => usage error)
  - invalid boards / missing tasks => clear errors

The `kanban_home` fixture pattern mirrors the other kanban CLI tests:
HERMES_HOME points at a tmpdir and Path.home is redirected so the module
under test resolves boards under the sandbox.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli import kanban_teleport as kt


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture
def kanban_home(tmp_path, monkeypatch):
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    return home


def make_board(home: Path, slug: str) -> Path:
    """Create a scratch board under the sandboxed HERMES_HOME."""
    board_dir = home / "boards" / slug
    board_dir.mkdir(parents=True, exist_ok=True)
    kb.init_db(board=slug)
    return board_dir


def seed_task(
    conn: sqlite3.Connection,
    task_id: str,
    *,
    title: str = "teleport me",
    status: str = "todo",
    n_comments: int = 1,
    n_events: int = 5,
    n_runs: int = 2,
) -> dict:
    """Insert a fully-populated task (comments, events, runs) + attachment."""
    now = int(time.time())
    conn.execute(
        "INSERT INTO tasks (id, title, body, assignee, status, priority, "
        "created_by, created_at, workspace_kind) "
        "VALUES (?, ?, ?, ?, ?, 0, 'test', ?, 'scratch')",
        (task_id, title, "body of " + task_id, "default", status, now),
    )
    for i in range(n_comments):
        conn.execute(
            "INSERT INTO task_comments (task_id, author, body, created_at) "
            "VALUES (?, 'tester', ?, ?)",
            (task_id, f"comment {i}", now + i),
        )
    for i in range(n_events):
        conn.execute(
            "INSERT INTO task_events (task_id, run_id, kind, payload, created_at) "
            "VALUES (?, NULL, 'created', ?, ?)",
            (task_id, json.dumps({"i": i}), now + i),
        )
    for i in range(n_runs):
        conn.execute(
            "INSERT INTO task_runs (task_id, profile, status, started_at, "
            "ended_at, outcome, summary) "
            "VALUES (?, 'default', 'done', ?, ?, 'completed', 'ok')",
            (task_id, now + i, now + i + 1),
        )
    conn.commit()
    return {"task_id": task_id, "n_comments": n_comments, "n_events": n_events, "n_runs": n_runs}


def args_for(**kwargs):
    """Build an argparse-ish namespace for cmd_teleport."""
    defaults = {
        "from_board": None,
        "to_board": None,
        "task": None,
        "export_file": None,
        "export_dir": None,
        "import_file": None,
        "import_dir": None,
        "tenant": None,
        "resubscribe": [],
        "force": False,
        "no_files": False,
        "lock_timeout": 30,
        "rollback": False,
        "yes": True,
        "verbose": False,
    }
    defaults.update(kwargs)
    return SimpleNamespace(**defaults)


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------

def test_successful_teleport_preserves_history(kanban_home, capsys):
    src = make_board(kanban_home, "src")
    dst = make_board(kanban_home, "dst")

    # Seed a rich task with an attachment file on the source
    with kb.connect_closing(board="src") as conn:
        info = seed_task(conn, "t_abc123", n_comments=2, n_events=6, n_runs=3)

    att_dir = kt._attachments_root_for_board("src") / "t_abc123"
    att_dir.mkdir(parents=True, exist_ok=True)
    att_file = att_dir / "evidence.txt"
    att_file.write_text("attachment-bytes-12345")
    with kb.connect_closing(board="src") as conn:
        conn.execute(
            "INSERT INTO task_attachments (task_id, filename, stored_path, "
            "content_type, size, uploaded_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("t_abc123", "evidence.txt", str(att_file), "text/plain",
             att_file.stat().st_size, "tester", int(time.time())),
        )
        conn.commit()

    rc = kt.cmd_teleport(args_for(
        from_board="src", to_board="dst", task="t_abc123",
        export_file=str(kanban_home / "teleport-envelope.json"),
    ))
    assert rc == kt.EXIT_OK, capsys.readouterr().err

    # --- Destination has the full copy ---
    with kb.connect_closing(board="dst") as conn:
        rows = conn.execute("SELECT * FROM tasks WHERE id = 't_abc123'").fetchall()
        assert len(rows) == 1
        task = rows[0]
        assert task["title"] == "teleport me"
        assert task["status"] == "todo"          # copied verbatim
        assert task["claim_lock"] is None         # volatile columns cleared
        assert task["worker_pid"] is None
        assert task["current_run_id"] is None

        n_comments = conn.execute(
            "SELECT COUNT(*) FROM task_comments WHERE task_id = 't_abc123'"
        ).fetchone()[0]
        n_events = conn.execute(
            "SELECT COUNT(*) FROM task_events WHERE task_id = 't_abc123'"
        ).fetchone()[0]
        n_runs = conn.execute(
            "SELECT COUNT(*) FROM task_runs WHERE task_id = 't_abc123'"
        ).fetchone()[0]
        n_att = conn.execute(
            "SELECT COUNT(*) FROM task_attachments WHERE task_id = 't_abc123'"
        ).fetchone()[0]
        assert n_comments == 2
        assert n_events == 6
        assert n_runs == 3
        assert n_att == 1

    # Attachment file physically present on destination with same bytes
    dst_att_dir = kt._attachments_root_for_board("dst") / "t_abc123"
    assert (dst_att_dir / "evidence.txt").exists()
    assert (dst_att_dir / "evidence.txt").read_text() == "attachment-bytes-12345"

    # --- Source is archived (retained, not deleted) ---
    with kb.connect_closing(board="src") as conn:
        src_task = conn.execute("SELECT * FROM tasks WHERE id = 't_abc123'").fetchone()
        assert src_task is not None                      # retained
        assert src_task["status"] == "done"              # archived
        assert src_task["completed_at"] is not None      # teleport timestamp
        # Archival comment present
        arch_comment = conn.execute(
            "SELECT body FROM task_comments WHERE task_id = 't_abc123' "
            "AND body LIKE 'Teleported to board dst%'"
        ).fetchone()
        assert arch_comment is not None
        # Archival run present
        arch_run = conn.execute(
            "SELECT summary FROM task_runs WHERE task_id = 't_abc123' "
            "AND summary = 'task teleported to dst'"
        ).fetchone()
        assert arch_run is not None


def test_teleport_preserves_created_at_and_volatile_clear(kanban_home):
    src = make_board(kanban_home, "src")
    dst = make_board(kanban_home, "dst")

    created_at = 1_600_000_000
    with kb.connect_closing(board="src") as conn:
        conn.execute(
            "INSERT INTO tasks (id, title, body, status, created_at, claim_lock, "
            "worker_pid, current_run_id) VALUES (?, 't', 'b', 'ready', ?, 'lock-x', 123, 99)",
            ("t_volatile", created_at),
        )
        conn.commit()

    rc = kt.cmd_teleport(args_for(
        from_board="src", to_board="dst", task="t_volatile",
        export_file=str(kanban_home / "env2.json"),
    ))
    assert rc == kt.EXIT_OK

    with kb.connect_closing(board="dst") as conn:
        task = conn.execute("SELECT * FROM tasks WHERE id = 't_volatile'").fetchone()
        assert task["created_at"] == created_at            # original creation time
        assert task["claim_lock"] is None
        assert task["worker_pid"] is None
        assert task["current_run_id"] is None
        assert task["status"] == "ready"


# ---------------------------------------------------------------------------
# Validation / error paths
# ---------------------------------------------------------------------------

def test_usage_error_missing_flags(kanban_home, capsys):
    rc = kt.cmd_teleport(args_for())
    assert rc == kt.EXIT_USAGE
    err = capsys.readouterr().err
    assert "--from, --to, and --task are required" in err


def test_usage_error_same_board(kanban_home, capsys):
    rc = kt.cmd_teleport(args_for(from_board="same", to_board="same", task="t_x"))
    assert rc == kt.EXIT_USAGE
    assert "--from and --to must differ" in capsys.readouterr().err


def test_invalid_board_clear_error(kanban_home, capsys):
    rc = kt.cmd_teleport(args_for(
        from_board="nope", to_board="also-nope", task="t_x",
    ))
    assert rc == kt.EXIT_DATA
    err = capsys.readouterr().err
    assert "board" in err and "does not exist" in err


def test_missing_task_clear_error(kanban_home, capsys):
    make_board(kanban_home, "src")
    make_board(kanban_home, "dst")
    rc = kt.cmd_teleport(args_for(
        from_board="src", to_board="dst", task="t_ghost",
        export_file=str(kanban_home / "e.json"),
    ))
    assert rc == kt.EXIT_DATA
    assert "task not found on source board" in capsys.readouterr().err


def test_id_collision_on_destination(kanban_home, capsys):
    src = make_board(kanban_home, "src")
    dst = make_board(kanban_home, "dst")
    with kb.connect_closing(board="src") as conn:
        seed_task(conn, "t_dup")
    with kb.connect_closing(board="dst") as conn:
        conn.execute(
            "INSERT INTO tasks (id, title, body, status, created_at) "
            "VALUES ('t_dup', 'already here', 'b', 'todo', 1)",
        )
        conn.commit()

    rc = kt.cmd_teleport(args_for(
        from_board="src", to_board="dst", task="t_dup",
        export_file=str(kanban_home / "e.json"),
    ))
    assert rc == kt.EXIT_DATA
    assert "task id collision on destination" in capsys.readouterr().err


def test_running_task_refused_without_force(kanban_home, capsys):
    src = make_board(kanban_home, "src")
    dst = make_board(kanban_home, "dst")
    with kb.connect_closing(board="src") as conn:
        seed_task(conn, "t_running", status="running")

    rc = kt.cmd_teleport(args_for(
        from_board="src", to_board="dst", task="t_running",
        export_file=str(kanban_home / "e.json"),
    ))
    assert rc == kt.EXIT_STATE
    assert "currently running" in capsys.readouterr().err
    # Nothing moved
    with kb.connect_closing(board="dst") as conn:
        assert conn.execute("SELECT COUNT(*) FROM tasks WHERE id = 't_running'").fetchone()[0] == 0

    # --force allows it; destination status forced to todo, run rewritten crashed
    rc = kt.cmd_teleport(args_for(
        from_board="src", to_board="dst", task="t_running", force=True,
        export_file=str(kanban_home / "e.json"),
    ))
    assert rc == kt.EXIT_OK
    with kb.connect_closing(board="dst") as conn:
        task = conn.execute("SELECT * FROM tasks WHERE id = 't_running'").fetchone()
        assert task["status"] == "todo"


# ---------------------------------------------------------------------------
# Checksum mismatch aborts with no destination changes
# ---------------------------------------------------------------------------

def test_checksum_mismatch_aborts_clean(kanban_home, capsys):
    src = make_board(kanban_home, "src")
    dst = make_board(kanban_home, "dst")
    with kb.connect_closing(board="src") as conn:
        seed_task(conn, "t_cs", n_comments=1, n_events=2, n_runs=1)

    att_dir = kt._attachments_root_for_board("src") / "t_cs"
    att_dir.mkdir(parents=True, exist_ok=True)
    (att_dir / "real.txt").write_text("the real bytes")
    with kb.connect_closing(board="src") as conn:
        conn.execute(
            "INSERT INTO task_attachments (task_id, filename, stored_path, "
            "content_type, size, uploaded_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("t_cs", "real.txt", str(att_dir / "real.txt"), "text/plain",
             14, "tester", int(time.time())),
        )
        conn.commit()

    # Tamper the checksum in the envelope manually
    envelope = kt.export_task("src", "t_cs",
                              export_file=kanban_home / "cs-env.json")
    envelope["attachments"][0]["sha256"] = "badhash"
    bad_env = kanban_home / "cs-env-bad.json"
    bad_env.write_text(json.dumps(envelope, default=str))

    # Import should abort
    with pytest.raises(ValueError, match="checksum mismatch"):
        kt.import_task("dst", json.loads(bad_env.read_text()))

    # Destination must be empty
    with kb.connect_closing(board="dst") as conn:
        assert conn.execute("SELECT COUNT(*) FROM tasks WHERE id = 't_cs'").fetchone()[0] == 0
    # Attachment file must not have been left behind
    assert not (kt._attachments_root_for_board("dst") / "t_cs").exists()


# ---------------------------------------------------------------------------
# No-files flag: metadata only, no physical copy
# ---------------------------------------------------------------------------

def test_no_files_metadata_only(kanban_home):
    src = make_board(kanban_home, "src")
    dst = make_board(kanban_home, "dst")
    with kb.connect_closing(board="src") as conn:
        seed_task(conn, "t_nf", n_comments=0, n_events=1, n_runs=1)

    att_dir = kt._attachments_root_for_board("src") / "t_nf"
    att_dir.mkdir(parents=True, exist_ok=True)
    (att_dir / "big.bin").write_bytes(b"\x00" * 10000)
    with kb.connect_closing(board="src") as conn:
        conn.execute(
            "INSERT INTO task_attachments (task_id, filename, stored_path, "
            "content_type, size, uploaded_by, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("t_nf", "big.bin", str(att_dir / "big.bin"), "application/octet-stream",
             10000, "tester", int(time.time())),
        )
        conn.commit()

    rc = kt.cmd_teleport(args_for(
        from_board="src", to_board="dst", task="t_nf",
        no_files=True,
        export_file=str(kanban_home / "nf-env.json"),
    ))
    assert rc == kt.EXIT_OK
    with kb.connect_closing(board="dst") as conn:
        row = conn.execute(
            "SELECT stored_path FROM task_attachments WHERE task_id = 't_nf'"
        ).fetchone()
        assert row["stored_path"] == ".MISSING"
    # No physical file on destination side
    assert not (kt._attachments_root_for_board("dst") / "t_nf").exists()


# ---------------------------------------------------------------------------
# Rollback (manual inversion)
# ---------------------------------------------------------------------------

def test_rollback_deletes_destination(kanban_home, capsys):
    src = make_board(kanban_home, "src")
    dst = make_board(kanban_home, "dst")
    with kb.connect_closing(board="src") as conn:
        seed_task(conn, "t_rb", n_comments=1, n_events=2, n_runs=1)

    # Teleport in, then rollback
    rc = kt.cmd_teleport(args_for(
        from_board="src", to_board="dst", task="t_rb",
        export_file=str(kanban_home / "rb-env.json"),
    ))
    assert rc == kt.EXIT_OK

    # Verify task present on destination
    with kb.connect_closing(board="dst") as conn:
        assert conn.execute("SELECT 1 FROM tasks WHERE id = 't_rb'").fetchone() is not None

    # Rollback via CLI
    rc = kt.cmd_teleport(args_for(
        to_board="dst", task="t_rb", rollback=True,
    ))
    assert rc == kt.EXIT_OK
    out = capsys.readouterr().out
    assert "rolled back" in out.lower()

    # Destination is now empty
    with kb.connect_closing(board="dst") as conn:
        assert conn.execute("SELECT COUNT(*) FROM tasks WHERE id = 't_rb'").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM task_comments WHERE task_id = 't_rb'").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM task_events WHERE task_id = 't_rb'").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM task_runs WHERE task_id = 't_rb'").fetchone()[0] == 0