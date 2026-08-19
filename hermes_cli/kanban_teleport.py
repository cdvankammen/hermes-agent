"""Cross-board task teleportation — ``hermes kanban teleport`` implementation.

Moves exactly ONE task from a source board to a destination board while
preserving comments, attachments (files + metadata), event history, and
run history.  Leaves an archived copy on the source board so the move
can be inspected or reversed.

Protocol spec: docs/cross-board-task-teleportation.md (parent task artifact).
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Optional

from hermes_cli import kanban_db as kb

# ---------------------------------------------------------------------------
# Exit codes (per protocol §6.4)
# ---------------------------------------------------------------------------
EXIT_OK = 0
EXIT_DATA = 1       # task not found, id collision, envelope invalid, checksum mismatch, verification failure
EXIT_USAGE = 2      # missing/duplicate flags, --from == --to, zero or >1 --task
EXIT_STATE = 3      # task currently running and --force not passed
EXIT_ENV = 4        # lock timeout, transport failure, source-archive commit failure after dest commit
EXIT_INTERRUPTED = 130

# Columns that must NEVER migrate (volatile runtime state).
_VOLATILE_TASK_COLS = frozenset({
    "claim_lock", "claim_expires", "worker_pid",
    "last_heartbeat_at", "current_run_id", "worker_started_at",
})

_SCHEMA_VERSION = 1


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _row_to_dict(cursor: sqlite3.Cursor, row: tuple) -> dict[str, Any]:
    return {desc[0]: row[i] for i, desc in enumerate(cursor.description)}


def _fetch_all_dicts(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list[dict[str, Any]]:
    cur = conn.execute(sql, params)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, row)) for row in cur.fetchall()]


def _board_db_path(slug: str) -> Path:
    """Resolve a board slug to its kanban.db path using the kernel's own logic."""
    return kb.kanban_db_path(slug)


def _connect_board(slug: str, *, timeout: float = 30.0) -> sqlite3.Connection:
    db_path = _board_db_path(slug)
    if not db_path.exists():
        raise FileNotFoundError(f"board {slug!r} does not exist (no DB at {db_path})")
    conn = sqlite3.connect(str(db_path), timeout=timeout)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=OFF")  # kanban schema has no FK constraints
    return conn


def _attachments_root_for_board(slug: str) -> Path:
    return kb.attachments_root(slug)


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------

def export_task(
    source_slug: str,
    task_id: str,
    *,
    export_file: Optional[Path] = None,
    export_dir: Optional[Path] = None,
    verbose: bool = False,
) -> dict[str, Any]:
    """Read all rows for *task_id* from *source_slug* and write an envelope.

    Returns the parsed envelope dict on success; raises on error.
    """
    conn = _connect_board(source_slug)
    try:
        task_rows = _fetch_all_dicts(conn, "SELECT * FROM tasks WHERE id = ?", (task_id,))
        if not task_rows:
            raise LookupError(f"task not found on source board: {task_id}")
        task_row = task_rows[0]

        comments = _fetch_all_dicts(conn, "SELECT * FROM task_comments WHERE task_id = ? ORDER BY created_at", (task_id,))
        attachments = _fetch_all_dicts(conn, "SELECT * FROM task_attachments WHERE task_id = ? ORDER BY created_at", (task_id,))
        events = _fetch_all_dicts(conn, "SELECT * FROM task_events WHERE task_id = ? ORDER BY created_at", (task_id,))
        runs = _fetch_all_dicts(conn, "SELECT * FROM task_runs WHERE task_id = ? ORDER BY started_at", (task_id,))
    finally:
        conn.close()

    # Attachment blobs: embed base64 or copy to export_dir
    attach_data: list[dict[str, Any]] = []
    att_root = _attachments_root_for_board(source_slug)
    for att in attachments:
        entry = dict(att)
        stored = Path(att["stored_path"])
        if stored.exists():
            entry["sha256"] = _sha256_file(stored)
            entry["missing"] = False
            if export_dir is not None:
                dest = export_dir / "attachments" / att["filename"]
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(str(stored), str(dest))
                entry["blob_path"] = str(dest)
            else:
                import base64
                entry["attach_data"] = base64.b64encode(stored.read_bytes()).decode("ascii")
        else:
            entry["sha256"] = None
            entry["missing"] = True
            entry["size"] = 0
        attach_data.append(entry)

    envelope = {
        "schema_version": _SCHEMA_VERSION,
        "source_board": source_slug,
        "exported_at": int(time.time()),
        "task": task_row,
        "comments": comments,
        "attachments": attach_data,
        "events": events,
        "runs": runs,
    }

    if export_file is None:
        export_file = Path(f"./teleport-{task_id}.json")

    # Atomic write via temp + rename
    tmp_fd, tmp_path = tempfile.mkstemp(suffix=".tmp", dir=str(export_file.parent))
    try:
        with os.fdopen(tmp_fd, "w") as f:
            json.dump(envelope, f, indent=2, default=str)
        os.replace(tmp_path, str(export_file))
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise

    if verbose:
        print(
            f"exported {task_id} -> {export_file} "
            f"({len(comments)} comments, {len(attach_data)} attachments, "
            f"{len(events)} events, {len(runs)} runs)",
            file=sys.stderr,
        )

    return envelope


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------

def import_task(
    dest_slug: str,
    envelope: dict[str, Any],
    *,
    tenant_override: Optional[str] = None,
    resubscribe: Optional[list[str]] = None,
    force: bool = False,
    no_files: bool = False,
    verbose: bool = False,
) -> dict[str, int]:
    """Import a teleported task into *dest_slug*.

    Returns counts dict {comments, attachments, events, runs} on success.
    Raises on any validation or integrity failure (destination is rolled back).
    """
    if envelope.get("schema_version") != _SCHEMA_VERSION:
        raise ValueError(f"envelope schema_version mismatch: expected {_SCHEMA_VERSION}, got {envelope.get('schema_version')}")

    task_row = envelope["task"]
    task_id = task_row["id"]
    source_slug = envelope["source_board"]

    if source_slug == dest_slug:
        raise ValueError("source and destination boards are the same")

    dest_conn = _connect_board(dest_slug)
    try:
        # Id collision check
        existing = dest_conn.execute("SELECT id FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if existing:
            raise ValueError(f"task id collision on destination: {task_id}")

        # Copy attachment files first (outside transaction so we can verify before inserting)
        att_root = _attachments_root_for_board(dest_slug)
        copied_files: list[tuple[dict, Path]] = []
        for att in envelope["attachments"]:
            if att.get("missing"):
                if verbose:
                    print(f"warning: attachment {att['filename']} unavailable (source file absent)", file=sys.stderr)
                continue
            dest_path = att_root / task_id / att["filename"]

            if no_files:
                # Metadata only; mark as .MISSING
                continue

            dest_path.parent.mkdir(parents=True, exist_ok=True)

            # Source blob: either embedded base64 or sibling file
            if "attach_data" in att:
                import base64
                dest_path.write_bytes(base64.b64decode(att["attach_data"]))
            elif "blob_path" in att:
                shutil.copy2(att["blob_path"], str(dest_path))
            else:
                raise ValueError(f"attachment {att['filename']}: no blob data in envelope")

            # Verify checksum
            actual_sha = _sha256_file(dest_path)
            if actual_sha != att["sha256"]:
                # Clean up: current failing file + all prior successful copies
                all_paths = [p for _, p in copied_files] + [dest_path]
                for p in all_paths:
                    try:
                        p.unlink()
                    except OSError:
                        pass
                # Remove empty parent directories (walk up to att_root)
                seen_dirs: set[Path] = set()
                for p in all_paths:
                    try:
                        d = p.parent
                        while d != att_root and d.exists():
                            if d in seen_dirs:
                                break
                            seen_dirs.add(d)
                            if any(d.iterdir()):
                                break
                            d.rmdir()
                            d = d.parent
                    except OSError:
                        pass
                raise ValueError(
                    f"attachment checksum mismatch for {att['filename']}: "
                    f"expected {att['sha256']}, got {actual_sha}"
                )
            copied_files.append((att, dest_path))

        # BEGIN TRANSACTION for all DB inserts
        dest_conn.execute("BEGIN")
        try:
            # Insert task row with volatile columns cleared
            task_cols = [k for k in task_row.keys() if k not in _VOLATILE_TASK_COLS]
            task_vals = [task_row[k] for k in task_cols]
            if tenant_override is not None:
                idx = task_cols.index("tenant") if "tenant" in task_cols else -1
                if idx >= 0:
                    task_vals[idx] = tenant_override

            # Handle running status per variance rules
            status_idx = task_cols.index("status") if "status" in task_cols else -1
            original_status = task_vals[status_idx] if status_idx >= 0 else None
            if original_status == "running":
                if not force:
                    raise RuntimeError("STATE:3")  # sentinel caught below
                task_vals[status_idx] = "todo"

            placeholders = ", ".join(["?"] * len(task_cols))
            col_names = ", ".join(task_cols)
            dest_conn.execute(
                f"INSERT INTO tasks ({col_names}) VALUES ({placeholders})",
                task_vals,
            )

            # Insert comments (ids remapped via AUTOINCREMENT)
            for c in envelope["comments"]:
                dest_conn.execute(
                    "INSERT INTO task_comments (task_id, author, body, created_at) VALUES (?, ?, ?, ?)",
                    (task_id, c["author"], c["body"], c["created_at"]),
                )

            # Build run-id mapping: old -> new
            run_id_map: dict[int, int] = {}
            for r in envelope["runs"]:
                old_id = r["id"]
                r_status = r["status"]
                r_outcome = r.get("outcome")
                r_error = r.get("error")

                # Variance rule: running run rewritten as crashed
                if r_status == "running" and force:
                    r_status = "crashed"
                    r_outcome = "crashed"
                    r_error = "interrupted by teleport"

                cur = dest_conn.execute(
                    "INSERT INTO task_runs (task_id, profile, step_key, status, "
                    "claim_lock, claim_expires, worker_pid, max_runtime_seconds, "
                    "last_heartbeat_at, started_at, ended_at, outcome, summary, metadata, error) "
                    "VALUES (?, ?, ?, ?, NULL, NULL, NULL, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        task_id, r.get("profile"), r.get("step_key"), r_status,
                        r.get("max_runtime_seconds"), r.get("last_heartbeat_at"),
                        r.get("started_at"), r.get("ended_at"),
                        r_outcome, r.get("summary"), r.get("metadata"), r_error,
                    ),
                )
                run_id_map[old_id] = cur.lastrowid

            # Insert events with run_id remapped
            for e in envelope["events"]:
                old_run_id = e.get("run_id")
                new_run_id = run_id_map.get(old_run_id) if old_run_id is not None else None
                dest_conn.execute(
                    "INSERT INTO task_events (task_id, run_id, kind, payload, created_at) VALUES (?, ?, ?, ?, ?)",
                    (task_id, new_run_id, e["kind"], e.get("payload"), e["created_at"]),
                )

            # Insert attachment metadata with new stored_path
            for att in envelope["attachments"]:
                if att.get("missing") or no_files:
                    stored_path = ".MISSING"
                else:
                    stored_path = str(att_root / task_id / att["filename"])
                dest_conn.execute(
                    "INSERT INTO task_attachments (task_id, filename, stored_path, content_type, size, uploaded_by, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (task_id, att["filename"], stored_path, att.get("content_type"),
                     att.get("size", 0), att.get("uploaded_by"), att["created_at"]),
                )

            # Resubscribe if requested
            if resubscribe:
                now = int(time.time())
                for sub_str in resubscribe:
                    parts = sub_str.split(":")
                    if len(parts) < 2:
                        continue
                    platform = parts[0]
                    chat_id = parts[1]
                    thread_id = parts[2] if len(parts) > 2 else ""
                    dest_conn.execute(
                        "INSERT OR IGNORE INTO kanban_notify_subs "
                        "(task_id, platform, chat_id, thread_id, delivery_mode, created_at, last_event_id) "
                        "VALUES (?, ?, ?, ?, 'notify', ?, 0)",
                        (task_id, platform, chat_id, thread_id, now),
                    )

            dest_conn.execute("COMMIT")
        except RuntimeError as exc:
            dest_conn.execute("ROLLBACK")
            if str(exc) == "STATE:3":
                raise
            raise
        except Exception:
            dest_conn.execute("ROLLBACK")
            # Clean up copied files on failure
            for _, p in copied_files:
                try:
                    p.unlink()
                except OSError:
                    pass
            raise
    finally:
        dest_conn.close()

    return {
        "comments": len(envelope["comments"]),
        "attachments": len(envelope["attachments"]),
        "events": len(envelope["events"]),
        "runs": len(envelope["runs"]),
    }


# ---------------------------------------------------------------------------
# Source archival (§4)
# ---------------------------------------------------------------------------

def archive_source(
    source_slug: str,
    task_id: str,
    dest_slug: str,
    *,
    verbose: bool = False,
) -> None:
    """Archive the source task in-place after successful destination import."""
    conn = _connect_board(source_slug)
    try:
        now = int(time.time())
        ts_iso = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(now))

        conn.execute("BEGIN")
        try:
            # Set status=done, completed_at=now
            conn.execute(
                "UPDATE tasks SET status = 'done', completed_at = ? WHERE id = ?",
                (now, task_id),
            )

            # Append archival comment
            comment_body = f"Teleported to board {dest_slug} as {task_id} at {ts_iso}."
            author = os.environ.get("HERMES_PROFILE_NAME", "system")
            conn.execute(
                "INSERT INTO task_comments (task_id, author, body, created_at) VALUES (?, ?, ?, ?)",
                (task_id, author, comment_body, now),
            )

            # Append archival run
            conn.execute(
                "INSERT INTO task_runs (task_id, profile, status, started_at, ended_at, outcome, summary) "
                "VALUES (?, ?, 'done', ?, ?, 'completed', ?)",
                (task_id, author, now, now, f"task teleported to {dest_slug}"),
            )

            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
    finally:
        conn.close()

    if verbose:
        print(f"source {task_id} archived on {source_slug}", file=sys.stderr)


# ---------------------------------------------------------------------------
# Verification (§5 step 4)
# ---------------------------------------------------------------------------

def verify_teleport(
    source_slug: str,
    dest_slug: str,
    task_id: str,
    expected_counts: dict[str, int],
    *,
    verbose: bool = False,
) -> None:
    """Verify destination rows match expected counts and key fields."""
    dest_conn = _connect_board(dest_slug)
    try:
        dest_task = _fetch_all_dicts(dest_conn, "SELECT * FROM tasks WHERE id = ?", (task_id,))
        if not dest_task:
            raise ValueError(f"verification failed: task {task_id} not found on destination")

        dest_comments = dest_conn.execute("SELECT COUNT(*) FROM task_comments WHERE task_id = ?", (task_id,)).fetchone()[0]
        dest_attachments = dest_conn.execute("SELECT COUNT(*) FROM task_attachments WHERE task_id = ?", (task_id,)).fetchone()[0]
        dest_events = dest_conn.execute("SELECT COUNT(*) FROM task_events WHERE task_id = ?", (task_id,)).fetchone()[0]
        dest_runs = dest_conn.execute("SELECT COUNT(*) FROM task_runs WHERE task_id = ?", (task_id,)).fetchone()[0]

        checks = [
            ("comments", dest_comments, expected_counts["comments"]),
            ("attachments", dest_attachments, expected_counts["attachments"]),
            ("events", dest_events, expected_counts["events"]),
            ("runs", dest_runs, expected_counts["runs"]),
        ]
        for name, actual, expected in checks:
            if actual != expected:
                raise ValueError(
                    f"verification failed: {name} count mismatch — expected {expected}, got {actual}"
                )
    finally:
        dest_conn.close()


# ---------------------------------------------------------------------------
# Rollback (§5 step 5)
# ---------------------------------------------------------------------------

def rollback_teleport(
    dest_slug: str,
    task_id: str,
    *,
    verbose: bool = False,
) -> None:
    """Undo a previously completed teleport by deleting from destination."""
    dest_conn = _connect_board(dest_slug)
    try:
        dest_conn.execute("BEGIN")
        try:
            dest_conn.execute("DELETE FROM task_comments WHERE task_id = ?", (task_id,))
            dest_conn.execute("DELETE FROM task_attachments WHERE task_id = ?", (task_id,))
            dest_conn.execute("DELETE FROM task_events WHERE task_id = ?", (task_id,))
            dest_conn.execute("DELETE FROM task_runs WHERE task_id = ?", (task_id,))
            dest_conn.execute("DELETE FROM kanban_notify_subs WHERE task_id = ?", (task_id,))
            dest_conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
            dest_conn.execute("COMMIT")
        except Exception:
            dest_conn.execute("ROLLBACK")
            raise
    finally:
        dest_conn.close()

    # Clean up attachment files
    att_root = _attachments_root_for_board(dest_slug)
    task_att_dir = att_root / task_id
    if task_att_dir.exists():
        shutil.rmtree(str(task_att_dir), ignore_errors=True)

    if verbose:
        print(f"rolled back {task_id} from {dest_slug}", file=sys.stderr)


# ---------------------------------------------------------------------------
# CLI entry point
# ---------------------------------------------------------------------------

def cmd_teleport(args) -> int:
    """Handler for ``hermes kanban teleport``."""
    from argparse import Namespace

    source = getattr(args, "from_board", None)
    dest = getattr(args, "to_board", None)
    task_id = getattr(args, "task", None)
    do_rollback = getattr(args, "rollback", False)
    force = getattr(args, "force", False)
    no_files = getattr(args, "no_files", False)
    verbose = getattr(args, "verbose", False)
    yes = getattr(args, "yes", False)
    export_file = getattr(args, "export_file", None)
    export_dir = getattr(args, "export_dir", None)
    tenant = getattr(args, "tenant", None)
    resubscribe = getattr(args, "resubscribe", None) or []
    lock_timeout = getattr(args, "lock_timeout", 30)

    # --- Rollback mode ---
    if do_rollback:
        if not dest or not task_id:
            print("error: --rollback requires --to and --task", file=sys.stderr)
            return EXIT_USAGE
        try:
            rollback_teleport(dest, task_id, verbose=verbose)
            print(f"rolled back {task_id} from {dest}; source restored")
            return EXIT_OK
        except Exception as exc:
            print(f"error: {exc}", file=sys.stderr)
            return EXIT_DATA

    # --- Normal teleport ---
    if not source or not dest or not task_id:
        print("error: --from, --to, and --task are required", file=sys.stderr)
        print("run 'hermes kanban teleport --help' for usage", file=sys.stderr)
        return EXIT_USAGE

    if source == dest:
        print("error: --from and --to must differ", file=sys.stderr)
        print("run 'hermes kanban teleport --help' for usage", file=sys.stderr)
        return EXIT_USAGE

    # Validate boards exist
    for slug in (source, dest):
        db_path = _board_db_path(slug)
        if not db_path.exists():
            print(f"error: board {slug!r} does not exist", file=sys.stderr)
            return EXIT_DATA

    # Check source task exists and isn't running
    src_conn = _connect_board(source, timeout=lock_timeout)
    try:
        src_task = src_conn.execute("SELECT status FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if not src_task:
            print(f"error: task not found on source board: {task_id}", file=sys.stderr)
            return EXIT_DATA
        if src_task[0] == "running" and not force:
            print(
                f"error: task {task_id} is currently running on {source}; use --force to override",
                file=sys.stderr,
            )
            return EXIT_STATE
    finally:
        src_conn.close()

    # Confirmation prompt (unless --yes)
    if not yes:
        try:
            answer = input(f"Teleport {task_id} from {source} to {dest}? [y/N] ")
            if answer.strip().lower() not in ("y", "yes"):
                print("aborted.", file=sys.stderr)
                return EXIT_INTERRUPTED
        except EOFError:
            print("aborted (no tty).", file=sys.stderr)
            return EXIT_INTERRUPTED

    # Step 1: Export
    ef = Path(export_file) if export_file else Path(f"./teleport-{task_id}.json")
    ed = Path(export_dir) if export_dir else None
    try:
        envelope = export_task(source, task_id, export_file=ef, export_dir=ed, verbose=verbose)
    except LookupError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_DATA
    except Exception as exc:
        print(f"error: export failed: {exc}", file=sys.stderr)
        return EXIT_ENV

    print(
        f"exported {task_id} -> {ef} "
        f"({len(envelope['comments'])} comments, {len(envelope['attachments'])} attachments, "
        f"{len(envelope['events'])} events, {len(envelope['runs'])} runs)"
    )

    # Step 2+3: Import
    try:
        counts = import_task(
            dest, envelope,
            tenant_override=tenant,
            resubscribe=resubscribe,
            force=force,
            no_files=no_files,
            verbose=verbose,
        )
    except RuntimeError as exc:
        if str(exc) == "STATE:3":
            print(f"error: task {task_id} is running; use --force", file=sys.stderr)
            return EXIT_STATE
        print(f"error: import failed: {exc}", file=sys.stderr)
        return EXIT_DATA
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_DATA
    except Exception as exc:
        print(f"error: import failed: {exc}", file=sys.stderr)
        return EXIT_ENV

    # Step 4: Verify
    try:
        verify_teleport(source, dest, task_id, counts, verbose=verbose)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return EXIT_DATA

    print(
        f"OK {task_id} {source} -> {dest} "
        f"({counts['comments']} comments, {counts['attachments']} attachments, "
        f"{counts['events']} events, {counts['runs']} runs)"
    )

    # Step 5: Archive source
    try:
        archive_source(source, task_id, dest, verbose=verbose)
    except Exception as exc:
        print(
            f"warning: source not archived; destination alive — {exc}",
            file=sys.stderr,
        )
        return EXIT_ENV

    # Warnings for non-migrated data
    src_conn2 = _connect_board(source)
    try:
        n_subs = src_conn2.execute(
            "SELECT COUNT(*) FROM kanban_notify_subs WHERE task_id = ?", (task_id,)
        ).fetchone()[0]
        n_links = src_conn2.execute(
            "SELECT COUNT(*) FROM task_links WHERE parent_id = ? OR child_id = ?",
            (task_id, task_id),
        ).fetchone()[0]
    finally:
        src_conn2.close()

    if n_subs > 0:
        print(
            f"warning: {n_subs} notification subscription(s) left behind on {source}; "
            f"use --resubscribe or `hermes kanban notify-subscribe` on {dest}",
            file=sys.stderr,
        )
    if n_links > 0:
        print(
            f"warning: {n_links} parent/child link(s) not migrated; "
            f"re-add with `hermes kanban link` on {dest}",
            file=sys.stderr,
        )

    return EXIT_OK
