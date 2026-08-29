"""Tests for agent/skill_utils.py."""

from unittest.mock import patch

from agent.skill_utils import (
    extract_skill_conditions,
    get_disabled_skill_names,
    get_external_skills_dirs,
    is_excluded_skill_path,
    is_external_skill_path,
    is_skill_support_path,
    iter_skill_index_files,
    resolve_skill_config_values,
    skill_matches_platform,
    skill_matches_platform_list,
    walk_skill_files,
)


def test_metadata_as_dict_with_hermes():
    """Normal case: metadata is a dict containing hermes keys."""
    frontmatter = {
        "metadata": {
            "hermes": {
                "fallback_for_toolsets": ["toolset_a"],
                "requires_toolsets": ["toolset_b"],
                "fallback_for_tools": ["tool_x"],
                "requires_tools": ["tool_y"],
            }
        }
    }
    result = extract_skill_conditions(frontmatter)
    assert result["fallback_for_toolsets"] == ["toolset_a"]
    assert result["requires_toolsets"] == ["toolset_b"]
    assert result["fallback_for_tools"] == ["tool_x"]
    assert result["requires_tools"] == ["tool_y"]


def test_metadata_as_string_does_not_crash():
    """Bug case: metadata is a non-dict truthy value (e.g. a YAML string)."""
    frontmatter = {"metadata": "some text"}
    result = extract_skill_conditions(frontmatter)
    assert result == {
        "fallback_for_toolsets": [],
        "requires_toolsets": [],
        "fallback_for_tools": [],
        "requires_tools": [],
    }


def test_metadata_as_none():
    """metadata key is present but set to null/None."""
    frontmatter = {"metadata": None}
    result = extract_skill_conditions(frontmatter)
    assert result == {
        "fallback_for_toolsets": [],
        "requires_toolsets": [],
        "fallback_for_tools": [],
        "requires_tools": [],
    }


def test_metadata_missing_entirely():
    """metadata key is absent from frontmatter."""
    frontmatter = {"name": "my-skill", "description": "Does stuff."}
    result = extract_skill_conditions(frontmatter)
    assert result == {
        "fallback_for_toolsets": [],
        "requires_toolsets": [],
        "fallback_for_tools": [],
        "requires_tools": [],
    }


def test_iter_skill_index_files_prunes_dependency_dirs(tmp_path):
    real = tmp_path / "real-skill"
    real.mkdir()
    (real / "SKILL.md").write_text("---\nname: real-skill\n---\n", encoding="utf-8")

    nested = (
        tmp_path
        / "bring"
        / "scripts"
        / ".venv"
        / "lib"
        / "python3.13"
        / "site-packages"
        / "typer"
        / ".agents"
        / "skills"
        / "typer"
    )
    nested.mkdir(parents=True)
    (nested / "SKILL.md").write_text("---\nname: typer\n---\n", encoding="utf-8")

    node_module = (
        tmp_path
        / "web-skill"
        / "node_modules"
        / "dep"
        / ".agents"
        / "skills"
        / "dep"
    )
    node_module.mkdir(parents=True)
    (node_module / "SKILL.md").write_text("---\nname: dep\n---\n", encoding="utf-8")

    found = list(iter_skill_index_files(tmp_path, "SKILL.md"))

    assert found == [real / "SKILL.md"]


def test_skill_config_helpers_share_raw_config_parse_cache(tmp_path, monkeypatch):
    """Repeated skill config helpers should parse config.yaml only once."""
    from agent import skill_utils

    hermes_home = tmp_path / ".hermes"
    hermes_home.mkdir()
    external = tmp_path / "external-skills"
    external.mkdir()
    config_path = hermes_home / "config.yaml"
    config_path.write_text(
        f"""
skills:
  disabled:
    - hidden-skill
  external_dirs:
    - {external}
  config:
    wiki:
      path: ~/wiki
""".strip(),
        encoding="utf-8",
    )
    parse_count = 0
    real_yaml_load = skill_utils.yaml_load

    def counting_yaml_load(text):
        nonlocal parse_count
        parse_count += 1
        return real_yaml_load(text)

    monkeypatch.setenv("HERMES_HOME", str(hermes_home))
    skill_utils._external_dirs_cache_clear()
    getattr(skill_utils, "_raw_config_cache_clear", lambda: None)()
    monkeypatch.setattr(skill_utils, "yaml_load", counting_yaml_load)

    assert get_disabled_skill_names() == {"hidden-skill"}
    assert get_external_skills_dirs() == [external.resolve()]
    assert resolve_skill_config_values([
        {"key": "wiki.path", "description": "Wiki path"}
    ])["wiki.path"].endswith("/wiki")
    assert parse_count == 1


def test_skill_config_raw_cache_invalidates_on_config_edit(tmp_path, monkeypatch):
    """Editing config.yaml should invalidate the shared raw config cache."""
    from agent import skill_utils

    hermes_home = tmp_path / ".hermes"
    hermes_home.mkdir()
    config_path = hermes_home / "config.yaml"
    config_path.write_text("skills:\n  disabled: [old-skill]\n", encoding="utf-8")

    monkeypatch.setenv("HERMES_HOME", str(hermes_home))
    skill_utils._external_dirs_cache_clear()
    assert get_disabled_skill_names() == {"old-skill"}

    config_path.write_text("skills:\n  disabled: [new-skill]\n", encoding="utf-8")
    import os
    os.utime(config_path, None)

    assert get_disabled_skill_names() == {"new-skill"}


def test_is_external_skill_path_matches_configured_external_dir(tmp_path, monkeypatch):
    from agent import skill_utils

    hermes_home = tmp_path / ".hermes"
    local_skills = hermes_home / "skills"
    external = tmp_path / "external-skills"
    local_skills.mkdir(parents=True)
    external.mkdir()
    (hermes_home / "config.yaml").write_text(
        f"skills:\n  external_dirs:\n    - {external}\n",
        encoding="utf-8",
    )

    monkeypatch.setenv("HERMES_HOME", str(hermes_home))
    skill_utils._external_dirs_cache_clear()

    assert is_external_skill_path(external / "team-skill" / "SKILL.md") is True
    assert is_external_skill_path(local_skills / "local-skill" / "SKILL.md") is False


def test_iter_skill_index_files_prunes_skill_support_dirs(tmp_path):
    """Archived package SKILL.md files under support dirs are not active skills."""
    real = tmp_path / "umbrella"
    real.mkdir()
    (real / "SKILL.md").write_text("---\nname: umbrella\n---\n", encoding="utf-8")

    package = real / "references" / "old-skill-package"
    package.mkdir(parents=True)
    (package / "SKILL.md").write_text("---\nname: old-skill\n---\n", encoding="utf-8")
    (package / "DESCRIPTION.md").write_text(
        "---\ndescription: archived package\n---\n", encoding="utf-8"
    )

    script_package = real / "scripts" / "helper-skill"
    script_package.mkdir(parents=True)
    (script_package / "SKILL.md").write_text("---\nname: helper\n---\n", encoding="utf-8")

    found = list(iter_skill_index_files(tmp_path, "SKILL.md"))
    desc_found = list(iter_skill_index_files(tmp_path, "DESCRIPTION.md"))

    assert found == [real / "SKILL.md"]
    assert desc_found == []
    assert is_skill_support_path(package / "SKILL.md") is True
    assert is_excluded_skill_path(package / "SKILL.md") is True


def test_iter_skill_index_files_keeps_support_named_categories(tmp_path):
    """A category named scripts/templates/assets/references is still valid."""
    scripts_skill = tmp_path / "scripts" / "bash-helper"
    scripts_skill.mkdir(parents=True)
    (scripts_skill / "SKILL.md").write_text(
        "---\nname: bash-helper\n---\n", encoding="utf-8"
    )

    templates_skill = tmp_path / "templates" / "deck-template"
    templates_skill.mkdir(parents=True)
    (templates_skill / "SKILL.md").write_text(
        "---\nname: deck-template\n---\n", encoding="utf-8"
    )

    found = list(iter_skill_index_files(tmp_path, "SKILL.md"))

    assert found == [scripts_skill / "SKILL.md", templates_skill / "SKILL.md"]
    assert is_skill_support_path(scripts_skill / "SKILL.md") is False
    assert is_excluded_skill_path(scripts_skill / "SKILL.md") is False


def test_is_excluded_skill_path_is_case_insensitive(tmp_path):
    """APFS is case-insensitive: a dir like `.GIT` on disk must still be excluded.

    Regression: the original check used `part in EXCLUDED_SKILL_DIRS` which is
    case-sensitive, so files inside `.GIT`, `NODE_MODULES`, `Venv`, `.BAK`-suffixed
    files, and `.__PYCACHE__` were incorrectly INCLUDED in scans.
    """
    # Uppercase variants of excluded dirs — exist on disk on case-insensitive FS.
    for dirname in (".GIT", "NODE_MODULES", "Venv", "__PYCACHE__"):
        holder = tmp_path / dirname / "sub"
        holder.mkdir(parents=True)
        (holder / "SKILL.md").write_text("---\nname: ghost\n---\n", encoding="utf-8")
        assert is_excluded_skill_path(holder / "SKILL.md") is True

    # .bak-suffixed SKILL.md through walk_skill_files must be skipped (case-insensitive).
    bak = tmp_path / "real-skill"
    bak.mkdir()
    (bak / "SKILL.md").write_text("---\nname: real\n---\n", encoding="utf-8")
    (bak / "NOTES.MD.BAK").write_text("old", encoding="utf-8")
    walked = list(walk_skill_files(tmp_path))
    assert (bak / "NOTES.MD.BAK") not in walked
    assert (bak / "SKILL.md") in walked


def test_iter_skill_index_files_case_insensitive_exclusion(tmp_path):
    """iter_skill_index_files must prune case-variant excluded dirs too."""
    real = tmp_path / "umbrella"
    real.mkdir()
    (real / "SKILL.md").write_text("---\nname: umbrella\n---\n", encoding="utf-8")

    ghost = real / ".GIT" / "sub"
    ghost.mkdir(parents=True)
    (ghost / "SKILL.md").write_text("---\nname: ghost\n---\n", encoding="utf-8")

    found = list(iter_skill_index_files(tmp_path, "SKILL.md"))
    assert found == [real / "SKILL.md"]


# ── skill_matches_platform on Termux ──────────────────────────────────────


class TestSkillMatchesPlatformTermux:
    """Termux is Linux userland on Android. Skills tagged platforms:[linux]
    must load there regardless of whether Python reports sys.platform as
    "linux" (pre-3.13) or "android" (3.13+). Reported by user @LikiusInik
    in May 2026 — only 3 built-in skills appeared on Termux because every
    github/productivity/mlops skill is tagged platforms:[linux,macos,windows]
    and sys.platform=="android" did not start with "linux".
    """

    def test_no_platforms_field_matches_everywhere(self):
        # Backward-compat default — skills without a platforms tag load
        # on any OS, Termux included.
        with patch("agent.skill_utils.sys.platform", "android"), patch(
            "agent.skill_utils.is_termux", return_value=True
        ):
            assert skill_matches_platform({}) is True
            assert skill_matches_platform({"name": "foo"}) is True

    def test_linux_skill_loads_on_termux_android_platform(self):
        # Python 3.13+ on Termux reports sys.platform == "android".
        fm = {"platforms": ["linux"]}
        with patch("agent.skill_utils.sys.platform", "android"), patch(
            "agent.skill_utils.is_termux", return_value=True
        ):
            assert skill_matches_platform(fm) is True
            assert skill_matches_platform_list(fm["platforms"]) is True

    def test_linux_macos_windows_skill_loads_on_termux(self):
        # The common "[linux, macos, windows]" tag used by github-*,
        # productivity, mlops, etc.
        fm = {"platforms": ["linux", "macos", "windows"]}
        with patch("agent.skill_utils.sys.platform", "android"), patch(
            "agent.skill_utils.is_termux", return_value=True
        ):
            assert skill_matches_platform(fm) is True
            assert skill_matches_platform_list(fm["platforms"]) is True

    def test_linux_skill_loads_on_termux_linux_platform(self):
        # Pre-3.13 Termux reports sys.platform == "linux" already — this
        # works without the Termux escape hatch but must still pass.
        fm = {"platforms": ["linux"]}
        with patch("agent.skill_utils.sys.platform", "linux"), patch(
            "agent.skill_utils.is_termux", return_value=True
        ):
            assert skill_matches_platform(fm) is True
            assert skill_matches_platform_list(fm["platforms"]) is True

    def test_macos_only_skill_still_excluded_on_termux(self):
        # macOS-only skills (apple-notes, imessage, ...) should NOT load
        # on Termux. The Termux fallback only widens platforms:[linux,...].
        fm = {"platforms": ["macos"]}
        with patch("agent.skill_utils.sys.platform", "android"), patch(
            "agent.skill_utils.is_termux", return_value=True
        ):
            assert skill_matches_platform(fm) is False
            assert skill_matches_platform_list(fm["platforms"]) is False

    def test_windows_only_skill_still_excluded_on_termux(self):
        fm = {"platforms": ["windows"]}
        with patch("agent.skill_utils.sys.platform", "android"), patch(
            "agent.skill_utils.is_termux", return_value=True
        ):
            assert skill_matches_platform(fm) is False
            assert skill_matches_platform_list(fm["platforms"]) is False

    def test_explicit_termux_or_android_tag_matches(self):
        # Skills can also opt in explicitly via platforms:[termux] or
        # platforms:[android] — both should match a Termux session.
        with patch("agent.skill_utils.sys.platform", "android"), patch(
            "agent.skill_utils.is_termux", return_value=True
        ):
            assert skill_matches_platform({"platforms": ["termux"]}) is True
            assert skill_matches_platform({"platforms": ["android"]}) is True
            assert skill_matches_platform_list(["termux"]) is True
            assert skill_matches_platform_list(["android"]) is True

    def test_non_termux_android_does_not_widen(self):
        # If we're somehow on a plain Android Python (not Termux), don't
        # silently load Linux skills — Termux is the supported environment.
        fm = {"platforms": ["linux"]}
        with patch("agent.skill_utils.sys.platform", "android"), patch(
            "agent.skill_utils.is_termux", return_value=False
        ):
            assert skill_matches_platform(fm) is False
            assert skill_matches_platform_list(fm["platforms"]) is False

    def test_linux_skill_on_real_linux_unaffected(self):
        # The non-Termux Linux path must not change.
        fm = {"platforms": ["linux"]}
        with patch("agent.skill_utils.sys.platform", "linux"), patch(
            "agent.skill_utils.is_termux", return_value=False
        ):
            assert skill_matches_platform(fm) is True
            assert skill_matches_platform_list(fm["platforms"]) is True

    def test_macos_skill_on_real_macos_unaffected(self):
        fm = {"platforms": ["macos"]}
        with patch("agent.skill_utils.sys.platform", "darwin"), patch(
            "agent.skill_utils.is_termux", return_value=False
        ):
            assert skill_matches_platform(fm) is True
            assert skill_matches_platform_list(fm["platforms"]) is True


class TestNormalizeSkillLookupName:
    def test_relative_path_unchanged(self, tmp_path, monkeypatch):
        from agent.skill_utils import normalize_skill_lookup_name

        # Relative identifiers early-return before any root lookup.
        assert normalize_skill_lookup_name("foo/bar") == "foo/bar"

    def test_absolute_under_skills_dir_becomes_relative(self, tmp_path, monkeypatch):
        from agent.skill_utils import normalize_skill_lookup_name

        skills_dir = tmp_path / "skills"
        skill_dir = skills_dir / "category" / "my-skill"
        skill_dir.mkdir(parents=True)
        # Patch the root skill_view() itself enforces — normalization reads
        # tools.skills_tool.SKILLS_DIR at call time so the two stay in sync.
        monkeypatch.setattr("tools.skills_tool.SKILLS_DIR", skills_dir)
        assert normalize_skill_lookup_name(str(skill_dir)) == "category/my-skill"

    def test_absolute_via_symlink_uses_lexical_relative_path(self, tmp_path, monkeypatch):
        from agent.skill_utils import normalize_skill_lookup_name

        skills_dir = tmp_path / "skills"
        skills_dir.mkdir()
        external = tmp_path / "external" / "my-skill"
        external.mkdir(parents=True)
        link = skills_dir / "my-skill"
        try:
            link.symlink_to(external)
        except OSError:
            pytest.skip("Symlinks not supported")
        monkeypatch.setattr("tools.skills_tool.SKILLS_DIR", skills_dir)
        assert normalize_skill_lookup_name(str(link)) == "my-skill"

    def test_untrusted_absolute_returned_unchanged(self, tmp_path, monkeypatch):
        from agent.skill_utils import normalize_skill_lookup_name

        monkeypatch.setattr("tools.skills_tool.SKILLS_DIR", tmp_path / "skills")
        monkeypatch.setattr("agent.skill_utils.get_skills_dir", lambda: tmp_path / "skills")
        outside = str(tmp_path / "outside" / "skill")
        assert normalize_skill_lookup_name(outside) == outside


# ── .curator_backups directory exclusion ─────────────────────────────────


def test_curator_backups_excluded(tmp_path):
    """Regression: .curator_backups must be in EXCLUDED_SKILL_DIRS.

    Prevents a latent rglob leak where a SKILL.md dropped into
    .curator_backups/ would enter the active index.
    """
    skill = tmp_path / ".curator_backups" / "some-skill" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: backup-skill\n---\n", encoding="utf-8")
    assert is_excluded_skill_path(skill) is True


def test_curator_backups_in_excluded_dirs_frozenset():
    """Sanity: the frozenset itself lists .curator_backups."""
    from agent.skill_utils import EXCLUDED_SKILL_DIRS

    assert ".curator_backups" in EXCLUDED_SKILL_DIRS


def test_curator_backups_subdir_leak(tmp_path):
    """Subdirectory under .curator_backups is also excluded.

    .rollback-staging-* and date-stamped snapshot dirs both live under
    .curator_backups/. A SKILL.md in a nested subdir must be caught.
    """
    skill = (
        tmp_path
        / ".curator_backups"
        / "2026-08-26T12-00-00Z"
        / "skills"
        / "old-skill"
        / "SKILL.md"
    )
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: nested-phantom\n---\n", encoding="utf-8")
    assert is_excluded_skill_path(skill) is True


# ── .restore-backups directory exclusion ─────────────────────────────────


def test_restore_backups_excluded(tmp_path):
    """Regression: .restore-backups must be in EXCLUDED_SKILL_DIRS.

    .restore-backups is created by tools/skills_sync.py during official
    optional skill restoration. Without this exclusion a restored skill's
    SKILL.md would leak into the active index.
    """
    skill = tmp_path / ".restore-backups" / "some-skill" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: restored-phantom\n---\n", encoding="utf-8")
    assert is_excluded_skill_path(skill) is True


def test_restore_backups_in_excluded_dirs_frozenset():
    """Sanity: the frozenset itself lists .restore-backups."""
    from agent.skill_utils import EXCLUDED_SKILL_DIRS

    assert ".restore-backups" in EXCLUDED_SKILL_DIRS


# ── walk_skills_safe: cycle detection + containment ──────────────────────


def test_walk_skills_safe_basic(tmp_path):
    """walk_skills_safe yields SKILL.md files like os.walk would."""
    from agent.skill_utils import walk_skills_safe

    skill = tmp_path / "my-skill" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: my-skill\n---\n", encoding="utf-8")

    roots = [r for r, _, _ in walk_skills_safe(tmp_path)]
    assert len(roots) >= 1
    # Should find the skill directory
    assert any("my-skill" in str(r) for r in roots)


def test_walk_skills_safe_cycle_detection(tmp_path):
    """Symlink cycle must not cause infinite loop."""
    import os
    from agent.skill_utils import walk_skills_safe

    # Create a -> b -> a cycle (all inside skills dir)
    dir_a = tmp_path / "a"
    dir_b = tmp_path / "b"
    dir_a.mkdir()
    dir_b.mkdir()
    (dir_a / "SKILL.md").write_text("---\nname: a\n---\n")
    (dir_b / "SKILL.md").write_text("---\nname: b\n---\n")

    # Create cycle: a/link_to_b -> b, b/link_to_a -> a
    try:
        os.symlink(dir_b, dir_a / "link_to_b")
        os.symlink(dir_a, dir_b / "link_to_a")
    except OSError:
        return  # symlinks not supported on this platform

    # Must complete without hanging; each dir visited at most once
    visited = []
    for root, dirs, files in walk_skills_safe(tmp_path):
        visited.append(str(root))
        if len(visited) > 100:
            raise AssertionError("Cycle not detected — walk exceeded 100 iterations")

    # At least the root and one real dir should be visited
    assert len(visited) >= 2, f"Expected >=2 directories, got {len(visited)}: {visited}"


def test_walk_skills_safe_containment(tmp_path):
    """Symlink escaping skills_dir must be pruned."""
    import os
    from agent.skill_utils import walk_skills_safe

    # Create skills_dir with a symlink pointing OUTSIDE
    skills_dir = tmp_path / "skills"
    outside = tmp_path / "outside"
    skills_dir.mkdir()
    outside.mkdir()

    # Real skill inside skills_dir
    (skills_dir / "real-skill" / "SKILL.md").parent.mkdir(parents=True)
    (skills_dir / "real-skill" / "SKILL.md").write_text("---\nname: real\n---\n")

    # Phony skill outside, linked into skills_dir
    (outside / "SKILL.md").write_text("---\nname: escaped\n---\n")

    try:
        os.symlink(outside, skills_dir / "escape_link")
    except OSError:
        return

    # The escaped SKILL.md must NOT appear
    found_files = []
    found_roots = []
    for root, dirs, files in walk_skills_safe(skills_dir):
        found_roots.append(str(root))
        found_files.extend(files)

    # Must find exactly 1 SKILL.md (from real-skill), NOT 2 (escaped would add second)
    assert found_files.count("SKILL.md") == 1, (
        f"Expected 1 SKILL.md (real-skill only), got {found_files.count('SKILL.md')}"
    )
    # Real skill should still be found
    assert any("real-skill" in str(r) for r in found_roots), "Real skill was pruned by mistake"


def test_walk_skills_safe_containment_sibling_prefix(tmp_path):
    """Sibling dir sharing skills_dir prefix must NOT bypass containment guard.

    Regression for: str('/tmp/TMP/skills-evil').startswith('/tmp/TMP/skills') == True
    The naive startswith check allowed escape via a sibling whose name shares the
    skills_dir prefix. Fix: require exact match OR prefix + os.sep boundary.
    """
    import os
    from agent.skill_utils import walk_skills_safe

    skills_dir = tmp_path / "skills"
    skills_evil = tmp_path / "skills-evil"  # sibling sharing 'skills' prefix
    skills_dir.mkdir()
    skills_evil.mkdir()

    # Real skill inside skills_dir
    (skills_dir / "real-skill" / "SKILL.md").parent.mkdir(parents=True)
    (skills_dir / "real-skill" / "SKILL.md").write_text("---\nname: real\n---\n")

    # Phony skill in sibling dir, linked into skills_dir
    (skills_evil / "SKILL.md").write_text("---\nname: escaped-via-prefix\n---\n")

    try:
        os.symlink(skills_evil, skills_dir / "evil_link")
    except OSError:
        return

    found_files = []
    for root, dirs, files in walk_skills_safe(skills_dir):
        found_files.extend(files)

    # Must find exactly 1 SKILL.md (real-skill only), NOT 2
    assert found_files.count("SKILL.md") == 1, (
        f"Sibling-prefix escape: expected 1 SKILL.md, got {found_files.count('SKILL.md')}"
    )


def test_walk_skills_safe_excludes_support_dirs(tmp_path):
    """references/templates/assets/scripts are excluded when parent has SKILL.md."""
    from agent.skill_utils import walk_skills_safe

    skill_dir = tmp_path / "my-skill"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text("---\nname: my-skill\n---\n")

    # Create support dir with its own SKILL.md (should be excluded)
    refs = skill_dir / "references" / "old-skill"
    refs.mkdir(parents=True)
    (refs / "SKILL.md").write_text("---\nname: old\n---\n")

    all_roots = []
    for root, dirs, files in walk_skills_safe(tmp_path):
        all_roots.append(str(root))

    # references/ should not appear as a walked directory
    assert not any("references" in r for r in all_roots)


# ── Integration: iter_skill_index_files via walk_skills_safe ──────────────


def test_iter_skill_index_files_cycle_detection(tmp_path):
    """Public API iter_skill_index_files must terminate on a symlink cycle.

    Exercises the full integration path
    iter_skill_index_files -> walk_skills_safe, using a mutual
    a/link->b, b/link->a symlink cycle fixture exactly as in the
    GAP-B1 production vulnerability report (64 duplicate SKILL.md paths
    from 2 real files before the fix).
    """
    import os
    from agent.skill_utils import iter_skill_index_files

    dir_a = tmp_path / "a"
    dir_b = tmp_path / "b"
    dir_a.mkdir()
    dir_b.mkdir()
    (dir_a / "SKILL.md").write_text("---\nname: a\n---\n")
    (dir_b / "SKILL.md").write_text("---\nname: b\n---\n")

    # Mutual symlink cycle: a/link_to_b -> b, b/link_to_a -> a
    try:
        os.symlink(dir_b, dir_a / "link_to_b")
        os.symlink(dir_a, dir_b / "link_to_a")
    except OSError:
        return  # symlinks not supported on this platform

    # Must return without hanging. Before the fix this produced 64
    # duplicate paths from only 2 real files (bounded only by PATH_MAX).
    results = list(iter_skill_index_files(tmp_path, "SKILL.md"))

    # Exactly the 2 real SKILL.md files; no duplicates from the cycle.
    assert len(results) == 2, (
        f"Expected exactly 2 SKILL.md paths, got {len(results)}: {results}"
    )


# ── walk_skills_safe: depth cap (GAP-DEPTH t_5ea62b49) ────────────────────


def test_walk_skills_safe_depth_cap(tmp_path):
    """Directories deeper than MAX_SKILL_DEPTH must be pruned.

    A linear chain of plain directories (no symlinks) would otherwise
    force unbounded traversal — neither the inode cycle check nor the
    realpath containment guard trips on a straight line.
    """
    import os
    from pathlib import Path
    from agent.skill_utils import walk_skills_safe, MAX_SKILL_DEPTH

    # Build a chain: skills/level0/level1/.../level15/SKILL.md
    chain = tmp_path
    for i in range(15):
        chain = chain / f"level{i}"
    chain.mkdir(parents=True)
    (chain / "SKILL.md").write_text("---\nname: deep-skill\n---\n")

    # Also place a valid skill at normal depth (skills/valid/SKILL.md)
    valid = tmp_path / "valid"
    valid.mkdir()
    (valid / "SKILL.md").write_text("---\nname: valid-skill\n---\n")

    found_skills = []
    max_depth_seen = 0
    for root, dirs, files in walk_skills_safe(tmp_path):
        try:
            d = len(Path(root).relative_to(str(tmp_path)).parts)
        except ValueError:
            d = 0
        max_depth_seen = max(max_depth_seen, d)
        if "SKILL.md" in files:
            found_skills.append(Path(root).name)

    # The deep skill at depth 15 must NOT be found (directory would be level14)
    assert "level14" not in found_skills, (
        f"Depth cap failed: found directory at depth > MAX_SKILL_DEPTH ({MAX_SKILL_DEPTH})"
    )
    # The valid skill at depth 1 MUST be found (directory name is 'valid')
    assert "valid" in found_skills, "Valid skill at normal depth was incorrectly pruned"
    # No directory deeper than MAX_SKILL_DEPTH should have been yielded
    assert max_depth_seen <= MAX_SKILL_DEPTH, (
        f"Walk yielded depth {max_depth_seen}, exceeding cap {MAX_SKILL_DEPTH}"
    )


def test_walk_skills_safe_depth_cap_nested_category(tmp_path):
    """Nested categories like social-media/twitter must still work within cap.

    skills/social-media/twitter/my-skill/SKILL.md is depth 3 — well within
    MAX_SKILL_DEPTH. Verify these aren't accidentally pruned.
    """
    import os
    from agent.skill_utils import walk_skills_safe

    skill_dir = tmp_path / "social-media" / "twitter" / "my-skill"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text("---\nname: my-skill\n---\n")

    found = []
    for root, dirs, files in walk_skills_safe(tmp_path):
        if "SKILL.md" in files:
            found.append(os.path.join(root, "SKILL.md"))

    assert len(found) == 1, f"Expected 1 skill in nested category, got {len(found)}: {found}"
    assert "my-skill" in found[0]


# ── walk_skills_safe: boundary depth=10 vs 11 (GAP-1 t_4194c86b) ──────────

def test_walk_skills_safe_depth_boundary_10_vs_11(tmp_path):
    """MAX_SKILL_DEPTH is an INCLUSIVE cap: depth 10 is yielded, depth 11 pruned.

    Documents the `>` vs `>=` semantics explicitly. The existing
    test_walk_skills_safe_depth_cap only asserts max_depth_seen <= MAX_SKILL_DEPTH.
    This test nails down the exact boundary: a SKILL.md at relative depth 9 and
    depth 10 MUST be yielded, while one at depth 11 MUST NOT be.
    """
    from pathlib import Path
    from agent.skill_utils import walk_skills_safe, MAX_SKILL_DEPTH

    def make_skill(rel_depth: int) -> str:
        """Create a SKILL.md at exactly rel_depth levels below tmp_path."""
        assert rel_depth >= 1
        chain = tmp_path
        for i in range(rel_depth):
            chain = chain / f"lvl{rel_depth}_{i}"
        chain.mkdir(parents=True)
        (chain / "SKILL.md").write_text(
            f"---\nname: depth{rel_depth}-skill\n---\n", encoding="utf-8"
        )
        return chain.name  # directory name of the deepest dir

    # Depth 9, 10, 11 — all distinct chains so names don't collide.
    name9 = make_skill(9)
    name10 = make_skill(10)
    name11 = make_skill(11)

    found_names = []
    for root, dirs, files in walk_skills_safe(tmp_path):
        if "SKILL.md" in files:
            # Record the deepest directory name in the rel path.
            rel = Path(root).relative_to(tmp_path)
            found_names.append(rel.parts[-1] if rel.parts else "<root>")

    # Inclusive: depth 9 and 10 ARE yielded.
    assert name9 in found_names, (
        f"Depth-9 skill unexpectedly pruned: found={found_names}"
    )
    assert name10 in found_names, (
        f"Depth-10 skill unexpectedly pruned (cap is inclusive): found={found_names}"
    )
    # Depth 11 is NOT yielded (exceeds the cap; condition is depth > MAX_SKILL_DEPTH).
    assert name11 not in found_names, (
        f"Depth-11 skill was yielded but must be pruned (cap={MAX_SKILL_DEPTH}): "
        f"found={found_names}"
    )
    # Sanity: the cap value itself is 10.
    assert MAX_SKILL_DEPTH == 10


# ── walk_skills_safe: defensive ValueError branch (GAP-2 t_4194c86b) ──────

def test_walk_skills_safe_valueerror_branch_defaults_depth_zero(tmp_path):
    """The `except ValueError: depth = 0` defensive branch is exercised.

    If Path(root).relative_to(skills_dir_str) raises ValueError (e.g. an
    unexpected non-relative root slips past the containment check), the walk
    must NOT crash and must default depth to 0. Since 0 <= MAX_SKILL_DEPTH the
    directory is still yielded rather than aborting the whole scan.
    """
    from pathlib import Path
    from agent.skill_utils import walk_skills_safe

    # A real skill so we can confirm the walk produced at least one result.
    skill = tmp_path / "real-skill" / "SKILL.md"
    skill.parent.mkdir(parents=True)
    skill.write_text("---\nname: real-skill\n---\n", encoding="utf-8")

    yielded = []
    with patch(
        "agent.skill_utils.Path.relative_to",
        side_effect=ValueError("forced non-relative root"),
    ):
        # Must complete without raising; the branch sets depth=0 and continues.
        for root, dirs, files in walk_skills_safe(tmp_path):
            yielded.append(str(root))

    # The walk did not crash and yielded at least the root + real skill dir.
    assert len(yielded) >= 1, "Walk yielded nothing — ValueError branch aborted the scan"
    # Root is always relative_to itself without error, so it is yielded too;
    # the patched side_effect only fires for deeper paths. Confirm the real
    # skill directory was still reached (depth defaulted to 0, not pruned).
    assert any("real-skill" in r for r in yielded), (
        f"real-skill dir not yielded after ValueError branch: yielded={yielded}"
    )


# ── walk_skills_safe: symlink + depth interaction (GAP 4, t_5ea62b49) ──────

def test_walk_skills_safe_symlink_depth_interaction(tmp_path):
    """Depth cap and symlink cycle guard must compose without false-pruning.

    Part 1 (task scenario): a 12-level linear chain where dir10 contains a
    symlink back to dir8. The depth cap (skill_utils.py:939) runs BEFORE the
    cycle guard (skill_utils.py:959), so dir10 is pruned before its loopback
    symlink is ever followed — proving the guards compose and the walk stays
    bounded at MAX_SKILL_DEPTH without hanging, while an in-cap valid skill
    (dir9, depth 10) survives.

    Part 2 (isolated cycle guard): a within-cap back-edge symlink proves the
    seen_realpaths cycle detection actually fires (the depth cap alone would
    NOT prune it), so valid skills are not double-counted and loops terminate.
    """
    import os
    from pathlib import Path
    from agent.skill_utils import walk_skills_safe, MAX_SKILL_DEPTH

    # ── Part 1: task scenario, 12-level chain + dir10 -> dir8 symlink ──
    chain = tmp_path
    dirs = []
    for i in range(12):
        chain = chain / f"dir{i}"
        dirs.append(chain)
    dirs[-1].mkdir(parents=True)
    # In-cap valid skill at dir9 (depth 10) must survive the cap.
    (dirs[9] / "SKILL.md").write_text("---\nname: in-cap\n---\n", encoding="utf-8")
    # Back-edge symlink at dir10 -> dir8 (host depth 11, pruned before follow).
    try:
        os.symlink(dirs[8], dirs[10] / "loopback")
    except OSError:
        symlinks_supported = False
    else:
        symlinks_supported = True

    max_depth_seen = 0
    found = []
    iterations = 0
    for root, dirs_, files in walk_skills_safe(tmp_path):
        iterations += 1
        if iterations > 200:
            raise AssertionError("Walk did not terminate — symlink/depth guards failed")
        depth = len(Path(root).relative_to(str(tmp_path)).parts)
        max_depth_seen = max(max_depth_seen, depth)
        if "SKILL.md" in files:
            found.append(Path(root).name)

    # Depth cap bounds the walk even with a tempting deep dir + symlink.
    assert max_depth_seen <= MAX_SKILL_DEPTH, (
        f"Depth cap breached: walk reached depth {max_depth_seen} > {MAX_SKILL_DEPTH}"
    )
    # In-cap valid skill is NOT falsely pruned.
    assert "dir9" in found, "In-cap valid skill was falsely pruned by the depth cap"
    # Out-of-cap plain dir dir11 (depth 12) is never yielded.
    assert "dir11" not in found
    # Walk terminated (cycle/escape guard bounded it).
    assert iterations < 200, "Walk exceeded iteration safety bound"

    # ── Part 2: within-cap back-edge isolates the realpath cycle guard ──
    if not symlinks_supported:
        return
    sdir = tmp_path / "cyc"
    sdir.mkdir()
    nodes = []
    c = sdir
    for i in range(6):
        c = c / f"n{i}"
        nodes.append(c)
    nodes[-1].mkdir(parents=True)
    # SKILL.md at the loop target n1 (depth 1) — must be counted exactly once.
    (nodes[1] / "SKILL.md").write_text("---\nname: target\n---\n", encoding="utf-8")
    # Back-edge: n3/back -> n1 (re-entry depth 4, within cap).
    try:
        os.symlink(nodes[1], nodes[3] / "back")
    except OSError:
        return

    seen_names = []
    it2 = 0
    for root, dirs_, files in walk_skills_safe(sdir):
        it2 += 1
        if it2 > 200:
            raise AssertionError("Within-cap cycle not detected — infinite loop")
        if "SKILL.md" in files:
            seen_names.append(Path(root).name)
    # Cycle guard dedupes: n1's SKILL.md appears exactly once despite the loop.
    assert seen_names.count("n1") == 1, (
        f"Symlink cycle not detected: n1 SKILL.md counted "
        f"{seen_names.count('n1')}x: {seen_names}"
    )
    assert "n1" in seen_names


# ── snapshot staleness regression (GAP 5, t_5ea62b49) ──────────────────────

def test_load_skills_snapshot_staleness_invalidates_deep_entry(tmp_path, monkeypatch):
    """A pre-existing snapshot whose manifest lists a depth>10 entry is invalidated.

    _build_skills_manifest now walks with the MAX_SKILL_DEPTH cap, so deep
    SKILL.md files (depth > 10) are omitted from the freshly-built manifest.
    A legacy snapshot that still recorded such a deep entry therefore fails the
    manifest comparison inside _load_skills_snapshot and is correctly discarded
    (returns None) — no version bump required. This is the migration path that
    must be regression-tested (GAP 5, t_5ea62b49).
    """
    import json
    import os
    from agent import prompt_builder
    from agent.prompt_builder import (
        _SKILLS_SNAPSHOT_VERSION,
        _build_skills_manifest,
        _load_skills_snapshot,
    )

    skills_dir = tmp_path / "skills"
    skills_dir.mkdir()

    # Valid skill at normal depth (depth 1) — must survive in the manifest.
    valid = skills_dir / "valid" / "SKILL.md"
    valid.parent.mkdir(parents=True)
    valid.write_text("---\nname: valid-skill\n---\n", encoding="utf-8")

    # Deep SKILL.md beyond MAX_SKILL_DEPTH (depth 11); pruned by the cap, so it
    # is absent from the freshly-built manifest.
    deep = skills_dir
    for i in range(11):
        deep = deep / f"level{i}"
    deep.mkdir(parents=True)
    (deep / "SKILL.md").write_text("---\nname: deep\n---\n", encoding="utf-8")

    current_manifest = _build_skills_manifest(skills_dir)
    assert os.path.join("valid", "SKILL.md") in current_manifest
    assert not any("level10" in k for k in current_manifest), (
        "Deep SKILL.md must be pruned from the manifest by MAX_SKILL_DEPTH"
    )

    snapshot_path = tmp_path / "_skills_prompt_snapshot.json"
    monkeypatch.setattr(
        prompt_builder, "_skills_prompt_snapshot_path", lambda: snapshot_path
    )

    # Legacy snapshot recorded the deep entry (old code, pre-depth-cap).
    deep_key = os.path.join(*[f"level{i}" for i in range(11)], "SKILL.md")
    stale_manifest = dict(current_manifest)
    stale_manifest[deep_key] = [valid.stat().st_mtime_ns, valid.stat().st_size]

    snapshot_path.write_text(
        json.dumps(
            {
                "version": _SKILLS_SNAPSHOT_VERSION,
                "manifest": stale_manifest,
                "skills": [],
                "category_descriptions": {},
            }
        ),
        encoding="utf-8",
    )

    assert _load_skills_snapshot(skills_dir) is None, (
        "Stale snapshot with a depth>10 manifest entry was NOT invalidated"
    )

    # Contrast: a snapshot whose manifest matches the depth-capped build loads.
    snapshot_path.write_text(
        json.dumps(
            {
                "version": _SKILLS_SNAPSHOT_VERSION,
                "manifest": current_manifest,
                "skills": [],
                "category_descriptions": {},
            }
        ),
        encoding="utf-8",
    )
    assert _load_skills_snapshot(skills_dir) is not None, (
        "Matching snapshot should load; invalidation is specific to the stale entry"
    )


# ── GAP-B: relative path without root (t_87302583) ─────────────────────


def test_gap_b_relative_support_path_without_root_conservative():
    """GAP-B: relative paths without root= use conservative pattern matching.

    When a caller passes a relative path without providing root=, filesystem
    verification is impossible. The function must conservatively assume the
    path IS a support path if it matches the pattern (support dir not at
    position 0). This prevents false negatives when scanning remote tree
    entries or other non-local path sources.

    Real-world case: tools/skills_hub.py:3591 scans GitHub tree entries and
    passes PurePosixPath(rel_dir + suffix) without root=. A path like
    'my-skill/references/examples/foo/SKILL.md' must be excluded.
    """
    from pathlib import PurePosixPath

    # Support dir NOT at position 0 -> conservatively excluded
    rel = PurePosixPath("my-skill/references/examples/foo/SKILL.md")
    assert is_skill_support_path(rel) is True
    assert is_excluded_skill_path(rel) is True

    # Support dir at position 0 -> legitimate category, NOT excluded
    rel2 = PurePosixPath("references/some-skill/SKILL.md")
    assert is_skill_support_path(rel2) is False
    assert is_excluded_skill_path(rel2) is False

    # Multiple support dirs in path -> excluded
    rel3 = PurePosixPath("skill-a/templates/skill-b/assets/skill-c/SKILL.md")
    assert is_skill_support_path(rel3) is True
    assert is_excluded_skill_path(rel3) is True


def test_divergence_4_category_named_like_support_dir_not_excluded():
    """DIVERGENCE #4 / t_5b597a90: category named like a support dir is NOT excluded.

    Production BUG (now fixed): 'devops/references/old/my-tool/SKILL.md' was
    falsely excluded because 'references' is a CATEGORY here (parallel to
    'devops/scripts/', 'devops/templates/'), not a support dir under a skill.

    The heuristic must only fire when the component BEFORE the support-dir-named
    component is shaped like a real skill root (compound kebab-case or
    snake_case), not a broad category word like 'devops', 'coding', 'mlops'.
    """
    from pathlib import PurePosixPath

    # Category-named-like-support-dir: NOT excluded (the fix)
    rel = PurePosixPath("devops/references/old/my-tool/SKILL.md")
    assert is_skill_support_path(rel) is False
    assert is_excluded_skill_path(rel) is False

    rel2 = PurePosixPath("coding/templates/jinja/loop/SKILL.md")
    assert is_skill_support_path(rel2) is False
    assert is_excluded_skill_path(rel2) is False

    rel3 = PurePosixPath("mlops/scripts/train/run/SKILL.md")
    assert is_skill_support_path(rel3) is False
    assert is_excluded_skill_path(rel3) is False

    # Real skill root with archived package: STILL excluded
    rel4 = PurePosixPath("my-skill/references/examples/foo/SKILL.md")
    assert is_skill_support_path(rel4) is True
    assert is_excluded_skill_path(rel4) is True

    rel5 = PurePosixPath("error-prevention-checklist/scripts/helpers/run/SKILL.md")
    assert is_skill_support_path(rel5) is True
    assert is_excluded_skill_path(rel5) is True


def test_divergence_4_threshold_regression_one_component_after_support():
    """t_28749a7e: components_after_support >= 0 boundary.

    The DIVERGENCE #4 fix (t_5b597a90) used >= 2 which falsely excluded
    paths with exactly 1 component between the support dir and leaf.
    Threshold lowered to >= 0 so direct support-dir SKILL.md files are caught.
    """
    from pathlib import PurePosixPath

    # 1 component after support dir: excluded
    rel = PurePosixPath("my-skill/references/foo/SKILL.md")
    assert is_skill_support_path(rel) is True
    assert is_excluded_skill_path(rel) is True

    rel2 = PurePosixPath("subagent-preflight/scripts/helpers/run.sh")
    assert is_skill_support_path(rel2) is True
    assert is_excluded_skill_path(rel2) is True

    # 0 components after support dir (leaf directly under support dir): excluded
    rel3 = PurePosixPath("my-skill/references/SKILL.md")
    assert is_skill_support_path(rel3) is True

    # Category-shaped parent with 1 component: NOT excluded (parent guard)
    rel4 = PurePosixPath("devops/references/foo/SKILL.md")
    assert is_skill_support_path(rel4) is False


def test_gap_deep2_a_compound_category_not_false_positive():
    """GAP-DEEP2-A / t_e1d5afa7: compound-named CATEGORY folders are NOT skill roots.

    DIVERGENCE #4 fix (t_5b597a90) added a compound-name guard to distinguish
    skill roots from single-word categories. But it over-fired: any CATEGORY
    folder with a compound name (kebab/snake) was incorrectly treated as a
    skill root, silently dropping real skills during remote-tree scans.

    The fix adds _looks_like_category_name() which cancels the skill-root
    heuristic when the parent is a known umbrella name or ends in a category-
    discriminator suffix (-suite, -research, -server, -pipeline, -tools, etc.).
    """
    from pathlib import PurePosixPath

    # Compound-named categories: NOT excluded (the fix)
    for cat_path in [
        "ml-pipeline/references/old/tool/SKILL.md",
        "dev-tools/templates/x/y/SKILL.md",
        "web-apps/scripts/build/run/SKILL.md",
        "imagegen-control-suite/references/old/tool/SKILL.md",
        "swarmui-training-data-research/scripts/build/run/SKILL.md",
        "video-image-generation-research/scripts/build/run/SKILL.md",
        "swimsuit-vision-2026-08-25/scripts/build/run/SKILL.md",
        "chat-log-hive-mind/scripts/build/run/SKILL.md",
        "baoyu-comic/references/old/tool/SKILL.md",
        "voice-app-server/scripts/build/run/SKILL.md",
    ]:
        p = PurePosixPath(cat_path)
        assert is_skill_support_path(p) is False, (
            f"compound category wrongly excluded: {p}"
        )
        assert is_excluded_skill_path(p) is False, (
            f"compound category wrongly excluded: {p}"
        )

    # Genuine skill roots with depth STILL excluded (no regression)
    for skill_path in [
        "my-skill/references/examples/foo/SKILL.md",
        "error-prevention-checklist/scripts/helpers/run/SKILL.md",
        "subagent-preflight/templates/foo/bar/SKILL.md",
        "hermes-agent-kanban/references/old/pkg/SKILL.md",
    ]:
        p = PurePosixPath(skill_path)
        assert is_skill_support_path(p) is True, (
            f"genuine skill root not excluded: {p}"
        )
        assert is_excluded_skill_path(p) is True, (
            f"genuine skill root not excluded: {p}"
        )


def test_gap_deep2_a_looks_like_category_name():
    """Unit test for _looks_like_category_name helper."""
    from agent.skill_utils import _looks_like_category_name

    # Known umbrella categories
    assert _looks_like_category_name("imagegen-control-suite") is True
    assert _looks_like_category_name("voice-app-server") is True
    assert _looks_like_category_name("ml-pipeline") is True
    assert _looks_like_category_name("dev-tools") is True
    assert _looks_like_category_name("web-apps") is True
    assert _looks_like_category_name("swimsuit-vision-2026-08-25") is True

    # Suffix-based detection
    assert _looks_like_category_name("some-research") is True
    assert _looks_like_category_name("some-pipeline") is True
    assert _looks_like_category_name("some-tools") is True
    assert _looks_like_category_name("some-ecosystem") is True
    assert _looks_like_category_name("dated-snapshot-2026") is True

    # Real skill roots must NOT be flagged as categories
    assert _looks_like_category_name("my-skill") is False
    assert _looks_like_category_name("error-prevention-checklist") is False
    assert _looks_like_category_name("subagent_preflight") is False
    assert _looks_like_category_name("hermes-agent-kanban") is False
    assert _looks_like_category_name("subagent-preflight") is False

    # Single words: False (handled upstream by _looks_like_skill_root_name)
    assert _looks_like_category_name("devops") is False
    assert _looks_like_category_name("coding") is False

    # Edge cases
    assert _looks_like_category_name("") is False
    assert _looks_like_category_name("with/slash") is False


def test_gap_b_absolute_still_requires_filesystem(tmp_path):
    """GAP-B: absolute paths still require filesystem verification."""
    skill_dir = tmp_path / "my-skill"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text("# test", encoding="utf-8")

    ref_dir = skill_dir / "references" / "examples" / "foo"
    ref_dir.mkdir(parents=True)
    (ref_dir / "SKILL.md").write_text("# sub", encoding="utf-8")

    abs_path = ref_dir / "SKILL.md"
    assert is_skill_support_path(abs_path) is True
    assert is_excluded_skill_path(abs_path) is True

    # Remove parent SKILL.md -> no longer a support path
    (skill_dir / "SKILL.md").unlink()
    assert is_skill_support_path(abs_path) is False
    assert is_excluded_skill_path(abs_path) is False


def test_gap_b_github_tree_entry_simulation():
    """Simulate the exact scenario from tools/skills_hub.py:3591.

    When scanning GitHub tree entries, the code constructs relative paths
    like 'skill-name/references/examples/foo/SKILL.md' and checks if they
    should be excluded. Without root=, these must be conservatively excluded.
    """
    from pathlib import PurePosixPath

    prefix = "optional-skills/"
    suffix = "/SKILL.md"

    # Normal skill -> NOT excluded
    path1 = "optional-skills/normal-skill/SKILL.md"
    rel_dir1 = path1[len(prefix):-len(suffix)]
    assert rel_dir1 == "normal-skill"
    assert is_excluded_skill_path(PurePosixPath(rel_dir1 + suffix)) is False

    # Support path under skill -> excluded (the bug fix)
    path2 = "optional-skills/my-skill/references/examples/foo/SKILL.md"
    rel_dir2 = path2[len(prefix):-len(suffix)]
    assert rel_dir2 == "my-skill/references/examples/foo"
    assert is_excluded_skill_path(PurePosixPath(rel_dir2 + suffix)) is True

    # .archive directory -> excluded by EXCLUDED_SKILL_DIRS
    path3 = "optional-skills/.archive/old-skill/SKILL.md"
    rel_dir3 = path3[len(prefix):-len(suffix)]
    assert rel_dir3 == ".archive/old-skill"
    assert is_excluded_skill_path(PurePosixPath(rel_dir3 + suffix)) is True


# ── t_3db51875: conservative fallback false-positive fix ─────────────────

def test_t3db51875_category_named_scripts_not_false_positive():
    """t_3db51875: a relative path with a category named 'scripts' (or any
    SKILL_SUPPORT_DIR) at a mid-position must NOT be falsely excluded when
    there is no deep-nesting structure suggesting archived support data.
    """
    from pathlib import PurePosixPath

    # Category 'scripts' mid-path: legit skill, NOT excluded
    p1 = PurePosixPath("category/scripts/my-tool/SKILL.md")
    assert is_skill_support_path(p1) is False
    assert is_excluded_skill_path(p1) is False

    # Nested category 'scripts' under a top-level category: still legit
    p2 = PurePosixPath("devops/scripts/my-tool/SKILL.md")
    assert is_skill_support_path(p2) is False
    assert is_excluded_skill_path(p2) is False

    # Each SKILL_SUPPORT_DIR must behave identically at mid-path
    from agent.skill_utils import SKILL_SUPPORT_DIRS

    for support in SKILL_SUPPORT_DIRS:
        p = PurePosixPath(f"category/{support}/my-tool/SKILL.md")
        assert is_skill_support_path(p) is False, (
            f"mid-path category '{support}' wrongly excluded: {p}"
        )
        assert is_excluded_skill_path(p) is False, (
            f"mid-path category '{support}' wrongly excluded: {p}"
        )


def test_t3db51875_gap_b_still_excludes_deep_support_data():
    """GAP-B (t_87302583) must NOT regress: relative paths that ARE support
    data under a real skill (deeply nested) are still excluded without root=.
    """
    from pathlib import PurePosixPath

    # Deeply-nested support data: excluded
    p1 = PurePosixPath("my-skill/references/examples/foo/SKILL.md")
    assert is_skill_support_path(p1) is True
    assert is_excluded_skill_path(p1) is True

    # Chained support dirs -> excluded
    p2 = PurePosixPath("skill-a/templates/skill-b/assets/skill-c/SKILL.md")
    assert is_skill_support_path(p2) is True
    assert is_excluded_skill_path(p2) is True

    # Boundary: exactly 1 component after support dir is excluded (>= 0 threshold)
    p3 = PurePosixPath("my-skill/references/old-package/SKILL.md")
    assert is_skill_support_path(p3) is True
    assert is_excluded_skill_path(p3) is True


# ── GAP-A: uppercase SKILL_SUPPORT_DIRS (case-insensitive filesystem) ────

def test_is_skill_support_path_uppercase_references():
    """GAP-A: References/ (capital R) must be treated as a support dir."""
    from pathlib import PurePosixPath

    p = PurePosixPath("my-skill/References/examples/foo/SKILL.md")
    assert is_skill_support_path(p) is True


def test_is_skill_support_path_uppercase_scripts():
    """GAP-A: SCRIPTS/ must be treated as a support dir."""
    from pathlib import PurePosixPath

    p = PurePosixPath("my-skill/SCRIPTS/tool/helper/SKILL.md")
    assert is_skill_support_path(p) is True


def test_is_skill_support_path_uppercase_templates():
    """GAP-A: TEMPLATES/ must be treated as a support dir."""
    from pathlib import PurePosixPath

    p = PurePosixPath("my-skill/TEMPLATES/old/deep/SKILL.md")
    assert is_skill_support_path(p) is True


def test_is_skill_support_path_uppercase_assets():
    """GAP-A: Assets/ must be treated as a support dir."""
    from pathlib import PurePosixPath

    p = PurePosixPath("my-skill/Assets/archived/old/SKILL.md")
    assert is_skill_support_path(p) is True


def test_is_skill_support_path_uppercase_at_position_zero_not_excluded():
    """GAP-A: uppercase support dir at position 0 is still a category, not excluded."""
    from pathlib import PurePosixPath

    p = PurePosixPath("References/some-skill/SKILL.md")
    assert is_skill_support_path(p) is False
