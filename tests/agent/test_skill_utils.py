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
    assert all(str(p).endswith("SKILL.md") for p in results)
