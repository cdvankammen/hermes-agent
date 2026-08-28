"""Tests for symlink cycle detection in skill walkers.

Covers both iter_skill_index_files (skill_utils) and
_build_skills_manifest (prompt_builder).  The cycle-detection logic is
inode-based: an (st_dev, st_ino) pair that has already been seen causes
os.walk to prune that subtree.

GAP-A/GAP-E: upstream ``os.walk(followlinks=True)`` is vulnerable to
A->B->A symlink cycles, which cause infinite walks.  The fix adds a
``seen_inodes`` set and a root-containment guard to both walkers.
"""

import os
import tempfile
from pathlib import Path

import pytest


@pytest.fixture()
def skills_root(tmp_path):
    """Create a minimal skills_dir with a real skill."""
    s = tmp_path / "skills"
    s.mkdir()
    (s / "real-skill").mkdir()
    (s / "real-skill" / "SKILL.md").write_text("name: real\n")
    return s


# ── iter_skill_index_files tests ─────────────────────────────────────────


def test_2cycle_does_not_hang(skills_root):
    """A -> B -> A symlink cycle is detected and pruned."""
    from agent.skill_utils import iter_skill_index_files

    a = skills_root / "a"
    b = skills_root / "b"
    a.mkdir()
    b.mkdir()
    os.symlink(str(b), str(a / "link"))
    os.symlink(str(a), str(b / "link"))

    results = list(iter_skill_index_files(skills_root, "SKILL.md"))
    assert len(results) == 1
    assert results[0].name == "SKILL.md"
    assert "real-skill" in str(results[0])


def test_3cycle_does_not_hang(skills_root):
    """A -> B -> C -> A 3-node cycle."""
    from agent.skill_utils import iter_skill_index_files

    a = skills_root / "a"
    b = skills_root / "b"
    c = skills_root / "c"
    for d in (a, b, c):
        d.mkdir()
    os.symlink(str(b), str(a / "link"))
    os.symlink(str(c), str(b / "link"))
    os.symlink(str(a), str(c / "link"))

    results = list(iter_skill_index_files(skills_root, "SKILL.md"))
    assert len(results) == 1


def test_selfloop_does_not_hang(skills_root):
    """A -> A self-loop symlink."""
    from agent.skill_utils import iter_skill_index_files

    a = skills_root / "self"
    a.mkdir()
    os.symlink(str(a), str(a / "self_link"))

    results = list(iter_skill_index_files(skills_root, "SKILL.md"))
    assert len(results) == 1


def test_escape_symlink_ignored(skills_root, tmp_path):
    """Symlink pointing outside skills_dir is pruned by containment guard."""
    from agent.skill_utils import iter_skill_index_files

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "SKILL.md").write_text("name: outside\n")
    os.symlink(str(outside), str(skills_root / "escape"))

    results = list(iter_skill_index_files(skills_root, "SKILL.md"))
    # Only the real-skill should be found; escape is pruned
    assert len(results) == 1
    assert "real-skill" in str(results[0])


def test_symlink_to_excluded_dir_ignored(skills_root):
    """Symlink named innocently but pointing to .venv is pruned."""
    from agent.skill_utils import iter_skill_index_files

    venv = skills_root / ".venv"
    venv.mkdir()
    (venv / "SKILL.md").write_text("name: venv\n")
    os.symlink(str(venv), str(skills_root / "innocent-name"))

    results = list(iter_skill_index_files(skills_root, "SKILL.md"))
    assert len(results) == 1  # only the real skill


# ── _build_skills_manifest tests ─────────────────────────────────────────


def test_manifest_2cycle(skills_root):
    """Manifest builder also survives a 2-cycle without hanging."""
    from agent.prompt_builder import _build_skills_manifest

    a = skills_root / "a"
    b = skills_root / "b"
    a.mkdir()
    b.mkdir()
    os.symlink(str(b), str(a / "link"))
    os.symlink(str(a), str(b / "link"))

    manifest = _build_skills_manifest(skills_root)
    assert len(manifest) == 1


def test_manifest_selfloop(skills_root):
    """Manifest builder survives self-loop."""
    from agent.prompt_builder import _build_skills_manifest

    a = skills_root / "self"
    a.mkdir()
    os.symlink(str(a), str(a / "self_link"))

    manifest = _build_skills_manifest(skills_root)
    assert len(manifest) == 1


def test_manifest_escape_symlink(skills_root, tmp_path):
    """Manifest builder prunes escape symlinks."""
    from agent.prompt_builder import _build_skills_manifest

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "SKILL.md").write_text("name: outside\n")
    os.symlink(str(outside), str(skills_root / "escape"))

    manifest = _build_skills_manifest(skills_root)
    assert all("escape" not in k for k in manifest)


# ── _is_excluded_skill_dir unit tests ────────────────────────────────────


def test_excluded_skill_dir_bak():
    from agent.skill_utils import _is_excluded_skill_dir
    assert _is_excluded_skill_dir("foo.bak", has_skill_md=False) is True


def test_excluded_skill_dir_dunder():
    from agent.skill_utils import _is_excluded_skill_dir
    assert _is_excluded_skill_dir(".__scratch", has_skill_md=False) is True


def test_excluded_skill_dir_support():
    from agent.skill_utils import _is_excluded_skill_dir
    assert _is_excluded_skill_dir("references", has_skill_md=True) is True
    assert _is_excluded_skill_dir("references", has_skill_md=False) is False


def test_excluded_skill_dir_venv_symlink(skills_root):
    from agent.skill_utils import _is_excluded_skill_dir

    venv = skills_root / ".venv"
    venv.mkdir()
    os.symlink(str(venv), str(skills_root / "innocent"))
    assert _is_excluded_skill_dir("innocent", has_skill_md=False,
                                  parent_path=str(skills_root)) is True
