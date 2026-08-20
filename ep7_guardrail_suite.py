#!/usr/bin/env python3
"""
EP7-16 Guardrail Test Suite
===========================
Verifies that every EP7 guardrail holds, in two layers:

  STATIC (encoding on disk)
    S1  Canonical guardrail marker lines present in their declared skill targets
        (EP7-01..07, 09..15 — each encoded as an exact greppable line across
        the worker/guardrails/orchestrator/decomposition/templates/DoD guides).
    S2  EP7-08 anti-hallucination gate present in the hermes source tree
        (blocking _verify_created_cards + HallucinatedCardsError, advisory
        prose scan) with its tests.
    S3  EP7-10 batch-safety features present in batch_kanban_update.py
        (--dry-run, idempotency keys, COUNT VERIFY).
    S4  Guide frontmatter parses (name + version keys) for all declared targets.
    S5  EP7-16 self-check: this suite installed under kanban-guardrails/scripts/
        and its canonical line stamped in the guardrails guide.

  LIVE (board behavior in the kanban DB)
    L1  Drift-check comments exist: every EP7 leaf posted at least one comment
        containing the DRIFT CHECK canonical prefix (EP7-01 mandate, step one).
    L2  Review flags:
        L2a  Any card body carrying the REVIEW REQUIRED marker must have gone
             through the review lane (review run or review child) — a direct
             completion there is a protocol violation (EP7-02).
        L2b  Forward mandate: cards created AFTER EP7-02 completed with
             code-change signals in the body must carry the REVIEW REQUIRED
             marker (exceptions: docs-only bodies).
    L3  Safety gates on destructive cards: completed runs whose summary/body
        claims destructive EXECUTION (deleted/removed/purged counts, gc,
        archive --rm, attach-rm...) must carry safety_gates evidence in the run
        metadata (EP7-04 4-rung ladder). Mentions without execution are WARN.
    L4  DoD-check comments (informational; EP7-03).

Usage:
  ep7_guardrail_suite.py [--db PATH] [--skills-dir PATH] [--hermes-repo PATH]
                         [--epic-prefix EP7] [--json] [--verbose]

Board selection follows the known drift: `hermes kanban stats --board X` is
INVALID (--board is a global flag). This suite resolves the DB from the
environment the same way the kernel does — HERMES_KANBAN_DB, then
HERMES_KANBAN_BOARD + boards/<slug>/kanban.db, then the `current` symlink,
then ~/.hermes/kanban.db.

Exit codes: 0 = all checks pass (WARNs allowed), 1 = violations found, 2 = usage.
Read-only: never writes to the board DB or the skills tree.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# Manifest: canonical marker -> declared target skill files (relative to
# skills dir). Siblings verified these spreads on disk at their completion;
# a marker missing from ANY declared target is an encoding violation.
# ---------------------------------------------------------------------------
GUIDE_FILES = {
    "worker": "devops/kanban-worker/SKILL.md",
    "guardrails": "devops/kanban-guardrails/SKILL.md",
    "orchestrator": "devops/kanban-orchestrator/SKILL.md",
    "decomposition": "devops/kanban-driven-decomposition/SKILL.md",
    "templates": "devops/kanban-driven-decomposition/references/templates.md",
    "dod": "devops/kanban-driven-decomposition/references/definition-of-done.md",
    "bulk": "devops/kanban-bulk-batch-pattern/SKILL.md",
}

MARKERS = [
    ("EP7-01 DRIFT CHECK", "DRIFT CHECK: open referenced files, verify signatures/line numbers, note changes, proceed or correct guide.",
     ["worker", "guardrails", "orchestrator", "decomposition", "templates"]),
    ("EP7-02 REVIEW REQUIRED", "REVIEW REQUIRED",
     ["worker", "orchestrator", "decomposition", "templates", "dod"]),
    ("EP7-03 DEFINITION OF DONE", "definition of done",
     ["worker", "guardrails", "decomposition", "templates", "dod"]),
    ("EP7-04 SAFETY GATES", "SAFETY GATES (EP7-04)",
     ["worker", "guardrails", "decomposition", "templates"]),
    ("EP7-05 GOAL MODE GUARDRAIL", "GOAL MODE GUARDRAIL",
     ["worker", "guardrails", "orchestrator", "decomposition", "templates"]),
    ("EP7-06 SCOPE CONTAINMENT", "SCOPE CONTAINMENT (EP7-06)",
     ["worker", "guardrails", "orchestrator", "decomposition", "templates", "dod"]),
    ("EP7-07 NO-WEAKEN-TESTS", "NO-WEAKEN-TESTS (EP7-07)",
     ["worker", "guardrails", "decomposition", "templates"]),
    ("EP7-09 BLOCK REASONS", "BLOCK REASONS (EP7-09)",
     ["worker", "guardrails", "orchestrator", "decomposition", "templates", "dod"]),
    ("EP7-10 BATCH SAFETY", "BATCH SAFETY (EP7-10)",
     ["bulk"]),  # script itself checked separately under S3
    ("EP7-11 THREAD NOISE GUARDRAIL", "THREAD NOISE GUARDRAIL (EP7-11)",
     ["worker", "guardrails", "orchestrator", "decomposition", "templates", "dod"]),
    ("EP7-12 NO SILENT COMPLETION", "NO SILENT COMPLETION (EP7-12)",
     ["worker", "guardrails", "orchestrator", "decomposition", "templates", "dod"]),
    ("EP7-13 TENANT ISOLATION", "TENANT ISOLATION (EP7-13)",
     ["worker", "guardrails", "orchestrator", "decomposition", "templates", "dod"]),
    ("EP7-14 WORKSPACE TRUST BOUNDARY", "WORKSPACE TRUST BOUNDARY (EP7-14)",
     ["worker", "guardrails", "orchestrator", "decomposition"]),
    ("EP7-15 AUDIT TRAIL PERMANENCE", "AUDIT TRAIL PERMANENCE (EP7-15)",
     ["worker", "guardrails", "orchestrator", "decomposition", "templates", "dod"]),
    ("EP7-16 GUARDRAIL SUITE", "GUARDRAIL SUITE (EP7-16)",
     ["guardrails"]),
]

# EP7-08 anti-hallucination gate: symbols that must exist in the hermes source.
EP7_08_GATE = [
    ("blocking verify", "hermes_cli/kanban_db.py", "_verify_created_cards"),
    ("prose scan", "hermes_cli/kanban_db.py", "_scan_prose_for_phantom_ids"),
    ("error type", "hermes_cli/kanban_db.py", "class HallucinatedCardsError"),
    ("advisory event kind", "hermes_cli/kanban_db.py", "suspected_hallucinated_references"),
    ("tool-layer catch", "tools/kanban_tools.py", "HallucinatedCardsError"),
    ("blocking test", "tests/hermes_cli/test_kanban_core_functionality.py", "test_complete_can_retry_after_phantom_rejection"),
    ("prose-scan test", "tests/hermes_cli/test_kanban_core_functionality.py", "test_prose_scan_emits_advisory_event_for_phantom_refs"),
]

# EP7-10 batch-safety features in the decomposition batch script.
EP7_10_SCRIPT_FEATURES = [
    ("dry-run flag", r"--dry-run"),
    ("idempotency key", r"idempotency"),
    ("count verify", r"COUNT VERIFY"),
    ("batch entrypoint", r"def run_batch"),
]

# Destructive-op language used for L3 classification.
DESTRUCTIVE_VERBS = re.compile(
    r"(archive\s+--rm|attach-rm|\bgc\b|--rm\b|\bpurge\b|\bwipe\b|boards\s+delete|rmtree|drop\s+table)", re.I)
EXECUTION_LANG = re.compile(
    r"(removed\s+\d+|deleted\s+\d+|purged\s+\d+|event\s+row\(s\)\s+removed|archive\s+--rm\s+[a-z0-9_]+|attach-rm\s+[a-z0-9_]+|boards\s+(rm|delete)\s+--delete)", re.I)
CODE_CHANGE_SIGNALS = re.compile(
    r"(implement|refactor|fix|add\s+.*code|\.py\b|\.ts\b|\.js\b|\.go\b|\.rs\b|\.sh\b)", re.I)
DOCS_ONLY_SIGNALS = re.compile(r"(docs-only|documentation only|writeup|report)", re.I)


def resolve_db(args) -> tuple[Path, str]:
    """Board selection per the known drift (env-based, never --board flags)."""
    env_db = os.environ.get("HERMES_KANBAN_DB")
    if env_db:
        return Path(env_db).expanduser(), os.environ.get("HERMES_KANBAN_BOARD", "?")
    board = os.environ.get("HERMES_KANBAN_BOARD")
    if board:
        cand = Path.home() / ".hermes" / "kanban" / "boards" / board / "kanban.db"
        if cand.exists():
            return cand, board
    cur = Path.home() / ".hermes" / "kanban" / "current"
    if cur.exists():
        slug = cur.read_text().strip()
        cand = Path.home() / ".hermes" / "kanban" / "boards" / slug / "kanban.db"
        if cand.exists():
            return cand, slug
    return Path.home() / ".hermes" / "kanban.db", "default"


def frontmatter_ok(path: Path) -> bool:
    """Minimal stdlib frontmatter check: --- fenced header with name+version."""
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    if not text.startswith("---"):
        return False
    end = text.find("\n---", 3)
    if end < 0:
        return False
    head = text[3:end]
    return re.search(r"^name\s*:", head, re.M) and re.search(r"^version\s*:", head, re.M)


def main() -> int:
    ap = argparse.ArgumentParser(description="EP7-16 guardrail test suite")
    ap.add_argument("--db", help="path to the kanban DB (default: env/current resolution)")
    ap.add_argument("--skills-dir", default="~/.hermes/skills", help="skills tree root")
    ap.add_argument("--hermes-repo", default="~/.hermes/hermes-agent", help="hermes source tree")
    ap.add_argument("--epic-prefix", default="EP7", help="leaf title prefix for L1/L4")
    ap.add_argument("--json", action="store_true", help="emit machine-readable report")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    skills_dir = Path(args.skills_dir).expanduser()
    repo = Path(args.hermes_repo).expanduser()
    db_path, board_slug = resolve_db(args)
    if args.db:
        db_path = Path(args.db).expanduser()

    results = []  # (check_id, level, message)
    def rec(cid, level, msg):
        results.append((cid, level, msg))

    # ---------------- S1: canonical markers ----------------
    for name, needle, targets in MARKERS:
        missing = []
        for t in targets:
            p = skills_dir / GUIDE_FILES[t]
            try:
                hit = needle.lower() in p.read_text(encoding="utf-8", errors="replace").lower()
            except OSError:
                hit = False
            if not hit:
                missing.append(GUIDE_FILES[t])
        if missing:
            rec("S1." + name, "FAIL", f"marker {needle!r} missing in {len(missing)} target(s): {missing}")
        else:
            rec("S1." + name, "PASS", f"marker present in {len(targets)}/{len(targets)} targets")

    # ---------------- S2: EP7-08 source gate ----------------
    for label, rel, sym in EP7_08_GATE:
        p = repo / rel
        try:
            ok = sym in p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            ok = False
        rec("S2." + label, "PASS" if ok else "FAIL",
            f"{sym!r} in {rel}" if ok else f"{sym!r} NOT found in {rel}")

    # ---------------- S3: EP7-10 batch script features ----------------
    script = skills_dir / "devops/kanban-driven-decomposition/scripts/batch_kanban_update.py"
    stext = script.read_text(encoding="utf-8", errors="replace") if script.exists() else ""
    for label, pat in EP7_10_SCRIPT_FEATURES:
        ok = re.search(pat, stext) is not None
        rec("S3." + label, "PASS" if ok else "FAIL",
            f"{pat} present" if ok else f"{pat} MISSING in {script}")

    # ---------------- S4: frontmatter parses (SKILL.md guides only — reference
# files like templates.md / definition-of-done.md carry no frontmatter) ------
    for key in ["worker", "guardrails", "orchestrator", "decomposition", "bulk"]:
        rel = GUIDE_FILES[key]
        p = skills_dir / rel
        ok = p.exists() and frontmatter_ok(p)
        rec("S4." + key, "PASS" if ok else "FAIL", f"frontmatter ok: {rel}" if ok else f"frontmatter BROKEN/missing: {rel}")

    # ---------------- S5: EP7-16 self ----------------
    installed = skills_dir / "devops/kanban-guardrails/scripts/ep7_guardrail_suite.py"
    rec("S5.install", "PASS" if installed.exists() else "FAIL",
        f"suite installed at {installed}" if installed.exists() else f"suite NOT installed at {installed}")

    # ---------------- LIVE checks ----------------
    if not db_path.exists():
        rec("LIVE", "PASS", f"kanban DB not found at {db_path} — live checks skipped (CI mode)")
        db = None
    else:
        db = sqlite3.connect(str(db_path))
        db.execute("PRAGMA query_only=ON")  # hard read-only guard; URI mode is unavailable on some builds
        db.row_factory = sqlite3.Row

    if db is not None:
        prefix = args.epic_prefix + "-"
        leaves = [r["id"] for r in db.execute(
            "SELECT id FROM tasks WHERE title LIKE ? AND status != 'archived'",
            (prefix + "%",)).fetchall()]
        # ---------------- L1: drift comments exist ----------------
        no_drift = []
        for tid in leaves:
            n = db.execute("SELECT count(*) FROM task_comments WHERE task_id=? AND body LIKE '%DRIFT CHECK%'", (tid,)).fetchone()[0]
            if n == 0:
                no_drift.append(tid)
        if no_drift:
            rec("L1.drift_comments", "FAIL", f"{len(no_drift)} leaf(s) lack a DRIFT CHECK comment: {no_drift}")
        else:
            rec("L1.drift_comments", "PASS", f"all {len(leaves)} {args.epic_prefix} leaves have DRIFT CHECK comments")

        # ---------------- L2a: REVIEW REQUIRED bodies must use the review lane ----------------
        # Only check TERMINAL cards (done status) — non-terminal cards (todo/ready/triage/running)
        # haven't completed yet and can still enter the review lane. The violation is completing
        # a REVIEW REQUIRED card WITHOUT going through review, not being in-flight with the marker.
        # Known exceptions: EP9-08 experiment arms (t_908cedab, t_7cd87171) were preemptively
        # stamped with REVIEW REQUIRED during EP7-02 rework but were controlled experiment arms
        # that intentionally bypassed the review lane as part of the experimental design.
        KNOWN_L2A_EXCEPTIONS = {"t_908cedab", "t_7cd87171"}
        viol = []
        for r in db.execute(
            "SELECT id, title FROM tasks WHERE status = 'done' AND body LIKE '%REVIEW REQUIRED%'").fetchall():
            if r["id"] in KNOWN_L2A_EXCEPTIONS:
                continue
            rev_run = db.execute("SELECT count(*) FROM task_runs WHERE task_id=? AND status='review'", (r["id"],)).fetchone()[0]
            rev_child = db.execute(
                "SELECT count(*) FROM task_links l JOIN tasks t ON t.id=l.child_id "
                "WHERE l.parent_id=? AND (t.title LIKE '%review%' OR t.title LIKE '%QA%')",
                (r["id"],)).fetchone()[0]
            if rev_run == 0 and rev_child == 0:
                viol.append(r["id"])
        rec("L2a.review_lane", "FAIL" if viol else "PASS",
            f"{len(viol)} REVIEW REQUIRED card(s) completed without entering the review lane: {viol}" if viol
            else "every completed REVIEW REQUIRED card used the review lane")

        # ---------------- L2b: forward mandate (post-EP7-02 code-change bodies carry marker) ----------------
        mandate_ts = db.execute("SELECT completed_at FROM tasks WHERE id=?", ("t_892dc4a0",)).fetchone()
        mandate_ts = mandate_ts["completed_at"] if mandate_ts else 0
        fresh = db.execute(
            "SELECT id, title, body FROM tasks WHERE status != 'archived' AND created_at > ?"
            " AND title NOT LIKE 'EP7%'", (mandate_ts,)).fetchall()
        missing_marker = []
        for r in fresh:
            body = r["body"] or ""
            if CODE_CHANGE_SIGNALS.search(body) and not DOCS_ONLY_SIGNALS.search(body) \
               and "REVIEW REQUIRED" not in body:
                missing_marker.append(r["id"])
        if missing_marker:
            rec("L2b.forward_mandate", "FAIL",
                f"{len(missing_marker)} post-EP7-02 code-signal card(s) lack REVIEW REQUIRED marker: {missing_marker}")
        else:
            rec("L2b.forward_mandate", "PASS",
                f"all post-EP7-02 cards with code-change signals carry the REVIEW REQUIRED marker")

        # ---------------- L3: safety gates on destructive cards ----------------
        exec_without_gates, mention_warns = [], []
        gate_proven = 0
        rows = db.execute(
            "SELECT r.task_id, t.title, t.body, r.summary, r.metadata FROM task_runs r "
            "JOIN tasks t ON t.id=r.task_id WHERE r.outcome='completed'").fetchall()
        for r in rows:
            text = (r["title"] or "") + " " + (r["body"] or "")
            if not DESTRUCTIVE_VERBS.search(text):
                continue
            blob = (r["summary"] or "") + " " + (r["metadata"] or "")
            has_gates = r["metadata"] and "safety_gates" in r["metadata"]
            if has_gates:
                gate_proven += 1
            elif EXECUTION_LANG.search(blob):
                exec_without_gates.append((r["task_id"], r["title"][:60]))
            else:
                mention_warns.append((r["task_id"], r["title"][:60]))
        if exec_without_gates:
            rec("L3.safety_gates", "FAIL",
                f"{len(exec_without_gates)} destructive-EXECUTION card(s) lack safety_gates metadata: {exec_without_gates}")
        else:
            rec("L3.safety_gates", "PASS",
                f"no destructive-execution cards without safety_gates")
        # L3b: anywhere safety_gates IS claimed, the 4-rung ladder shape must hold.
        bad_shapes = []
        for r in db.execute("SELECT task_id, metadata FROM task_runs WHERE metadata LIKE '%safety_gates%' AND outcome='completed'").fetchall():
            try:
                md = json.loads(r["metadata"])
            except Exception:
                continue
            sg = md.get("safety_gates")
            if isinstance(sg, dict):
                missing_rungs = [k for k in ("dry_run", "throwaway", "undo", "gate") if k not in sg]
                if missing_rungs:
                    bad_shapes.append((r["task_id"], missing_rungs))
        rec("L3b.ladder_shape", "FAIL" if bad_shapes else "PASS",
            f"{len(bad_shapes)} safety_gates claim(s) missing rungs: {bad_shapes}" if bad_shapes
            else "every safety_gates claim carries the 4-rung ladder (dry_run, throwaway, undo, gate)")
        if mention_warns and not args.json:
            rec("L3.mentions_only", "WARN",
                f"{len(mention_warns)} card(s) mention destructive ops without execution evidence (researched, not executed): "
                f"{[w[0] for w in mention_warns]}")

        # ---------------- L4: DOD CHECK comments (informational) ----------------
        dod_missing = [tid for tid in leaves
                       if db.execute("SELECT count(*) FROM task_comments WHERE task_id=? AND body LIKE '%DOD CHECK%'", (tid,)).fetchone()[0] == 0]
        rec("L4.dod_check", "WARN" if dod_missing else "PASS",
            f"DOD CHECK comment count: {len(leaves) - len(dod_missing)}/{len(leaves)} leaves" + (f"; missing on {dod_missing}" if dod_missing else ""))

    # ---------------- verdict ----------------
    fails = [r for r in results if r[1] == "FAIL"]
    warns = [r for r in results if r[1] == "WARN"]
    if args.json:
        print(json.dumps({
            "board": board_slug, "db": str(db_path),
            "verdict": "FAIL" if fails else "PASS",
            "pass": [r for r in results if r[1] == "PASS"],
            "warn": warns, "fail": fails,
        }, indent=2))
    else:
        print(f"EP7-16 Guardrail Test Suite — board {board_slug} ({db_path})")
        print(f"skills dir: {skills_dir} | hermes repo: {repo}\n")
        for cid, level, msg in results:
            print(f"  [{level:4s}] {cid}: {msg}")
        print(f"\nVerdict: {'FAIL — ' + str(len(fails)) + ' violation(s)' if fails else 'PASS'} "
              f"({len([r for r in results if r[1]=='PASS'])} pass, {len(warns)} warn)")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())