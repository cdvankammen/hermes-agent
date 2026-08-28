"""Functional test: curated-lock blocks create+delete, allows edit/patch/write_file/remove_file.

The curated-lock mechanism gates the SKILL DIRECTORY SET (which skills exist),
not the content of existing skills.  _create_skill and _delete_skill call
_curated_lock_mutation_guard(); the other four mutation functions intentionally
skip it (see the NOTE comments in each).

Run from the hermes-agent repo root:
    /opt/homebrew/bin/python3.12 tests/test_curated_lock_mutation_guards.py
"""
import sys
from pathlib import Path
from unittest.mock import patch, MagicMock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# Pre-inject fake skills_sync to avoid hermes_constants import chain
import types
_fake = types.ModuleType("tools.skills_sync")
_fake.is_curated_locked = lambda skills_dir=None, force=False: not force
sys.modules.setdefault("tools.skills_sync", _fake)

import tools.skill_manager_tool as sm  # noqa: E402

MOCKED_SKILL_PATH = Path("/fake/skills/demo-skill")


def _mock_find_skill(name):
    """Simulate finding a skill in the active profile."""
    if name == "demo-skill":
        return {"name": name, "path": MOCKED_SKILL_PATH, "source": "test"}
    return None


def _is_curated_lock_error(result_or_exception):
    """Check if a result dict or exception is from curated-lock blocking."""
    if isinstance(result_or_exception, dict):
        return "curated-locked" in (result_or_exception.get("error") or "")
    # Exception case
    return "curated-locked" in str(result_or_exception)


def _run():
    with patch.object(sm, "_find_skill", side_effect=_mock_find_skill), \
         patch.object(sm, "_skills_dir", return_value=Path("/fake/skills")), \
         patch.object(sm, "atomic_write_text"), \
         patch.object(sm, "_security_scan_skill", return_value=None), \
         patch.object(sm, "_background_review_write_guard", return_value=None), \
         patch.object(sm, "_org_mirror_write_guard", return_value=None), \
         patch.object(sm, "_background_review_read_before_write_guard", return_value=None):

        results = []
        name = "demo-skill"

        # --- Test mutations that should be BLOCKED by curated lock ---

        # create — should be blocked BEFORE any file I/O
        r = sm._create_skill(name="new-skill", content="---\nname: x\ndescription: y\n---\nbody")
        is_blocked = r.get("success") is False and "curated-locked" in (r.get("error") or "")
        results.append(("create", is_blocked, r.get("error", "")[:80]))

        # delete — should be blocked BEFORE any file I/O
        r = sm._delete_skill(name)
        is_blocked = r.get("success") is False and "curated-locked" in (r.get("error") or "")
        results.append(("delete", is_blocked, r.get("error", "")[:80]))

        # --- Test mutations that should be ALLOWED (not blocked by curated lock) ---
        # Curated-lock intentionally does NOT guard edits to existing skills.
        # These may fail on file I/O (no real files), but the error must NOT
        # be from curated-lock.

        # edit — no curated-lock guard in implementation (line 1093-1095)
        try:
            r = sm._edit_skill(name, "---\nname: %s\ndescription: x\n---\n\nok\n" % name)
            is_blocked_by_lock = _is_curated_lock_error(r)
        except Exception as e:
            is_blocked_by_lock = _is_curated_lock_error(e)
            r = {"error": str(e)[:80]}
        results.append(("edit", not is_blocked_by_lock, r.get("error", "")[:80]))

        # patch — no curated-lock guard in implementation (line 1167-1169)
        try:
            r = sm._patch_skill(name, "description: x", "description: y")
            is_blocked_by_lock = _is_curated_lock_error(r)
        except Exception as e:
            is_blocked_by_lock = _is_curated_lock_error(e)
            r = {"error": str(e)[:80]}
        results.append(("patch", not is_blocked_by_lock, r.get("error", "")[:80]))

        # write_file — no curated-lock guard in implementation (line 1406-1408)
        try:
            r = sm._write_file(name, "references/test.py", "# allowed")
            is_blocked_by_lock = _is_curated_lock_error(r)
        except Exception as e:
            is_blocked_by_lock = _is_curated_lock_error(e)
            r = {"error": str(e)[:80]}
        results.append(("write_file", not is_blocked_by_lock, r.get("error", "")[:80]))

        # remove_file — no curated-lock guard in implementation (line 1460-1462)
        try:
            r = sm._remove_file(name, "SKILL.md")
            is_blocked_by_lock = _is_curated_lock_error(r)
        except Exception as e:
            is_blocked_by_lock = _is_curated_lock_error(e)
            r = {"error": str(e)[:80]}
        results.append(("remove_file", not is_blocked_by_lock, r.get("error", "")[:80]))

        print("=== Curated-lock mutation guard test (locked profile) ===")
        print("  Design: create=BLOCKED, delete=BLOCKED")
        print("          edit/patch/write_file/remove_file=ALLOWED")
        print()
        all_correct = True
        for action, ok, err in results:
            if action in ("create", "delete"):
                status = "BLOCKED" if ok else "NOT BLOCKED  <-- FAIL"
            else:
                status = "ALLOWED" if ok else "BLOCKED  <-- FAIL"
            if not ok:
                all_correct = False
            print(f"  {action:12s} {status:18s} {err}")

        # --- Test force override bypass for create/delete ---
        print("\n=== Force-override bypass check (should NOT block) ===")
        import os
        os.environ["HERMES_OVERRIDE_CURATED_LOCK"] = "1"

        r = sm._edit_skill(name, "---\nname: %s\ndescription: x\n---\n\nok\n" % name)
        is_not_locked = "curated-locked" not in (r.get("error") or "")
        print(f"  edit(force)   {'ALLOWED (not locked)' if is_not_locked else 'BLOCKED  <-- FAIL'}")

        with patch.object(Path, "mkdir"):
            r = sm._create_skill(name="force-skill", content="---\nname: x\ndescription: y\n---\nbody")
        is_not_locked_create = "curated-locked" not in (r.get("error") or "")
        print(f"  create(force) {'ALLOWED (not locked)' if is_not_locked_create else 'BLOCKED  <-- FAIL'}")

        del os.environ["HERMES_OVERRIDE_CURATED_LOCK"]

    ok = all_correct and is_not_locked and is_not_locked_create
    print(f"\n{'='*60}")
    print("RESULT:", "PASS" if ok else "FAIL")
    print(f"  create+delete blocked in locked mode:   {'YES' if all_correct else 'NO'}")
    print(f"  edit/patch/write_file/remove_file allowed: {'YES' if all_correct else 'NO'}")
    print(f"  Force override bypasses lock:            {'YES' if (is_not_locked and is_not_locked_create) else 'NO'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(_run())
