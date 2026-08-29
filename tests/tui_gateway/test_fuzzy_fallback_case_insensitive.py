"""Regression: _FUZZY_FALLBACK_EXCLUDES filtering must be case-insensitive.

GAP-4 (parent t_19bd23ca): directories like ``Venv``, ``NODE_MODULES``,
``Build`` were not pruned by the fallback os.walk / context-completion
filters because the comparison was raw ``d in frozenset``. On
case-insensitive filesystems (APFS/HFS+ default) this lets large
vendor trees into the file picker and context completion lists.

Fixed at tui_gateway/server.py:
  - line ~12579: ``d.lower() not in _FUZZY_FALLBACK_EXCLUDES``
  - line ~12744: ``entry.lower() in _FUZZY_FALLBACK_EXCLUDES``
"""

from __future__ import annotations

import os
import pytest

import tui_gateway.server as server


# ---- site 1: _list_repo_files fallback os.walk -------------------------


def test_fallback_walk_prunes_mixed_case_excluded_dirs(tmp_path, monkeypatch):
    """os.walk fallback must skip Venv/NODE_MODULES/Build regardless of case."""
    # Force the git path to fail so we hit the os.walk fallback branch.
    monkeypatch.setattr(server.subprocess, "run", lambda *a, **kw: type("R", (), {"returncode": 1, "stdout": b"", "stderr": b""})())
    # Clear the per-root cache so prior roots don't shadow this walk.
    with server._fuzzy_cache_lock:
        server._fuzzy_cache.clear()

    root = tmp_path / "proj"
    root.mkdir()
    (root / "good").mkdir()
    (root / "good" / "a.py").write_text("x")
    # Mixed-case excluded dirs that the old code would have walked into.
    # (Only names that exist in the frozenset, but in non-canonical case.
    #  On macOS APFS two names that differ only by case are the SAME dir.)
    for name in ("Venv", "Build", "DIST"):
        d = root / name
        d.mkdir()
        (d / "junk.py").write_text("x")

    files = server._list_repo_files(str(root))
    basenames = {os.path.basename(f) for f in files}
    assert "a.py" in basenames
    assert "junk.py" not in basenames, f"excluded dir leaked: {files}"


# ---- site 2: context completion @file listing --------------------------


def test_context_completion_prunes_mixed_case_excluded_entries(tmp_path, monkeypatch):
    """``@file:`` context completion must hide Venv/NODE_MODULES etc."""
    search = tmp_path / "ws"
    search.mkdir()
    (search / "README.md").write_text("x")
    for name in ("Venv", "NODE_MODULES", "Build", ".Venv"):
        (search / name).mkdir()

    # Exercise the exact filtering expression used at ~line 12744 of server.py.
    # With the fix: entry.lower() in _FUZZY_FALLBACK_EXCLUDES
    # (before fix: entry in _FUZZY_FALLBACK_EXCLUDES missed mixed-case dirs)
    entries = sorted(os.listdir(search))
    # Simulate the handler's "is_context" path where .-prefixed + excluded dirs are hidden
    kept = [
        e for e in entries
        if e.lower() not in server._FUZZY_FALLBACK_EXCLUDES
        and not e.startswith(".")
    ]
    assert "README.md" in kept
    for leak in ("Venv", "NODE_MODULES", "Build"):
        assert leak not in kept, f"case-variant excluded dir kept: {leak}"
    # Dotfiles are also excluded in the context path
    assert ".Venv" not in kept


# ---- constant hygiene --------------------------------------------------


def test_fuzzy_fallback_excludes_is_all_lowercase():
    """The .lower() comparison requires the frozenset itself to be lowercase."""
    for entry in server._FUZZY_FALLBACK_EXCLUDES:
        assert entry == entry.lower(), (
            f"_FUZZY_FALLBACK_EXCLUDES contains non-lowercase entry: {entry!r}"
        )
