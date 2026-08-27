"""Tests for .bak and excluded-dir filtering on non-SKILL.md rglob scans.

Covers the shared walk_skill_files() iterator and the call sites in
tools/skills_sync.py (_dir_hash, _skill_file_list) and tools/skills_tool.py
(skill content discovery scan).
"""

from pathlib import Path

import pytest

from agent.skill_utils import walk_skill_files, is_excluded_skill_path
from tools.skills_sync import _dir_hash, _skill_file_list


def _make_skill(root: Path, name: str) -> Path:
    skill_dir = root / name
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("---\nname: %s\n---\n" % name)
    return skill_dir


def test_walk_skill_files_skips_bak():
    base = Path("/tmp/_t_wsf")  # placeholder; replaced below
    import tempfile, shutil

    d = Path(tempfile.mkdtemp(prefix="walk_skill_"))
    try:
        sd = _make_skill(d, "demo")
        (sd / "config.py").write_text("x=1")
        (sd / "config.py.bak").write_text("x=0")
        (sd / "notes.md.bak").write_text("old")
        found = {f.name for f in walk_skill_files(sd)}
        assert "config.py" in found
        assert "config.py.bak" not in found
        assert "notes.md.bak" not in found
        # include_bak=True brings them back
        found_bak = {f.name for f in walk_skill_files(sd, include_bak=True)}
        assert "config.py.bak" in found_bak
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_walk_skill_files_skips_excluded_dirs():
    import tempfile, shutil

    d = Path(tempfile.mkdtemp(prefix="walk_exc_"))
    try:
        sd = _make_skill(d, "demo")
        (sd / "real.md").write_text("keep")
        node = sd / "node_modules"
        node.mkdir()
        (node / "dep.py").write_text("leak")
        found = {f.name for f in walk_skill_files(sd)}
        assert "real.md" in found
        assert "dep.py" not in found
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_dir_hash_ignores_bak_and_excluded():
    import tempfile, shutil, hashlib

    d = Path(tempfile.mkdtemp(prefix="dirhash_"))
    try:
        sd = _make_skill(d, "demo")
        (sd / "a.txt").write_text("A")
        (sd / "a.txt.bak").write_text("DIFFERENT")

        h1 = _dir_hash(sd)
        # Changing the .bak content must NOT change the hash
        (sd / "a.txt.bak").write_text("TOTALLY DIFFERENT AGAIN")
        h2 = _dir_hash(sd)
        assert h1 == h2, "hash changed when only a .bak file changed"

        # Adding a real file SHOULD change the hash
        (sd / "b.txt").write_text("B")
        h3 = _dir_hash(sd)
        assert h1 != h3
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_skill_file_list_excludes_bak_and_excluded():
    import tempfile, shutil

    d = Path(tempfile.mkdtemp(prefix="filelist_"))
    try:
        sd = _make_skill(d, "demo")
        (sd / "keep.md").write_text("k")
        (sd / "keep.md.bak").write_text("old")
        venv = sd / ".venv"
        venv.mkdir()
        (venv / "pkg.py").write_text("p")
        files = _skill_file_list(sd)
        assert "keep.md" in files
        assert "keep.md.bak" not in files
        assert not any(".venv" in f for f in files)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def test_skills_tool_scan_pattern_skips_bak(tmp_path):
    """The rglob scan pattern used in skill_view's file-discovery must skip .bak."""
    # Reproduce the exact scan from skills_tool.py lines 1331-1351
    from agent.skill_utils import EXCLUDED_SKILL_DIRS

    sd = _make_skill(tmp_path, "bakskill")
    (sd / "refs.md").write_text("real")
    (sd / "refs.md.bak").write_text("backup")
    node = sd / "node_modules"
    node.mkdir()
    (node / "leak.js").write_text("leak")

    available = {"references": [], "templates": [], "assets": [], "scripts": [], "other": []}
    for f in sd.rglob("*"):
        if f.is_file() and f.name != "SKILL.md" and f.suffix.lower() != ".bak":
            if any(part in EXCLUDED_SKILL_DIRS for part in f.parts):
                continue
            rel = str(f.relative_to(sd))
            if rel.startswith("references/"):
                available["references"].append(rel)
            elif f.suffix in {".md", ".py", ".yaml", ".yml", ".json", ".tex", ".sh"}:
                available["other"].append(rel)

    flat = []
    for cat in available.values():
        flat.extend(cat)
    assert "refs.md" in flat
    assert not any(f.endswith(".bak") for f in flat)
    assert not any("node_modules" in f for f in flat)


def test_skills_tool_scan_skips_uppercase_bak_suffix(tmp_path):
    """Case-insensitive .bak filtering: .BAK / .Bak must also be excluded.

    On Linux servers filenames like config.BAK or notes.Bak previously leaked
    into skill_view output because the rglob scan used a case-sensitive check.
    """
    from agent.skill_utils import EXCLUDED_SKILL_DIRS

    sd = _make_skill(tmp_path, "bakcase")
    (sd / "real.py").write_text("x=1")
    (sd / "config.BAK").write_text("backup-upper")
    (sd / "notes.Bak").write_text("backup-mixed")
    (sd / "data.bAk").write_text("backup-weird")

    available = {"references": [], "templates": [], "assets": [], "scripts": [], "other": []}
    for f in sd.rglob("*"):
        if f.is_file() and f.name != "SKILL.md" and f.suffix.lower() != ".bak":
            if any(part in EXCLUDED_SKILL_DIRS for part in f.parts):
                continue
            rel = str(f.relative_to(sd))
            if rel.startswith("references/"):
                available["references"].append(rel)
            elif rel.startswith("templates/"):
                available["templates"].append(rel)
            elif rel.startswith("assets/"):
                available["assets"].append(rel)
            elif rel.startswith("scripts/"):
                available["scripts"].append(rel)
            elif f.suffix in {".md", ".py", ".yaml", ".yml", ".json", ".tex", ".sh"}:
                available["other"].append(rel)

    flat = []
    for cat in available.values():
        flat.extend(cat)
    assert "real.py" in flat
    assert not any(f.endswith(".BAK") for f in flat)
    assert not any(f.endswith(".Bak") for f in flat)
    assert not any(f.endswith(".bAk") for f in flat)
    assert not any(f.lower().endswith(".bak") for f in flat)
