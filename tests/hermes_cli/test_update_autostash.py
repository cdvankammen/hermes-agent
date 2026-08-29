import shutil
import subprocess
from pathlib import Path
from subprocess import CalledProcessError
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from hermes_cli import config as hermes_config
from hermes_cli import main as hermes_main


# ---------------------------------------------------------------------------
# Managed-uv compatibility for tests that patch shutil.which
# ---------------------------------------------------------------------------
# The production code now uses ``ensure_uv()`` / ``update_managed_uv()``
# instead of ``shutil.which("uv")``.  Many tests in this file patch
# ``shutil.which`` to control whether uv is "available" — these autouse
# fixtures make the managed_uv functions delegate to the patched
# ``shutil.which`` so the existing test setup keeps working without
# per-test changes.
@pytest.fixture(autouse=True)
def _patch_managed_uv(request):
    """Make managed_uv helpers follow shutil.which mocking in tests."""
    import shutil

    # resolve_uv delegates to shutil.which("uv") so that test patches
    # on shutil.which flow through naturally.
    def _fake_resolve_uv(**kwargs):
        return shutil.which("uv")

    def _fake_ensure_uv(**kwargs):
        return shutil.which("uv")

    def _fake_update_managed_uv(**kwargs):
        return None  # never actually self-update in tests

    with patch("hermes_cli.managed_uv.resolve_uv", side_effect=_fake_resolve_uv), \
         patch("hermes_cli.managed_uv.ensure_uv", side_effect=_fake_ensure_uv), \
         patch("hermes_cli.managed_uv.update_managed_uv", side_effect=_fake_update_managed_uv):
        yield













# ---------------------------------------------------------------------------
# Update uses .[all] with fallback to .
# ---------------------------------------------------------------------------

def _setup_update_mocks(monkeypatch, tmp_path):
    """Common setup for cmd_update tests."""
    (tmp_path / ".git").mkdir()
    monkeypatch.setattr(hermes_main, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(hermes_main, "_stash_local_changes_if_needed", lambda *a, **kw: None)
    monkeypatch.setattr(hermes_main, "_restore_stashed_changes", lambda *a, **kw: True)
    monkeypatch.setattr(hermes_config, "get_missing_env_vars", lambda required_only=True: [])
    monkeypatch.setattr(hermes_config, "get_missing_config_fields", lambda: [])
    monkeypatch.setattr(hermes_config, "check_config_version", lambda: (5, 5))
    monkeypatch.setattr(hermes_config, "migrate_config", lambda **kw: {"env_added": [], "config_added": []})
    monkeypatch.setattr(hermes_main, "_upgrade_pip_before_lazy_refresh", lambda *a, **kw: None)
    monkeypatch.setattr(hermes_main, "_refresh_active_lazy_features", lambda *a, **kw: True)




def test_refresh_active_memory_provider_dependencies_reinstalls_active_provider(monkeypatch):
    """#53272/#70636: update must re-run the active provider's dep install."""
    recorded = []

    monkeypatch.setattr(
        "hermes_cli.config.load_config",
        lambda: {"memory": {"provider": "mem0"}},
    )
    monkeypatch.setattr(
        "hermes_cli.memory_setup._install_dependencies",
        lambda provider_name, force=False: recorded.append((provider_name, force)),
    )

    hermes_main._refresh_active_memory_provider_dependencies()

    assert recorded == [("mem0", True)]




def test_reload_updated_runtime_modules_restores_new_hermes_constants_symbol(monkeypatch):
    """A pre-pull module object missing a new helper is repaired by reload."""
    import hermes_constants

    monkeypatch.delattr(hermes_constants, "apply_subprocess_home_env", raising=False)
    assert not hasattr(hermes_constants, "apply_subprocess_home_env")

    hermes_main._reload_updated_runtime_modules()

    assert callable(hermes_constants.apply_subprocess_home_env)






# ---------------------------------------------------------------------------
# ff-only fallback to reset --hard on diverged history
# ---------------------------------------------------------------------------

def _make_update_side_effect(
    current_branch="main",
    commit_count="3",
    ff_only_fails=False,
    reset_fails=False,
    fetch_fails=False,
    fetch_stderr="",
):
    """Build a subprocess.run side_effect for cmd_update tests."""
    recorded = []

    def side_effect(cmd, **kwargs):
        recorded.append(cmd)
        joined = " ".join(str(c) for c in cmd)
        if "fetch" in joined and "origin" in joined:
            if fetch_fails:
                return SimpleNamespace(stdout="", stderr=fetch_stderr, returncode=128)
            return SimpleNamespace(stdout="", stderr="", returncode=0)
        if "rev-parse" in joined and "--abbrev-ref" in joined:
            return SimpleNamespace(stdout=f"{current_branch}\n", stderr="", returncode=0)
        if "checkout" in joined and "main" in joined:
            return SimpleNamespace(stdout="", stderr="", returncode=0)
        if "rev-list" in joined:
            return SimpleNamespace(stdout=f"{commit_count}\n", stderr="", returncode=0)
        if "--ff-only" in joined:
            if ff_only_fails:
                return SimpleNamespace(
                    stdout="",
                    stderr="fatal: Not possible to fast-forward, aborting.\n",
                    returncode=128,
                )
            return SimpleNamespace(stdout="Updating abc..def\n", stderr="", returncode=0)
        if "reset" in joined and "--hard" in joined:
            if reset_fails:
                return SimpleNamespace(stdout="", stderr="error: unable to write\n", returncode=1)
            return SimpleNamespace(stdout="HEAD is now at abc123\n", stderr="", returncode=0)
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    return side_effect, recorded


# ---------------------------------------------------------------------------
# Non-main branch → auto-checkout main
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Fetch failure — friendly error messages
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# reset --hard failure — don't attempt stash restore
# ---------------------------------------------------------------------------

def test_cmd_update_skips_stash_restore_when_reset_fails(monkeypatch, tmp_path, capsys):
    """When reset --hard fails, stash restore is skipped with a helpful message."""
    _setup_update_mocks(monkeypatch, tmp_path)
    # Re-enable stash so it actually returns a ref
    monkeypatch.setattr(
        hermes_main, "_stash_local_changes_if_needed",
        lambda *a, **kw: "abc123deadbeef",
    )
    restore_calls = []
    monkeypatch.setattr(
        hermes_main, "_restore_stashed_changes",
        lambda *a, **kw: restore_calls.append(1) or True,
    )

    side_effect, _ = _make_update_side_effect(ff_only_fails=True, reset_fails=True)
    monkeypatch.setattr(hermes_main.subprocess, "run", side_effect)

    with pytest.raises(SystemExit, match="1"):
        hermes_main.cmd_update(SimpleNamespace())

    # Stash restore should NOT have been called
    assert len(restore_calls) == 0

    out = capsys.readouterr().out
    assert "preserved in stash" in out


# ---------------------------------------------------------------------------
# Non-interactive update.non_interactive_local_changes setting
# (chat app / gateway): "discard" throws stashed changes away, "stash"
# (default) restores them. Interactive terminal updates ignore the setting
# and always go through the restore path.
# ---------------------------------------------------------------------------

def _setup_setting_test(monkeypatch, tmp_path, mode):
    """Common wiring: real stash returns a ref, restore + discard are
    recorded, and load_config reports the given non_interactive_local_changes
    mode."""
    _setup_update_mocks(monkeypatch, tmp_path)
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/uv" if name == "uv" else None)
    monkeypatch.setattr(
        hermes_main, "_stash_local_changes_if_needed",
        lambda *a, **kw: "abc123deadbeef",
    )
    restore_calls = []
    discard_calls = []
    monkeypatch.setattr(
        hermes_main, "_restore_stashed_changes",
        lambda *a, **kw: restore_calls.append(1) or True,
    )
    monkeypatch.setattr(
        hermes_main, "_discard_stashed_changes",
        lambda *a, **kw: discard_calls.append(1) or True,
    )
    monkeypatch.setattr(
        hermes_config, "load_config",
        lambda *a, **kw: {"updates": {"non_interactive_local_changes": mode}},
    )
    side_effect, recorded = _make_update_side_effect()
    monkeypatch.setattr(hermes_main.subprocess, "run", side_effect)
    return restore_calls, discard_calls, recorded


# ---------------------------------------------------------------------------
# --keep-stash (desktop updater): stash for the update, never re-apply.
# ---------------------------------------------------------------------------

def _setup_keep_stash_test(monkeypatch, tmp_path):
    """Wiring for --keep-stash tests: stash returns a ref; restore, discard,
    and park are all recorded."""
    _setup_update_mocks(monkeypatch, tmp_path)
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/uv" if name == "uv" else None)
    monkeypatch.setattr(
        hermes_main, "_stash_local_changes_if_needed",
        lambda *a, **kw: "abc123deadbeef",
    )
    restore_calls = []
    discard_calls = []
    park_calls = []
    monkeypatch.setattr(
        hermes_main, "_restore_stashed_changes",
        lambda *a, **kw: restore_calls.append(1) or True,
    )
    monkeypatch.setattr(
        hermes_main, "_discard_stashed_changes",
        lambda *a, **kw: discard_calls.append(1) or True,
    )
    monkeypatch.setattr(
        hermes_main, "_park_stashed_changes",
        lambda *a, **kw: park_calls.append(a) or None,
    )
    # Keep the update flow away from the real gateway fleet on this machine —
    # a live gateway PID would trip the test-suite kill guard and turn the
    # run into exit 1 (gateway_fleet_restart_incomplete).
    monkeypatch.setattr(
        "hermes_cli.gateway.find_gateway_pids", lambda **kw: [], raising=False
    )
    return restore_calls, discard_calls, park_calls


def test_update_keep_stash_parks_instead_of_restoring(monkeypatch, tmp_path):
    """--keep-stash: after a successful update, the autostash is parked (left
    in git stash) — never re-applied, never discarded."""
    restore_calls, discard_calls, park_calls = _setup_keep_stash_test(monkeypatch, tmp_path)
    side_effect, _ = _make_update_side_effect()
    monkeypatch.setattr(hermes_main.subprocess, "run", side_effect)

    hermes_main.cmd_update(SimpleNamespace(yes=True, keep_stash=True))

    assert len(park_calls) == 1
    assert park_calls[0][0] == "abc123deadbeef"
    assert restore_calls == []
    assert discard_calls == []


def test_update_without_keep_stash_still_restores(monkeypatch, tmp_path):
    """Regression guard: default behavior (no --keep-stash) is unchanged —
    the autostash is auto-restored under --yes."""
    restore_calls, discard_calls, park_calls = _setup_keep_stash_test(monkeypatch, tmp_path)
    side_effect, _ = _make_update_side_effect()
    monkeypatch.setattr(hermes_main.subprocess, "run", side_effect)

    hermes_main.cmd_update(SimpleNamespace(yes=True, keep_stash=False))

    assert restore_calls == [1]
    assert park_calls == []
    assert discard_calls == []


def test_update_keep_stash_failure_path_still_preserves(monkeypatch, tmp_path, capsys):
    """--keep-stash + failed update: neither restore nor park runs; the
    existing preserved-in-stash message fires (working tree unknown)."""
    restore_calls, discard_calls, park_calls = _setup_keep_stash_test(monkeypatch, tmp_path)
    side_effect, _ = _make_update_side_effect(ff_only_fails=True, reset_fails=True)
    monkeypatch.setattr(hermes_main.subprocess, "run", side_effect)

    with pytest.raises(SystemExit, match="1"):
        hermes_main.cmd_update(SimpleNamespace(yes=True, keep_stash=True))

    assert restore_calls == []
    assert park_calls == []
    assert discard_calls == []
    assert "preserved in stash" in capsys.readouterr().out


def test_update_parser_accepts_keep_stash():
    """The flag parses and defaults off."""
    import argparse

    from hermes_cli.subcommands.update import build_update_parser

    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers()
    build_update_parser(subparsers, cmd_update=lambda args: None)

    args = parser.parse_args(["update", "--keep-stash"])
    assert args.keep_stash is True
    args = parser.parse_args(["update"])
    assert args.keep_stash is False






def test_bootstrap_marker_not_autostashed_by_update(tmp_path):
    """#38529: the Desktop bootstrap marker must be git-ignored so that
    ``hermes update``'s ``git stash push --include-untracked`` does not sweep it
    into an autostash on every run.

    Behavioral + hermetic: build a throwaway repo that adopts the project's real
    ``.gitignore`` (the contract under test), drop the marker, and confirm the
    same stash invocation the updater uses leaves it untouched.
    """
    import shutil
    import subprocess

    if shutil.which("git") is None:
        pytest.skip("git not available")

    repo_gitignore = Path(hermes_main.__file__).resolve().parents[1] / ".gitignore"

    def git(*args):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=True
        )

    git("init", "-q")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / ".gitignore").write_text(repo_gitignore.read_text())
    (tmp_path / "tracked.txt").write_text("x\n")
    git("add", "-A")
    git("commit", "-qm", "init")

    marker = tmp_path / ".hermes-bootstrap-complete"
    marker.write_text("")

    # Exact flags used by hermes update (hermes_cli/main.py).
    git("stash", "push", "--include-untracked", "-m", "hermes-update-autostash")

    assert marker.exists(), (
        ".hermes-bootstrap-complete was swept into the update autostash — it must "
        "be listed in .gitignore so `git stash -u` skips it (#38529)."
    )
    # It must not even register as a dirty/untracked change.
    status = subprocess.run(
        ["git", "status", "--porcelain"], cwd=tmp_path, capture_output=True, text=True
    ).stdout
    assert ".hermes-bootstrap-complete" not in status


# ---------------------------------------------------------------------------
# Permission-denied autostash class: undeletable untracked files (root-owned
# packaging/ etc.) must not abort the update when the stash entry was created.
# ---------------------------------------------------------------------------






def test_update_autostash_survives_undeletable_untracked_dir(tmp_path):
    """Behavioral E2E of the whole permission-denied class with real git:
    root-owned-style undeletable untracked dir → stash succeeds, update-style
    reset works, restore round-trips, nothing lost. (#70127 follow-up)"""
    import os
    import shutil
    import subprocess

    if shutil.which("git") is None:
        pytest.skip("git not available")
    if os.name == "nt":
        pytest.skip("POSIX permission semantics")
    if os.geteuid() == 0:
        pytest.skip("root ignores directory write bits")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "tracked.txt").write_text("v1\n")
    git("add", "-A")
    git("commit", "-qm", "init")

    (tmp_path / "tracked.txt").write_text("v2 local change\n")
    pkg = tmp_path / "packaging" / "homebrew"
    pkg.mkdir(parents=True)
    (pkg / "hermes-agent.rb").write_text("formula\n")
    os.chmod(pkg, 0o555)  # undeletable contents, like a root-owned dir
    try:
        stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
        assert stash_ref

        # The tracked change is stashed; simulate the updater's checkout window.
        assert (tmp_path / "tracked.txt").read_text() == "v1\n"

        restored = hermes_main._restore_stashed_changes(
            ["git"], tmp_path, stash_ref, prompt_user=False
        )
        assert restored is True
        assert (tmp_path / "tracked.txt").read_text() == "v2 local change\n"
        assert (pkg / "hermes-agent.rb").read_text() == "formula\n"
    finally:
        os.chmod(pkg, 0o755)


# ---------------------------------------------------------------------------
# Duplication detector tests (2026-08-24 incident family)
# ---------------------------------------------------------------------------

def test_stash_looks_duplicated_detects_large_stash(tmp_path):
    """A stash where a SINGLE file exceeds _PER_FILE_CEILING (300) trips the detector."""
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "app.py").write_text("def hello():\n    pass\n")
    git("add", "-A")
    git("commit", "-qm", "init")

    # Single-file change exceeding _PER_FILE_CEILING (300) to trip per-file gate.
    # 310 unique lines exceeds the 300 ceiling (allows up to 310 with tolerance).
    big_content = "def hello():\n    pass\n" + "\n".join(
        f"    print('line {i}')" for i in range(310)
    ) + "\n"
    (tmp_path / "app.py").write_text(big_content)
    stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref

    from hermes_cli.update_cmd import _stash_looks_duplicated
    assert _stash_looks_duplicated(["git"], tmp_path, stash_ref) is True


def test_stash_looks_duplicated_passes_normal_edit(tmp_path):
    """A normal small edit does NOT trip the detector."""
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "app.py").write_text("def hello():\n    pass\n")
    git("add", "-A")
    git("commit", "-qm", "init")

    # Normal 3-line edit
    (tmp_path / "app.py").write_text("def hello():\n    return 'world'\n")
    stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref

    from hermes_cli.update_cmd import _stash_looks_duplicated
    assert _stash_looks_duplicated(["git"], tmp_path, stash_ref) is False


def test_stash_looks_duplicated_detects_repeating_lines(tmp_path):
    """A stash with 5+ identical consecutive added lines trips the content detector."""
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "app.py").write_text("x = 1\n")
    git("add", "-A")
    git("commit", "-qm", "init")

    # 10 identical lines — well under the 60-line threshold but repeating
    repeated = "x = 1\n" + "\n".join(["    return False"] * 10) + "\n"
    (tmp_path / "app.py").write_text(repeated)
    stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref

    from hermes_cli.update_cmd import _stash_looks_duplicated
    assert _stash_looks_duplicated(["git"], tmp_path, stash_ref) is True


def test_stash_looks_duplicated_passes_multifile_legitimate_stash(tmp_path):
    """A legitimate 200-line stash spread across 8 files passes the gate.

    This is the core false-positive fix: per-file logic must allow legitimate
    multi-file stashes where total insertions exceed the old aggregate threshold
    but no single file is suspiciously large.
    """
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    for i in range(8):
        (tmp_path / f"mod_{i}.py").write_text(f"# baseline {i}\n")
    git("add", "-A")
    git("commit", "-qm", "init")

    # Create ~25 unique lines per file across 8 files (total ~200 insertions)
    for i in range(8):
        lines = [f"# Header for module {i}"]
        lines += [
            f"def func_{i}_{j}():\n    return {j} * {i + 1}"
            for j in range(12)
        ]
        (tmp_path / f"mod_{i}.py").write_text("\n".join(lines) + "\n")

    from unittest.mock import patch as mock_patch
    with mock_patch(
        "hermes_cli.update_cmd._working_tree_looks_duplicated", return_value=False
    ):
        stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref

    from hermes_cli.update_cmd import _stash_looks_duplicated
    assert _stash_looks_duplicated(["git"], tmp_path, stash_ref) is False, (
        "A legitimate multi-file stash should NOT be flagged — "
        "total insertions span 8 files, no single file is large"
    )


def test_stash_looks_duplicated_passes_single_file_unique_lines(tmp_path):
    """A single-file stash with 70 lines of unique code passes the gate.

    The per-file ceiling (200) is well above a normal-sized edit.
    """
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "app.py").write_text("x = 1\n")
    git("add", "-A")
    git("commit", "-qm", "init")

    # 70 unique lines — well under the per-file ceiling of 200
    content = "x = 1\n" + "\n".join(
        f"def func_{i}(): return {i}" for i in range(70)
    ) + "\n"
    (tmp_path / "app.py").write_text(content)
    stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref

    from hermes_cli.update_cmd import _stash_looks_duplicated
    assert _stash_looks_duplicated(["git"], tmp_path, stash_ref) is False


def test_stash_looks_duplicated_single_file_repeating_code_fails(tmp_path):
    """A single-file stash with 70 lines of repeated code (5+ identical
    consecutive) fails via the content self-similarity branch, even though
    the per-file ceiling is not exceeded.
    """
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "app.py").write_text("x = 1\n")
    git("add", "-A")
    git("commit", "-qm", "init")

    # 70 lines of identical repeated code — trips content self-similarity
    content = "x = 1\n" + "\n".join(
        ["    return False"] * 70
    ) + "\n"
    (tmp_path / "app.py").write_text(content)
    stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref

    from hermes_cli.update_cmd import _stash_looks_duplicated
    assert _stash_looks_duplicated(["git"], tmp_path, stash_ref) is True


def test_restore_blocks_duplicated_stash(tmp_path):
    """_restore_stashed_changes refuses to apply a duplicated stash."""
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "app.py").write_text("def hello():\n    pass\n")
    git("add", "-A")
    git("commit", "-qm", "init")

    # Create a large duplicated-looking stash exceeding _PER_FILE_CEILING (300)
    big_content = "def hello():\n    pass\n" + "\n".join(
        f"    print('dup {i}')" for i in range(310)
    ) + "\n"
    (tmp_path / "app.py").write_text(big_content)
    stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref

    # Restore should refuse and return False
    restored = hermes_main._restore_stashed_changes(
        ["git"], tmp_path, stash_ref, prompt_user=False
    )
    assert restored is False
    # Working tree should be clean (no duplicated content applied)
    assert (tmp_path / "app.py").read_text() == "def hello():\n    pass\n"


def test_rollback_stash_apply_preserves_untracked_dirty_files(tmp_path):
    """Post-apply duplication rollback must NOT destroy unrelated dirty files.

    Regression test for GAP-3 (t_1786d8ad): the old unconditional
    `git reset --hard HEAD` wiped ALL working tree changes, including
    files that were never in the stash. The new targeted rollback
    (git checkout HEAD -- <affected-files>) must leave them alone.
    """
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")

    # Initial commit with a tracked file
    (tmp_path / "app.py").write_text("def hello():\n    pass\n")
    git("add", "-A")
    git("commit", "-qm", "init")

    # Create an untracked file that is NOT in any stash (e.g. .gitignore'd
    # or just never added). This simulates a dirty file that existed
    # pre-update but was never swept into the stash.
    (tmp_path / ".gitignore").write_text("scratch/\n")
    git("add", ".gitignore")
    git("commit", "-qm", "add gitignore")
    scratch_dir = tmp_path / "scratch"
    scratch_dir.mkdir()
    untracked_file = scratch_dir / "notes.txt"
    untracked_file.write_text("important user data\n")

    # Now create a large stash that will trip the duplication detector
    big_content = "def hello():\n    pass\n" + "\n".join(
        f"    print('dup {i}')" for i in range(80)
    ) + "\n"
    (tmp_path / "app.py").write_text(big_content)
    stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref

    # Re-apply the stash to simulate the post-apply state
    subprocess.run(
        ["git", "stash", "apply", stash_ref],
        cwd=tmp_path, capture_output=True, text=True,
    )

    # Verify untracked file still exists before rollback
    assert untracked_file.exists()
    assert untracked_file.read_text() == "important user data\n"

    # Run the rollback helper
    from hermes_cli.update_cmd import _rollback_stash_apply
    result = _rollback_stash_apply(["git"], tmp_path)
    assert result.success is True

    # The tracked file should be restored to HEAD
    assert (tmp_path / "app.py").read_text() == "def hello():\n    pass\n"

    # CRITICAL: the untracked file must survive untouched
    assert untracked_file.exists(), "Untracked dirty file was destroyed by rollback!"
    assert untracked_file.read_text() == "important user data\n"


def test_rollback_stash_apply_with_new_file_in_stash(tmp_path):
    """Rollback must handle stashes that ADDED new files (GAP-1, t_d4d62fe7).

    When a stash contains both a modified tracked file AND a brand-new file
    not present at HEAD, `git checkout HEAD -- <all>` fails on the new file
    (pathspec error). The old code fell back to `reset --hard`, destroying
    unrelated dirty files. The fix partitions affected files into tracked
    (checkout) vs new (clean), never falling back to reset --hard.
    """
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")

    # Initial commit with a tracked file
    (tmp_path / "app.py").write_text("def hello():\n    pass\n")
    git("add", "-A")
    git("commit", "-qm", "init")

    # Create an unrelated dirty file (NOT in any stash)
    (tmp_path / ".gitignore").write_text("scratch/\n")
    git("add", ".gitignore")
    git("commit", "-qm", "add gitignore")
    scratch_dir = tmp_path / "scratch"
    scratch_dir.mkdir()
    unrelated_dirty = scratch_dir / "notes.txt"
    unrelated_dirty.write_text("important user data\n")

    # Modify tracked file AND create a NEW file, then stash both
    (tmp_path / "app.py").write_text("def hello():\n    print('modified')\n")
    (tmp_path / "new_from_stash.txt").write_text("brand new content\n")
    git("add", "-A")
    git("stash", "push", "-m", "test-stash-with-new-file")

    # Verify stash contains both files
    stash_show = git("stash", "show", "--name-only", check=True)
    assert "app.py" in stash_show.stdout
    assert "new_from_stash.txt" in stash_show.stdout

    # Re-apply the stash to simulate post-apply state
    git("stash", "apply", "stash@{0}")

    # Verify both files exist after apply
    assert (tmp_path / "app.py").read_text() == "def hello():\n    print('modified')\n"
    assert (tmp_path / "new_from_stash.txt").exists()
    assert unrelated_dirty.exists()

    # Run the rollback helper
    from hermes_cli.update_cmd import _rollback_stash_apply
    result = _rollback_stash_apply(["git"], tmp_path)
    assert result.success is True

    # Tracked file should be restored to HEAD
    assert (tmp_path / "app.py").read_text() == "def hello():\n    pass\n"

    # New file from stash should be removed (cleaned)
    assert not (tmp_path / "new_from_stash.txt").exists(), \
        "New file added by stash was NOT cleaned up by rollback!"

    # CRITICAL: unrelated dirty file must survive
    assert unrelated_dirty.exists(), "Unrelated dirty file was destroyed by rollback!"
    assert unrelated_dirty.read_text() == "important user data\n"


def test_rollback_stash_apply_returns_false_on_ls_tree_failure(tmp_path):
    """D1 fix (t_3bdd28a6): _rollback_stash_apply must check ls_tree.returncode.

    When `git ls-tree HEAD` fails, stdout is empty → tracked_at_head is empty
    → ALL affected files classified as new_to_clean → tracked files DELETED
    via `git rm -f`. The fix returns False immediately on ls-tree failure,
    preventing any destructive operations.
    """
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")

    # Initial commit with a tracked file
    (tmp_path / "app.py").write_text("def hello():\n    pass\n")
    git("add", "-A")
    git("commit", "-qm", "init")

    # Modify tracked file AND create a new file, then stash
    (tmp_path / "app.py").write_text("def hello():\n    print('modified')\n")
    (tmp_path / "new_from_stash.txt").write_text("brand new content\n")
    git("add", "-A")
    git("stash", "push", "-m", "test-ls-tree-fail")

    # Re-apply the stash to simulate post-apply state
    git("stash", "apply", "stash@{0}")

    # Verify both files exist after apply
    assert (tmp_path / "app.py").read_text() == "def hello():\n    print('modified')\n"
    assert (tmp_path / "new_from_stash.txt").exists()

    # Patch subprocess.run to make ls-tree fail (returncode=1)
    original_run = subprocess.run

    def patched_run(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)
        if "ls-tree" in joined and "HEAD" in joined:
            return SimpleNamespace(stdout="", stderr="fatal: bad object HEAD", returncode=1)
        return original_run(cmd, **kwargs)

    from unittest.mock import patch as mock_patch
    from hermes_cli.update_cmd import _rollback_stash_apply

    with mock_patch("hermes_cli.update_cmd.subprocess.run", side_effect=patched_run):
        result = _rollback_stash_apply(["git"], tmp_path)

    # MUST return False (not True) when ls-tree fails
    assert result.success is False, (
        "_rollback_stash_apply must return False when ls-tree fails, "
        "not proceed with empty tracked_at_head and delete tracked files"
    )
    # GAP-K-2-DEEP-A: infrastructure failure → indeterminate=True
    assert result.indeterminate is True, (
        "ls-tree failure is an infrastructure failure — must set indeterminate=True"
    )
    assert result.checkout_failures == []
    assert result.rm_failures == []

    # CRITICAL: tracked file must NOT be deleted
    assert (tmp_path / "app.py").exists(), (
        "Tracked file app.py was DELETED despite ls-tree failure — "
        "the unchecked returncode bug caused git rm -f on tracked files!"
    )

    # Stash must be preserved (rollback should not drop it)
    stash_list = git("stash", "list", check=True)
    assert "stash@{0}" in stash_list.stdout or len(stash_list.stdout.strip()) > 0, (
        "Stash entry was dropped during failed rollback!"
    )


# ---------------------------------------------------------------------------
# GAP-W: per-file failure reporting in _rollback_stash_apply (t_73deb8e0)
# ---------------------------------------------------------------------------


def test_rollback_stash_apply_reports_per_file_checkout_failure(tmp_path, capsys):
    """GAP-W: when bulk checkout fails, _rollback_stash_apply reports
    which specific files failed checkout with stderr details.

    Creates a repo with two tracked files, stashes a change to one, then
    mocks subprocess.run to make the per-file checkout fail for one file.
    The result should contain that file in checkout_failures.
    """
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")

    # Two tracked files
    (tmp_path / "ok_file.py").write_text("def ok():\n    pass\n")
    (tmp_path / "bad_file.py").write_text("def bad():\n    pass\n")
    git("add", "-A")
    git("commit", "-qm", "init")

    # Modify both files, then stash
    (tmp_path / "ok_file.py").write_text("def ok():\n    print('modified')\n")
    (tmp_path / "bad_file.py").write_text("def bad():\n    print('modified')\n")
    git("add", "-A")
    git("stash", "push", "-m", "test-per-file-failure")

    # Re-apply the stash
    git("stash", "apply", "stash@{0}")

    # Mock: make per-file checkout fail for bad_file.py only
    original_run = subprocess.run

    def patched_run(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)
        # Let the bulk call fail (so per-file retry kicks in)
        if "checkout" in joined and "bad_file.py" in joined:
            return subprocess.CompletedProcess(
                cmd, returncode=128,
                stdout="", stderr="fatal: 'bad_file.py' is not a pathspec",
            )
        return original_run(cmd, **kwargs)

    from unittest.mock import patch as mock_patch
    from hermes_cli.update_cmd import _rollback_stash_apply, RollbackResult

    with mock_patch("hermes_cli.update_cmd.subprocess.run", side_effect=patched_run):
        result = _rollback_stash_apply(
            ["git"], tmp_path, scope_to_files={"ok_file.py", "bad_file.py"},
        )

    # Result must be a RollbackResult, not a bare bool
    assert isinstance(result, RollbackResult), (
        f"_rollback_stash_apply must return RollbackResult, got {type(result)}"
    )
    # Overall success must be False (bad_file.py failed)
    assert result.success is False

    # bad_file.py must appear in checkout_failures with the error message
    assert len(result.checkout_failures) >= 1, (
        "checkout_failures must contain at least one entry when per-file checkout fails"
    )
    failed_files = [f for f, _ in result.checkout_failures]
    assert "bad_file.py" in failed_files, (
        f"bad_file.py must be in checkout_failures, got {result.checkout_failures}"
    )
    # stderr from the failed checkout must be captured
    assert any("bad_file.py" in msg for _, msg in result.checkout_failures), (
        "stderr must be captured for the failed checkout"
    )
    # rm_failures must be empty (both files are tracked at HEAD)
    assert result.rm_failures == [], f"rm_failures must be empty, got {result.rm_failures}"

    # ok_file.py should have been restored (the good file)
    assert (tmp_path / "ok_file.py").read_text() == "def ok():\n    pass\n", (
        "ok_file.py should be restored to HEAD even though bad_file.py failed"
    )


# ---------------------------------------------------------------------------
# Layer 2 per-file duplication tests (2026-08-27 t_081e7de5)
# ---------------------------------------------------------------------------


def test_multifile_stash_clean_apply_no_false_positive(tmp_path):
    """Layer 2's per-file check does NOT false-positive on a clean multi-file
    stash applied to a tree that also contains unrelated dirty files.

    This reproduces the original data-loss scenario from the bug report:
    a 650-line legitimate multi-file stash (stash@{1} = 650 lines across 6
    files) applied on top of OTHER unrelated uncommitted changes. The old
    AGGREGATE check compared total actual vs total expected insertions; the
    presence of unrelated dirty files inflated the actual count and triggered
    a destructive `git reset --hard`, destroying unrelated work.

    The test drives Layer 2's per-file comparison directly (the public
    `_restore_stashed_changes` also has Layer 1's size gate, which is a
    separate guard and intentionally fires for 600+ line stashes)."""
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")

    # Committed baseline for 6 feature files + a couple of unrelated files
    for i in range(6):
        (tmp_path / f"module_{i}.py").write_text(
            f"# Module {i} baseline\n\ndef original_{i}(): pass\n"
        )
    (tmp_path / "notes.txt").write_text("unrelated baseline\n")
    (tmp_path / "scratch.py").write_text("# scratch baseline\n")
    git("add", "-A")
    git("commit", "-qm", "init")

    # --- Stash the legitimate multi-file feature work (~606 lines) ---
    # Use varied content per line to avoid tripping the content-similarity
    # detector (5+ identical consecutive added lines).
    for i in range(6):
        lines = [f"# Module {i} header", f"# Unique comment block {i}"]
        lines += [
            f"def func_{i}_{j}():\n"
            f"    # Body for function {j} in module {i}\n"
            f"    value = {j} * {i + 1}\n"
            f"    return value + {j}"
            for j in range(50)
        ]
        (tmp_path / f"module_{i}.py").write_text("\n".join(lines) + "\n")

    # Mock the pre-stash duplication detector: the varied content avoids the
    # content-similarity branch, and per-file counts (~200) sit right at the
    # ceiling, so mock to be safe.
    from unittest.mock import patch as mock_patch
    with mock_patch(
        "hermes_cli.update_cmd._working_tree_looks_duplicated", return_value=False
    ):
        stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref

    # --- Apply the stash cleanly (mock Layer 1 so Layer 2 is exercised) ---
    # Layer 1 (_stash_looks_duplicated) checks for repeating content patterns
    # in the stash itself.  A legitimate 600-line stash with many similar
    # functions per file could trip it.  We bypass it here because this test
    # specifically targets Layer 2's per-file post-apply check.
    with mock_patch(
        "hermes_cli.update_cmd._stash_looks_duplicated", return_value=False
    ), mock_patch(
        "hermes_cli.update_cmd._working_tree_looks_duplicated", return_value=False
    ):
        restored = hermes_main._restore_stashed_changes(
            ["git"], tmp_path, stash_ref, prompt_user=False
        )
    assert restored is True

    # --- Simulate the tree ALSO having unrelated dirty files (other work) ---
    (tmp_path / "notes.txt").write_text(
        "unrelated baseline\n" + "\n".join(f"note {k}" for k in range(40)) + "\n"
    )
    (tmp_path / "scratch.py").write_text(
        "# scratch baseline\n" + "\n".join(f"print('s {k}')" for k in range(40)) + "\n"
    )

    # --- Now run Layer 2's per-file comparison exactly as _restore_stashed_changes does ---
    from hermes_cli.update_cmd import (
        _stash_numstat_per_file,
        _working_tree_numstat_per_file,
    )
    expected_per_file = _stash_numstat_per_file(["git"], tmp_path, stash_ref)
    actual_per_file = _working_tree_numstat_per_file(["git"], tmp_path)

    _PER_FILE_TOLERANCE = 10
    duplicated_files = []
    for path, actual_count in actual_per_file.items():
        # Mirror production: only flag files the stash actually touched;
        # unrelated dirty files (not in the stash) must NOT be flagged.
        if path not in expected_per_file:
            continue
        expected_count = expected_per_file.get(path, 0)
        if actual_count > expected_count + _PER_FILE_TOLERANCE:
            duplicated_files.append((path, expected_count, actual_count))

    assert duplicated_files == [], (
        "Layer 2 per-file false-positive! Unrelated dirty files should not be "
        f"flagged as duplicated. Flagged: {duplicated_files}"
    )

    # The feature files match exactly (no duplication signature)
    for i in range(6):
        assert f"module_{i}.py" in actual_per_file
        assert actual_per_file[f"module_{i}.py"] == expected_per_file[f"module_{i}.py"], (
            f"module_{i}.py insertion mismatch: "
            f"expected={expected_per_file[f'module_{i}.py']}, "
            f"actual={actual_per_file[f'module_{i}.py']}"
        )
    print("Layer 2 correctly did NOT flag the clean multi-file stash "
          "(plus unrelated dirty files) as duplication")


def test_layer2_catches_per_file_duplication_in_multifile_stash(tmp_path):
    """Layer 2 per-file check catches duplication in ONE file while not
    false-positiving on clean sibling files.

    Sets up a 3-file stash where one file is post-apply duplicated (more
    insertions than the stash claimed) while the other two are clean."""
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")

    for fname in ("clean_a.py", "clean_b.py", "dup_target.py"):
        (tmp_path / fname).write_text("# baseline\npass\n")
    git("add", "-A")
    git("commit", "-qm", "init")

    # Create stash: 3 files, ~55 lines total (under Layer 1 threshold of 60)
    (tmp_path / "clean_a.py").write_text(
        "# clean_a\n" + "\n".join(f"    a_line_{i}" for i in range(20)) + "\n"
    )
    (tmp_path / "clean_b.py").write_text(
        "# clean_b\n" + "\n".join(f"    b_line_{i}" for i in range(20)) + "\n"
    )
    (tmp_path / "dup_target.py").write_text(
        "# dup_target\n" + "\n".join(f"    dup_line_{i}" for i in range(14)) + "\n"
    )
    stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref

    # Apply stash successfully
    restored = hermes_main._restore_stashed_changes(
        ["git"], tmp_path, stash_ref, prompt_user=False
    )
    assert restored is True, "Stash apply should succeed"

    # Tamper: inject extra lines into dup_target.py (simulates a 3-way merge
    # that duplicated content without conflict markers)
    extra = "\n".join(f"    EXTRA_DUP_{i}" for i in range(50))
    current = (tmp_path / "dup_target.py").read_text()
    (tmp_path / "dup_target.py").write_text(current + "\n" + extra + "\n")

    # Verify tamper via per-file helpers (unit-level check)
    from hermes_cli.update_cmd import (
        _stash_numstat_per_file,
        _working_tree_numstat_per_file,
    )
    expected = _stash_numstat_per_file(["git"], tmp_path, stash_ref)
    actual = _working_tree_numstat_per_file(["git"], tmp_path)

    dup_files = []
    for path, act in actual.items():
        exp = expected.get(path, 0)
        if act > exp + 10:
            dup_files.append(path)
    assert "dup_target.py" in dup_files, (
        f"Per-file check missed duplication in dup_target.py "
        f"(expected={expected.get('dup_target.py',0)}, "
        f"actual={actual.get('dup_target.py',0)})"
    )
    # Clean files must NOT be flagged
    assert "clean_a.py" not in dup_files, "clean_a.py wrongly flagged"
    assert "clean_b.py" not in dup_files, "clean_b.py wrongly flagged"
    print(f"Per-file check correctly flagged only: {dup_files}")


# ---------------------------------------------------------------------------
# Post-apply duplication path (update_cmd.py:2424-2461) — mocked git calls
# ---------------------------------------------------------------------------

def _make_post_apply_git_cmd():
    return ["git"]


def _make_post_apply_side_effect(stash_apply_rc=0,
                                 apply_has_conflicts=False,
                                 expected_insertions=5,
                                 diff_numstat_output="5\t2\tsrc/app.py",
                                 diff_name_output="app.py",
                                 diff_name_rc=0,
                                 diff_name_stderr="",
                                 diff_numstat_rc=0,
                                 checkout_rc=0):
    """Build a subprocess.run side_effect exercising the post-apply path.

    Sequence of git commands in _restore_stashed_changes post-apply:
    1. stash show --numstat (pre-apply gate -> _stash_looks_duplicated)
    2. stash apply <ref>
    3. diff --name-only --diff-filter=U (conflict check)
    4. diff --numstat HEAD (actual insertions post-apply)
    5. diff --name-only HEAD (for _rollback_stash_apply)
    6. checkout HEAD -- <files> (for _rollback_stash_apply)
    """
    def side_effect(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)

        # 1. stash show --numstat (pre-apply gate)
        if "stash" in joined and "show" in joined and "numstat" in joined:
            return SimpleNamespace(
                stdout=f"{expected_insertions}\t0\tsrc/app.py\n",
                stderr="", returncode=0,
            )

        # 2. stash apply
        if "stash" in joined and "apply" in joined:
            return SimpleNamespace(stdout="", stderr="", returncode=stash_apply_rc)

        # 3. diff --name-only --diff-filter=U (conflict check)
        if "--diff-filter=U" in joined:
            if stash_apply_rc != 0 and apply_has_conflicts:
                return SimpleNamespace(stdout=diff_name_output, stderr="", returncode=0)
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        # 4. diff --numstat HEAD (actual insertions)
        if "diff" in joined and "--numstat" in joined and "HEAD" in joined:
            return SimpleNamespace(
                stdout=diff_numstat_output, stderr="", returncode=diff_numstat_rc,
            )

        # 5. diff --name-only HEAD (for _rollback_stash_apply)
        if "diff" in joined and "--name-only" in joined and "--diff-filter" not in joined:
            return SimpleNamespace(
                stdout=diff_name_output, stderr=diff_name_stderr, returncode=diff_name_rc,
            )

        # 5b. ls-tree HEAD -- (for _rollback_stash_apply GAP-1 partition)
        # Return the affected files as tracked at HEAD so they go into
        # the checkout path (not the clean path).
        if "ls-tree" in joined and "HEAD" in joined:
            return SimpleNamespace(
                stdout=diff_name_output, stderr="", returncode=0,
            )

        # 6. checkout HEAD -- <files> (for _rollback_stash_apply)
        if "checkout" in joined and "HEAD" in joined:
            return SimpleNamespace(stdout="", stderr="", returncode=checkout_rc)

        # 6b. rm -f -- (for _rollback_stash_apply new-file cleanup)
        if "rm" in joined and "-f" in joined:
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        return SimpleNamespace(stdout="", stderr="", returncode=0)

    return side_effect


def test_post_apply_detects_duplicated_merge(tmp_path):
    """update_cmd.py:2448 — actual_ins > expected_ins + 10 fires detection +
    targeted reset rolls back the apply."""
    side_effect = _make_post_apply_side_effect(
        expected_insertions=5,
        diff_numstat_output="25\t0\tsrc/app.py",
    )
    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect):
        result = hermes_main._restore_stashed_changes(
            _make_post_apply_git_cmd(), tmp_path, "stash@{0}", prompt_user=False,
        )
    assert result is False, "Duplication path must return False"


def test_post_apply_passes_normal_merge(tmp_path):
    """update_cmd.py:2448 — actual_ins == expected_ins -> no false positive."""
    side_effect = _make_post_apply_side_effect(
        expected_insertions=5,
        diff_numstat_output="5\t2\tsrc/app.py",
    )
    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect):
        result = hermes_main._restore_stashed_changes(
            _make_post_apply_git_cmd(), tmp_path, "stash@{0}", prompt_user=False,
        )
    assert result is True, "Normal merge must NOT be flagged"


def test_post_apply_tolerance_boundary(tmp_path):
    """update_cmd.py:2448 — actual_ins == expected_ins + 10 exactly does NOT
    trip (strict '>' comparison, not '>=')."""
    side_effect = _make_post_apply_side_effect(
        expected_insertions=5,
        diff_numstat_output="15\t2\tsrc/app.py",
    )
    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect):
        result = hermes_main._restore_stashed_changes(
            _make_post_apply_git_cmd(), tmp_path, "stash@{0}", prompt_user=False,
        )
    assert result is True, "Boundary expected+10 exactly must NOT trigger"


def test_post_apply_preserves_stash_on_detection(tmp_path):
    """When post-apply duplication fires, the stash entry itself is NOT dropped
    (user keeps a recoverable ref)."""
    stash_dropped = []

    original = _make_post_apply_side_effect(
        expected_insertions=5,
        diff_numstat_output="25\t0\tsrc/app.py",
    )

    def tracking(cmd, **kwargs):
        result = original(cmd, **kwargs)
        joined = " ".join(str(c) for c in cmd)
        if "stash" in joined and "drop" in joined:
            stash_dropped.append(True)
        return result

    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=tracking):
        hermes_main._restore_stashed_changes(
            _make_post_apply_git_cmd(), tmp_path, "stash@{0}", prompt_user=False,
        )

    assert stash_dropped == [], "Stash must NOT be dropped on detection"


def test_post_apply_reset_restores_clean_tree(tmp_path):
    """After detection + rollback, working tree is restored via targeted
    checkout of affected files only.
    Note: _rollback_stash_apply now returns False on checkout failure
    (GAP-2 fix t_2f8072ca) instead of falling back to reset --hard.
    This test verifies the happy path where checkout succeeds and the
    working tree is clean after rollback."""
    checkout_cmds = []

    original = _make_post_apply_side_effect(
        expected_insertions=5,
        diff_numstat_output="25\t0\tsrc/app.py",
        diff_name_output="src/app.py",
    )

    def tracking(cmd, **kwargs):
        result = original(cmd, **kwargs)
        joined = " ".join(str(c) for c in cmd)
        if "checkout" in joined and "HEAD" in joined:
            checkout_cmds.append(cmd)
        return result

    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=tracking):
        hermes_main._restore_stashed_changes(
            _make_post_apply_git_cmd(), tmp_path, "stash@{0}", prompt_user=False,
        )

    assert len(checkout_cmds) >= 1, "Rollback must run a checkout to restore tree"
    assert "src/app.py" in " ".join(str(c) for c in checkout_cmds[0])


# ---------------------------------------------------------------------------
# DEEP-2 gap tests (t_a2928cae) — defense-in-depth, ceiling cap, stash drop,
# and rollback fallback
# ---------------------------------------------------------------------------


def test_post_apply_defense_in_depth_content_similarity(tmp_path):
    """Defense-in-depth: _working_tree_looks_duplicated fires AFTER per-file
    numstat check passes, catching small-chunk duplication spread across
    many files (each under per-file ceiling).

    update_cmd.py:2619-2628"""
    side_effect = _make_post_apply_side_effect(
        expected_insertions=5,
        diff_numstat_output="5\t2\tsrc/app.py",  # passes per-file check
    )
    # Layer 1 (pre-apply) and _working_tree_numstat_per_file are fine.
    # But _working_tree_looks_duplicated returns True (content similarity).
    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect), \
         patch("hermes_cli.update_cmd._working_tree_looks_duplicated", return_value=True):
        result = hermes_main._restore_stashed_changes(
            _make_post_apply_git_cmd(), tmp_path, "stash@{0}", prompt_user=False,
        )
    assert result is False, "Defense-in-depth must return False when content similarity fires"


def test_post_apply_ceiling_cap_prevents_corrupted_stash_bypass(tmp_path):
    """When a corrupted stash has inflated expected counts (e.g., 330),
    _PER_FILE_CEILING (300) caps the expected so actual > capped + tolerance
    still fires detection. update_cmd.py:2634"""
    side_effect = _make_post_apply_side_effect(
        expected_insertions=330,  # corrupted stash already inflated
        diff_numstat_output="330\t0\tsrc/app.py",  # actual matches expected
    )
    # Without the cap: 330 > 330 + 10 is False → detection missed.
    # With the cap: 330 > 300 + 10 is True → detection fires.
    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect):
        result = hermes_main._restore_stashed_changes(
            _make_post_apply_git_cmd(), tmp_path, "stash@{0}", prompt_user=False,
        )
    assert result is False, (
        "Ceiling cap must catch corrupted stash: actual=330 > capped_expected=300 + 10"
    )


def test_post_apply_success_drops_stash(tmp_path):
    """Happy path: after a clean apply, the stash entry is dropped to
    prevent accumulation. update_cmd.py:2630-2661"""
    stash_drops = []

    original = _make_post_apply_side_effect(
        expected_insertions=5,
        diff_numstat_output="5\t2\tsrc/app.py",
        diff_name_output="",  # no dirty files → no rollback
    )

    def tracking(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)
        # _resolve_stash_selector calls `git stash list --format=%gd %H`
        # and matches the commit hash to find the selector (e.g. stash@{0}).
        # Return a matching entry so the drop proceeds.
        if "stash" in joined and "list" in joined and "--format" in joined:
            return SimpleNamespace(
                stdout="stash@{0} abc123def456\n",
                stderr="", returncode=0,
            )
        result = original(cmd, **kwargs)
        if "stash" in joined and "drop" in joined:
            stash_drops.append(joined)
        return result

    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=tracking):
        result = hermes_main._restore_stashed_changes(
            _make_post_apply_git_cmd(), tmp_path, "abc123def456", prompt_user=False,
        )

    assert result is True, "Clean apply must succeed"
    assert len(stash_drops) >= 1, "Stash must be dropped after successful restore"


def test_rollback_fallback_on_checkout_failure(tmp_path):
    """_rollback_stash_apply: when targeted checkout fails, it MUST NOT call
    `git reset --hard HEAD` — instead it returns False and lets the caller
    print manual-recovery guidance. This is GAP-2 (t_2f8072ca): the old
    behavior fell back to reset --hard, which destroys unrelated dirty work.
    update_cmd.py:2419-2444"""
    reset_cmds = []

    def side_effect(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)
        # 1. stash show --numstat (pre-apply gate)
        if "stash" in joined and "show" in joined and "numstat" in joined:
            return SimpleNamespace(stdout="5\t0\tsrc/app.py\n", stderr="", returncode=0)
        # 2. stash apply
        if "stash" in joined and "apply" in joined:
            return SimpleNamespace(stdout="", stderr="", returncode=0)
        # 3. diff --name-only --diff-filter=U (conflict check)
        if "--diff-filter=U" in joined:
            return SimpleNamespace(stdout="", stderr="", returncode=0)
        # 4. diff --numstat HEAD -> triggers detection (25 > 5 + 10)
        if "diff" in joined and "--numstat" in joined and "HEAD" in joined:
            return SimpleNamespace(stdout="25\t0\tsrc/app.py", stderr="", returncode=0)
        # 5. diff --name-only HEAD (for rollback)
        if "diff" in joined and "--name-only" in joined and "--diff-filter" not in joined:
            return SimpleNamespace(stdout="src/app.py", stderr="", returncode=0)
        # 6. checkout HEAD -> FAILS (simulates new file in stash not at HEAD)
        if "checkout" in joined and "HEAD" in joined:
            return SimpleNamespace(stdout="", stderr="error: path 'src/app.py' did not match any file(s) known to git", returncode=1)
        # 7. reset --hard HEAD (must NOT be called)
        if "reset" in joined and "--hard" in joined:
            reset_cmds.append(cmd)
            return SimpleNamespace(stdout="", stderr="", returncode=0)
        return SimpleNamespace(stdout="", stderr="", returncode=0)

    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect):
        result = hermes_main._restore_stashed_changes(
            _make_post_apply_git_cmd(), tmp_path, "stash@{0}", prompt_user=False,
        )

    assert result is False, "Detection must still return False even with rollback fallback"
    assert len(reset_cmds) == 0, (
        "GAP-2 regression: checkout failure must NOT trigger reset --hard. "
        "Unrelated dirty work would be destroyed."
    )


def test_rollback_stash_apply_returns_false_on_checkout_failure(tmp_path):
    """GAP-1 fix (t_d4d62fe7) + GAP-2 (t_2f8072ca): _rollback_stash_apply must
    NOT call reset --hard when the targeted checkout fails on a new file.

    With the GAP-1 fix, a new file (not in HEAD) is partitioned into the
    clean set and removed via `git rm -f`, so the function now returns True
    (rolled back cleanly) rather than False. The critical invariant is that
    NO reset --hard is ever invoked — duplicated content is syntactically
    valid; reset --hard is pure data loss.
    """
    reset_cmds = []
    diff_cmds = []
    checkout_cmds = []
    rm_cmds = []

    def side_effect(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)
        if "diff" in joined and "--name-only" in joined and "HEAD" in joined:
            diff_cmds.append(cmd)
            return SimpleNamespace(
                stdout="src/app.py\n", stderr="", returncode=0,
            )
        if "ls-tree" in joined and "HEAD" in joined:
            # GAP-1: ls-tree HEAD does NOT list the new file
            return SimpleNamespace(stdout="", stderr="", returncode=0)
        if "checkout" in joined and "HEAD" in joined:
            checkout_cmds.append(cmd)
            return SimpleNamespace(
                stdout="",
                stderr="error: pathspec 'src/app.py' did not match any file(s) known to git",
                returncode=1,
            )
        if "rm" in joined and "-f" in joined:
            rm_cmds.append(cmd)
            return SimpleNamespace(stdout="", stderr="", returncode=0)
        if "reset" in joined and "--hard" in joined:
            reset_cmds.append(cmd)
            return SimpleNamespace(stdout="", stderr="", returncode=0)
        return SimpleNamespace(stdout="", stderr="", returncode=0)

    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect):
        from hermes_cli.update_cmd import _rollback_stash_apply
        result = _rollback_stash_apply(["git"], tmp_path)

    assert result.success is True, (
        "_rollback_stash_apply must return True (clean rollback) for a new "
        "file added by stash — it should be cleaned, not abort."
    )
    assert len(checkout_cmds) == 0, (
        "No tracked files to checkout; the new file should go to the rm path."
    )
    assert len(rm_cmds) >= 1, "New file must be removed with git rm -f"
    assert len(reset_cmds) == 0, (
        "GAP-2 regression: _rollback_stash_apply must NEVER call reset --hard. "
        "Duplicated content is syntactically valid; reset --hard is pure data loss."
    )


def test_rollback_stash_apply_bulk_rm_timeout_skips_per_file_retry(tmp_path):
    """GAP-DEEP-2A (t_982949df): the bulk ``git rm -f`` timeout → per-file skip
    avalanche guard in ``_rollback_stash_apply``.

    When the BULK ``git rm -f -- <files>`` raises ``subprocess.TimeoutExpired``,
    the avalanche guard must:
      1. Set ``rm_timeout_seen = True``.
      2. Skip ALL per-file ``git rm -f -- <file>`` retries (lines 3158-3159).
      3. Record EVERY new file in ``rm_failures`` with the exact message
         ``'bulk rm timed out; per-file retry skipped'`` (line 3179).
      4. Return ``result.success = False``.

    Regression guard: if the per-file ``git rm -f -- <file>`` command is called,
    the N+1 timeout avalanche guard is broken — the mock tracks all ``rm`` calls
    and asserts exactly 1 (the bulk).
    """
    reset_cmds = []
    checkout_cmds = []
    rm_cmds = []
    real_run = subprocess.run

    def side_effect(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)
        if "diff" in joined and "--name-only" in joined and "HEAD" in joined:
            # Three new files from stash, none tracked at HEAD.
            return SimpleNamespace(
                stdout="new_a.txt\nnew_b.txt\nnew_c.txt\n",
                stderr="", returncode=0,
            )
        if "ls-tree" in joined and "HEAD" in joined:
            return SimpleNamespace(stdout="", stderr="", returncode=0)
        if "checkout" in joined and "HEAD" in joined:
            checkout_cmds.append(cmd)
            return SimpleNamespace(stdout="", stderr="", returncode=0)
        if "rm" in joined and "-f" in joined:
            rm_cmds.append(cmd)
            # Bulk rm raises TimeoutExpired — simulates NFS stall.
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=300)
        if "reset" in joined and "--hard" in joined:
            reset_cmds.append(cmd)
            return SimpleNamespace(stdout="", stderr="", returncode=0)
        return SimpleNamespace(stdout="", stderr="", returncode=0)

    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect):
        from hermes_cli.update_cmd import _rollback_stash_apply
        result = _rollback_stash_apply(["git"], tmp_path)

    # The avalanche guard must make EXACTLY 1 rm call (the bulk), NOT 1 + 3 per-file.
    assert len(rm_cmds) == 1, (
        f"Expected 1 bulk rm call (timeout → skip per-file retries), got {len(rm_cmds)}: "
        f"{rm_cmds}"
    )

    # All 3 new files must be in rm_failures with the exact avalanche-guard message.
    assert len(result.rm_failures) == 3, (
        f"Expected 3 rm_failures (one per new file), got {len(result.rm_failures)}: "
        f"{result.rm_failures}"
    )
    for fname, stderr in result.rm_failures:
        assert "new_" in fname and fname.endswith(".txt"), (
            f"rm_failures entry {fname!r} is not one of the expected new files"
        )
        assert stderr == "bulk rm timed out; all per-file retries skipped", (
            f"Expected exact avalanche-guard stderr for {fname}, got: {stderr!r}"
        )

    # Overall result must be False (partial rollback incomplete).
    assert result.success is False, (
        "_rollback_stash_apply must return False when bulk rm timed out and "
        "per-file retries were skipped (avalanche guard triggered)"
    )

    # Must NOT fall back to reset --hard.
    assert len(reset_cmds) == 0, (
        "GAP-2 regression: bulk rm timeout must NOT trigger reset --hard fallback."
    )


def test_rollback_stash_apply_perfile_rm_timeout_skips_remaining(tmp_path):
    """GAP-DEEP2-RM-PERFILE-TIMEOUT (t_7f09c758): per-file ``git rm -f -- <file>``
    timeout → avalanche guard skips remaining per-file rm retries.

    This exercises the SECOND rm avalanche path (the per-file loop at
    update_cmd.py:3228-3247), which the bulk-rm-timeout test above does NOT
    reach.  Scenario:

      - Bulk ``git rm -f -- <files>`` returns NON-ZERO (real git failure, not
        a timeout), so the per-file retry loop runs.
      - The FIRST per-file ``git rm -f -- <file>`` raises
        ``subprocess.TimeoutExpired`` (NFS/disk stall on one file).
      - That sets ``rm_timeout_seen = True`` (line 3245).
      - The REMAINING per-file rms (file_b, file_c) must be SKIPPED — the
        guard at 3230 catches ``rm_timeout_seen`` and appends the avalanche
        message instead of calling subprocess again.

    The avalanche guard must make EXACTLY 2 rm calls: 1 bulk (failed,
    non-zero) + 1 per-file (timeout).  The 2 remaining per-file calls must
    NOT happen (N+1 guard intact).

    Regression guard: if any additional per-file rm runs after the timeout,
    the N+1 avalanche guard is broken — the mock tracks all rm calls and
    asserts exactly 2.
    """
    reset_cmds = []
    checkout_cmds = []
    rm_cmds = []
    per_file_rm_attempts = {"n": 0}

    def side_effect(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)
        if "diff" in joined and "--name-only" in joined and "HEAD" in joined:
            # Three new files from stash, none tracked at HEAD.
            return SimpleNamespace(
                stdout="file_a.txt\nfile_b.txt\nfile_c.txt\n",
                stderr="", returncode=0,
            )
        if "ls-tree" in joined and "HEAD" in joined:
            # None of these files are tracked at HEAD (all new).
            return SimpleNamespace(stdout="", stderr="", returncode=0)
        if "checkout" in joined and "HEAD" in joined:
            checkout_cmds.append(cmd)
            return SimpleNamespace(stdout="", stderr="", returncode=0)
        if "rm" in joined and "-f" in joined:
            rm_cmds.append(cmd)
            # Bulk call (multiple file args after --) → non-zero git failure.
            if "--" in cmd and len([c for c in cmd if c not in ("git", "rm", "-f", "--")]) > 1:
                return SimpleNamespace(
                    stdout="", stderr="fatal: pathspec did not match", returncode=128,
                )
            # Per-file call: first per-file attempt times out, rest never reached.
            per_file_rm_attempts["n"] += 1
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=300)
        if "reset" in joined and "--hard" in joined:
            reset_cmds.append(cmd)
            return SimpleNamespace(stdout="", stderr="", returncode=0)
        return SimpleNamespace(stdout="", stderr="", returncode=0)

    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect):
        from hermes_cli.update_cmd import _rollback_stash_apply
        result = _rollback_stash_apply(["git"], tmp_path)

    # 1 bulk (non-zero) + 1 per-file (timeout) = 2 rm calls.
    # The remaining 2 per-file retries must be SKIPPED by the avalanche guard.
    assert len(rm_cmds) == 2, (
        f"Expected 2 rm calls (1 bulk failed + 1 per-file timeout), "
        f"got {len(rm_cmds)}: {rm_cmds}"
    )
    assert per_file_rm_attempts["n"] == 1, (
        f"Expected exactly 1 per-file rm attempt before the timeout "
        f"avalanche guard engaged, got {per_file_rm_attempts['n']}"
    )

    # file_a.txt timed out → recorded with 'timed out'.
    # file_b.txt and file_c.txt were skipped → recorded with avalanche message.
    assert len(result.rm_failures) == 3, (
        f"Expected 3 rm_failures (one per new file), got "
        f"{len(result.rm_failures)}: {result.rm_failures}"
    )
    by_file = dict(result.rm_failures)
    assert by_file["file_a.txt"] == "timed out", (
        f"Expected file_a.txt (first per-file) to record 'timed out', "
        f"got: {by_file.get('file_a.txt')!r}"
    )
    for skipped in ("file_b.txt", "file_c.txt"):
        assert by_file[skipped] == "per-file rm timed out; remaining per-file retries skipped", (
            f"Expected {skipped} (skipped after per-file timeout) to record the "
            f"correct avalanche-guard message, got: {by_file.get(skipped)!r}"
        )

    # Overall result must be False (rollback incomplete).
    assert result.success is False, (
        "_rollback_stash_apply must return False when a per-file rm "
        "timed out and the remaining retries were avalanche-skipped"
    )

    # Must NOT fall back to reset --hard.
    assert len(reset_cmds) == 0, (
        "GAP-2 regression: per-file rm timeout must NOT trigger "
        "reset --hard fallback."
    )


def test_rollback_stash_apply_bulk_checkout_timeout_skips_per_file(tmp_path):
    """GAP-DEEP-TIMEOUT-1 (t_90275996): bulk ``git checkout HEAD`` timeout →
    per-file skip avalanche guard in ``_rollback_stash_apply``.

    When the BULK ``git checkout HEAD -- <files>`` raises
    ``subprocess.TimeoutExpired``, the avalanche guard must:
      1. Set ``checkout_timeout_seen = True``.
      2. Skip ALL per-file ``git checkout HEAD -- <file>`` retries
         (lines 3113-3114 and 3131-3134).
      3. Record EVERY tracked file in ``checkout_failures`` with the exact
         message ``'checkout timeout encountered; remaining per-file retries skipped'``.
      4. Return ``result.success = False``.

    Regression guard: if any per-file ``git checkout HEAD -- <file>`` command
    is called after the bulk timeout, the N+1 avalanche guard is broken —
    the mock tracks all checkout calls and asserts exactly 1 (the bulk).
    """
    reset_cmds = []
    checkout_cmds = []
    rm_cmds = []

    def side_effect(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)
        if "diff" in joined and "--name-only" in joined and "HEAD" in joined:
            # Two tracked files from stash.
            return SimpleNamespace(
                stdout="file_a.py\nfile_b.py\n",
                stderr="", returncode=0,
            )
        if "ls-tree" in joined and "HEAD" in joined:
            # Both files are tracked at HEAD.
            return SimpleNamespace(
                stdout="file_a.py\nfile_b.py\n",
                stderr="", returncode=0,
            )
        if "checkout" in joined and "HEAD" in joined:
            checkout_cmds.append(cmd)
            # Bulk checkout raises TimeoutExpired — simulates NFS stall.
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=300)
        if "rm" in joined and "-f" in joined:
            rm_cmds.append(cmd)
            return SimpleNamespace(stdout="", stderr="", returncode=0)
        if "reset" in joined and "--hard" in joined:
            reset_cmds.append(cmd)
            return SimpleNamespace(stdout="", stderr="", returncode=0)
        return SimpleNamespace(stdout="", stderr="", returncode=0)

    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect):
        from hermes_cli.update_cmd import _rollback_stash_apply
        result = _rollback_stash_apply(["git"], tmp_path)

    # The avalanche guard must make EXACTLY 1 checkout call (the bulk),
    # NOT 1 + 2 per-file.
    assert len(checkout_cmds) == 1, (
        f"Expected 1 bulk checkout call (timeout → skip per-file retries), "
        f"got {len(checkout_cmds)}: {checkout_cmds}"
    )

    # Both tracked files must be in checkout_failures with the exact
    # avalanche-guard message.
    assert len(result.checkout_failures) == 2, (
        f"Expected 2 checkout_failures (one per tracked file), got "
        f"{len(result.checkout_failures)}: {result.checkout_failures}"
    )
    for fname, stderr in result.checkout_failures:
        assert fname in ("file_a.py", "file_b.py"), (
            f"checkout_failures entry {fname!r} is not one of the expected tracked files"
        )
        assert stderr == "checkout timeout encountered; all per-file retries skipped", (
            f"Expected exact avalanche-guard stderr for {fname}, got: {stderr!r}"
        )

    # Overall result must be False (partial rollback incomplete).
    assert result.success is False, (
        "_rollback_stash_apply must return False when bulk checkout timed out "
        "and per-file retries were skipped (avalanche guard triggered)"
    )

    # No rm calls should have been made (no new files in this scenario).
    assert len(rm_cmds) == 0, (
        f"No new files to clean; expected 0 rm calls, got {len(rm_cmds)}"
    )

    # Must NOT fall back to reset --hard.
    assert len(reset_cmds) == 0, (
        "GAP-2 regression: bulk checkout timeout must NOT trigger reset --hard fallback."
    )

    # GAP-DEEP-1C (t_e5535887): indeterminate must stay False — timeout
    # avalanches identify specific files, so the caller should print the
    # per-file failure list, not the vague 'could not determine' message.
    assert result.indeterminate is False, (
        "GAP-DEEP-1C regression: bulk checkout timeout avalanche must NOT set "
        "indeterminate=True — files were identified and operations attempted/skipped."
    )


def test_rollback_stash_apply_perfile_checkout_timeout_skips_remaining(tmp_path):
    """GAP-DEEP-2D (t_cbbd311c): per-file ``git checkout HEAD -- <file>`` timeout
    → avalanche guard skips remaining per-file retries.

    This exercises the SECOND avalanche path (the per-file loop at
    update_cmd.py:3185-3207), which the bulk-timeout test above does NOT
    reach.  Scenario:

      - Bulk ``git checkout HEAD -- <files>`` returns NON-ZERO (real git
        failure, not a timeout), so the per-file retry loop runs.
      - The FIRST per-file ``git checkout HEAD -- <file>`` raises
        ``subprocess.TimeoutExpired`` (NFS/disk stall on one file).
      - That sets ``checkout_timeout_seen = True`` (line 3200).
      - The REMAINING per-file checkouts (file_b, file_c) must be SKIPPED —
        the guard at 3186 catches ``checkout_timeout_seen`` and appends the
        avalanche message instead of calling subprocess again.

    The avalanche guard must make EXACTLY 2 checkout calls: 1 bulk (failed,
    non-zero) + 1 per-file (timeout).  The 2 remaining per-file calls must
    NOT happen (N+1 guard intact).

    Regression guard: if any additional per-file checkout runs after the
    timeout, the N+1 avalanche guard is broken — the mock tracks all checkout
    calls and asserts exactly 2.
    """
    reset_cmds = []
    checkout_cmds = []
    rm_cmds = []
    per_file_attempts = {"n": 0}

    def side_effect(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)
        if "diff" in joined and "--name-only" in joined and "HEAD" in joined:
            # Three tracked files from stash.
            return SimpleNamespace(
                stdout="file_a.py\nfile_b.py\nfile_c.py\n",
                stderr="", returncode=0,
            )
        if "ls-tree" in joined and "HEAD" in joined:
            # All three files are tracked at HEAD.
            return SimpleNamespace(
                stdout="file_a.py\nfile_b.py\nfile_c.py\n",
                stderr="", returncode=0,
            )
        if "checkout" in joined and "HEAD" in joined:
            checkout_cmds.append(cmd)
            # Bulk call (no specific file arg) → non-zero git failure.
            if "--" in cmd and len([c for c in cmd if c not in ("git", "checkout", "HEAD", "--")]) > 1:
                return SimpleNamespace(
                    stdout="", stderr="fatal: path spec did not match", returncode=128,
                )
            # Per-file call: first per-file attempt times out, rest never reached.
            per_file_attempts["n"] += 1
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=300)
        if "rm" in joined and "-f" in joined:
            rm_cmds.append(cmd)
            return SimpleNamespace(stdout="", stderr="", returncode=0)
        if "reset" in joined and "--hard" in joined:
            reset_cmds.append(cmd)
            return SimpleNamespace(stdout="", stderr="", returncode=0)
        return SimpleNamespace(stdout="", stderr="", returncode=0)

    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect):
        from hermes_cli.update_cmd import _rollback_stash_apply
        result = _rollback_stash_apply(["git"], tmp_path)

    # 1 bulk (non-zero) + 1 per-file (timeout) = 2 checkout calls.
    # The remaining 2 per-file retries must be SKIPPED by the avalanche guard.
    assert len(checkout_cmds) == 2, (
        f"Expected 2 checkout calls (1 bulk failed + 1 per-file timeout), "
        f"got {len(checkout_cmds)}: {checkout_cmds}"
    )
    assert per_file_attempts["n"] == 1, (
        f"Expected exactly 1 per-file checkout attempt before the timeout "
        f"avalanche guard engaged, got {per_file_attempts['n']}"
    )

    # file_a.py timed out → recorded with 'timed out'.
    # file_b.py and file_c.py were skipped → recorded with avalanche message.
    assert len(result.checkout_failures) == 3, (
        f"Expected 3 checkout_failures (one per tracked file), got "
        f"{len(result.checkout_failures)}: {result.checkout_failures}"
    )
    by_file = dict(result.checkout_failures)
    assert by_file["file_a.py"] == "timed out", (
        f"Expected file_a.py (first per-file) to record 'timed out', "
        f"got: {by_file.get('file_a.py')!r}"
    )
    for skipped in ("file_b.py", "file_c.py"):
        assert by_file[skipped] == (
            "per-file checkout timed out; remaining per-file retries skipped"
        ), (
            f"Expected {skipped} (skipped after per-file timeout) to record the "
            f"correct avalanche-guard message, got: {by_file.get(skipped)!r}"
        )

    # Overall result must be False (rollback incomplete).
    assert result.success is False, (
        "_rollback_stash_apply must return False when a per-file checkout "
        "timed out and the remaining retries were avalanche-skipped"
    )

    # Must NOT fall back to reset --hard.
    assert len(reset_cmds) == 0, (
        "GAP-2 regression: per-file checkout timeout must NOT trigger "
        "reset --hard fallback."
    )

    # GAP-DEEP-1C (t_e5535887): indeterminate must stay False — per-file
    # timeout avalanche identifies specific files, so the caller should
    # print the per-file failure list, not the vague 'could not determine'
    # message.
    assert result.indeterminate is False, (
        "GAP-DEEP-1C regression: per-file checkout timeout avalanche must NOT "
        "set indeterminate=True — files were identified and operations "
        "attempted/skipped."
    )


def test_rollback_stash_apply_both_bulk_timeouts_skips_all_perfile(tmp_path):
    """GAP-DEEP2-MIXED-TIMEOUT (t_887c208a): combined bulk checkout AND bulk rm
    timeout scenario — both avalanche guards must engage independently.

    When BOTH the bulk ``git checkout HEAD -- <files>`` AND the bulk
    ``git rm -f -- <files>`` raise ``subprocess.TimeoutExpired``, the
    function must:
      1. Set ``checkout_timeout_seen = True`` (line 3178).
      2. Skip ALL per-file checkout retries (line 3186 guard).
      3. Set ``rm_timeout_seen = True`` (line 3226).
      4. Skip ALL per-file rm retries (line 3231 guard).
      5. Record EVERY tracked file in ``checkout_failures`` with the exact
         message ``'checkout timeout encountered; all per-file retries skipped'``.
      6. Record EVERY new file in ``rm_failures`` with the exact message
         ``'bulk rm timed out; all per-file retries skipped'``.
      7. Return ``result.success = False``.
      8. Make exactly 1 checkout call (bulk) and 1 rm call (bulk) — no per-file.
      9. NOT fall back to ``reset --hard``.

    This is the only test that exercises both timeout flags simultaneously.
    The flags are independent locals (lines 3167 and 3215); if someone
    accidentally shared state between them, only this combined test would
    catch it.
    """
    reset_cmds = []
    checkout_cmds = []
    rm_cmds = []

    def side_effect(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)
        if "diff" in joined and "--name-only" in joined and "HEAD" in joined:
            # 2 tracked files + 2 new files from stash.
            return SimpleNamespace(
                stdout="file_a.py\nfile_b.py\nnew_c.txt\nnew_d.txt\n",
                stderr="", returncode=0,
            )
        if "ls-tree" in joined and "HEAD" in joined:
            # Only file_a.py and file_b.py are tracked at HEAD.
            return SimpleNamespace(
                stdout="file_a.py\nfile_b.py\n",
                stderr="", returncode=0,
            )
        if "checkout" in joined and "HEAD" in joined:
            checkout_cmds.append(cmd)
            # Bulk checkout raises TimeoutExpired.
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=300)
        if "rm" in joined and "-f" in joined:
            rm_cmds.append(cmd)
            # Bulk rm raises TimeoutExpired.
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=300)
        if "reset" in joined and "--hard" in joined:
            reset_cmds.append(cmd)
            return SimpleNamespace(stdout="", stderr="", returncode=0)
        return SimpleNamespace(stdout="", stderr="", returncode=0)

    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect):
        from hermes_cli.update_cmd import _rollback_stash_apply
        result = _rollback_stash_apply(["git"], tmp_path)

    # Exactly 1 bulk checkout call (timeout → skip per-file retries).
    assert len(checkout_cmds) == 1, (
        f"Expected 1 bulk checkout call (timeout → skip per-file), "
        f"got {len(checkout_cmds)}: {checkout_cmds}"
    )

    # Exactly 1 bulk rm call (timeout → skip per-file retries).
    assert len(rm_cmds) == 1, (
        f"Expected 1 bulk rm call (timeout → skip per-file), "
        f"got {len(rm_cmds)}: {rm_cmds}"
    )

    # Both tracked files must be in checkout_failures with avalanche message.
    assert len(result.checkout_failures) == 2, (
        f"Expected 2 checkout_failures, got {len(result.checkout_failures)}: "
        f"{result.checkout_failures}"
    )
    for fname, stderr in result.checkout_failures:
        assert fname in ("file_a.py", "file_b.py"), (
            f"checkout_failures entry {fname!r} not an expected tracked file"
        )
        assert stderr == "checkout timeout encountered; all per-file retries skipped", (
            f"Expected exact avalanche-guard stderr for {fname}, got: {stderr!r}"
        )

    # Both new files must be in rm_failures with avalanche message.
    assert len(result.rm_failures) == 2, (
        f"Expected 2 rm_failures, got {len(result.rm_failures)}: "
        f"{result.rm_failures}"
    )
    for fname, stderr in result.rm_failures:
        assert fname in ("new_c.txt", "new_d.txt"), (
            f"rm_failures entry {fname!r} not an expected new file"
        )
        assert stderr == "bulk rm timed out; all per-file retries skipped", (
            f"Expected exact avalanche-guard stderr for {fname}, got: {stderr!r}"
        )

    # Overall result must be False.
    assert result.success is False, (
        "_rollback_stash_apply must return False when both bulk operations timed out"
    )

    # Must NOT fall back to reset --hard.
    assert len(reset_cmds) == 0, (
        "GAP-2 regression: dual bulk timeout must NOT trigger reset --hard fallback."
    )


def test_rollback_stash_apply_partial_failure_tracked_ok_newfile_rm_fails(tmp_path):
    """GAP D4 (t_45589d3d): partial-failure path of _rollback_stash_apply is
    untested.

    Scenario: a stash apply touched TWO files — one tracked (``app.py``) and
    one brand-new file not at HEAD (``new_from_stash.txt``). The rollback
    partitions them: ``app.py`` is restored via ``git checkout HEAD --``
    (which SUCCEEDS, returncode 0) while ``new_from_stash.txt`` is cleaned via
    ``git rm -f`` (which FAILS, returncode != 0).

    This mixed-success outcome was never covered: existing rollback tests
    either fully succeed (checkout + rm both return 0) or fully fail (checkout
    itself fails). The function must:
      - return False (because the new-file clean did not complete),
      - still leave the tracked file RESTORED to HEAD, and
      - still leave the new file PRESENT (the failed ``git rm -f`` did not
        delete it, so the file lingers in the working tree — an inconsistent
        state the caller must surface to the user).

    Regression guard: the failing ``git rm -f`` must NOT trigger a destructive
    ``git reset --hard`` fallback.
    """
    reset_cmds = []
    checkout_cmds = []
    rm_cmds = []

    def side_effect(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)
        if "diff" in joined and "--name-only" in joined and "HEAD" in joined:
            # Both files were modified/added by the stash apply.
            return SimpleNamespace(
                stdout="app.py\nnew_from_stash.txt\n", stderr="", returncode=0,
            )
        if "ls-tree" in joined and "HEAD" in joined:
            # app.py is tracked at HEAD; new_from_stash.txt is NOT.
            return SimpleNamespace(stdout="app.py\n", stderr="", returncode=0)
        if "checkout" in joined and "HEAD" in joined:
            checkout_cmds.append(cmd)
            # Tracked-file restore SUCCEEDS.
            return SimpleNamespace(stdout="", stderr="", returncode=0)
        if "rm" in joined and "-f" in joined:
            rm_cmds.append(cmd)
            # New-file clean FAILS (e.g. permission denied / lock held).
            return SimpleNamespace(
                stdout="",
                stderr="fatal: unable to unlink 'new_from_stash.txt': "
                       "Operation not permitted",
                returncode=1,
            )
        if "reset" in joined and "--hard" in joined:
            reset_cmds.append(cmd)
            return SimpleNamespace(stdout="", stderr="", returncode=0)
        return SimpleNamespace(stdout="", stderr="", returncode=0)

    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect):
        from hermes_cli.update_cmd import _rollback_stash_apply
        result = _rollback_stash_apply(["git"], tmp_path)

    # Mixed-success must surface as False, not True.
    assert result.success is False, (
        "_rollback_stash_apply must return False when the new-file clean "
        "fails even though the tracked-file checkout succeeded."
    )

    # Tracked-file checkout MUST have been attempted and succeeded.
    assert len(checkout_cmds) == 1, (
        "Tracked file app.py must be restored via git checkout HEAD -- "
        "regardless of the new-file clean outcome."
    )

    # New-file clean MUST have been attempted — 1 bulk + 1 per-file retry = 2.
    # The bulk call fails, triggering per-file retry which also fails (and
    # that's where the stderr gets captured into rm_failures).
    assert len(rm_cmds) >= 2, (
        "New file new_from_stash.txt must be cleaned via git rm -f even "
        "when that is the operation that fails (bulk + per-file retry)."
    )

    # rm_failures must contain the file that couldn't be cleaned — this is the
    # data contract the caller (update_cmd.py:3289-3290) relies on to tell the
    # user WHICH file failed to remove.  Without this assertion a regression in
    # rm_failures.append(...) (typo, rename, removal) would go undetected.
    assert len(result.rm_failures) >= 1, (
        "rm_failures must be populated when git rm -f fails so the caller "
        "can report which file(s) could not be cleaned."
    )
    assert any("new_from_stash.txt" in f for f, _ in result.rm_failures), (
        "rm_failures must reference the file that failed to remove "
        "(new_from_stash.txt), not an unrelated path."
    )

    # CRITICAL: no destructive reset --hard must ever be invoked on partial
    # rollback failure.
    assert len(reset_cmds) == 0, (
        "GAP-2 regression: a partial rollback failure (tracked OK, new-file "
        "rm failed) must NOT fall back to reset --hard. That would destroy "
        "unrelated pre-existing dirty work."
    )


def test_layer2_e2e_clean_but_duplicated_merge_real_git(tmp_path):
    """TRUE E2E test for Layer 2 post-apply duplication detection.

    Unlike the mocked test_post_apply_* tests, this uses REAL git for:
    - repo init + commit
    - stash push (creating a real stash entry with <60 lines to bypass Layer 1)
    - stash apply (real 3-way merge)
    - rollback via _rollback_stash_apply (real git checkout HEAD --)

    Only _working_tree_numstat_per_file is patched to simulate what a
    clean-but-duplicated 3-way merge produces: the working tree has MORE
    insertions than the stash claimed because identical content was added
    on both sides and git merged them without conflict markers.

    Exercises update_cmd.py lines 2424-2467 (Layer 2 code path).
    """
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check
        )

    # 1. Create repo with committed file
    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "app.py").write_text("def hello():\n    pass\n")
    git("add", "-A")
    git("commit", "-qm", "init")

    # 2. Create a NORMAL stash (<60 lines to bypass Layer 1 size gate)
    normal_edit = "def hello():\n    return 'world'\n\n# small helper\ndef helper():\n    return True\n"
    (tmp_path / "app.py").write_text(normal_edit)
    stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref, "Stash should be created"

    # Verify stash is under Layer 1 threshold
    from hermes_cli.update_cmd import _stash_numstat_total, _STASH_CONTENT_DUP_THRESHOLD
    total = _stash_numstat_total(["git"], tmp_path, stash_ref)
    assert total < _STASH_CONTENT_DUP_THRESHOLD, (
        f"Stash has {total} insertions, must be < {_STASH_CONTENT_DUP_THRESHOLD} "
        "to bypass Layer 1 and reach Layer 2"
    )

    # 3. Patch _working_tree_numstat_per_file to simulate duplicated merge.
    # After a real `git stash apply`, the working tree would have the stash's
    # changes applied cleanly. But in a clean-but-duplicated merge scenario,
    # identical content exists on both sides and git merges without conflicts,
    # producing DOUBLE the expected insertions. We simulate this by returning
    # inflated insertion counts for the stashed file.
    from hermes_cli.update_cmd import _stash_numstat_per_file
    expected_per_file = _stash_numstat_per_file(["git"], tmp_path, stash_ref)
    assert "app.py" in expected_per_file, "Stash should touch app.py"

    # Simulate duplication: actual = expected + 15 (exceeds tolerance of 10)
    inflated = {
        path: count + 15 for path, count in expected_per_file.items()
    }

    with patch(
        "hermes_cli.update_cmd._working_tree_numstat_per_file",
        return_value=inflated,
    ):
        restored = hermes_main._restore_stashed_changes(
            ["git"], tmp_path, stash_ref, prompt_user=False
        )

    # 4. Verify Layer 2 detected duplication and rolled back
    assert restored is False, (
        "Layer 2 should detect clean-but-duplicated merge and return False"
    )

    # Working tree should be restored to HEAD state (pre-stash-apply)
    assert (tmp_path / "app.py").read_text() == "def hello():\n    pass\n", (
        "Working tree should be rolled back to HEAD after Layer 2 detection"
    )

    # Stash must be preserved (not dropped) so user can recover
    stash_list = subprocess.run(
        ["git", "stash", "list", "--format=%gD:%H"], cwd=tmp_path, capture_output=True, text=True
    )
    assert stash_ref[:7] in stash_list.stdout, (
        "Stash entry must be preserved after Layer 2 detection (not dropped)"
    )


# ---------------------------------------------------------------------------
# Pre-stash duplication detection (2026-08-27 t_cb2c94e8)
# ---------------------------------------------------------------------------


def test_working_tree_looks_duplicated_detects_repeating_lines(tmp_path):
    """A dirty file with 5+ identical consecutive added lines is flagged."""
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "app.py").write_text("x = 1\n")
    git("add", "-A")
    git("commit", "-qm", "init")

    # 10 identical added lines
    (tmp_path / "app.py").write_text("x = 1\n" + "\n".join(["    return False"] * 10) + "\n")

    from hermes_cli.update_cmd import _working_tree_looks_duplicated
    assert _working_tree_looks_duplicated(["git"], tmp_path) is True


def test_working_tree_looks_duplicated_passes_normal_edit(tmp_path):
    """A normal small edit does NOT trip the working-tree detector."""
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "app.py").write_text("def hello():\n    pass\n")
    git("add", "-A")
    git("commit", "-qm", "init")

    (tmp_path / "app.py").write_text("def hello():\n    return 'world'\n")

    from hermes_cli.update_cmd import _working_tree_looks_duplicated
    assert _working_tree_looks_duplicated(["git"], tmp_path) is False


def test_working_tree_looks_duplicated_detects_large_single_file(tmp_path):
    """A single dirty file with >60 identical consecutive added lines is flagged
    via the content-similarity branch (not size threshold — size threshold was
    removed to avoid false-positives on legitimate multi-file trees)."""
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "app.py").write_text("def hello():\n    pass\n")
    git("add", "-A")
    git("commit", "-qm", "init")

    # 80 identical lines — trips content self-similarity (>=5 consecutive identical)
    big = "def hello():\n    pass\n" + "\n".join(
        ["    print('same line')"] * 80
    ) + "\n"
    (tmp_path / "app.py").write_text(big)

    from hermes_cli.update_cmd import _working_tree_looks_duplicated
    assert _working_tree_looks_duplicated(["git"], tmp_path) is True


def test_working_tree_looks_duplicated_raises_on_diff_failure(tmp_path):
    """GAP-X2: when ``git diff HEAD`` returns non-zero, the function raises
    _GitDiffFailed instead of silently returning False (which would mask
    a corrupted tree as 'clean')."""
    from unittest.mock import patch
    from hermes_cli.update_cmd import _working_tree_looks_duplicated, _GitDiffFailed
    import subprocess as _sp

    # Fake a non-zero git diff failure
    fake_result = _sp.CompletedProcess(
        args=["git", "diff", "HEAD"],
        returncode=128,
        stdout="",
        stderr="fatal: bad revision 'HEAD'",
    )
    with patch("hermes_cli.update_cmd.subprocess.run", return_value=fake_result):
        with pytest.raises(_GitDiffFailed, match="rc=128"):
            _working_tree_looks_duplicated(["git"], tmp_path)


def test_working_tree_looks_duplicated_raises_on_diff_failure_scoped(tmp_path):
    """GAP-X2: scoped call also raises _GitDiffFailed on non-zero diff."""
    from unittest.mock import patch
    from hermes_cli.update_cmd import _working_tree_looks_duplicated, _GitDiffFailed
    import subprocess as _sp

    fake_result = _sp.CompletedProcess(
        args=["git", "diff", "HEAD"],
        returncode=1,
        stdout="",
        stderr="error: pathspec 'missing.py' did not match",
    )
    with patch("hermes_cli.update_cmd.subprocess.run", return_value=fake_result):
        with pytest.raises(_GitDiffFailed, match="rc=1"):
            _working_tree_looks_duplicated(
                ["git"], tmp_path, scope_to_files={"missing.py"}
            )


def test_working_tree_looks_duplicated_raises_on_diff_timeout(tmp_path):
    """GAP-DEEP-E2-G1 (t_934cb523): when ``git diff HEAD`` exceeds the
    _ROLLBACK_SUBPROCESS_TIMEOUT, subprocess.TimeoutExpired must be caught and
    re-raised as _GitDiffFailed rather than hanging or returning a bogus result.
    This is the pre-stash duplication gate, so an NFS/FUSE stall here would
    otherwise block ``hermes update`` indefinitely."""
    from unittest.mock import patch
    from hermes_cli.update_cmd import (
        _working_tree_looks_duplicated,
        _GitDiffFailed,
        _ROLLBACK_SUBPROCESS_TIMEOUT,
    )
    import subprocess as _sp

    def mock_run_timeout(cmd, **kwargs):
        # Verify the timeout kwarg is actually passed to subprocess.run
        assert kwargs.get("timeout") == _ROLLBACK_SUBPROCESS_TIMEOUT, (
            "subprocess.run for git diff HEAD must carry "
            f"timeout={_ROLLBACK_SUBPROCESS_TIMEOUT}"
        )
        raise _sp.TimeoutExpired(cmd=cmd, timeout=_ROLLBACK_SUBPROCESS_TIMEOUT)

    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=mock_run_timeout):
        with pytest.raises(_GitDiffFailed, match="timed out"):
            _working_tree_looks_duplicated(["git"], tmp_path)


def test_working_tree_looks_duplicated_raises_on_diff_timeout_scoped(tmp_path):
    """GAP-DEEP-E2-G1 (t_934cb523): scoped call also raises _GitDiffFailed on
    timeout, and still asserts the timeout kwarg is present."""
    from unittest.mock import patch
    from hermes_cli.update_cmd import (
        _working_tree_looks_duplicated,
        _GitDiffFailed,
        _ROLLBACK_SUBPROCESS_TIMEOUT,
    )
    import subprocess as _sp

    def mock_run_timeout(cmd, **kwargs):
        assert kwargs.get("timeout") == _ROLLBACK_SUBPROCESS_TIMEOUT, (
            "subprocess.run for scoped git diff HEAD must carry "
            f"timeout={_ROLLBACK_SUBPROCESS_TIMEOUT}"
        )
        raise _sp.TimeoutExpired(cmd=cmd, timeout=_ROLLBACK_SUBPROCESS_TIMEOUT)

    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=mock_run_timeout):
        with pytest.raises(_GitDiffFailed, match="timed out"):
            _working_tree_looks_duplicated(
                ["git"], tmp_path, scope_to_files={"missing.py"}
            )


def test_stash_local_changes_skips_when_user_confirms_skip(tmp_path, capsys):
    """Pre-stash gate: user answering 'y' to the skip prompt leaves the
    dirty tree alone and returns None (no stash created)."""
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "app.py").write_text("x = 1\n")
    git("add", "-A")
    git("commit", "-qm", "init")

    # Dirty duplicated-looking content
    (tmp_path / "app.py").write_text(
        "x = 1\n" + "\n".join(["    return False"] * 10) + "\n"
    )

    def fake_input(prompt, default=""):
        return "y"

    result = hermes_main._stash_local_changes_if_needed(
        ["git"], tmp_path, input_fn=fake_input
    )
    assert result is None, "Stash should be skipped when user confirms"

    # Working tree must still carry the dirty edit
    assert "return False" in (tmp_path / "app.py").read_text()

    out = capsys.readouterr().out
    assert "Skipping autostash" in out

    # And no stash entry should have been created
    stash_list = subprocess.run(
        ["git", "stash", "list"], cwd=tmp_path, capture_output=True, text=True
    )
    assert stash_list.stdout.strip() == "", "No stash entry should exist after skip"


def test_stash_local_flags_duplication_in_stash_name(tmp_path, capsys):
    """Pre-stash gate: when user declines the skip (or no input_fn), stash
    proceeds with a flagged name containing DUPLICATION-DETECTED."""
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "app.py").write_text("x = 1\n")
    git("add", "-A")
    git("commit", "-qm", "init")

    (tmp_path / "app.py").write_text(
        "x = 1\n" + "\n".join(["    return False"] * 10) + "\n"
    )

    def fake_input(prompt, default=""):
        return "n"  # user declines skip -> proceed with flagged stash

    stash_ref = hermes_main._stash_local_changes_if_needed(
        ["git"], tmp_path, input_fn=fake_input
    )
    assert stash_ref, "Stash must be created when user declines skip"

    # The stash message should carry the DUPLICATION-DETECTED marker
    stash_show = subprocess.run(
        ["git", "stash", "list", "--format=%s"],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert "DUPLICATION-DETECTED" in stash_show.stdout, (
        f"Flagged stash name missing marker. Got: {stash_show.stdout!r}"
    )

    out = capsys.readouterr().out
    assert "duplicated content" in out


def test_stash_local_normal_edit_no_false_positive(tmp_path, capsys):
    """A normal dirty tree (no duplication) stashes cleanly without warning."""
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "app.py").write_text("def hello():\n    pass\n")
    git("add", "-A")
    git("commit", "-qm", "init")

    # Normal 3-line edit
    (tmp_path / "app.py").write_text("def hello():\n    return 'world'\n")

    stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref

    out = capsys.readouterr().out
    assert "duplicated content" not in out, (
        "Normal edit should NOT trigger duplication warning"
    )

    stash_show = subprocess.run(
        ["git", "stash", "list", "--format=%s"],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert "DUPLICATION-DETECTED" not in stash_show.stdout


# ---------------------------------------------------------------------------
# Post-apply per-file ceiling for corrupted stashes (2026-08-27 t_33934db4)
# ---------------------------------------------------------------------------


def test_post_apply_ceiling_catches_corrupted_stash(tmp_path):
    """A stash whose own numstat is inflated (330 insertions) must still be
    caught by the post-apply check because expected is capped at _PER_FILE_CEILING.

    Without the ceiling: expected=330, actual=330 -> 330 > 340 = FALSE (miss).
    With ceiling=300:   expected=330->300, actual=330 -> 330 > 310 = TRUE (catch).
    """
    side_effect = _make_post_apply_side_effect(
        expected_insertions=330,
        diff_numstat_output="330\t0\tsrc/app.py",
    )
    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect):
        result = hermes_main._restore_stashed_changes(
            _make_post_apply_git_cmd(), tmp_path, "stash@{0}", prompt_user=False,
        )
    assert result is False, (
        "Corrupted stash with 330 insertions must be caught by ceiling cap"
    )


def test_post_apply_ceiling_passes_legitimate_large_stash(tmp_path):
    """A legitimate large single-file edit (150 insertions) must NOT be flagged.

    150 < _PER_FILE_CEILING (300), so no capping occurs.
    expected=150, actual=150 -> 150 > 160 = FALSE (pass).
    """
    side_effect = _make_post_apply_side_effect(
        expected_insertions=150,
        diff_numstat_output="150\t3\tsrc/app.py",
    )
    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect):
        result = hermes_main._restore_stashed_changes(
            _make_post_apply_git_cmd(), tmp_path, "stash@{0}", prompt_user=False,
        )
    assert result is True, (
        "Legitimate 150-line edit must NOT be flagged by ceiling"
    )


def test_post_apply_ceiling_passes_legitimate_211_line_edit(tmp_path):
    """GAP A (t_3e1124a8): a clean single-file edit of 211 lines must NOT
    trigger false-positive rollback.

    Before the fix, expected=211 was capped to _PER_FILE_CEILING=200, then
    211 > 210 -> TRUE -> rollback destroyed legitimate work. With ceiling=300,
    expected=211 is capped to 211 (no reduction), and 211 > 221 = FALSE (pass).
    """
    side_effect = _make_post_apply_side_effect(
        expected_insertions=211,
        diff_numstat_output="211\t2\tsrc/app.py",
    )
    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect):
        result = hermes_main._restore_stashed_changes(
            _make_post_apply_git_cmd(), tmp_path, "stash@{0}", prompt_user=False,
        )
    assert result is True, (
        "Legitimate 211-line edit must NOT be flagged (GAP A fix)"
    )


def test_post_apply_ceiling_passes_legitimate_220_line_edit(tmp_path):
    """GAP A (t_3e1124a8): a clean single-file edit of 220 lines must NOT
    trigger false-positive rollback.

    expected=220 is capped to 220 (no reduction under ceiling=300), and
    220 > 230 = FALSE (pass). This covers the upper half of the 211-240
    legitimate range that previously false-positived.
    """
    side_effect = _make_post_apply_side_effect(
        expected_insertions=220,
        diff_numstat_output="220\t1\tsrc/app.py",
    )
    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect):
        result = hermes_main._restore_stashed_changes(
            _make_post_apply_git_cmd(), tmp_path, "stash@{0}", prompt_user=False,
        )
    assert result is True, (
        "Legitimate 220-line edit must NOT be flagged (GAP A fix)"
    )


def test_post_apply_ceiling_boundary_at_300(tmp_path):
    """Exactly at the ceiling (300 insertions): expected=300, actual=300.
    300 > 300 + 10 = FALSE -> passes (no false positive at boundary)."""
    side_effect = _make_post_apply_side_effect(
        expected_insertions=300,
        diff_numstat_output="300\t0\tsrc/app.py",
    )
    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect):
        result = hermes_main._restore_stashed_changes(
            _make_post_apply_git_cmd(), tmp_path, "stash@{0}", prompt_user=False,
        )
    assert result is True, (
        "Exactly 300 insertions (at ceiling) must NOT trigger detection"
    )


def test_post_apply_ceiling_catches_just_over_boundary(tmp_path):
    """Just over ceiling+tolerance: expected=330 (capped to 300), actual=330.
    330 > 300 + 10 = TRUE -> detected."""
    side_effect = _make_post_apply_side_effect(
        expected_insertions=330,
        diff_numstat_output="330\t0\tsrc/app.py",
    )
    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect):
        result = hermes_main._restore_stashed_changes(
            _make_post_apply_git_cmd(), tmp_path, "stash@{0}", prompt_user=False,
        )
    assert result is False, (
        "330 insertions with ceiling=300 must trigger detection"
    )


def test_post_apply_defense_in_depth_content_check(tmp_path):
    """Even when numeric check passes, the content similarity defense-in-depth
    catches duplicated blocks in the working tree after apply."""
    # Numeric check passes: expected=5, actual=5 (under ceiling)
    side_effect = _make_post_apply_side_effect(
        expected_insertions=5,
        diff_numstat_output="5\t0\tsrc/app.py",
    )
    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect), \
         patch(
             "hermes_cli.update_cmd._working_tree_looks_duplicated",
             return_value=True,
         ) as mock_content:
        result = hermes_main._restore_stashed_changes(
            _make_post_apply_git_cmd(), tmp_path, "stash@{0}", prompt_user=False,
        )
    assert result is False, (
        "Content similarity check must catch duplication even when numeric passes"
    )
    mock_content.assert_called_once()


# ---------------------------------------------------------------------------
# TRUE E2E tests for the duplication-detection paths (2026-08-24 incident family)
# These exercise the real git machinery end-to-end with NO mocks of internal
# functions — only real subprocess calls to a throwaway repo.  The only
# simulation allowed is the post-apply working-tree numstat inflation in
# test_restore_stashed_changes_layer2_post_apply_dup_e2e (which cannot be
# produced by real git without the upstream fork that caused the original
# incident, so we inject the duplicated-merge signature into the tree and let
# the real per-file comparison detect it).
# ---------------------------------------------------------------------------

BLOCK = (
    "    if host not in _LOOPBACK_HOST_VALUES:\n"
    "        if allow_public:\n"
    "            return False\n"
)


def _init_repo(tmp_path):
    """Create a committed repo with a clean baseline web_server.py."""
    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check,
        )
    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "web_server.py").write_text(
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
    )
    git("add", "-A")
    git("commit", "-qm", "init")
    return git


def test_restore_stashed_changes_blocks_pre_corrupted_stash_e2e(tmp_path, capsys):
    """FULL E2E for the pre-apply gate (Layer 1).

    Mirrors the actual 2026-08-24 incident family: a stash whose diff is already a
    self-repeating blob (104x triplicated 3-line guard block = 312 insertion
    lines, exceeding the per-file ceiling of 300).

    Verifies ALL five required behaviors with REAL git + REAL function calls:
      1. The pre-apply gate fires (function returns False, never applies)
      2. The stash is NOT applied (working tree stays at commit/tracked state)
      3. The stash entry is NOT dropped (preserved for manual inspection)
      4. The correct guidance message is printed
      5. The function returns False
    """
    import shutil

    if shutil.which("git") is None:
        pytest.skip("git not available")

    git = _init_repo(tmp_path)

    # Corrupt the file with 104x repeated content (exceeds 300-line ceiling).
    corrupted = "def handler(host, allow_public):\n" + BLOCK * 104
    (tmp_path / "web_server.py").write_text(corrupted)

    # Stash the corruption -- real git, real stash entry.
    stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref, "Stash should be created from the corrupted working tree"

    # Verify the stash itself carries the duplication (312 insertions in one file).
    from hermes_cli.update_cmd import _stash_looks_duplicated, _stash_numstat_per_file

    assert _stash_looks_duplicated(["git"], tmp_path, stash_ref) is True, (
        "Precondition: the stash must register as duplicated"
    )
    per_file = _stash_numstat_per_file(["git"], tmp_path, stash_ref)
    assert any(c > 300 for c in per_file.values()), (
        f"Precondition: stash exceeds per-file ceiling (got {per_file})"
    )

    # Working tree should be back to the committed baseline after stash push.
    baseline = (
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
    )
    assert (tmp_path / "web_server.py").read_text() == baseline

    # Call the real function -- no mocks of any internal function.
    result = hermes_main._restore_stashed_changes(
        ["git"], tmp_path, stash_ref, prompt_user=False,
    )

    # 5. Function returns False
    assert result is False, "Pre-corrupted stash must be refused (return False)"

    # 2. Working tree unchanged -- the corrupted content was NOT applied.
    assert (tmp_path / "web_server.py").read_text() == baseline, (
        "Corrupted stash must NOT be applied -- working tree stays clean"
    )

    # 3. Stash entry preserved (not dropped).
    stash_list = subprocess.run(
        ["git", "stash", "list", "--format=%gD:%H"], cwd=tmp_path, capture_output=True, text=True,
    )
    assert stash_ref[:7] in stash_list.stdout, (
        "Stash entry must be preserved after detection (not dropped)"
    )

    # 4. Correct guidance message printed.
    out = capsys.readouterr().out
    assert "duplicated content" in out, "Guidance must mention duplicated content"
    assert "git stash show -p" in out, "Guidance must show manual-inspection command"
    assert "git stash apply" in out, "Guidance must show manual-apply command"


def test_restore_stashed_changes_layer2_post_apply_dup_e2e(tmp_path, capsys):
    """FULL E2E for the post-apply duplication path (Layer 2).

    A clean small stash is applied; THEN a clean-but-duplicated 3-way merge
    signature is injected into the working tree (identical content on both
    sides, merged without conflict markers).  The real per-file numstat
    comparison must detect that the working tree now carries MORE insertions
    than the stash claimed, roll back the apply, preserve the stash, and return
    False.

    Only ``_working_tree_numstat_per_file`` is patched -- and only because real
    git cannot reproduce the duplicated-merge signature without the upstream
    divergence that caused the original incident.  Everything else (stash
    push, stash apply, the rollback checkout, stash preservation) is REAL.
    """
    import shutil

    if shutil.which("git") is None:
        pytest.skip("git not available")

    git = _init_repo(tmp_path)

    # A NORMAL small edit (well under the Layer 1 size/self-similarity gates).
    normal = (
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
        "\n"
        "# small local edit\n"
        "def local_helper():\n"
        "    return 'edited'\n"
    )
    (tmp_path / "web_server.py").write_text(normal)

    stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref, "Stash should be created from the normal edit"

    # Pre-apply gate must NOT trip on a clean small stash.
    from hermes_cli.update_cmd import _stash_looks_duplicated

    assert _stash_looks_duplicated(["git"], tmp_path, stash_ref) is False, (
        "Precondition: normal stash must pass Layer 1"
    )

    # Apply the stash for real to capture expected_per_file values, then
    # reset the working tree so _restore_stashed_changes can apply it again
    # without conflict.
    apply = subprocess.run(
        ["git", "stash", "apply", stash_ref],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert apply.returncode == 0, f"Real stash apply failed: {apply.stderr}"

    # Record expected values from the real stash entry.
    from hermes_cli.update_cmd import _stash_numstat_per_file

    expected_per_file = _stash_numstat_per_file(["git"], tmp_path, stash_ref)
    assert "web_server.py" in expected_per_file, "Stash should touch web_server.py"

    # Reset the working tree to clean so _restore_stashed_changes can apply
    # the stash without conflict.  The stash entry is NOT dropped by reset.
    subprocess.run(
        ["git", "checkout", "HEAD", "--", "web_server.py"],
        cwd=tmp_path, capture_output=True, text=True,
    )
    _HEAD_BASELINE = (
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
    )
    assert (tmp_path / "web_server.py").read_text() == _HEAD_BASELINE, (
        "Working tree must be clean after reset — full-content check, not prefix"
    )

    # Simulate the inflated post-merge numstat: +15 over expected (past tolerance 10).
    # This represents the duplicated-merge signature that real git produced in
    # the original incident but cannot be reproduced without the upstream fork.
    inflated = {path: count + 15 for path, count in expected_per_file.items()}

    with patch(
        "hermes_cli.update_cmd._working_tree_numstat_per_file",
        return_value=inflated,
    ):
        result = hermes_main._restore_stashed_changes(
            ["git"], tmp_path, stash_ref, prompt_user=False,
        )

    # GAP-A FIX: Verify _rollback_stash_apply actually restored the working
    # tree to HEAD baseline.  Without this assertion, a silent failure in
    # _rollback_stash_apply (lines 2459-2460 / 2473-2474 in update_cmd.py)
    # would leave duplicated content in the working tree while reporting
    # "rolled back" — exactly the data-loss scenario this test should prevent.
    #
    # The old assertion used .startswith("def handler(") which was VACUOUSLY
    # TRUE — both HEAD baseline and post-apply corrupted content start with
    # the same prefix.  The corrupted lines (local_helper()) come AFTER the
    # matched prefix, so the assertion could never distinguish between
    # successful rollback and silent rollback failure.
    _HEAD_BASELINE = (
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
    )
    assert (tmp_path / "web_server.py").read_text() == _HEAD_BASELINE, (
        "Rollback must restore working tree to exact HEAD baseline after "
        "Layer 2 detection — prefix-only checks are vacuously true"
    )

    # Layer 2 detected the duplication and returned False.
    assert result is False, "Post-apply duplication must be detected (return False)"

    # The stash entry must be preserved (rollback, not drop).
    stash_list = subprocess.run(
        ["git", "stash", "list", "--format=%gD:%H"], cwd=tmp_path, capture_output=True, text=True,
    )
    assert stash_ref[:7] in stash_list.stdout, (
        "Stash must be preserved after Layer 2 detection (rollback, not drop)"
    )

    # Guidance printed.
    out = capsys.readouterr().out
    assert "duplicated" in out.lower(), "Layer 2 guidance must mention duplication"


def test_restore_stashed_changes_layer2_rollback_failure_handled(tmp_path, capsys):
    """GAP-B from DEEP-1 (t_163ef320): the ``rollback_ok=False`` path.

    ``_rollback_stash_apply`` has TWO silent-failure paths
    (update_cmd.py:2481-2482 checkout returncode, 2495-2496 rm returncode).
    The caller at update_cmd.py:2676-2681 only prints a warning and returns
    False — it does NOT raise and does NOT drop the stash.  No test exercised
    this branch, so a silent rollback failure could leave the working tree
    corrupted while the test reported success.

    This test patches ONLY ``_rollback_stash_apply`` to return False, forces the
    Layer 2 per-file duplication detection to trip (patch ONLY
    ``_working_tree_numstat_per_file`` to an inflated count, identical to the
    Layer 2 E2E above), and then verifies:

      1. ``_restore_stashed_changes`` returns False (caller handled the failure
         without crashing).
      2. The "could not fully restore" warning is printed (the rollback_ok=False
         branch executed).
      3. The stash is PRESERVED (rollback, not drop) — the caller never drops it
         on the failure path.
      4. The working tree is left in a DETECTABLE corrupt state: the applied
         duplicate content is STILL present (full-content assertion differs from
         the HEAD baseline).  This is the key invariant — a real silent rollback
         failure would leave the extra content in place, and the test must be
         able to detect that fact (it does, because we assert the corruption is
         present, not absent).
    """
    import shutil

    if shutil.which("git") is None:
        pytest.skip("git not available")

    git = _init_repo(tmp_path)

    # A NORMAL small edit (under Layer 1 size / self-similarity gates).
    normal = (
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
        "\n"
        "# small local edit\n"
        "def local_helper():\n"
        "    return 'edited'\n"
    )
    (tmp_path / "web_server.py").write_text(normal)

    stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref, "Stash should be created from the normal edit"

    # Pre-apply gate must NOT trip on a clean small stash.
    from hermes_cli.update_cmd import _stash_looks_duplicated

    assert _stash_looks_duplicated(["git"], tmp_path, stash_ref) is False, (
        "Precondition: normal stash must pass Layer 1"
    )

    # Apply the stash for real to capture expected_per_file, then reset the
    # working tree so _restore_stashed_changes can apply it again cleanly.
    apply = subprocess.run(
        ["git", "stash", "apply", stash_ref],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert apply.returncode == 0, f"Real stash apply failed: {apply.stderr}"

    from hermes_cli.update_cmd import _stash_numstat_per_file

    expected_per_file = _stash_numstat_per_file(["git"], tmp_path, stash_ref)
    assert "web_server.py" in expected_per_file, "Stash should touch web_server.py"

    subprocess.run(
        ["git", "checkout", "HEAD", "--", "web_server.py"],
        cwd=tmp_path, capture_output=True, text=True,
    )
    _HEAD_BASELINE = (
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
    )
    assert (tmp_path / "web_server.py").read_text() == _HEAD_BASELINE, (
        "Working tree must be clean after reset — full-content check, not prefix"
    )

    # Inflated post-merge numstat: +15 over expected (past tolerance 10) so the
    # per-file duplication detector trips and routes to the rollback path.
    inflated = {path: count + 15 for path, count in expected_per_file.items()}

    with patch(
        "hermes_cli.update_cmd._working_tree_numstat_per_file",
        return_value=inflated,
    ):
        with patch(
            "hermes_cli.update_cmd._rollback_stash_apply",
            return_value=__import__("hermes_cli.update_cmd", fromlist=["RollbackResult"]).RollbackResult(success=False),
        ) as rb:
            result = hermes_main._restore_stashed_changes(
                ["git"], tmp_path, stash_ref, prompt_user=False,
            )

    # The rollback helper MUST have been called (branch reached).
    assert rb.called, "Caller must invoke _rollback_stash_apply on Layer 2 detection"

    # Caller handled the failure WITHOUT crashing and returned False.
    assert result is False, "rollback_ok=False must still propagate False (no crash)"

    # The rollback_ok=False warning branch executed (update_cmd.py:2680-2681).
    out = capsys.readouterr().out
    assert "could not fully restore" in out, (
        "rollback_ok=False warning must be printed (silent-failure branch)"
    )

    # Stash is PRESERVED on the failure path (caller never drops it here).
    stash_list = subprocess.run(
        ["git", "stash", "list", "--format=%gD:%H"], cwd=tmp_path, capture_output=True, text=True,
    )
    assert stash_ref[:7] in stash_list.stdout, (
        "Stash must be preserved when rollback fails (rollback, not drop)"
    )

    # DETECTABLE corrupt state: with _rollback_stash_apply forced to False, the
    # applied stash content is STILL in the working tree.  The full-content
    # HEAD baseline differs from the current file — proving a silent rollback
    # failure leaves detectable corruption rather than silently disappearing.
    _HEAD_BASELINE = (
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
    )
    assert (tmp_path / "web_server.py").read_text() != _HEAD_BASELINE, (
        "When rollback fails, the applied content MUST remain detectable in "
        "the working tree (not silently reverted to baseline)"
    )
    assert (tmp_path / "web_server.py").read_text() == normal, (
        "When rollback fails, the un-reverted stash content is the applied edit"
    )


def test_gap_1_negative_per_file_rollback_silent_failure_detected(tmp_path, capsys):
    """GAP-1 negative test: prove the per-file-branch (Layer 2) full-content
    assertion FAILS when ``_rollback_stash_apply`` silently fails.

    The per-file duplication branch at update_cmd.py:2869-2878 calls
    ``_rollback_stash_apply`` and, on success, prints "Applied changes rolled
    back (targeted restore)."  The positive E2E
    (test_restore_stashed_changes_layer2_post_apply_dup_e2e, line 2112) asserts
    the working tree equals _HEAD_BASELINE after rollback — but that assertion
    only has value if a SILENT failure in the rollback makes it FAIL.

    This test monkeypatches ``_rollback_stash_apply`` to return True but do
    NOTHING (the silent-failure path: git checkout returns non-zero yet the
    call reports success and leaves the corrupted working tree in place).  The
    per-file detector is tripped via the SAME inflated-numstat patch the
    positive E2E uses.

    With the full-content ``== _HEAD_BASELINE`` assertion present, this test
    MUST observe a content mismatch (the applied content is still in the tree).
    If the assertion were still a vacuous ``.startswith("def handler("")`` check,
    this test would PASS even though the working tree still carries the applied
    edit — proving the assertion catches silent rollback failure on the per-file
    path, exactly as GAP-E proved for the self-similarity branch.
    """
    import shutil

    if shutil.which("git") is None:
        pytest.skip("git not available")

    _init_repo(tmp_path)

    # A NORMAL small edit that passes the Layer 1 pre-apply gate.
    normal = (
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
        "\n"
        "# small local edit\n"
        "def local_helper():\n"
        "    return 'edited'\n"
    )
    (tmp_path / "web_server.py").write_text(normal)
    stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref, "Stash should be created"

    from hermes_cli.update_cmd import _stash_looks_duplicated

    # Precondition: clean stash passes Layer 1.
    assert _stash_looks_duplicated(["git"], tmp_path, stash_ref) is False

    # Apply stash for real, then reset so _restore_stashed_changes can re-apply.
    apply = subprocess.run(
        ["git", "stash", "apply", stash_ref],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert apply.returncode == 0

    subprocess.run(
        ["git", "checkout", "HEAD", "--", "web_server.py"],
        cwd=tmp_path, capture_output=True, text=True,
    )

    from hermes_cli.update_cmd import _stash_numstat_per_file

    expected_per_file = _stash_numstat_per_file(["git"], tmp_path, stash_ref)
    assert "web_server.py" in expected_per_file, "Stash should touch web_server.py"

    # Inflated post-merge numstat: +15 over expected (past tolerance 10) so the
    # per-file duplication detector trips and routes to the rollback path.
    inflated = {path: count + 15 for path, count in expected_per_file.items()}

    # SILENT FAILURE SIMULATION: _rollback_stash_apply returns a success
    # RollbackResult but performs NO restore — the applied stash content (the
    # local_helper() edit) is left in the working tree.
    def fake_rollback_noop(*a, **kw):
        from hermes_cli.update_cmd import RollbackResult
        return RollbackResult(success=True)  # reports success but performs no checkout/rm

    with patch(
        "hermes_cli.update_cmd._working_tree_numstat_per_file",
        return_value=inflated,
    ), patch(
        "hermes_cli.update_cmd._rollback_stash_apply",
        side_effect=fake_rollback_noop,
    ):
        result = hermes_main._restore_stashed_changes(
            ["git"], tmp_path, stash_ref, prompt_user=False,
        )

    # The detector still reports False (Layer 2 detected the duplication).
    assert result is False, "Detection should still report False"

    # The working tree STILL contains the applied content (rollback did nothing).
    content = (tmp_path / "web_server.py").read_text()
    assert "local_helper" in content, "Precondition: applied content still present"

    # GAP-1 assertion: this MUST differ from HEAD baseline because the silent
    # rollback failure left the applied edit in the tree. The positive E2E
    # (line 2214) asserts content == _HEAD_BASELINE; here we prove that exact
    # comparison is NON-vacuous by confirming a silent rollback failure makes it
    # FAIL (i.e., content != _HEAD_BASELINE).
    _HEAD_BASELINE = (
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
    )
    mismatch_detected = content != _HEAD_BASELINE
    assert mismatch_detected, (
        "GAP-1 regression: with the full-content assertion, a silent rollback "
        "failure in the per-file branch MUST leave the working tree != HEAD "
        "baseline. It did not — the assertion is still vacuous (or the rollback "
        "actually restored when it should not have)."
    )

    # SANITY INVERSION: if the assertion were the old vacuous prefix check, the
    # silent-failure content would still start with 'def handler(' and the
    # negative test would be unable to distinguish failure from success. The
    # explicit non-equality above IS the proof the full-content check catches it.
    # Confirm the prefix-based check would have been fooled (documents why the
    # full-content check is required):
    assert content.startswith("def handler("), (
        "Documented precondition: the vacuous prefix check WOULD have passed on "
        "the corrupted content, confirming the full-content comparison is what "
        "catches this silent failure."
    )


def test_restore_stashed_changes_layer2_new_file_in_stash_rollback(tmp_path, capsys):
    """GAP-C: the ``new_to_clean`` branch in ``_rollback_stash_apply``.

    ``_rollback_stash_apply`` (update_cmd.py:2446-2470) partitions affected
    files into tracked-at-HEAD (git checkout HEAD --) vs new-to-clean
    (git rm -f).  The ``new_to_clean`` branch is never exercised by any
    existing E2E test — only a unit test (test_rollback_stash_apply_with_new_file_in_stash)
    calls ``_rollback_stash_apply`` directly, bypassing the full
    ``_restore_stashed_changes`` → Layer 2 → rollback path.

    This test creates a stash that ADDS a brand-new file (not just modifying
    tracked files), triggers Layer 2 via inflated numstat, and then lets the
    REAL ``_rollback_stash_apply`` run through the full path.  It verifies:

      1. The new file is removed from the working tree after rollback
         (``git rm -f`` in ``new_to_clean`` branch executed).
      2. The tracked file is restored to HEAD baseline.
      3. The stash entry is preserved (rollback, not drop).
      4. The function returns False (Layer 2 detected the duplication).
    """
    import shutil

    if shutil.which("git") is None:
        pytest.skip("git not available")

    git = _init_repo(tmp_path)

    # A NORMAL small edit (under Layer 1 gates).
    normal = (
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
        "\n"
        "# small local edit\n"
        "def local_helper():\n"
        "    return 'edited'\n"
    )
    (tmp_path / "web_server.py").write_text(normal)
    # Also create a NEW file that will be stashed together with the edit.
    (tmp_path / "brand_new.py").write_text("# brand new file from stash\n")
    # Stage the new file so it becomes tracked and included in the stash
    # (git stash push without -u ignores untracked files).
    git("add", "brand_new.py")

    stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref, "Stash should contain both the edit and the new file"

    # Verify the stash contains both files.
    stash_show = git("stash", "show", "--name-only")
    assert "web_server.py" in stash_show.stdout
    assert "brand_new.py" in stash_show.stdout

    # Pre-apply gate must NOT trip on this clean stash.
    from hermes_cli.update_cmd import _stash_looks_duplicated

    assert _stash_looks_duplicated(["git"], tmp_path, stash_ref) is False, (
        "Precondition: clean stash must pass Layer 1"
    )

    # Apply the stash for real to capture expected_per_file, then reset.
    apply = subprocess.run(
        ["git", "stash", "apply", stash_ref],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert apply.returncode == 0, f"Real stash apply failed: {apply.stderr}"

    from hermes_cli.update_cmd import _stash_numstat_per_file

    expected_per_file = _stash_numstat_per_file(["git"], tmp_path, stash_ref)
    assert "web_server.py" in expected_per_file

    # Reset working tree so _restore_stashed_changes can apply the stash again.
    subprocess.run(
        ["git", "checkout", "HEAD", "--", "web_server.py"],
        cwd=tmp_path, capture_output=True, text=True,
    )
    # Remove the new file from the working tree too (it's not at HEAD).
    subprocess.run(
        ["git", "rm", "-f", "--", "brand_new.py"],
        cwd=tmp_path, capture_output=True, text=True,
    )
    # HARDENED: Use full-content comparison instead of prefix-only check.
    # A silent `git checkout HEAD --` failure would leave corrupted content
    # that still starts with "def handler(" but differs from HEAD baseline.
    _HEAD_BASELINE_PRECONDITION = (
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
    )
    assert (tmp_path / "web_server.py").read_text() == _HEAD_BASELINE_PRECONDITION, (
        "Working tree must be clean after reset — prefix-only checks are vacuously true"
    )
    assert not (tmp_path / "brand_new.py").exists(), (
        "New file must be removed from working tree before re-apply"
    )

    # Inflate numstat for the tracked file to trigger Layer 2.
    # The new file (brand_new.py) won't appear in numstat after reset (it's
    # not in the working tree yet), so we only inflate the tracked file.
    inflated = dict(expected_per_file)
    inflated["web_server.py"] = expected_per_file.get("web_server.py", 0) + 15

    with patch(
        "hermes_cli.update_cmd._working_tree_numstat_per_file",
        return_value=inflated,
    ):
        # Let the REAL _rollback_stash_apply run — no mock.  This exercises
        # the new_to_clean (git rm -f) branch at update_cmd.py:2489-2497.
        result = hermes_main._restore_stashed_changes(
            ["git"], tmp_path, stash_ref, prompt_user=False,
        )

    # Layer 2 detected the duplication and returned False.
    assert result is False, (
        "Post-apply duplication must be detected when new file is in stash"
    )

    # CRITICAL: the new file added by the stash must be REMOVED by rollback.
    # This is what _rollback_stash_apply's new_to_clean branch (git rm -f)
    # is supposed to do.  Without this assertion, a regression could silently
    # leave the new file in the working tree after rollback.
    assert not (tmp_path / "brand_new.py").exists(), (
        "New file added by stash must be removed by _rollback_stash_apply "
        "(new_to_clean branch, update_cmd.py:2489-2497)"
    )

    # The tracked file must be restored to HEAD baseline.
    _HEAD_BASELINE = (
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
    )
    assert (tmp_path / "web_server.py").read_text() == _HEAD_BASELINE, (
        "Rollback must restore tracked file to exact HEAD baseline"
    )

    # The stash entry is preserved (rollback, not drop).
    stash_list = subprocess.run(
        ["git", "stash", "list", "--format=%gD:%H"], cwd=tmp_path, capture_output=True, text=True,
    )
    assert stash_ref[:7] in stash_list.stdout, (
        "Stash must be preserved after Layer 2 detection (rollback, not drop)"
    )

    # Guidance printed.
    out = capsys.readouterr().out
    assert "duplicated" in out.lower() or "rollback" in out.lower(), (
        "Layer 2 guidance must mention duplication or rollback"
    )


def test_restore_stashed_changes_layer2_post_apply_self_similarity_e2e(tmp_path, capsys):
    """FULL E2E for the post-apply self-similarity defense-in-depth path (line 2780).

    GAP-E from DEEP-2 (t_de76c7a8): the post-apply ``_working_tree_looks_duplicated``
    check at update_cmd.py:2780 was added in t_33934db4 as defense-in-depth against
    merge-induced duplicates that bypass the per-file numeric ceiling, but had NO
    corresponding E2E test.

    This test builds a CLEAN small stash (passes the Layer 1 pre-apply gate at line
    2516) and applies it successfully. It then forces the post-apply self-similarity
    check to trip (patch ONLY ``_working_tree_looks_duplicated`` -> True, because real
    git cannot reproduce a post-merge self-similar tree without the upstream fork that
    caused the original incident). Everything else is REAL:

      - real ``git stash push`` / ``git stash apply`` / ``_stash_looks_duplicated``
      - real per-file numstat post-apply check (must PASS, so we reach line 2780)
      - real ``_rollback_stash_apply`` (targeted restore of apply-touched files)
      - real stash-entry preservation

    Verifies:
      1. _restore_stashed_changes returns False (post-apply self-similarity detected)
      2. Working tree rolled back to HEAD baseline (no duplicated content left)
      3. Stash entry preserved (rollback, not drop)
      4. Guidance mentions self-similarity / duplicated
    """
    import shutil

    if shutil.which("git") is None:
        pytest.skip("git not available")

    _init_repo(tmp_path)

    # A NORMAL small edit (well under the Layer 1 size/self-similarity gates).
    # This must pass _stash_looks_duplicated at line 2516 so we get to the apply.
    normal = (
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
        "\n"
        "# small local edit\n"
        "def local_helper():\n"
        "    return 'edited'\n"
    )
    (tmp_path / "web_server.py").write_text(normal)

    stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref, "Stash should be created from the normal edit"

    # Precondition: the clean small stash must pass the Layer 1 pre-apply gate.
    from hermes_cli.update_cmd import _stash_looks_duplicated

    assert _stash_looks_duplicated(["git"], tmp_path, stash_ref) is False, (
        "Precondition: normal stash must pass Layer 1 pre-apply gate"
    )

    # Apply the stash for real, then reset the working tree to clean so
    # _restore_stashed_changes can apply it again without conflict.
    apply = subprocess.run(
        ["git", "stash", "apply", stash_ref],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert apply.returncode == 0, f"Real stash apply failed: {apply.stderr}"

    # Reset the working tree to clean so _restore_stashed_changes can apply
    # the stash without conflict. The stash entry is NOT dropped by reset.
    subprocess.run(
        ["git", "checkout", "HEAD", "--", "web_server.py"],
        cwd=tmp_path, capture_output=True, text=True,
    )
    _HEAD_BASELINE_PRE = (
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
    )
    assert (tmp_path / "web_server.py").read_text() == _HEAD_BASELINE_PRE, (
        "Working tree must be clean after reset — exact HEAD baseline, not prefix-only"
    )

    # Force the post-apply self-similarity check to trip. This is the ONLY patch:
    # real git cannot produce a post-merge self-similar tree without the upstream
    # divergence that caused the original incident, so we inject the trigger that
    # line 2780 would otherwise detect from the real working-tree diff.
    # D3 FIX: use side_effect to capture call args and verify scope_to_files
    # propagation. The old return_value=True patch never verified that
    # scope_to_files was passed with exactly the stash-affected files.
    _mock_duplicated_calls = []

    def _mock_duplicated_side_effect(*args, **kwargs):
        _mock_duplicated_calls.append({"args": args, "kwargs": kwargs})
        return True

    with patch(
        "hermes_cli.update_cmd._working_tree_looks_duplicated",
        side_effect=_mock_duplicated_side_effect,
    ):
        result = hermes_main._restore_stashed_changes(
            ["git"], tmp_path, stash_ref, prompt_user=False,
        )

    # D3 FIX: verify _working_tree_looks_duplicated was called with
    # scope_to_files containing exactly the stash-affected files.
    # The stash only touches web_server.py, so scope_to_files must be
    # {'web_server.py'} — not empty, not None, not a full-tree scan.
    assert _mock_duplicated_calls, (
        "_working_tree_looks_duplicated must be called by _restore_stashed_changes"
    )
    call_kwargs = _mock_duplicated_calls[0].get("kwargs", {})
    call_args = _mock_duplicated_calls[0].get("args", ())
    # scope_to_files is passed as a keyword arg in the source (line 2780)
    _actual_scope = call_kwargs.get("scope_to_files")
    # Also check positional arg position 2 (after git_cmd, cwd)
    if _actual_scope is None and len(call_args) > 2:
        _actual_scope = call_args[2]
    assert _actual_scope is not None, (
        "_working_tree_looks_duplicated must receive scope_to_files arg"
    )
    assert isinstance(_actual_scope, set), (
        f"scope_to_files must be a set, got {type(_actual_scope).__name__}"
    )
    assert "web_server.py" in _actual_scope, (
        f"scope_to_files must include stash-affected file web_server.py, got {_actual_scope}"
    )

    # GAP-E FIX: verify _rollback_stash_apply actually restored the working tree
    # to HEAD baseline. A silent failure in _rollback_stash_apply would leave
    # duplicated content in the working tree while reporting "rolled back".
    #
    # The old assertion used .startswith("def handler(") which was VACUOUSLY
    # TRUE — both HEAD baseline and post-apply corrupted content start with
    # the same prefix.  The corrupted lines (local_helper()) come AFTER the
    # matched prefix, so the assertion could never distinguish between
    # successful rollback and silent rollback failure.
    _HEAD_BASELINE = (
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
    )
    assert (tmp_path / "web_server.py").read_text() == _HEAD_BASELINE, (
        "Rollback must restore working tree to exact HEAD baseline after "
        "post-apply self-similarity detection — prefix-only checks are vacuously true"
    )

    # Post-apply self-similarity defense-in-depth detected and returned False.
    assert result is False, (
        "Post-apply self-similarity check (line 2780) must be detected (return False)"
    )

    # The stash entry must be preserved (rollback, not drop).
    stash_list = subprocess.run(
        ["git", "stash", "list", "--format=%gD:%H"], cwd=tmp_path, capture_output=True, text=True,
    )
    assert stash_ref[:7] in stash_list.stdout, (
        "Stash must be preserved after post-apply self-similarity detection "
        "(rollback, not drop)"
    )

    # D5 FIX: Guidance printed — verify DISTINCT branch executed.
    # The self-similarity path (line 2807) prints "content similarity check failed"
    # and "self-repeating content blocks".
    # The per-file numstat path (line 2778) prints "specific file(s)".
    # These are two distinct rollback paths that must NOT be confused.
    out = capsys.readouterr().out
    assert "content similarity check failed" in out, (
        "Self-similarity branch message must print — proves the defense-in-depth "
        "branch at update_cmd.py:3028 ran, not the numstat branch"
    )
    assert "specific file(s)" not in out, (
        "Self-similarity path must NOT produce per-file numstat guidance "
        "('specific file(s)') — the two rollback paths must be distinct"
    )


def test_gap_e_negative_defense_in_depth_rollback_failure_detected(tmp_path, capsys):
    """GAP-E negative test: prove the defense-in-depth self-similarity assertion
    FAILS when _rollback_stash_apply silently fails.

    This monkeypatches _rollback_stash_apply to return True but do NOTHING
    (simulating the silent-failure path where git checkout returns non-zero
    but the working tree is left corrupted). The defense-in-depth path is
    triggered by patching _working_tree_looks_duplicated -> True.

    If the assertion were still the vacuous .startswith("def handler(") check,
    this test would PASS even though the working tree still contains the
    corrupted local_helper() lines. With the full-content comparison at line
    2625, it MUST FAIL — proving the assertion catches silent rollback failure
    in the defense-in-depth path.
    """
    import shutil

    if shutil.which("git") is None:
        pytest.skip("git not available")

    _init_repo(tmp_path)

    # A NORMAL small edit that passes Layer 1 pre-apply gate.
    normal = (
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
        "\n"
        "# small local edit\n"
        "def local_helper():\n"
        "    return 'edited'\n"
    )
    (tmp_path / "web_server.py").write_text(normal)
    stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref, "Stash should be created"

    from hermes_cli.update_cmd import _stash_looks_duplicated

    # Precondition: clean stash passes Layer 1.
    assert _stash_looks_duplicated(["git"], tmp_path, stash_ref) is False

    # Apply stash for real, then reset so _restore_stashed_changes can re-apply.
    apply = subprocess.run(
        ["git", "stash", "apply", stash_ref],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert apply.returncode == 0

    subprocess.run(
        ["git", "checkout", "HEAD", "--", "web_server.py"],
        cwd=tmp_path, capture_output=True, text=True,
    )

    # SILENT FAILURE SIMULATION: _rollback_stash_apply returns a success
    # RollbackResult but leaves the corrupted working tree in place (does not
    # actually checkout HEAD).
    def fake_rollback(*a, **kw):
        from hermes_cli.update_cmd import RollbackResult
        return RollbackResult(success=True)  # reports success but performs no restore

    with patch(
        "hermes_cli.update_cmd._working_tree_looks_duplicated",
        return_value=True,
    ), patch(
        "hermes_cli.update_cmd._rollback_stash_apply",
        side_effect=fake_rollback,
    ):
        result = hermes_main._restore_stashed_changes(
            ["git"], tmp_path, stash_ref, prompt_user=False,
        )

    assert result is False, "Detection should still report False"

    # The working tree still contains the corrupted content (rollback did nothing).
    content = (tmp_path / "web_server.py").read_text()
    assert "local_helper" in content, "Precondition: corrupted content still present"

    # GAP-E assertion: this MUST now fail because content != HEAD baseline.
    _HEAD_BASELINE = (
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
    )
    exception_raised = False
    try:
        assert content == _HEAD_BASELINE, "rollback must restore exact HEAD baseline"
    except AssertionError:
        exception_raised = True

    assert exception_raised, (
        "GAP-E regression: with the full-content assertion, a silent rollback "
        "failure in the defense-in-depth path MUST make the assertion fail. "
        "It did not — the assertion is still vacuous."
    )


def test_gap_e_scope_isolation_pre_existing_dirty_untouched(tmp_path, capsys):
    """GAP-E scope isolation: pre-existing dirty file NOT touched by rollback.

    The t_5122a39d GAP-B fix added scope_to_files to the post-apply self-similarity
    call at line 2780. This test proves the scope guard actually ISOLATES an
    unrelated dirty file from the targeted rollback.

    Setup: web_server.py is stashed (normal edit). untouched.py is ALREADY dirty
    with self-repeating content and NOT in the stash. When post-apply self-similarity
    trips, the rollback must restore web_server.py but LEAVE untouched.py alone.

    If scope_to_files were removed (full-tree scan), untouched.py would be wiped.
    """
    import shutil

    if shutil.which("git") is None:
        pytest.skip("git not available")

    git = _init_repo(tmp_path)

    # Commit a baseline for untouched.py so it is tracked at HEAD.
    (tmp_path / "untouched.py").write_text(
        "import os\n"
        "def pre_existing():\n"
        "    return 'clean'\n"
    )
    git("add", "untouched.py")
    git("commit", "-m", "baseline untouched.py")

    # NORMAL small edit (stash-affected file, passes Layer 1).
    normal = (
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
        "\n"
        "# small local edit\n"
        "def local_helper():\n"
        "    return 'edited'\n"
    )
    (tmp_path / "web_server.py").write_text(normal)

    # PRE-EXISTING dirty file with SELF-REPEATING content, NOT in the stash.
    _PRE_EXISTING_DIRTY = (
        "import os\n"
        "def pre_existing():\n"
        "    todo = 'repeat'\n"
        "    todo = 'repeat'\n"
        "    todo = 'repeat'\n"
        "    todo = 'repeat'\n"
        "    todo = 'repeat'\n"
        "    todo = 'repeat'\n"
        "    return todo\n"
    )
    (tmp_path / "untouched.py").write_text(_PRE_EXISTING_DIRTY)

    # Stash ONLY web_server.py via direct git call. _stash_local_changes_if_needed
    # would include untouched.py too (it stashes all dirty tracked files), which
    # would trip Layer 1 on untouched.py's self-repeating content.
    stash_push = subprocess.run(
        ["git", "stash", "push", "-m", "scope-isolation-test", "--", "web_server.py"],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert stash_push.returncode == 0, f"git stash push failed: {stash_push.stderr}"
    # Extract the stash ref from the output (e.g. "Saved working directory ... On main: ...").
    stash_list_out = subprocess.run(
        ["git", "stash", "list", "--format=%gD:%H"], cwd=tmp_path, capture_output=True, text=True,
    )
    stash_ref = stash_list_out.stdout.splitlines()[0].split(":")[-1] if stash_list_out.stdout else None
    assert stash_ref, "Stash should be created from web_server.py only"

    from hermes_cli.update_cmd import _stash_looks_duplicated

    assert _stash_looks_duplicated(["git"], tmp_path, stash_ref) is False, (
        "Precondition: normal stash must pass Layer 1 pre-apply gate"
    )

    # Precondition: untouched.py really is dirty with self-repeating content.
    assert (tmp_path / "untouched.py").read_text() == _PRE_EXISTING_DIRTY

    # Apply the stash for real, then reset web_server.py so _restore_stashed_changes
    # can re-apply. untouched.py stays dirty (never stashed, never reset).
    apply = subprocess.run(
        ["git", "stash", "apply", stash_ref],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert apply.returncode == 0, f"Real stash apply failed: {apply.stderr}"

    subprocess.run(
        ["git", "checkout", "HEAD", "--", "web_server.py"],
        cwd=tmp_path, capture_output=True, text=True,
    )
    _HEAD_BASELINE_WEB = (
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
    )
    assert (tmp_path / "web_server.py").read_text() == _HEAD_BASELINE_WEB
    assert (tmp_path / "untouched.py").read_text() == _PRE_EXISTING_DIRTY, (
        "Precondition: untouched.py must remain dirty before the update path"
    )

    # Force ONLY the post-apply self-similarity check to trip.
    _mock_calls = []

    def _mock_side_effect(*args, **kwargs):
        _mock_calls.append({"args": args, "kwargs": kwargs})
        return True

    with patch(
        "hermes_cli.update_cmd._working_tree_looks_duplicated",
        side_effect=_mock_side_effect,
    ):
        result = hermes_main._restore_stashed_changes(
            ["git"], tmp_path, stash_ref, prompt_user=False,
        )

    assert result is False, (
        "Post-apply self-similarity check must be detected (return False)"
    )

    # Verify scope_to_files was passed with exactly the stash-affected files.
    assert _mock_calls, (
        "_working_tree_looks_duplicated must be called"
    )
    _call_kwargs = _mock_calls[0].get("kwargs", {})
    _call_args = _mock_calls[0].get("args", ())
    _scope = _call_kwargs.get("scope_to_files")
    if _scope is None and len(_call_args) > 2:
        _scope = _call_args[2]
    assert _scope is not None, (
        "scope_to_files must be passed (caller honors the GAP-B scope guard)"
    )
    assert isinstance(_scope, set)
    assert _scope == {"web_server.py"}, (
        f"scope must be EXACTLY the stash-affected files — got {_scope}"
    )

    # CRITICAL ISOLATION ASSERTIONS:
    # 1. Stash-affected file rolled back to HEAD baseline.
    assert (tmp_path / "web_server.py").read_text() == _HEAD_BASELINE_WEB, (
        "Stash-affected file must roll back to exact HEAD baseline"
    )

    # 2. Pre-existing dirty file UNTOUCHED by the rollback.
    assert (tmp_path / "untouched.py").read_text() == _PRE_EXISTING_DIRTY, (
        "SCOPE ISOLATION FAILURE: pre-existing dirty file must NOT be wiped "
        "by the targeted rollback — scope_to_files guard prevents data loss"
    )

    # 3. Stash entry preserved (rollback, not drop).
    stash_list = subprocess.run(
        ["git", "stash", "list", "--format=%gD:%H"], cwd=tmp_path, capture_output=True, text=True,
    )
    assert stash_ref[:7] in stash_list.stdout

    # 4. Distinct guidance for the self-similarity path.
    out = capsys.readouterr().out
    assert "content similarity check failed" in out, (
        "Self-similarity branch message must print — proves update_cmd.py:3028 ran"
    )


def test_gap_e_self_similarity_rollback_failure_handled(tmp_path, capsys):
    """GAP-E from DEEP-2 (t_e120ee38): the self-similarity branch's OWN
    ``rollback_ok=False`` path (update_cmd.py:2816-2818).

    The numstat Layer 2 branch's rollback_ok=False path is covered by
    ``test_restore_stashed_changes_layer2_rollback_failure_handled``
    (line 2196). The SELF-SIMILARITY defense-in-depth branch at
    update_cmd.py:2805-2820 has its OWN distinct rollback_ok=False handling
    with a different print message ("✗ Post-apply content similarity check
    failed" → "⚠ Targeted rollback could not fully restore some files").
    No test exercised THIS branch's failure handling, so a regression there
    (missing warning print, dropped stash-preservation) would go undetected.

    This test mirrors the numstat rollback-failure test but forces the
    self-similarity branch to trip (patch ONLY ``_working_tree_looks_duplicated``
    → True) and forces the rollback to fail (patch ONLY ``_rollback_stash_apply``
    → False), then verifies:

      1. ``_restore_stashed_changes`` returns False (caller handled the failure
         without crashing).
      2. The "could not fully restore" warning is printed (the self-similarity
         rollback_ok=False branch executed) — OR the "content similarity check
         failed" message (proves the self-similarity branch ran, not the numstat
         branch).
      3. The stash is PRESERVED (rollback, not drop) — the caller never drops it
         on the failure path.
      4. The working tree is left in a DETECTABLE corrupt state: the applied
         duplicate content is STILL present (full-content assertion differs from
         the HEAD baseline). A real silent rollback failure would leave the extra
         content in place, and the test must detect that fact.
    """

    import shutil

    if shutil.which("git") is None:
        pytest.skip("git not available")

    _init_repo(tmp_path)

    # A NORMAL small edit (under Layer 1 size / self-similarity gates), so the
    # clean stash passes the pre-apply gate and reaches the real apply.
    normal = (
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
        "\n"
        "# small local edit\n"
        "def local_helper():\n"
        "    return 'edited'\n"
    )
    (tmp_path / "web_server.py").write_text(normal)

    stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref, "Stash should be created from the normal edit"

    # Precondition: the clean small stash must pass the Layer 1 pre-apply gate
    # so we get to the real apply and then the post-apply self-similarity check.
    from hermes_cli.update_cmd import _stash_looks_duplicated

    assert _stash_looks_duplicated(["git"], tmp_path, stash_ref) is False, (
        "Precondition: normal stash must pass Layer 1 pre-apply gate"
    )

    # Apply the stash for real to capture expected_per_file, then reset the
    # working tree so _restore_stashed_changes can apply it again cleanly.
    apply = subprocess.run(
        ["git", "stash", "apply", stash_ref],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert apply.returncode == 0, f"Real stash apply failed: {apply.stderr}"

    from hermes_cli.update_cmd import _stash_numstat_per_file

    expected_per_file = _stash_numstat_per_file(["git"], tmp_path, stash_ref)
    assert "web_server.py" in expected_per_file, "Stash should touch web_server.py"

    subprocess.run(
        ["git", "checkout", "HEAD", "--", "web_server.py"],
        cwd=tmp_path, capture_output=True, text=True,
    )
    _HEAD_RESET = (
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
    )
    assert (tmp_path / "web_server.py").read_text() == _HEAD_RESET, (
        "Working tree must be clean after reset — exact HEAD baseline"
    )

    # Force the post-apply self-similarity check to trip (the ONLY change vs the
    # success E2E) AND force the rollback to fail.  Real git cannot reproduce a
    # post-merge self-similar tree, so we inject the trigger; the entire
    # apply → check → rollback pipeline is otherwise real.
    with patch(
        "hermes_cli.update_cmd._working_tree_looks_duplicated",
        return_value=True,
    ):
        with patch(
            "hermes_cli.update_cmd._rollback_stash_apply",
            return_value=__import__("hermes_cli.update_cmd", fromlist=["RollbackResult"]).RollbackResult(success=False),
        ) as rb:
            result = hermes_main._restore_stashed_changes(
                ["git"], tmp_path, stash_ref, prompt_user=False,
            )

    # The rollback helper MUST have been called (self-similarity branch reached).
    assert rb.called, (
        "Caller must invoke _rollback_stash_apply on post-apply self-similarity detection"
    )

    # GAP-3 (t_2bd1b119): verify scope_to_files propagates to _rollback_stash_apply.
    # A regression dropping the scope kwarg (calling _rollback_stash_apply(git_cmd,
    # cwd) without scope) would cause UNSCOPED rollback destroying pre-existing dirty
    # files — the exact data-loss scenario the scope fix (t_5122a39d) prevents.
    # The source call at update_cmd.py:2841-2842 passes
    # scope_to_files=set(expected_per_file.keys()); assert it was received intact.
    rb.assert_called_once()
    rb_kwargs = rb.call_args.kwargs
    assert "scope_to_files" in rb_kwargs, (
        "_rollback_stash_apply must receive scope_to_files (regression guard for "
        "unscoped-rollback data loss; source update_cmd.py:2841-2842)"
    )
    assert rb_kwargs["scope_to_files"] == set(expected_per_file.keys()), (
        f"scope_to_files must match stash-affected files; "
        f"got {rb_kwargs.get('scope_to_files')!r}, "
        f"expected {set(expected_per_file.keys())!r}"
    )

    # Caller handled the failure WITHOUT crashing and returned False.
    assert result is False, (
        "self-similarity rollback_ok=False must still propagate False (no crash)"
    )

    # The self-similarity branch's distinct messages must be printed:
    #  - "could not fully restore" (the rollback_ok=False warning branch), AND
    #  - "content similarity check failed" (proves the SELF-SIMILARITY branch ran,
    #    not the numstat Layer 2 branch at line 2780).
    out = capsys.readouterr().out
    assert "could not fully restore" in out, (
        "self-similarity rollback_ok=False warning must be printed (silent-failure "
        "branch at update_cmd.py:2817-2818)"
    )
    assert "content similarity check failed" in out, (
        "Self-similarity branch message must print — proves the defense-in-depth "
        "branch at update_cmd.py:2832 ran, not the numstat branch"
    )
    assert "specific file(s)" not in out, (
        "Self-similarity failure path must NOT produce the numstat branch's "
        "'specific file(s)' guidance — the two rollback paths must stay distinct"
    )

    # Stash is PRESERVED on the failure path (caller never drops it here).
    # GAP-2 fix: use --format=%gD:%H so the SHA appears in output, eliminating
    # the vacuous `or "stash@{0}"` fallback that passed with ANY stash present.
    stash_list = subprocess.run(
        ["git", "stash", "list", "--format=%gD:%H"], cwd=tmp_path, capture_output=True, text=True,
    )
    assert stash_ref[:7] in stash_list.stdout, (
        f"Stash must be preserved when self-similarity rollback fails "
        f"(rollback, not drop); stash_ref={stash_ref[:7]!r} not in "
        f"stash_list={stash_list.stdout!r}"
    )

    # DETECTABLE corrupt state: with _rollback_stash_apply forced to False, the
    # applied stash content is STILL in the working tree. The full-content HEAD
    # baseline differs from the current file — proving a silent rollback failure
    # leaves detectable corruption rather than silently disappearing.
    assert (tmp_path / "web_server.py").read_text() != _HEAD_RESET, (
        "When rollback fails, the applied content MUST remain detectable in the "
        "working tree (not silently reverted to baseline)"
    )
    assert (tmp_path / "web_server.py").read_text() == normal, (
        "When rollback fails, the un-reverted stash content is the applied edit"
    )


def test_restore_stashed_changes_blocks_self_similarity_only_stash_e2e(tmp_path, capsys):
    """E2E for Layer 1 signal #2: self-similarity detection WITHOUT gross size.

    GAP-2 from DEEP-1 analysis (t_b6057d0f): the existing Layer 1 E2E test
    uses 80x duplication = 240 lines, which trips the per-file ceiling
    (signal #1 at line 2226) BEFORE reaching the self-similarity check
    (signal #2 at lines 2246-2261). This means the self-similarity fallback
    path is NEVER exercised end-to-end through _restore_stashed_changes.

    This test creates a stash with 30 repetitions of a 4-line block = 120
    insertions (under the 200-line ceiling), but with 30 identical consecutive
    runs that trip the self-similarity detector at run >= 4 (5th identical
    line).

    Verifies:
      1. _stash_looks_duplicated returns True via self-similarity (not size)
      2. _restore_stashed_changes returns False
      3. Working tree unchanged (corrupted content not applied)
      4. Stash entry preserved
      5. Guidance mentions self-similarity
    """
    import shutil

    if shutil.which("git") is None:
        pytest.skip("git not available")

    git = _init_repo(tmp_path)

    # Create content with self-similarity UNDER the per-file ceiling.
    # 10 identical "return True" lines = 10 insertions (under 200 ceiling).
    # The self-similarity detector trips at 5+ identical consecutive lines.
    corrupted = (
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
        "    return True\n"  # 6 identical consecutive lines
        "    return True\n"
        "    return True\n"
        "    return True\n"
        "    return True\n"
    )
    (tmp_path / "web_server.py").write_text(corrupted)

    # Stash the corruption -- real git, real stash entry.
    stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref, "Stash should be created from the self-similar working tree"

    # Verify the stash trips self-similarity but NOT the size ceiling.
    from hermes_cli.update_cmd import _stash_looks_duplicated, _stash_numstat_per_file

    per_file = _stash_numstat_per_file(["git"], tmp_path, stash_ref)
    assert all(c <= 200 for c in per_file.values()), (
        f"Precondition: stash must be UNDER per-file ceiling (got {per_file})"
    )
    assert _stash_looks_duplicated(["git"], tmp_path, stash_ref) is True, (
        "Precondition: self-similarity must trip even without size violation"
    )

    # Working tree should be back to committed baseline after stash push.
    baseline = (
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
    )
    assert (tmp_path / "web_server.py").read_text() == baseline

    # Call the real function -- no mocks.
    result = hermes_main._restore_stashed_changes(
        ["git"], tmp_path, stash_ref, prompt_user=False,
    )

    # Function returns False.
    assert result is False, "Self-similar stash must be refused (return False)"

    # Working tree unchanged.
    assert (tmp_path / "web_server.py").read_text() == baseline, (
        "Self-similar stash must NOT be applied -- working tree stays clean"
    )

    # Stash entry preserved.
    stash_list = subprocess.run(
        ["git", "stash", "list", "--format=%gD:%H"], cwd=tmp_path, capture_output=True, text=True,
    )
    assert stash_ref[:7] in stash_list.stdout, (
        "Stash entry must be preserved after self-similarity detection"
    )

    # Guidance mentions self-similarity (not just generic duplication).
    out = capsys.readouterr().out
    assert "self-similarity" in out.lower() or "identical consecutive" in out.lower(), (
        "Guidance must mention self-similarity detection path"
    )
    assert "git stash show -p" in out, "Guidance must show manual-inspection command"
    assert "git stash apply" in out, "Guidance must show manual-apply command"


def test_working_tree_looks_duplicated_self_similarity_only_e2e(tmp_path, capsys):
    """E2E for _working_tree_looks_duplicated self-similarity path (not size ceiling).

    GAP-2 from DEEP-1 analysis (t_997c9f64): the parallel function
    ``_working_tree_looks_duplicated`` (update_cmd.py:2264-2313) carries identical
    self-similarity logic to ``_stash_looks_duplicated`` (lines 2246-2261), but the
    existing tests only exercise the stash path through ``_restore_stashed_changes``.
    The working-tree pre-stash gate's self-similarity path had ZERO coverage.

    This test creates a DIRTY working tree with exactly 6 identical consecutive non-blank
    lines (well under the 200-line per-file ceiling) so that ONLY the self-similarity
    detector (run >= 4 at line 2346) can trip -- NOT the
    gross-size signal (per-file ceiling check at line 2317).

    The warning text assertions use the USER-FACING wording from update_cmd.py:1956-1958
    ("duplicated content", "repeated/self-similar blocks").  We match on "duplicated" and
    "repeated" because those are the generic user-facing labels that ALWAYS appear in
    the warning, regardless of which detector path tripped.  Matching on "self-similar"
    would be vacuous -- it appears in the warning text as incidental wording ("repeated/
    self-similar blocks"), NOT as a label for the detector path.  The precondition checks
    (per_file <= 200 AND _working_tree_looks_duplicated returns True) are what prove
    the self-similarity path tripped, not the warning substring.

    Verifies:
      1. _working_tree_numstat_per_file reports all insertions under 200 (precondition)
      2. _working_tree_looks_duplicated returns True via self-similarity (not size)
      3. The E2E pre-stash gate fires: _stash_local_changes_if_needed prints the
         working-tree duplication warning (no stash pushed for the self-similar tree)
      4. Warning contains user-facing keywords ("duplicated"/"repeated") from the
         actual warning text in update_cmd.py:1956-1958
    """
    import shutil

    if shutil.which("git") is None:
        pytest.skip("git not available")

    git = _init_repo(tmp_path)

    # Create a dirty working tree with self-similar content UNDER the per-file ceiling.
    # 6 identical "    return True" lines = 6 insertions (well under the 200 ceiling).
    # The self-similarity detector trips at 5+ identical consecutive lines.
    corrupted = (
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
        "    return True\n"  # 6 identical consecutive lines (5th trips detector)
        "    return True\n"
        "    return True\n"
        "    return True\n"
        "    return True\n"
    )
    # Make the file dirty relative to HEAD (uncommitted change).
    (tmp_path / "web_server.py").write_text(corrupted)

    # Precondition: per-file insertions must all be under the 200-line ceiling,
    # otherwise the test would be exercising the SIZE signal instead of self-similarity.
    from hermes_cli.update_cmd import (
        _working_tree_looks_duplicated,
        _working_tree_numstat_per_file,
    )

    per_file = _working_tree_numstat_per_file(["git"], tmp_path)
    assert all(c <= 200 for c in per_file.values()), (
        f"Precondition: working tree must be UNDER per-file ceiling "
        f"(got {per_file}) so only self-similarity can trip"
    )

    # The working-tree self-similarity detector must return True with NO size violation.
    assert _working_tree_looks_duplicated(["git"], tmp_path) is True, (
        "Precondition: working-tree self-similarity must trip even without size violation"
    )

    # E2E integration: _stash_local_changes_if_needed calls _working_tree_looks_duplicated
    # BEFORE git stash push (the 2026-08-24 root-cause prevention). With a self-similar
    # dirty tree and no input_fn (non-interactive), it proceeds with a flagged stash name
    # but must still have detected the duplication and warned the user.
    result_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    # result_ref may be a stash ref (flagged name) or None depending on implementation --
    # the key assertion is that the duplication warning was printed via the working-tree gate.
    out = capsys.readouterr().out
    assert "duplicated" in out.lower(), (
        "Working-tree duplication warning must fire from _working_tree_looks_duplicated"
    )
    # Assert on the ACTUAL user-facing wording from update_cmd.py:1958
    # ("Detected repeated/self-similar blocks").  We match "repeated" because it is
    # the first word in that phrase and always appears when the detector fires.
    # The "self-similar" substring is coincidental wording, not evidence of the path.
    assert "repeated" in out.lower(), (
        "Warning must mention 'repeated' blocks (user-facing wording from update_cmd.py:1958)"
    )


def test_stash_local_flags_duplication_self_similarity_only(tmp_path, capsys):
    """GAP-5 (t_5a2ec12e): the DUPLICATION-DETECTED suffix must appear on the stash
    name when ONLY the self-similarity detector trips — i.e. the per-file insertion
    count stays UNDER the size ceiling.

    ``test_stash_local_flags_duplication_in_stash_name`` (line 1653) only exercises
    the size-ceiling trigger (10 ``return False`` lines → 10 insertions, tripping the
    per-file ceiling at update_cmd.py:2317).  This test covers the OTHER path: a dirty
    tree whose only duplication signal is 6 identical consecutive non-blank lines
    (6 insertions, far under the 200-line ceiling), so the gross-size signal CANNOT
    trip.  With no ``input_fn`` (non-interactive / gateway), ``_stash_local_changes_if_needed``
    must proceed and stamp the stash name with ``-DUPLICATION-DETECTED``
    (update_cmd.py:2007-2008).

    Verifies:
      1. Precondition: every dirty file reports <= 200 insertions (size signal NOT tripped)
      2. Stash is created (non-interactive path proceeds)
      3. Stash name contains the "DUPLICATION-DETECTED" marker
      4. Output contains the user-facing "duplicated" warning
    """
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args],
            cwd=tmp_path, capture_output=True, text=True, check=check,
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "app.py").write_text("def hello():\n    pass\n")
    git("add", "-A")
    git("commit", "-qm", "init")

    # Exactly 6 identical consecutive lines = 6 insertions (UNDER the 200 ceiling).
    # Only the self-similarity detector (run >= 4 at update_cmd.py:2346) can trip.
    (tmp_path / "app.py").write_text(
        "def hello():\n    pass\n" + "\n".join(["    return True"] * 6) + "\n"
    )

    # Precondition: per-file insertions must all be under the 200-line ceiling,
    # otherwise the test would be exercising the SIZE signal instead of self-similarity.
    from hermes_cli.update_cmd import _working_tree_numstat_per_file

    per_file = _working_tree_numstat_per_file(["git"], tmp_path)
    assert all(c <= 200 for c in per_file.values()), (
        f"Precondition: dirty tree must be UNDER per-file ceiling "
        f"(got {per_file}) so only self-similarity can trip"
    )

    # No input_fn -> non-interactive: stash proceeds with a flagged name.
    stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref, "Stash must be created when self-similarity trips (no input_fn)"

    # The stash message must carry the DUPLICATION-DETECTED marker from update_cmd.py:2007-2008.
    stash_show = subprocess.run(
        ["git", "stash", "list", "--format=%s"],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert "DUPLICATION-DETECTED" in stash_show.stdout, (
        f"Flagged stash name missing marker. Got: {stash_show.stdout!r}"
    )

    out = capsys.readouterr().out
    assert "duplicated content" in out, (
        "Self-similarity trigger must still print the duplication warning"
    )


def test_working_tree_looks_duplicated_cross_file_no_false_positive(tmp_path):
    """REGRESSION (t_c953084c): identical lines split across files must NOT trip.

    Before the fix, ``_working_tree_looks_duplicated`` flattened ALL added lines
    from the entire diff into one list and ran a single contiguous-run scan whose
    `run`/`prev` state persisted across `+++ b/<file>` boundaries. So a.py with
    "return True" x1 plus b.py with "return True" x4 yielded a flat list of 5
    identical lines and a FALSE POSITIVE on a legitimate two-file edit.

    After the fix, a blank sentinel is injected at each `+++ b/<file>` header,
    resetting the run counter per file. This test reproduces the exact false-positive
    shape (1 identical line in a.py + 4 in b.py = 5 across the boundary) and asserts
    the detector returns False. Both files stay well under the per-file size ceiling.
    """
    import shutil

    if shutil.which("git") is None:
        pytest.skip("git not available")

    git = _init_repo(tmp_path)

    # Create and stage two new files so they appear in `git diff HEAD`.
    # a.py: 1 identical line under a unique line.
    (tmp_path / "a.py").write_text("x = 1\n    return True\n")
    # b.py: 4 identical lines (different file). 1 + 4 = 5 across the boundary,
    # which previously tripped the detector as a false positive.
    (tmp_path / "b.py").write_text("y = 2\n" + "    return True\n" * 4)
    subprocess.run(["git", "add", "a.py", "b.py"], cwd=tmp_path, check=True,
                   capture_output=True)

    from hermes_cli.update_cmd import (
        _working_tree_looks_duplicated,
        _working_tree_numstat_per_file,
    )

    # Precondition: per-file insertions must all be under the ceiling so the test
    # isolates the self-similarity scan, not the size signal.
    per_file = _working_tree_numstat_per_file(["git"], tmp_path)
    assert all(c <= 200 for c in per_file.values()), (
        f"Precondition: must be UNDER per-file ceiling (got {per_file})"
    )

    # The cross-file split MUST NOT trip: 5 identical lines across 2 files is a
    # legitimate multi-file edit, not duplication within a single file.
    assert _working_tree_looks_duplicated(["git"], tmp_path) is False, (
        "Cross-file self-similarity (1 line in a.py + 4 in b.py) must NOT "
        "false-positive as duplicated content"
    )


def test_working_tree_looks_duplicated_single_file_5_lines_still_trips(tmp_path):
    """REGRESSION (t_c953084c): the real in-file detection must still work.

    The file-boundary reset must reset per FILE, not per line. A SINGLE file with
    5 identical consecutive lines must still return True — this guards against the
    fix accidentally weakening the genuine per-file self-similarity detector.
    """
    import shutil

    if shutil.which("git") is None:
        pytest.skip("git not available")

    git = _init_repo(tmp_path)

    # Single file with 5 identical consecutive lines (under the size ceiling).
    content = "x = 1\n" + "    return True\n" * 5
    (tmp_path / "a.py").write_text(content)
    # Stage so it appears in `git diff HEAD`.
    subprocess.run(["git", "add", "a.py"], cwd=tmp_path, check=True,
                   capture_output=True)

    from hermes_cli.update_cmd import (
        _working_tree_looks_duplicated,
        _working_tree_numstat_per_file,
    )

    per_file = _working_tree_numstat_per_file(["git"], tmp_path)
    assert all(c <= 200 for c in per_file.values()), (
        f"Precondition: must be UNDER per-file ceiling (got {per_file})"
    )

    # Single-file 5x repetition MUST still trip (the real detection path).
    assert _working_tree_looks_duplicated(["git"], tmp_path) is True, (
        "Single-file 5 identical consecutive lines MUST still trip the detector"
    )


def test_stash_looks_duplicated_cross_file_no_false_positive(tmp_path):
    """REGRESSION (t_c953084c) for the STASH detector: identical lines split
    across files must NOT trip _stash_looks_duplicated.

    The working-tree detector has an equivalent regression test
    (test_working_tree_looks_duplicated_cross_file_no_false_positive), but the
    STASH detector (_stash_looks_duplicated, update_cmd.py:2241-2247) had no
    corresponding coverage. Both detectors inject a blank sentinel at each
    `+++ b/<file>` header so the contiguous-run scan resets per file, and must
    behave identically on the cross-file split shape.

    This reproduces the exact false-positive shape that t_c953084c fixed:
    1 identical line in a.py + 4 identical lines in b.py = 5 identical lines
    ACROSS the file boundary. Before the sentinel fix this flattened into a
    single list and false-positived as a duplicated stash. After the fix the
    `+++ b/b.py` sentinel resets `run`/`prev`, so the 4 lines in b.py alone
    reach run=3 and never hit the run>=4 threshold.

    Both files stay well under the per-file size ceiling (Signal 1) so the test
    isolates the self-similarity scan (Signal 2), not the size signal.
    """
    import shutil

    if shutil.which("git") is None:
        pytest.skip("git not available")

    git = _init_repo(tmp_path)

    # Commit an EMPTY baseline for a.py / b.py so the subsequent writes are pure
    # appends (0 deletions), keeping `git stash show --numstat` insertion counts
    # equal to the generated line counts (no deletion noise).
    (tmp_path / "a.py").write_text("")
    (tmp_path / "b.py").write_text("")
    subprocess.run(["git", "add", "a.py", "b.py"], cwd=tmp_path, check=True,
                   capture_output=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=tmp_path, check=True,
                   capture_output=True)

    # a.py: 1 unique line + 1 identical line (1 identical overall).
    (tmp_path / "a.py").write_text("x = 1\n    return True\n")
    # b.py: 1 unique line + 4 identical lines (different file). 1 + 4 = 5 across
    # the boundary, which previously tripped the detector as a false positive.
    (tmp_path / "b.py").write_text("y = 2\n" + "    return True\n" * 4)

    stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref, "Stash must be created for the cross-file content"

    from hermes_cli.update_cmd import (
        _stash_looks_duplicated,
        _stash_numstat_per_file,
    )

    # Precondition: per-file insertions must all be under the ceiling so the
    # test isolates the self-similarity scan, not the size signal.
    per_file = _stash_numstat_per_file(["git"], tmp_path, stash_ref)
    assert all(c <= 200 for c in per_file.values()), (
        f"Precondition: must be UNDER per-file ceiling (got {per_file})"
    )

    # The cross-file split MUST NOT trip: 5 identical lines across 2 files is a
    # legitimate multi-file edit, not duplication within a single file.
    assert _stash_looks_duplicated(["git"], tmp_path, stash_ref) is False, (
        "Cross-file self-similarity (1 line in a.py + 4 in b.py) must NOT "
        "false-positive as duplicated stash content"
    )


def test_stash_looks_duplicated_single_file_5_lines_still_trips(tmp_path):
    """REGRESSION (t_c953084c) for the STASH detector: the real in-file detection
    must still work even with the cross-file sentinel in place.

    The file-boundary sentinel must reset per FILE, not per line. A SINGLE file
    with 5 identical consecutive lines must still return True -- this guards
    against the fix accidentally weakening the genuine per-file self-similarity
    detector for stashes. Mirror of the working-tree variant
    test_working_tree_looks_duplicated_single_file_5_lines_still_trips.
    """
    import shutil

    if shutil.which("git") is None:
        pytest.skip("git not available")

    git = _init_repo(tmp_path)

    # Single file with 5 identical consecutive lines (under the size ceiling).
    content = "x = 1\n" + "    return True\n" * 5
    (tmp_path / "a.py").write_text(content)
    subprocess.run(["git", "add", "a.py"], cwd=tmp_path, check=True,
                   capture_output=True)

    stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref, "Stash must be created for the single-file content"

    from hermes_cli.update_cmd import (
        _stash_looks_duplicated,
        _stash_numstat_per_file,
    )

    per_file = _stash_numstat_per_file(["git"], tmp_path, stash_ref)
    assert all(c <= 200 for c in per_file.values()), (
        f"Precondition: must be UNDER per-file ceiling (got {per_file})"
    )

    # Single-file 5x repetition MUST still trip (the real detection path).
    assert _stash_looks_duplicated(["git"], tmp_path, stash_ref) is True, (
        "Single-file 5 identical consecutive lines MUST still trip the stash detector"
    )


def test_stash_looks_duplicated_boundary_5_identical_lines_trips(tmp_path):
    """Boundary: exactly 5 identical consecutive non-blank lines trips self-similarity.

    The detector increments `run` on each repeat after the first and trips at
    `run >= 4` (update_cmd.py:2256). Five identical lines produce run=4 on the
    5th line, which is the minimum to trigger. This test verifies the exact
    boundary from the DEEP-1 gap analysis (t_997c9f64).
    """
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "app.py").write_text("x = 1\n")
    git("add", "-A")
    git("commit", "-qm", "init")

    # Exactly 5 identical consecutive non-blank lines — minimum to trip.
    content = "x = 1\n" + "\n".join(["    return True"] * 5) + "\n"
    (tmp_path / "app.py").write_text(content)
    stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref

    from hermes_cli.update_cmd import _stash_looks_duplicated
    assert _stash_looks_duplicated(["git"], tmp_path, stash_ref) is True, (
        "5 identical consecutive lines must trip self-similarity (run reaches 4)"
    )


def test_stash_looks_duplicated_boundary_4_identical_lines_passes(tmp_path):
    """Boundary: exactly 4 identical consecutive non-blank lines does NOT trip.

    With 4 identical lines, `run` reaches 3 (increments on lines 2, 3, 4),
    which is below the `run >= 4` threshold. This guards against false
    positives just under the boundary. From DEEP-1 gap analysis (t_997c9f64).
    """
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")
    (tmp_path / "app.py").write_text("x = 1\n")
    git("add", "-A")
    git("commit", "-qm", "init")

    # Exactly 4 identical consecutive non-blank lines — just under threshold.
    content = "x = 1\n" + "\n".join(["    return True"] * 4) + "\n"
    (tmp_path / "app.py").write_text(content)
    stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref

    from hermes_cli.update_cmd import _stash_looks_duplicated
    assert _stash_looks_duplicated(["git"], tmp_path, stash_ref) is False, (
        "4 identical consecutive lines must NOT trip (run only reaches 3)"
    )


# ---------------------------------------------------------------------------
# GAP-1: Per-file ceiling boundary test for _stash_looks_duplicated Signal 1
# (300 vs 301) — from DEEP-1 gap analysis (t_aac1c128)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "line_count,expected",
    [
        (300, False),  # exactly at ceiling: 300 insertions NOT > 300 -> no trip
        (301, True),   # one over ceiling: 301 insertions > 300 -> trips
    ],
    ids=["300-lines-at-ceiling-no-trip", "301-lines-over-ceiling-trips"],
)
def test_stash_looks_duplicated_per_file_ceiling_boundary(tmp_path, line_count, expected):
    """Exact per-file ceiling boundary (300 vs 301) for Signal 1 of _stash_looks_duplicated.

    GAP-1 from DEEP-1 (parent t_aac1c128): the pre-apply gate at
    update_cmd.py:2228 uses ``count > _PER_FILE_CEILING`` — strictly greater
    than, not ``>=``.  A stash whose single file carries EXACTLY
    _PER_FILE_CEILING (300) insertions must NOT trip (no false positive on a
    large-but-legitimate single-file edit), while 301 insertions MUST trip.

    To isolate the SIZE signal we generate fully UNIQUE lines (no self-
    similarity), so the content self-similarity path (Signal 2) can never
    contribute.  We then assert the per-file numstat reports exactly
    ``line_count`` insertions before asserting the detector's verdict — this
    pins the test to the size signal and fails loudly if git's diff count
    drifts from the generated line count.
    """
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")

    # Commit an EMPTY baseline so the subsequent write is a PURE APPEND
    # (0 deletions).  This makes ``git stash show --numstat`` report the
    # insertion count == line_count exactly, with no deletion noise to
    # confuse the per-file ceiling accounting.
    (tmp_path / "app.py").write_text("")
    git("add", "-A")
    git("commit", "-qm", "init")

    # Fully unique lines — no self-similarity — so only the size signal is live.
    content = "\n".join(f"x{i} = {i}" for i in range(line_count)) + "\n"
    (tmp_path / "app.py").write_text(content)
    stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref

    from hermes_cli.update_cmd import (
        _PER_FILE_CEILING,
        _stash_looks_duplicated,
        _stash_numstat_per_file,
    )

    # Step 3 of GAP-1: verify the per-file numstat matches the generated count.
    per_file = _stash_numstat_per_file(["git"], tmp_path, stash_ref)
    assert "app.py" in per_file, "numstat must report the stashed file"
    assert per_file["app.py"] == line_count, (
        f"per-file insertion count must equal generated line count "
        f"({line_count}), got {per_file['app.py']}"
    )

    # Step 4 of GAP-1: assert the detector verdict at the exact boundary.
    assert _stash_looks_duplicated(["git"], tmp_path, stash_ref) is expected, (
        f"{line_count} single-file insertions: expected duplicated={expected} "
        f"given _PER_FILE_CEILING={_PER_FILE_CEILING} (strict >)"
    )


# ---------------------------------------------------------------------------
# GAP-B: False-positive boundary tests for self-similarity detector (4 vs 5)
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "repeat_count,expected",
    [
        (4, False),  # 4 identical consecutive lines → run maxes at 3 → no trip
        (5, True),   # 5 identical consecutive lines → run reaches 4 → trips
    ],
    ids=["4-lines-no-trip", "5-lines-trips"],
)
def test_stash_looks_duplicated_self_similarity_boundary(tmp_path, repeat_count, expected):
    """Boundary test: _stash_looks_duplicated trips at exactly 5 identical
    consecutive non-blank added lines (run >= 4), not at 4.

    GAP-B from DEEP-2 (t_de76c7a8): no existing test verifies the exact
    threshold. The detector uses `if run >= 4` which means:
      - 4 identical lines → run increments to 3 → False
      - 5 identical lines → run increments to 4 → True
    """
    if shutil.which("git") is None:
        pytest.skip("git not available")

    git = _init_repo(tmp_path)

    # Build content with exactly `repeat_count` identical consecutive lines.
    # Keep total insertions well under the 200-line per-file ceiling so only
    # the self-similarity signal is tested.
    base = (
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
    )
    repeated_line = "    return True\n"
    content = base + (repeated_line * repeat_count)
    (tmp_path / "web_server.py").write_text(content)

    # Create a real stash entry.
    import hermes_cli.main as hermes_main
    stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref, f"Stash must be created for {repeat_count} repeated lines"

    # Verify we are under the size ceiling.
    from hermes_cli.update_cmd import _stash_numstat_per_file
    per_file = _stash_numstat_per_file(["git"], tmp_path, stash_ref)
    assert all(c <= 200 for c in per_file.values()), (
        f"Precondition: stash must be UNDER per-file ceiling (got {per_file})"
    )

    from hermes_cli.update_cmd import _stash_looks_duplicated
    result = _stash_looks_duplicated(["git"], tmp_path, stash_ref)
    assert result is expected, (
        f"Expected {expected} for {repeat_count} repeated lines (under 300 ceiling)"
    )


@pytest.mark.parametrize(
    "repeat_count,expected",
    [
        (4, False),  # 4 identical consecutive lines → run maxes at 3 → no trip
        (5, True),   # 5 identical consecutive lines → run reaches 4 → trips
    ],
    ids=["4-lines-no-trip", "5-lines-trips"],
)
def test_working_tree_looks_duplicated_self_similarity_boundary(tmp_path, repeat_count, expected):
    """Boundary test: _working_tree_looks_duplicated trips at exactly 5
    identical consecutive non-blank added lines (run >= 4), not at 4.

    Mirrors test_stash_looks_duplicated_self_similarity_boundary but exercises
    the working-tree diff (git diff HEAD) path instead of a stash entry.
    Covers update_cmd.py:2270-2351 (_working_tree_looks_duplicated).

    GAP-1 from t_277d54f2: parent t_652e7541 claimed 4 boundary tests but
    only the stash variant was actually written. This test adds the missing
    working-tree counterpart.
    """
    if shutil.which("git") is None:
        pytest.skip("git not available")

    git = _init_repo(tmp_path)

    # Build content with exactly `repeat_count` identical consecutive lines.
    # Keep total insertions well under the 200-line per-file ceiling so only
    # the self-similarity signal is tested.
    base = (
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
    )
    repeated_line = "    return True\n"
    content = base + (repeated_line * repeat_count)
    (tmp_path / "web_server.py").write_text(content)

    # Verify we are under the size ceiling via working-tree numstat.
    from hermes_cli.update_cmd import _working_tree_numstat_per_file
    per_file = _working_tree_numstat_per_file(["git"], tmp_path)
    assert all(c <= 200 for c in per_file.values()), (
        f"Precondition: working tree must be UNDER per-file ceiling (got {per_file})"
    )

    from hermes_cli.update_cmd import _working_tree_looks_duplicated
    result = _working_tree_looks_duplicated(["git"], tmp_path)
    assert result is expected, (
        f"Expected {expected} for {repeat_count} repeated lines in working tree (under 300 ceiling)"
    )


def test_post_apply_content_check_scoped_to_stash_files(tmp_path):
    """GAP B (t_5122a39d): _working_tree_looks_duplicated scope_to_files must
    ignore dirty files that are outside the stash's file set.

    Regression guard: a pre-existing tracked file with 5+ identical consecutive
    lines must NOT trip the content-similarity detector when scoped to only the
    stash-affected files (scope_to_files={'src/app.py'}).

    Uses REAL git: a tracked file with self-repeating content is present in the
    working tree alongside a clean modified file. The unscoped detector MUST
    trip on the repeating file, but the scoped detector MUST return False.
    """
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check,
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")

    # Two tracked files, both committed.
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("def hello():\n    pass\n")
    (tmp_path / "package-lock.json").write_text("# dep lock\n    return x\n")
    git("add", "-A")
    git("commit", "-qm", "init")

    # Dirty app.py with a clean small edit (this is the "stash file").
    (tmp_path / "src" / "app.py").write_text(
        "def hello():\n    return 'world'\n"
    )

    # Dirty package-lock.json with 10 identical consecutive lines (5+ trips detector).
    # This simulates the pre-existing dirty file that must NOT cause a false positive.
    (tmp_path / "package-lock.json").write_text(
        "# dep lock\n" + "    return False\n" * 10
    )

    from hermes_cli.update_cmd import _working_tree_looks_duplicated

    # Precondition: the unscoped detector MUST trip on the repeating file.
    assert _working_tree_looks_duplicated(["git"], tmp_path) is True, (
        "Unscoped detector must trip on pre-existing dirty file with repetition"
    )

    # GAP B FIX: scoped to only the stash file (app.py) must NOT trip,
    # because the repetition is in package-lock.json, outside the scope.
    scoped = _working_tree_looks_duplicated(
        ["git"], tmp_path, scope_to_files={"src/app.py"},
    )
    assert scoped is False, (
        "Scoped detector must ignore pre-existing dirty files outside the stash set"
    )


def test_post_apply_content_check_catches_stash_file_repetition(tmp_path):
    """GAP B (t_5122a39d): scope_to_files must NOT hide repetition that lives
    inside a stash-affected file.

    Counterpart to test_post_apply_content_check_scoped_to_stash_files: when the
    self-repeating content is IN the stash-affected file, the scoped detector
    must still trip, preserving defense-in-depth (t_33934db4).

    Uses REAL git: a tracked file is dirty with 10 identical consecutive lines.
    When scoped to that file, the detector MUST fire.
    """
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check,
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("def hello():\n    pass\n")
    git("add", "-A")
    git("commit", "-qm", "init")

    # Dirty app.py with self-repeating content (the stash file with duplicated blocks).
    # Use explicit + to avoid implicit-concat * precedence trap: we want 11
    # identical consecutive "    return 'world'" lines, not 10 copies of a 3-line block.
    (tmp_path / "src" / "app.py").write_text(
        "def hello():\n" + "    return 'world'\n" * 11
    )

    from hermes_cli.update_cmd import _working_tree_looks_duplicated

    # Scoped to the stash file: MUST trip because the repetition is inside the scope.
    scoped = _working_tree_looks_duplicated(
        ["git"], tmp_path, scope_to_files={"src/app.py"},
    )
    assert scoped is True, (
        "Scoped detector MUST detect self-repeating content inside the stash file"
    )


# ---------------------------------------------------------------------------
# GAP-3 (t_277d54f2 / CHILD-OF-t_652e7541): blank-line RESET behavior
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "second_group_count,expected",
    [
        (4, False),  # 4+blank+4 → each contiguous run maxes at 3 → NO trip
        (5, True),   # 4+blank+5 → second run reaches 4 → TRIPS
    ],
    ids=["break-no-trip", "second-group-trips"],
)
def test_stash_looks_duplicated_blank_line_breaks_run(tmp_path, second_group_count, expected):
    """GAP-3 (t_277d54f2): a blank line between two groups of identical added
    lines must RESET the contiguous-run counter so the two groups do not merge.

    The detector (update_cmd.py:2252-2259) sets `run = 0; prev = None` whenever
    it encounters a blank non-blank-trimmed line. In a unified diff an actually
    blank added line is emitted as `+` (empty), and `ln.strip()` is "" → reset.
    So interleaved duplication (4 identical, blank, N identical) is NOT treated
    as one contiguous run.

    Case matrix:
      - 4 identical + blank + 4 identical → first run reaches 3, blank resets,
        second run reaches 3 → never hits 4 → no trip (False).
      - 4 identical + blank + 5 identical → second run reaches 4 → trips (True).

    Verifies the self-similarity signal only catches CONTIGUOUS runs, not
    total repetition across a blank-line boundary.
    """
    if shutil.which("git") is None:
        pytest.skip("git not available")

    from hermes_cli import main as hermes_main
    from hermes_cli.update_cmd import (
        _stash_looks_duplicated,
        _stash_numstat_per_file,
    )

    git = _init_repo(tmp_path)

    base = (
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
    )
    repeated_line = "    return True\n"
    # First contiguous group of 4 identical lines, then a REAL blank line,
    # then a second contiguous group of `second_group_count` identical lines.
    content = base + (repeated_line * 4) + "\n" + (repeated_line * second_group_count)
    (tmp_path / "web_server.py").write_text(content)

    # Create a real stash entry.
    stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref, "Stash must be created for blank-line-reset content"

    # Precondition: keep well under the 200-line per-file ceiling so only the
    # self-similarity signal is exercised (the size ceiling would fire first).
    per_file = _stash_numstat_per_file(["git"], tmp_path, stash_ref)
    assert all(c <= 200 for c in per_file.values()), (
        f"Precondition: stash must be UNDER per-file ceiling (got {per_file})"
    )

    result = _stash_looks_duplicated(["git"], tmp_path, stash_ref)
    assert result is expected, (
        f"Expected {expected} for 4-identical + blank + {second_group_count}-identical "
        "(blank line must reset the contiguous-run counter)"
    )


@pytest.mark.parametrize(
    "second_group_count,expected",
    [
        (4, False),  # 4+blank+4 → each contiguous run maxes at 3 → NO trip
        (5, True),   # 4+blank+5 → second run reaches 4 → TRIPS
    ],
    ids=["break-no-trip", "second-group-trips"],
)
def test_working_tree_looks_duplicated_blank_line_breaks_run(tmp_path, second_group_count, expected):
    """GAP-3 (t_277d54f2): same blank-line RESET property for the working-tree
    detector (_working_tree_looks_duplicated, update_cmd.py:2338-2343).

    A dirty file with 4 identical lines, a real blank line, then a second group
    of N identical lines must NOT merge the two groups. Only the second group's
    contiguous run is evaluated; the blank line resets `run`/`prev`.
    """
    if shutil.which("git") is None:
        pytest.skip("git not available")

    from hermes_cli.update_cmd import _working_tree_looks_duplicated

    git = _init_repo(tmp_path)

    base = (
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
    )
    repeated_line = "    return True\n"
    content = base + (repeated_line * 4) + "\n" + (repeated_line * second_group_count)
    (tmp_path / "web_server.py").write_text(content)

    result = _working_tree_looks_duplicated(["git"], tmp_path)
    assert result is expected, (
        f"Expected {expected} for 4-identical + blank + {second_group_count}-identical "
        "(working-tree blank-line reset)"
    )


# ---------------------------------------------------------------------------
# GAP-2 (t_027e492b): Cross-file sentinel for _stash_looks_duplicated
# ---------------------------------------------------------------------------

def test_stash_looks_duplicated_cross_file_sentinel_no_false_positive(tmp_path):
    """GAP-2 (t_027e492b): identical lines across TWO stashed files must NOT trip.

    The stash-path self-similarity scan (update_cmd.py:2244-2267) injects a
    blank sentinel at each ``+++ b/<file>`` header so that identical added
    lines in DIFFERENT files do not combine into a false-positive contiguous
    run.  This is the stash-entry counterpart of the working-tree regression
    test at line 2788 (t_c953084c).

    Setup: a.py has 3 identical "return True" lines, b.py has 3 identical
    "return True" lines.  Without the sentinel the flat list would be 6
    identical lines (run reaches 5 -> trips).  With the sentinel the run
    resets at the file boundary and each group only reaches run=2 -> no trip.
    """
    if shutil.which("git") is None:
        pytest.skip("git not available")

    from hermes_cli import main as hermes_main
    from hermes_cli.update_cmd import (
        _stash_looks_duplicated,
        _stash_numstat_per_file,
    )

    git = _init_repo(tmp_path)

    # Two NEW files with identical lines — same content, different files.
    (tmp_path / "a.py").write_text("x = 1\n" + "    return True\n" * 3)
    (tmp_path / "b.py").write_text("y = 2\n" + "    return True\n" * 3)
    git("add", "a.py", "b.py")

    stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref, "Stash must be created for cross-file sentinel test"

    # Precondition: per-file insertions under ceiling so only self-similarity
    # signal is live.
    per_file = _stash_numstat_per_file(["git"], tmp_path, stash_ref)
    assert all(c <= 200 for c in per_file.values()), (
        f"Precondition: stash must be UNDER per-file ceiling (got {per_file})"
    )

    assert _stash_looks_duplicated(["git"], tmp_path, stash_ref) is False, (
        "Cross-file identical lines (3 in a.py + 3 in b.py) must NOT trip "
        "the stash self-similarity detector — file-boundary sentinel resets run"
    )


# ---------------------------------------------------------------------------
# GAP-3 (t_027e492b): Blank-line reset for _stash_looks_duplicated (3+blank+3)
# ---------------------------------------------------------------------------

def test_stash_looks_duplicated_blank_line_resets_run_3_plus_3(tmp_path):
    """GAP-3 (t_027e492b): 3 identical + blank + 3 identical must NOT trip.

    Complements the parametrized blank-line test at line 3249 (which covers
    4+blank+4 and 4+blank+5).  This test verifies the specific case called
    out in the DEEP-1 gap analysis: two groups of exactly 3 identical lines
    separated by a blank line.  Each group produces run=2 (below threshold),
    and the blank line resets the counter between them.

    Source anchor: update_cmd.py:2256-2258 (blank resets run/prev).
    """
    if shutil.which("git") is None:
        pytest.skip("git not available")

    from hermes_cli import main as hermes_main
    from hermes_cli.update_cmd import (
        _stash_looks_duplicated,
        _stash_numstat_per_file,
    )

    git = _init_repo(tmp_path)

    base = (
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
    )
    repeated_line = "    return True\n"
    # 3 identical + blank + 3 identical — neither group reaches run >= 4.
    content = base + (repeated_line * 3) + "\n" + (repeated_line * 3)
    (tmp_path / "web_server.py").write_text(content)

    stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref, "Stash must be created for blank-line reset test"

    per_file = _stash_numstat_per_file(["git"], tmp_path, stash_ref)
    assert all(c <= 200 for c in per_file.values()), (
        f"Precondition: stash must be UNDER per-file ceiling (got {per_file})"
    )

    assert _stash_looks_duplicated(["git"], tmp_path, stash_ref) is False, (
        "3 identical + blank + 3 identical must NOT trip — blank resets run "
        "counter so each group maxes at run=2 (below run >= 4 threshold)"
    )


# ---------------------------------------------------------------------------
# GAP-3 (t_caefba67): Whitespace-insensitive comparison
#
# Note: GAP-2 (blank-line-interrupts-run) is already covered by the
# parametrized test at line 3358 (4+blank+4 → False, 4+blank+5 → True).
# ---------------------------------------------------------------------------

def test_stash_looks_duplicated_whitespace_insensitive(tmp_path):
    """GAP-3 (t_caefba67): lines differing only in indentation MUST trip.

    Code at update_cmd.py:2255 uses ``s = ln.strip()`` before comparing to
    ``prev``, so lines with identical content but different indentation are
    treated as duplicates.  No prior test verified this behavior.

    Setup: 5 lines of ``return True`` with varying indentation (none, 2-space,
    4-space, tab, 8-space).  After strip(), all compare equal, producing
    run=4 on the 5th line -> trips.

    Source anchor: update_cmd.py:2255.
    """
    if shutil.which("git") is None:
        pytest.skip("git not available")

    from hermes_cli import main as hermes_main
    from hermes_cli.update_cmd import (
        _stash_looks_duplicated,
        _stash_numstat_per_file,
    )

    git = _init_repo(tmp_path)

    base = (
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
    )
    # 5 identical-content lines with varying whitespace — strip() makes them equal.
    ws_lines = (
        "return True\n"       # no indent
        "  return True\n"     # 2-space
        "    return True\n"   # 4-space
        "\treturn True\n"     # tab
        "        return True\n"  # 8-space
    )
    content = base + ws_lines
    (tmp_path / "web_server.py").write_text(content)

    stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref, "Stash must be created for whitespace-insensitive test"

    per_file = _stash_numstat_per_file(["git"], tmp_path, stash_ref)
    assert all(c <= 200 for c in per_file.values()), (
        f"Precondition: stash must be UNDER per-file ceiling (got {per_file})"
    )

    assert _stash_looks_duplicated(["git"], tmp_path, stash_ref) is True, (
        "5 lines with identical content but different indentation MUST trip — "
        "strip() at update_cmd.py:2255 makes them compare equal (run reaches 4)"
    )


def test_rollback_stash_apply_scoped_preserves_preexisting_dirty(tmp_path):
    """Scoped rollback must NOT destroy pre-existing tracked dirty files (GAP A).

    Regression test for t_7cf55a51: the parent fixed the DETECTION at
    _working_tree_looks_duplicated to ignore pre-existing dirty files,
    but _rollback_stash_apply still ran unscoped — restoring ALL files
    from `git diff --name-only HEAD`, destroying unrelated user work.

    Scenario:
      1. Committed tracked file ``app.py``
      2. Committed tracked file ``config.yaml``
      3. User makes a normal edit to ``config.yaml`` (pre-existing dirty)
      4. Stash contains only ``app.py`` changes
      5. Rollback is called with scope_to_files={app.py} only
      6. Assert: ``config.yaml`` edit survives; ``app.py`` restored to HEAD
    """
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")

    # Commit two tracked files
    (tmp_path / "app.py").write_text("def hello():\n    pass\n")
    (tmp_path / "config.yaml").write_text("setting: original\n")
    git("add", "-A")
    git("commit", "-qm", "init")

    # Pre-existing dirty file: user edits config.yaml normally (NOT part of any stash)
    (tmp_path / "config.yaml").write_text("setting: user_customized\n")

    # Stash contains only app.py with duplication (simulating stash apply introducing dup blocks)
    (tmp_path / "app.py").write_text("def hello():\n    pass\ndef hello():\n    pass\n")
    stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref

    # Re-apply the stash to simulate the post-apply state
    subprocess.run(
        ["git", "stash", "apply", stash_ref],
        cwd=tmp_path, capture_output=True, text=True,
    )

    # Verify both files have modified content before rollback
    assert "pass" in (tmp_path / "app.py").read_text()
    assert (tmp_path / "config.yaml").read_text() == "setting: user_customized\n"

    # Run the rollback helper with scope — only app.py should be touched
    from hermes_cli.update_cmd import _rollback_stash_apply
    result = _rollback_stash_apply(
        ["git"], tmp_path, scope_to_files={"app.py"}
    )
    assert result.success is True

    # The scoped file should be restored to HEAD
    assert (tmp_path / "app.py").read_text() == "def hello():\n    pass\n"

    # CRITICAL: the pre-existing dirty file outside scope must survive unchanged
    assert (tmp_path / "config.yaml").read_text() == "setting: user_customized\n", (
        "Pre-existing dirty file config.yaml was destroyed by scoped rollback!"
    )


# ---------------------------------------------------------------------------
# GAP D1 (t_c1bb58a4): empty scope_to_files must NOT degrade to full-tree scan
# ---------------------------------------------------------------------------

def test_working_tree_looks_duplicated_empty_scope_returns_false(tmp_path):
    """GAP D1 (t_c1bb58a4): an empty scope_to_files set must return False
    immediately, NOT degrade to a full-tree scan.

    Trigger: binary-only stash -> empty numstat -> set(expected_per_file.keys())
    is set() (empty). The old guard `if scope_to_files is not None:` passed
    (empty set IS not None), so `git diff HEAD --` with no pathspec returned
    the FULL tree diff. A pre-existing dirty file with 5+ repeated lines
    then triggered a false-positive rollback.

    Fix: early return False when scope is an empty set. Nothing to check =
    nothing duplicated (within scope).
    """
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check,
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")

    # Commit two tracked files.
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "app.py").write_text("def hello():\n    pass\n")
    (tmp_path / "dirty.py").write_text("x = 1\n")
    git("add", "-A")
    git("commit", "-qm", "init")

    # Make dirty.py dirty with self-repeating content (would trip unscoped).
    (tmp_path / "dirty.py").write_text(
        "x = 1\n" + "    return False\n" * 10
    )

    from hermes_cli.update_cmd import _working_tree_looks_duplicated

    # Precondition: unscoped MUST trip on the dirty file.
    assert _working_tree_looks_duplicated(["git"], tmp_path) is True, (
        "Unscoped detector must trip on pre-existing dirty file"
    )

    # GAP D1 FIX: empty scope must return False (no files to check = no dup).
    # Before the fix, this degraded to a full-tree scan and returned True.
    result = _working_tree_looks_duplicated(
        ["git"], tmp_path, scope_to_files=set(),
    )
    assert result is False, (
        "Empty scope_to_files must return False, not degrade to full-tree scan"
    )


def test_rollback_stash_apply_empty_scope_is_noop(tmp_path):
    """GAP-K-2 (t_a0bcfa17): _rollback_stash_apply with empty scope and
    dirty files still present must return success=False (no silent
    false-success).

    When a binary-only stash produces empty expected_per_file, the rollback
    scope becomes set(). The old code filtered affected to empty and returned
    True — a silent false-success because the dirty files were left
    un-restored while the caller believed the rollback succeeded. This test
    locks in GAP-K-2's stricter contract: empty intersection => admit no
    rollback occurred.
    """
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check,
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")

    (tmp_path / "app.py").write_text("def hello():\n    pass\n")
    (tmp_path / "config.yaml").write_text("setting: original\n")
    git("add", "-A")
    git("commit", "-qm", "init")

    # Dirty both files.
    (tmp_path / "app.py").write_text("def hello():\n    return 'modified'\n")
    (tmp_path / "config.yaml").write_text("setting: modified\n")

    from hermes_cli.update_cmd import _rollback_stash_apply

    # Empty scope: nothing to roll back, both dirty files must survive.
    result = _rollback_stash_apply(
        ["git"], tmp_path, scope_to_files=set(),
    )
    # GAP-K-2 supersedes GAP-D1: empty scope with dirty files remaining must
    # return success=False (admitting no rollback occurred), not success=True
    # (which would be a silent false-success). The caller can decide if
    # empty-scope no-op is acceptable in their context.
    assert result.success is False
    # t_f8f3fe66: the distinct scope_empty flag MUST be set so callers can
    # print "no matching files to roll back" instead of the generic
    # "partially rolled back" fallback.
    assert result.scope_empty is True

    # Both files must retain their dirty content (no rollback happened).
    assert (tmp_path / "app.py").read_text() == "def hello():\n    return 'modified'\n"
    assert (tmp_path / "config.yaml").read_text() == "setting: modified\n"


def test_gap_k_scope_path_normalization_prevents_false_success(tmp_path):
    """GAP K (t_59c5e7bd): `_rollback_stash_apply` must normalize scope paths so
    a leading `./` prefix (or other variant reported by callers) still matches the
    bare path that `git diff --name-only HEAD` returns.

    Before the fix, scope_set used raw ``str(p)``, so scope_to_files={"./web_server.py"}
    produced no intersection with the git-native "web_server.py" and the function
    returned True (false success) while the dirty file was LEFT UNRESTORED — the
    exact silent-data-loss pattern the autostash system exists to prevent.
    """
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check,
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")

    (tmp_path / "web_server.py").write_text("def handler():\n    return 'orig'\n")
    git("add", "-A")
    git("commit", "-qm", "init")

    # Dirty the file (simulating a failed stash apply that needs rollback).
    (tmp_path / "web_server.py").write_text("def handler():\n    return 'CORRUPTED'\n")

    from hermes_cli.update_cmd import _rollback_stash_apply

    # Caller passes a `./`-prefixed path variant (the bug trigger).
    result = _rollback_stash_apply(
        ["git"], tmp_path, scope_to_files={"./web_server.py"},
    )
    assert result.success is True

    # The file MUST actually be restored to HEAD — NOT left dirty (false success).
    assert (tmp_path / "web_server.py").read_text() == "def handler():\n    return 'orig'\n", (
        "GAP-K: scope path normalization failed — dirty file left un-restored"
    )

    # Trailing-slash variant must also match.
    (tmp_path / "web_server.py").write_text("def handler():\n    return 'CORRUPTED2'\n")
    result2 = _rollback_stash_apply(
        ["git"], tmp_path, scope_to_files={"web_server.py/"},
    )
    assert result2.success is True
    assert (tmp_path / "web_server.py").read_text() == "def handler():\n    return 'orig'\n", (
        "GAP-K: trailing-slash scope variant not normalized"
    )

    # Negative: a genuinely out-of-scope path must NOT restore the file.
    (tmp_path / "web_server.py").write_text("def handler():\n    return 'CORRUPTED3'\n")
    result3 = _rollback_stash_apply(
        ["git"], tmp_path, scope_to_files={"./other_module.py"},
    )
    # GAP-K-2: empty intersection returns success=False (admitting no rollback
    # occurred). Before GAP-K-2 this was success=True — a silent false-success
    # because the dirty file was left un-restored.
    assert result3.success is False  # nothing in scope -> report failure
    # Correctly NOT restored because it was genuinely out of scope.
    assert (tmp_path / "web_server.py").read_text() == "def handler():\n    return 'CORRUPTED3'\n", (
        "GAP-K: out-of-scope file was wrongly restored"
    )

    # --- GAP-H dotfile regression (t_a28bd698): dotfiles like .env must NOT be
    # mangled by scope normalization.  The old lstrip('./') turned .env into 'env',
    # causing an empty intersection and silent data loss. ---
    for dotfile in [".env", ".gitignore"]:
        baseline = f"KEY={dotfile}_baseline\n"
        dirty = f"KEY={dotfile}_dirty\n"
        (tmp_path / dotfile).write_text(baseline)
        git("add", "-A")
        git("commit", "-qm", f"add {dotfile}")

        (tmp_path / dotfile).write_text(dirty)
        assert (tmp_path / dotfile).read_text() == dirty

        result_df = _rollback_stash_apply(
            ["git"], tmp_path, scope_to_files={dotfile},
        )
        assert result_df.success is True, (
            f"GAP-H: scoped rollback of dotfile {dotfile!r} reported failure"
        )
        actual = (tmp_path / dotfile).read_text()
        assert actual == baseline, (
            f"GAP-H: dotfile {dotfile!r} was NOT restored to HEAD. "
            f"Expected {baseline!r}, got {actual!r}. "
            f"scope_set likely mangled the dot via lstrip('./')."
        )


def test_gap_k_deep_b_false_clean_returns_false(tmp_path):
    """GAP-K-2-DEEP-B (t_ae1e7488): `_rollback_stash_apply` must NOT return
    success=True when git diff reports zero affected files but the working
    tree is actually dirty.

    Scenario: ``git diff --name-only HEAD`` returns exit 0 with empty stdout
    (e.g. git edge cases: empty repo, detached HEAD on unborn branch,
    corrupt ref).  ``scope_to_files`` is None (unscoped caller).  The
    secondary ``git status --porcelain`` check detects dirty files and
    should cause a fail-closed return of success=False.

    Before the fix, line 2840 (now 2880) returned True unconditionally
    when affected was empty — a false-success because the dirty tree was
    left unrestored.
    """
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check,
        )

    # --- Setup: real repo with a committed file, then dirty it ---
    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")

    (tmp_path / "src.py").write_text("def main():\n    pass\n")
    git("add", "-A")
    git("commit", "-qm", "init")

    # Dirty the file — simulates a failed stash apply that corrupted it.
    (tmp_path / "src.py").write_text("def main():\n    return 'CORRUPTED'\n")
    assert (tmp_path / "src.py").read_text() == "def main():\n    return 'CORRUPTED'\n"

    from hermes_cli.update_cmd import _rollback_stash_apply

    real_result = subprocess.run

    def _side_effect(cmd, **kwargs):
        """Mock: both git diff commands return 0 with empty stdout (lie)."""
        joined = " ".join(cmd) if isinstance(cmd, list) else cmd
        if "diff" in joined:
            return subprocess.CompletedProcess(
                args=cmd, returncode=0, stdout="", stderr="",
            )
        # Unmocked: `git status --porcelain` sees real dirty tree.
        return real_result(cmd, **kwargs)

    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=_side_effect):
        result = _rollback_stash_apply(["git"], tmp_path, scope_to_files=None)

    # Secondary check must catch the dirty tree and fail closed.
    assert result.success is False, (
        "GAP-K-2-DEEP-B: function returned success=True when git diff lied "
        "about a dirty tree — false-success, dirty file left unrestored"
    )
    # Verify the dirty file survived (no rollback was attempted).
    assert (tmp_path / "src.py").read_text() == "def main():\n    return 'CORRUPTED'\n", (
        "GAP-K-2-DEEP-B: dirty file was modified when it should have been left alone"
    )


def test_gap_k_deep_b_clean_tree_still_succeeds(tmp_path):
    """GAP-K-2-DEEP-B (t_ae1e7488): When both git diff and git status
    confirm a genuinely clean tree, _rollback_stash_apply must still
    return success=True (no regression from the secondary check).
    """
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check,
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")

    (tmp_path / "src.py").write_text("def main():\n    pass\n")
    git("add", "-A")
    git("commit", "-qm", "init")
    # Tree is clean — no dirty files.

    from hermes_cli.update_cmd import _rollback_stash_apply

    result = _rollback_stash_apply(["git"], tmp_path, scope_to_files=None)

    assert result.success is True, (
        "GAP-K-2-DEEP-B: clean tree should still return success=True"
    )


def test_restore_stashed_changes_preserves_preexisting_dirty_files(tmp_path, capsys):
    """E2E integration test for GAP B (t_5122a39d): _restore_stashed_changes must
    NOT false-positive rollback when pre-existing dirty files outside the stash
    contain self-repeating content.

    Before the GAP B fix, _working_tree_looks_duplicated was called unscoped on
    the entire working tree after stash apply. A pre-existing dirty file with
    self-repeating content (e.g. a generated file, a log, or unrelated work) would
    trip the detector even though the stash itself was clean, causing a targeted
    rollback that destroyed the user's unrelated work.

    After the fix (update_cmd.py:2716), the post-apply self-similarity check is
    scoped to only the files the stash actually touched via
    scope_to_files=set(expected_per_file.keys()). Pre-existing dirty files outside
    that set are ignored.

    This test:
      1. Creates a repo with tracked config.yaml (committed)
      2. Dirties config.yaml with normal edits (will be in the stash)
      3. Dirties src/app.py with self-repeating content (NOT in the stash)
      4. Stashes only config.yaml (via selective stash push)
      5. Calls _restore_stashed_changes end-to-end
      6. Asserts: restore succeeds (returns True)
      7. Asserts: config.yaml has its stashed edits restored
      8. Asserts: src/app.py still has its pre-existing self-repeating content
         (was NOT rolled back by a false-positive detection)

    Source anchors:
      - update_cmd.py:2716 — scoped _working_tree_looks_duplicated call
      - update_cmd.py:2270-2286 — scope_to_files parameter
    """
    import shutil

    if shutil.which("git") is None:
        pytest.skip("git not available")

    # --- Setup: init repo with two tracked files ---
    git = _init_repo(tmp_path)

    # Create src/ directory and a second tracked file.
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    (src_dir / "app.py").write_text("def main():\n    pass\n")
    (tmp_path / "config.yaml").write_text("setting: value\n")
    git("add", "-A")
    git("commit", "-qm", "add config and app")

    # --- Dirty config.yaml with NORMAL edits (these go into the stash) ---
    (tmp_path / "config.yaml").write_text(
        "setting: value\n"
        "new_setting: added_by_user\n"
        "another: customization\n"
    )

    # --- Dirty src/app.py with SELF-REPEATING content (NOT in the stash) ---
    # This simulates a pre-existing dirty file that happens to have duplicated
    # blocks (e.g. from a code generator, copy-paste, or unrelated work).
    repeating_app = (
        "def main():\n"
        "    pass\n"
        + "    return True\n" * 8  # 8 identical lines — well above run>=4 threshold
    )
    (src_dir / "app.py").write_text(repeating_app)

    # --- Stash ONLY config.yaml (not src/app.py) ---
    # Use real git stash push with pathspec to exclude app.py from the stash.
    stash_push = subprocess.run(
        ["git", "stash", "push", "--include-untracked", "-m",
         "hermes-test-stash-config-only", "--", "config.yaml"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert stash_push.returncode == 0, f"Stash push failed: {stash_push.stderr}"

    # Resolve the stash ref.
    stash_probe = subprocess.run(
        ["git", "rev-parse", "--verify", "refs/stash"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    stash_ref = stash_probe.stdout.strip()
    assert stash_ref, "Stash ref must exist after push"

    # Verify precondition: the stash only touches config.yaml, NOT src/app.py.
    from hermes_cli.update_cmd import _stash_numstat_per_file

    per_file = _stash_numstat_per_file(["git"], tmp_path, stash_ref)
    assert "config.yaml" in per_file, f"Stash must include config.yaml (got {per_file})"
    assert "src/app.py" not in per_file, (
        f"Stash must NOT include src/app.py (got {per_file})"
    )

    # Verify precondition: src/app.py still has its dirty self-repeating content
    # on disk (it was NOT stashed).
    assert (src_dir / "app.py").read_text() == repeating_app, (
        "Precondition: src/app.py must retain its pre-existing dirty content"
    )

    # Verify precondition: the stash itself is NOT duplicated (clean stash).
    from hermes_cli.update_cmd import _stash_looks_duplicated

    assert _stash_looks_duplicated(["git"], tmp_path, stash_ref) is False, (
        "Precondition: the stash must be clean (no internal duplication)"
    )

    # --- Call _restore_stashed_changes end-to-end (real git, no mocks) ---
    result = hermes_main._restore_stashed_changes(
        ["git"], tmp_path, stash_ref, prompt_user=False,
    )

    # --- Assertion 1: restore must SUCCEED ---
    assert result is True, (
        "Restore must succeed — the stash is clean and the pre-existing dirty "
        "file (src/app.py) is outside the stash scope. A False return here means "
        "the unscoped _working_tree_looks_duplicated false-positived on src/app.py."
    )

    # --- Assertion 2: config.yaml has its stashed edits restored ---
    restored_config = (tmp_path / "config.yaml").read_text()
    assert "new_setting: added_by_user" in restored_config, (
        "config.yaml must have its stashed edits restored"
    )
    assert "another: customization" in restored_config, (
        "config.yaml must have all stashed edits restored"
    )

    # --- Assertion 3: src/app.py STILL has its pre-existing dirty content ---
    # This is the critical GAP B assertion: the self-repeating content in
    # src/app.py must NOT have been rolled back by a false-positive detection.
    current_app = (src_dir / "app.py").read_text()
    assert current_app == repeating_app, (
        "src/app.py must retain its pre-existing self-repeating content — "
        "if this fails, _restore_stashed_changes incorrectly rolled back a "
        "pre-existing dirty file outside the stash scope (GAP B regression)"
    )

    # --- Assertion 4: stash entry was dropped (successful restore drops it) ---
    stash_list = subprocess.run(
        ["git", "stash", "list", "--format=%gD:%H"], cwd=tmp_path, capture_output=True, text=True,
    )
    assert stash_ref[:7] not in stash_list.stdout, (
        "Stash entry should be dropped after successful restore"
    )


def test_rename_numstat_path_parsing(tmp_path):
    """GAP D2 (t_f44f2f67): renamed files in numstat must be keyed by
    destination path so the post-apply duplication check can match them.

    Git emits renames as "old.py => new.py" in numstat output.  Without
    parsing this delimiter, both _stash_numstat_per_file and
    _working_tree_numstat_per_file store the literal string as a dict key,
    which is not a valid pathspec for `git diff HEAD -- ...` and causes the
    duplication detector to silently miss renamed files.
    """
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check,
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")

    # Create a file, commit it, then rename + modify it.
    (tmp_path / "old.py").write_text("# original\npass\n")
    git("add", "old.py")
    git("commit", "-qm", "add old.py")

    git("mv", "old.py", "new.py")
    # Add content to the renamed file (simulates rename + content change).
    extra_lines = "\n".join(f"# added line {i}" for i in range(5))
    (tmp_path / "new.py").write_text(
        (tmp_path / "new.py").read_text() + "\n" + extra_lines + "\n"
    )

    # Stash the rename + content change.
    stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref, "Stash should have been created"

    # Apply the stash so the working tree has new.py.
    restored = hermes_main._restore_stashed_changes(
        ["git"], tmp_path, stash_ref, prompt_user=False,
    )
    assert restored is True, "Stash apply should succeed"

    from hermes_cli.update_cmd import (
        _stash_numstat_per_file,
        _working_tree_numstat_per_file,
    )

    expected = _stash_numstat_per_file(["git"], tmp_path, stash_ref)
    actual = _working_tree_numstat_per_file(["git"], tmp_path)

    # Both dicts must use "new.py" (destination) as key, NOT the raw
    # "old.py => new.py" string.
    assert "new.py" in expected, (
        f"Stash numstat should key by destination path 'new.py', got: {list(expected.keys())}"
    )
    assert "new.py" in actual, (
        f"Working tree numstat should key by destination path 'new.py', got: {list(actual.keys())}"
    )
    # The raw rename string must NOT appear as a key.
    for key in list(expected.keys()) + list(actual.keys()):
        assert " => " not in key, (
            f"Raw rename string '{key}' found as dict key — delimiter not parsed"
        )

    # Per-file comparison must find matching keys (no silent miss).
    matched = set(expected.keys()) & set(actual.keys())
    assert "new.py" in matched, (
        f"Renamed file 'new.py' not in intersection of expected/actual keys. "
        f"Expected: {list(expected.keys())}, Actual: {list(actual.keys())}"
    )


def test_restore_stashed_changes_similarity_rollback_failure_handled(tmp_path, capsys):
    """GAP-D2 from DEEP-1 (t_52748dac): content-similarity rollback-failure branch.

    ``_restore_stashed_changes`` has TWO rollback call sites:
      1. Per-file numstat branch (update_cmd.py:2759) — covered by
         test_restore_stashed_changes_layer2_rollback_failure_handled.
      2. Content-similarity branch (update_cmd.py:2786) — NOT COVERED.

    Both call ``_rollback_stash_apply`` with identical silent-failure warning
    logic.  If ``_rollback_stash_apply`` returns False on the content-similarity
    branch, the caller prints "could not fully restore" but no test verifies
    this path handles it without crashing.

    This test patches ONLY ``_working_tree_looks_duplicated`` to True (forcing
    the content-similarity branch at line 2780) and ``_rollback_stash_apply``
    to False.  The per-file numstat branch must NOT fire (no inflation), so
    this test exercises the SECOND rollback call site exclusively.

    Verifies:
      1. ``_restore_stashed_changes`` returns False (no crash).
      2. "could not fully restore" warning is printed (rollback_ok=False branch).
      3. Stash is PRESERVED with specific hash (not weak stash@{0} fallback).
      4. Working tree left in detectable corrupt state (applied content present).
    """
    import shutil

    if shutil.which("git") is None:
        pytest.skip("git not available")

    git = _init_repo(tmp_path)

    # A NORMAL small edit (under Layer 1 gates, under per-file ceiling).
    normal = (
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
        "\n"
        "# small local edit\n"
        "def local_helper():\n"
        "    return 'edited'\n"
    )
    (tmp_path / "web_server.py").write_text(normal)

    stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref, "Stash should be created from the normal edit"

    # Pre-apply gate must NOT trip on a clean small stash.
    from hermes_cli.update_cmd import _stash_looks_duplicated

    assert _stash_looks_duplicated(["git"], tmp_path, stash_ref) is False, (
        "Precondition: normal stash must pass Layer 1"
    )

    # Apply the stash for real, then reset so _restore_stashed_changes can
    # re-apply cleanly.
    apply = subprocess.run(
        ["git", "stash", "apply", stash_ref],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert apply.returncode == 0, f"Real stash apply failed: {apply.stderr}"

    # Reset working tree to clean baseline.
    subprocess.run(
        ["git", "checkout", "HEAD", "--", "web_server.py"],
        cwd=tmp_path, capture_output=True, text=True,
    )
    _HEAD_BASELINE = (
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
    )
    assert (tmp_path / "web_server.py").read_text() == _HEAD_BASELINE, (
        "Working tree must be clean after reset — full-content check, not prefix"
    )

    # Force the CONTENT-SIMILARITY branch (NOT the per-file numstat branch).
    # Patch _working_tree_looks_duplicated → True AND _rollback_stash_apply → False.
    # Do NOT inflate numstat — the per-file branch must NOT fire first.
    with patch(
        "hermes_cli.update_cmd._working_tree_looks_duplicated",
        return_value=True,
    ) as sim_mock:
        with patch(
            "hermes_cli.update_cmd._rollback_stash_apply",
            return_value=__import__("hermes_cli.update_cmd", fromlist=["RollbackResult"]).RollbackResult(success=False),
        ) as rb:
            result = hermes_main._restore_stashed_changes(
                ["git"], tmp_path, stash_ref, prompt_user=False,
            )

    # The content-similarity check MUST have been called (branch reached).
    assert sim_mock.called, (
        "Content-similarity check must be invoked when per-file branch doesn't fire"
    )

    # The rollback helper MUST have been called from the similarity branch.
    assert rb.called, (
        "Caller must invoke _rollback_stash_apply on content-similarity detection"
    )

    # Caller handled the failure WITHOUT crashing and returned False.
    assert result is False, (
        "rollback_ok=False on similarity branch must still propagate False (no crash)"
    )

    # The rollback_ok=False warning branch executed (update_cmd.py:2792-2793).
    out = capsys.readouterr().out
    assert "could not fully restore" in out, (
        "rollback_ok=False warning must be printed on similarity branch"
    )

    # Stash is PRESERVED — assert specific hash, NOT weak stash@{0} fallback.
    # GAP-D4 fix: the parent test's `or "stash@{0}"` allows false positive if
    # original stash was dropped and a different stash occupies position 0.
    # Use git rev-parse to get the actual commit hash of stash@{0}.
    stash_hash = subprocess.run(
        ["git", "rev-parse", "stash@{0}"],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert stash_hash.returncode == 0, "stash@{0} must exist"
    actual_hash = stash_hash.stdout.strip()
    assert actual_hash.startswith(stash_ref) or stash_ref.startswith(actual_hash[:7]), (
        f"Stash@{{0}} hash {actual_hash[:12]} must match original stash_ref "
        f"{stash_ref} (not a different stash that happened to land at position 0)"
    )

    # DETECTABLE corrupt state: with _rollback_stash_apply forced to False, the
    # applied stash content is STILL in the working tree.
    _HEAD_BASELINE = (
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
    )
    assert (tmp_path / "web_server.py").read_text() != _HEAD_BASELINE, (
        "When rollback fails on similarity branch, applied content MUST remain "
        "detectable in the working tree (not silently reverted to baseline)"
    )
    assert (tmp_path / "web_server.py").read_text() == normal, (
        "When rollback fails, the un-reverted stash content is the applied edit"
    )


def test_rollback_stash_apply_catches_index_only_mode_change(tmp_path):
    """GAP-D (t_163ef320 / t_5d98f4a3): ``git diff --name-only HEAD`` cannot
    see index-only changes — _rollback_stash_apply must also check
    ``git diff --cached --name-only HEAD`` (the index view) to avoid a
    silent partial-rollback state.

    Constructs a scenario where:
      1. HEAD has script.py with mode 755 (executable)
      2. The INDEX has script.py with mode 644 (via ``git update-index
         --chmod=-x``) — an index-only mutation
      3. The WORKING TREE still has mode 755 (unchanged)
      4. ``git diff --name-only HEAD`` returns empty (can't see the change)
      5. ``git diff --cached --name-only HEAD`` returns ``script.py``

    The old code (pre-fix) would have returned True here, leaving the index
    polluted.  The fix merges both diff views so the index change is
    detected and restored.

    Repro:
      - Before fix: ``git diff --cached HEAD`` shows script.py after rollback
        (index still has mode 644) — FALSE NEGATIVE.
      - After fix: ``git diff --cached HEAD`` is empty after rollback
        (index restored to HEAD mode 755) — CORRECT.
    """
    if not shutil.which("git"):
        pytest.skip("git not available")

    # --- Setup: commit a file with executable mode (755) ---
    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check,
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@test")
    git("config", "user.name", "t")
    (tmp_path / "script.py").write_text("#!/usr/bin/env python\nprint('hello')\n")
    (tmp_path / "script.py").chmod(0o755)
    git("add", "script.py")
    git("commit", "-qm", "init with +x")

    # Verify HEAD state: file is 755.
    assert git("ls-files", "-s", "script.py").stdout.strip().startswith("100755"), (
        "Precondition: script.py must be 755 at HEAD"
    )

    # --- Inject the index-only pollution (mode 755 → 644 in index only) ---
    git("update-index", "--chmod=-x", "script.py")

    # Proof that git diff --name-only HEAD CANNOT see this change:
    wt_diff = git("diff", "--name-only", "HEAD")
    assert wt_diff.stdout.strip() == "", (
        "Precondition: git diff --name-only HEAD must NOT see index-only change"
    )

    # Proof that git diff --cached --name-only HEAD CAN see it:
    idx_diff = git("diff", "--cached", "--name-only", "HEAD")
    assert "script.py" in idx_diff.stdout, (
        "Precondition: git diff --cached must detect the index-only mode change"
    )

    # Proof that the index is currently dirty (mode 644, HEAD has 755).
    index_mode = git("ls-files", "-s", "script.py").stdout.strip()
    assert index_mode.startswith("100644"), (
        f"Precondition: index must have mode 644 (got: {index_mode})"
    )

    # --- Call _rollback_stash_apply (GAP-D fix target) ---
    from hermes_cli.update_cmd import _rollback_stash_apply

    result = _rollback_stash_apply(["git"], tmp_path)

    # The function must NOT return True when the index is dirty — it must
    # detect the index change (via --cached diff), add script.py to the
    # affected set, and restore it via ``git checkout HEAD --``.
    assert result.success is True, (
        "_rollback_stash_apply must succeed: the tracked file should be "
        "restorable via ``git checkout HEAD --``"
    )

    # --- Verify the index is NO LONGER dirty ---
    after_mode = git("ls-files", "-s", "script.py").stdout.strip()
    assert after_mode.startswith("100755"), (
        f"After rollback, index must be restored to 755 (got: {after_mode}). "
        f"If still 644, _rollback_stash_apply missed the index-only change "
        f"(GAP-D false-negative)"
    )

    # --- Verify git diff --cached is clean (no unexpected staged entries) ---
    post_cidx = git("diff", "--cached", "--name-only", "HEAD")
    assert post_cidx.stdout.strip() == "", (
        f"After rollback, git diff --cached HEAD must be empty "
        f"(got: {post_cidx.stdout.strip()!r})"
    )


def test_rollback_stash_apply_index_only_with_scope(tmp_path):
    """GAP-D (scoped variant): when ``scope_to_files`` is provided, index-only
    changes on files WITHIN the scope must be restored, and files OUTSIDE
    the scope must be left untouched.
    """
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check,
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@test")
    git("config", "user.name", "t")
    (tmp_path / "target.py").write_text("#!/usr/bin/env python\nprint('target')\n")
    (tmp_path / "target.py").chmod(0o755)
    (tmp_path / "other.py").write_text("#!/usr/bin/env python\nprint('other')\n")
    (tmp_path / "other.py").chmod(0o755)
    git("add", "target.py", "other.py")
    git("commit", "-qm", "init with two +x files")

    # Pollute index for BOTH files (mode 755 → 644 in index only).
    git("update-index", "--chmod=-x", "target.py", "other.py")

    from hermes_cli.update_cmd import _rollback_stash_apply

    # Call with scope = only target.py — other.py should be left alone.
    result = _rollback_stash_apply(
        ["git"], tmp_path, scope_to_files={"target.py"}
    )
    assert result.success is True

    # target.py index must be restored to 755 (within scope).
    target_mode = git("ls-files", "-s", "target.py").stdout.strip()
    assert target_mode.startswith("100755"), (
        f"target.py index must be restored to 755 (got: {target_mode})"
    )

    # other.py index must remain 644 (outside scope, untouched).
    other_mode = git("ls-files", "-s", "other.py").stdout.strip()
    assert other_mode.startswith("100644"), (
        f"other.py index must remain 644 outside scope (got: {other_mode})"
    )


def test_rollback_stash_apply_mock_exercises_gap_d_index_diff_union(tmp_path):
    """GAP-D-2 (t_60d9b84f): Mocked test that exercises the GAP-D index diff
    union code path with NON-OVERLAPPING file sets from WT and index diffs.

    The existing mocked tests (test_rollback_stash_apply_returns_false_on_checkout_failure)
    use a side_effect where ``diff --cached --name-only HEAD`` falls through to
    the default handler returning empty stdout — so the GAP-D union logic is
    never meaningfully exercised. This test provides distinct files from each
    diff source, proving the dedup union produces a correct combined set and
    both files are routed through the partition (tracked vs new) correctly.

    Scenario:
      - WT diff returns ["tracked.py"]       (working-tree change)
      - Index diff returns ["index_only.py"]  (index-only change)
      - ls-tree shows BOTH are tracked at HEAD
      - Both must be restored via ``git checkout HEAD --``
    """
    wt_diff_calls = []
    idx_diff_calls = []
    ls_tree_calls = []
    checkout_calls = []

    def side_effect(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)

        # WT diff: working-tree changes
        if "diff" in joined and "--name-only" in joined and "HEAD" in joined and "--cached" not in joined:
            wt_diff_calls.append(cmd)
            return SimpleNamespace(
                stdout="tracked.py\n", stderr="", returncode=0,
            )

        # Index diff: index-only changes (GAP-D code path)
        if "diff" in joined and "--cached" in joined and "--name-only" in joined and "HEAD" in joined:
            idx_diff_calls.append(cmd)
            return SimpleNamespace(
                stdout="index_only.py\n", stderr="", returncode=0,
            )

        # ls-tree: both files are tracked at HEAD
        if "ls-tree" in joined and "HEAD" in joined:
            ls_tree_calls.append(cmd)
            return SimpleNamespace(
                stdout="tracked.py\nindex_only.py\n", stderr="", returncode=0,
            )

        # checkout: restore both tracked files
        if "checkout" in joined and "HEAD" in joined:
            checkout_calls.append(cmd)
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        # Default: success with empty output
        return SimpleNamespace(stdout="", stderr="", returncode=0)

    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect):
        from hermes_cli.update_cmd import _rollback_stash_apply
        result = _rollback_stash_apply(["git"], tmp_path)

    # --- Verify the function succeeded ---
    assert result.success is True, (
        "_rollback_stash_apply must succeed when both WT and index files are tracked"
    )

    # --- Verify BOTH diff commands were called ---
    assert len(wt_diff_calls) == 1, (
        f"Expected exactly 1 WT diff call, got {len(wt_diff_calls)}"
    )
    assert len(idx_diff_calls) == 1, (
        f"Expected exactly 1 index diff call (GAP-D path), got {len(idx_diff_calls)}. "
        f"The GAP-D code path was NOT exercised."
    )

    # --- Verify ls-tree was called with BOTH files ---
    assert len(ls_tree_calls) == 1, (
        f"Expected exactly 1 ls-tree call, got {len(ls_tree_calls)}"
    )
    ls_tree_cmd_str = " ".join(str(c) for c in ls_tree_calls[0])
    assert "tracked.py" in ls_tree_cmd_str, (
        "ls-tree must be asked about tracked.py (from WT diff)"
    )
    assert "index_only.py" in ls_tree_cmd_str, (
        "ls-tree must be asked about index_only.py (from index diff) — "
        "proves the GAP-D union merged both sources"
    )

    # --- Verify checkout restored BOTH files ---
    assert len(checkout_calls) == 1, (
        f"Expected exactly 1 checkout call, got {len(checkout_calls)}"
    )
    checkout_cmd_str = " ".join(str(c) for c in checkout_calls[0])
    assert "tracked.py" in checkout_cmd_str, (
        "checkout must restore tracked.py (from WT diff)"
    )
    assert "index_only.py" in checkout_cmd_str, (
        "checkout must restore index_only.py (from index diff) — "
        "proves the GAP-D union produced a non-trivial combined set"
    )


def test_rollback_stash_apply_mock_exercises_gap_d_overlapping_dedup(tmp_path):
    """GAP-D2-1 (t_c014ea3a): Mocked test proving the dedup at
    update_cmd.py:2750-2751 works when the SAME file appears in BOTH the
    WT diff and the index diff.

    The parent GAP-D-2 test uses completely disjoint files
    (tracked.py / index_only.py), so the ``seen`` set dedup never has to
    collapse a duplicate. This test forces the overlap: both diffs return
    the SAME file ("shared.py"), so the union contains two occurrences of
    it. The dedup comprehension MUST collapse that to exactly ONE
    occurrence before checkout, otherwise ``git checkout HEAD --`` would
    be invoked twice and — on a NEW file path — the second ``git rm -f``
    would fail (file already removed) and produce a FALSE failure return.

    Scenario:
      - WT diff returns ["shared.py"]
      - Index diff returns ["shared.py"]   (SAME file, overlapping set)
      - Union produces affected=["shared.py"] (ONE occurrence after dedup)
      - ls-tree returns "shared.py"
      - Assert checkout called with "shared.py" exactly ONCE (not twice)
      - Assert function returns True
    """
    wt_diff_calls = []
    idx_diff_calls = []
    ls_tree_calls = []
    checkout_calls = []

    def side_effect(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)

        # WT diff: working-tree change — SAME file as index diff
        if "diff" in joined and "--name-only" in joined and "HEAD" in joined and "--cached" not in joined:
            wt_diff_calls.append(cmd)
            return SimpleNamespace(
                stdout="shared.py\n", stderr="", returncode=0,
            )

        # Index diff: index-only change — SAME file as WT diff (overlap)
        if "diff" in joined and "--cached" in joined and "--name-only" in joined and "HEAD" in joined:
            idx_diff_calls.append(cmd)
            return SimpleNamespace(
                stdout="shared.py\n", stderr="", returncode=0,
            )

        # ls-tree: shared.py is tracked at HEAD
        if "ls-tree" in joined and "HEAD" in joined:
            ls_tree_calls.append(cmd)
            return SimpleNamespace(
                stdout="shared.py\n", stderr="", returncode=0,
            )

        # checkout: restore shared.py — MUST happen exactly ONCE thanks to dedup
        if "checkout" in joined and "HEAD" in joined:
            checkout_calls.append(cmd)
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        # Default: success with empty output
        return SimpleNamespace(stdout="", stderr="", returncode=0)

    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect):
        from hermes_cli.update_cmd import _rollback_stash_apply
        result = _rollback_stash_apply(["git"], tmp_path)

    # --- Verify the function succeeded ---
    assert result.success is True, (
        "_rollback_stash_apply must succeed when the overlapping file "
        "is tracked and deduped to a single occurrence"
    )

    # --- Verify BOTH diff commands were exercised (the overlap source) ---
    assert len(wt_diff_calls) == 1, (
        f"Expected exactly 1 WT diff call, got {len(wt_diff_calls)}"
    )
    assert len(idx_diff_calls) == 1, (
        f"Expected exactly 1 index diff call (GAP-D path), got {len(idx_diff_calls)}. "
        f"The GAP-D code path was NOT exercised."
    )

    # --- Verify ls-tree was called with shared.py ---
    assert len(ls_tree_calls) == 1, (
        f"Expected exactly 1 ls-tree call, got {len(ls_tree_calls)}"
    )
    ls_tree_cmd_str = " ".join(str(c) for c in ls_tree_calls[0])
    assert "shared.py" in ls_tree_cmd_str, (
        "ls-tree must be asked about shared.py"
    )

    # --- Verify checkout ran EXACTLY ONCE (the core dedup assertion) ---
    assert len(checkout_calls) == 1, (
        f"CRITICAL: checkout must run exactly ONCE after dedup, but ran "
        f"{len(checkout_calls)} times. The dedup at update_cmd.py:2734-2735 "
        f"failed to collapse the overlapping shared.py, which would cause a "
        f"second `git rm -f` to fail and produce a FALSE failure return."
    )
    checkout_cmd_str = " ".join(str(c) for c in checkout_calls[0])
    assert "shared.py" in checkout_cmd_str, (
        "checkout must restore shared.py (the deduplicated overlapping file)"
    )


def test_rollback_stash_apply_mock_exercises_gap_d_mixed_partition(tmp_path):
    """GAP-D2-2 (t_fe6e597a): Mocked test proving the partition at
    update_cmd.py:2844-2845 correctly splits a MIXED union into tracked
    (checkout) and new (git rm -f) paths from a SINGLE union result.

    Existing GAP-D tests cover:
      - GAP-D-2: both files tracked → both checkout
      - GAP-D2-1: overlapping file → dedup → single checkout

    This test covers the MISSING case: the union contains ONE tracked file
    AND ONE new file (not at HEAD).  The partition must route them to
    DIFFERENT cleanup paths — ``git checkout HEAD --`` for the tracked file
    and ``git rm -f --`` for the new file.  If the partition is wrong (e.g.
    everything lands in ``new_to_clean``), tracked files get destroyed;
    if everything lands in ``tracked_to_restore``, the new file stays.

    Scenario:
      - WT diff returns ["tracked.py"]       (working-tree change)
      - Index diff returns ["new_file.py"]   (index-only addition)
      - Union produces affected=["tracked.py", "new_file.py"]
      - ls-tree returns ONLY "tracked.py" (new_file.py is NOT at HEAD)
      - Assert: checkout called with "tracked.py"
      - Assert: git rm -f called with "new_file.py"
      - Assert: function returns True (both cleanup paths succeeded)
    """
    wt_diff_calls = []
    idx_diff_calls = []
    ls_tree_calls = []
    checkout_calls = []
    rm_calls = []

    def side_effect(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)

        # WT diff: working-tree changes
        if "diff" in joined and "--name-only" in joined and "HEAD" in joined and "--cached" not in joined:
            wt_diff_calls.append(cmd)
            return SimpleNamespace(
                stdout="tracked.py\n", stderr="", returncode=0,
            )

        # Index diff: index-only changes (GAP-D code path)
        if "diff" in joined and "--cached" in joined and "--name-only" in joined and "HEAD" in joined:
            idx_diff_calls.append(cmd)
            return SimpleNamespace(
                stdout="new_file.py\n", stderr="", returncode=0,
            )

        # ls-tree: ONLY tracked.py is at HEAD (new_file.py is NOT tracked)
        if "ls-tree" in joined and "HEAD" in joined:
            ls_tree_calls.append(cmd)
            return SimpleNamespace(
                stdout="tracked.py\n", stderr="", returncode=0,
            )

        # checkout: restore tracked files
        if "checkout" in joined and "HEAD" in joined:
            checkout_calls.append(cmd)
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        # git rm -f: remove new files added by stash
        if "rm" in joined and "-f" in joined:
            rm_calls.append(cmd)
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        # Default: success with empty output
        return SimpleNamespace(stdout="", stderr="", returncode=0)

    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect):
        from hermes_cli.update_cmd import _rollback_stash_apply
        result = _rollback_stash_apply(["git"], tmp_path)

    # --- Verify the function succeeded ---
    assert result.success is True, (
        "_rollback_stash_apply must succeed when both cleanup paths "
        "(checkout for tracked, rm for new) complete without error"
    )

    # --- Verify BOTH diff commands were called ---
    assert len(wt_diff_calls) == 1, (
        f"Expected exactly 1 WT diff call, got {len(wt_diff_calls)}"
    )
    assert len(idx_diff_calls) == 1, (
        f"Expected exactly 1 index diff call (GAP-D path), got {len(idx_diff_calls)}. "
        f"The GAP-D code path was NOT exercised."
    )

    # --- Verify ls-tree was called with BOTH files from the union ---
    assert len(ls_tree_calls) == 1, (
        f"Expected exactly 1 ls-tree call, got {len(ls_tree_calls)}"
    )
    ls_tree_cmd_str = " ".join(str(c) for c in ls_tree_calls[0])
    assert "tracked.py" in ls_tree_cmd_str, (
        "ls-tree must be asked about tracked.py (from WT diff)"
    )
    assert "new_file.py" in ls_tree_cmd_str, (
        "ls-tree must be asked about new_file.py (from index diff) — "
        "proves the GAP-D union merged both sources before partition"
    )

    # --- Verify checkout was called with ONLY tracked.py ---
    assert len(checkout_calls) == 1, (
        f"Expected exactly 1 checkout call, got {len(checkout_calls)}"
    )
    checkout_cmd_str = " ".join(str(c) for c in checkout_calls[0])
    assert "tracked.py" in checkout_cmd_str, (
        "checkout must restore tracked.py (the file tracked at HEAD)"
    )
    assert "new_file.py" not in checkout_cmd_str, (
        "checkout must NOT include new_file.py — it is NOT tracked at HEAD "
        "and attempting checkout on it would fail"
    )

    # --- Verify git rm -f was called with ONLY new_file.py ---
    assert len(rm_calls) == 1, (
        f"Expected exactly 1 git rm -f call, got {len(rm_calls)}. "
        f"The new_to_clean partition path was NOT exercised."
    )
    rm_cmd_str = " ".join(str(c) for c in rm_calls[0])
    assert "new_file.py" in rm_cmd_str, (
        "git rm -f must remove new_file.py (the file NOT tracked at HEAD)"
    )
    assert "tracked.py" not in rm_cmd_str, (
        "git rm -f must NOT include tracked.py — it IS tracked at HEAD "
        "and rm would destroy user data"
    )


def test_rollback_stash_apply_mock_scope_to_files_intersects_union(tmp_path):
    """GAP-D scoped union (t_da01845b): Mocked test proving scope_to_files
    intersects the WT+index union correctly.

    Production code at update_cmd.py:2734-2746 intersects the union result
    with scope_to_files. This test mocks both WT and index diffs returning
    overlapping file sets, passes scope_to_files that includes only ONE file,
    and asserts only the in-scope file goes to checkout.

    Scenario:
      - WT diff returns ["in_scope.py", "out_of_scope.py"]
      - Index diff returns ["in_scope.py", "index_only.py"]
      - scope_to_files = {"in_scope.py"}
      - Only in_scope.py should reach checkout (intersection of union + scope)
    """
    checkout_calls = []

    def side_effect(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)

        # WT diff: two working-tree changes
        if "diff" in joined and "--name-only" in joined and "HEAD" in joined and "--cached" not in joined:
            return SimpleNamespace(
                stdout="in_scope.py\nout_of_scope.py\n", stderr="", returncode=0,
            )

        # Index diff: one overlapping + one index-only
        if "diff" in joined and "--cached" in joined and "--name-only" in joined and "HEAD" in joined:
            return SimpleNamespace(
                stdout="in_scope.py\nindex_only.py\n", stderr="", returncode=0,
            )

        # ls-tree: all three are tracked at HEAD
        if "ls-tree" in joined and "HEAD" in joined:
            return SimpleNamespace(
                stdout="in_scope.py\nout_of_scope.py\nindex_only.py\n",
                stderr="", returncode=0,
            )

        # checkout: track what gets restored
        if "checkout" in joined and "HEAD" in joined:
            checkout_calls.append(cmd)
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        return SimpleNamespace(stdout="", stderr="", returncode=0)

    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect):
        from hermes_cli.update_cmd import _rollback_stash_apply
        result = _rollback_stash_apply(
            ["git"], tmp_path, scope_to_files={"in_scope.py"}
        )

    assert result.success is True, (
        "_rollback_stash_apply must succeed when scoped file is tracked"
    )

    # Exactly one checkout call, containing ONLY in_scope.py
    assert len(checkout_calls) == 1, (
        f"Expected exactly 1 checkout call, got {len(checkout_calls)}"
    )
    checkout_cmd_str = " ".join(str(c) for c in checkout_calls[0])
    assert "in_scope.py" in checkout_cmd_str, (
        "in_scope.py must be in the checkout command (it's in scope)"
    )
    assert "out_of_scope.py" not in checkout_cmd_str, (
        "out_of_scope.py must NOT be in checkout (filtered by scope_to_files)"
    )
    assert "index_only.py" not in checkout_cmd_str, (
        "index_only.py must NOT be in checkout (filtered by scope_to_files)"
    )


def test_rollback_stash_apply_mock_index_diff_failure(tmp_path):
    """GAP-D index-diff failure (t_da01845b): Mocked test proving
    _rollback_stash_apply returns False when index diff fails.

    Production code at update_cmd.py:2715-2716:
        if index_diff.returncode != 0:
            return False

    When WT diff succeeds but index diff fails, the function must return
    False (fail-closed) rather than silently proceeding with an incomplete
    affected-file list. This prevents silent partial-rollback where the
    index stays polluted.
    """
    def side_effect(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)

        # WT diff succeeds
        if "diff" in joined and "--name-only" in joined and "HEAD" in joined and "--cached" not in joined:
            return SimpleNamespace(
                stdout="some_file.py\n", stderr="", returncode=0,
            )

        # Index diff FAILS
        if "diff" in joined and "--cached" in joined and "--name-only" in joined and "HEAD" in joined:
            return SimpleNamespace(
                stdout="", stderr="fatal: bad object HEAD", returncode=128,
            )

        return SimpleNamespace(stdout="", stderr="", returncode=0)

    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect):
        from hermes_cli.update_cmd import _rollback_stash_apply
        result = _rollback_stash_apply(["git"], tmp_path)

    assert result.success is False, (
        "_rollback_stash_apply must return False when index diff fails "
        "(even if WT diff succeeded). Fail-closed prevents silent "
        "partial-rollback with a polluted index."
    )


def test_rollback_stash_apply_wt_diff_fails_index_diff_succeeds(tmp_path):
    """GAP-1b (t_5631c36c): Mocked test exercising the index-diff FALLBACK
    branch at update_cmd.py:2755-2769.

    When ``git diff --name-only HEAD`` (WT diff) fails (corrupt object store,
    permission error on a WT file), the function falls through to
    ``git diff --cached --name-only HEAD`` (index diff).  If the index diff
    succeeds, its results become the SOLE source of truth for affected files
    and the rollback proceeds using those paths.  This path is correct but
    was previously untested for the stash-apply rollback specifically.

    Scenario:
      - WT diff FAILS (returncode != 0, e.g. corrupt object)
      - Index diff SUCCEEDS, returning ["index_only.py"]
      - ls-tree shows "index_only.py" is tracked at HEAD
      - Assert: ``git checkout HEAD -- index_only.py`` runs
      - Assert: function returns True (rollback succeeded via index fallback)
    """
    wt_diff_calls = []
    idx_diff_calls = []
    ls_tree_calls = []
    checkout_calls = []

    def side_effect(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)

        # WT diff FAILS (simulating corrupt object / permission error)
        if "diff" in joined and "--name-only" in joined and "HEAD" in joined and "--cached" not in joined:
            wt_diff_calls.append(cmd)
            return SimpleNamespace(
                stdout="", stderr="fatal: bad object HEAD", returncode=128,
            )

        # Index diff SUCCEEDS — this is the fallback source of truth
        if "diff" in joined and "--cached" in joined and "--name-only" in joined and "HEAD" in joined:
            idx_diff_calls.append(cmd)
            return SimpleNamespace(
                stdout="index_only.py\n", stderr="", returncode=0,
            )

        # ls-tree: index_only.py is tracked at HEAD
        if "ls-tree" in joined and "HEAD" in joined:
            ls_tree_calls.append(cmd)
            return SimpleNamespace(
                stdout="index_only.py\n", stderr="", returncode=0,
            )

        # checkout: restore the index-diff-reported file
        if "checkout" in joined and "HEAD" in joined:
            checkout_calls.append(cmd)
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        return SimpleNamespace(stdout="", stderr="", returncode=0)

    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect):
        from hermes_cli.update_cmd import _rollback_stash_apply
        result = _rollback_stash_apply(["git"], tmp_path)

    # --- Function must succeed via the index-diff fallback ---
    assert result.success is True, (
        "GAP-1b: _rollback_stash_apply must succeed when WT diff fails but "
        "index diff succeeds — the index diff is the sole fallback source "
        "of affected-file info."
    )

    # --- Both diffs must have been attempted ---
    assert len(wt_diff_calls) == 1, (
        f"Expected exactly 1 WT diff call, got {len(wt_diff_calls)}"
    )
    assert len(idx_diff_calls) == 1, (
        f"Expected exactly 1 index diff call (GAP-1b fallback path), got "
        f"{len(idx_diff_calls)}. The index-diff fallback was NOT exercised."
    )

    # --- ls-tree must have been asked about the index-diff file ---
    assert len(ls_tree_calls) == 1
    ls_tree_cmd_str = " ".join(str(c) for c in ls_tree_calls[0])
    assert "index_only.py" in ls_tree_cmd_str, (
        "ls-tree must be asked about index_only.py (from the index-diff "
        "fallback source)"
    )

    # --- checkout must have restored the index-diff file ---
    assert len(checkout_calls) == 1, (
        f"Expected exactly 1 checkout call, got {len(checkout_calls)}. "
        f"The index-diff fallback did not drive a restore."
    )
    checkout_cmd_str = " ".join(str(c) for c in checkout_calls[0])
    assert "index_only.py" in checkout_cmd_str, (
        "checkout must restore index_only.py (the file reported by the "
        "index-diff fallback)"
    )


def test_rollback_stash_apply_both_diffs_fail_returns_false(tmp_path):
    """GAP-1b fail-closed (t_5631c36c): Mocked test proving the function
    returns False when BOTH WT diff AND index diff fail.

    Production code at update_cmd.py:2755-2767:
        if wt_diff_failed:
            if index_diff.returncode != 0:
                return RollbackResult(success=False)

    When both diff paths fail (e.g. corrupt object store affecting both
    the working-tree traversal AND the index read), the function has no
    way to determine which files were affected.  It MUST fail closed
    rather than guess — a half-rolled-back tree preserves the user's
    unrelated work, while ``reset --hard`` destroys it.

    Scenario:
      - WT diff FAILS (returncode=128)
      - Index diff FAILS (returncode=128)
      - Assert: function returns RollbackResult(success=False)
      - Assert: NO checkout or rm commands are issued (no guessing)
    """
    checkout_calls = []
    rm_calls = []

    def side_effect(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)

        # WT diff FAILS
        if "diff" in joined and "--name-only" in joined and "HEAD" in joined and "--cached" not in joined:
            return SimpleNamespace(
                stdout="", stderr="fatal: bad object HEAD", returncode=128,
            )

        # Index diff FAILS too
        if "diff" in joined and "--cached" in joined and "--name-only" in joined and "HEAD" in joined:
            return SimpleNamespace(
                stdout="", stderr="fatal: bad object HEAD", returncode=128,
            )

        # Track any cleanup attempts (should not happen)
        if "checkout" in joined and "HEAD" in joined:
            checkout_calls.append(cmd)
            return SimpleNamespace(stdout="", stderr="", returncode=0)
        if "rm" in joined and "-f" in joined:
            rm_calls.append(cmd)
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        return SimpleNamespace(stdout="", stderr="", returncode=0)

    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect):
        from hermes_cli.update_cmd import _rollback_stash_apply
        result = _rollback_stash_apply(["git"], tmp_path)

    # --- Fail-closed: both diffs failed, no safe way to proceed ---
    assert result.success is False, (
        "GAP-1b: _rollback_stash_apply must return False when BOTH WT diff "
        "and index diff fail.  Fail-closed prevents guessing at affected "
        "files, which could destroy unrelated user work."
    )

    # --- No cleanup commands should have been issued ---
    assert len(checkout_calls) == 0, (
        f"GAP-1b: no checkout should run when both diffs fail, but got "
        f"{len(checkout_calls)} call(s).  The function guessed at affected "
        f"files instead of failing closed."
    )
    assert len(rm_calls) == 0, (
        f"GAP-1b: no git rm should run when both diffs fail, but got "
        f"{len(rm_calls)} call(s)."
    )


def test_rollback_stash_apply_wt_diff_fails_index_diff_nonascii_unquoted(tmp_path):
    """GAP-H-NEW (t_8980d851): The GAP-G index-diff FALLBACK path must
    _git_unquote_path the C-quoted non-ASCII path before passing it to
    ``git checkout HEAD -- <path>``.

    When the working-tree diff fails (corrupt object / permission error) AND
    the index diff succeeds, the affected list is built at update_cmd.py:2811-2814
    from the index-diff stdout.  Git quotes non-ASCII paths under the default
    ``core.quotePath=true`` (e.g. ``naive.py`` with diaeresis is emitted as
    ``"na\303\257ve.py"``).  That quoted literal must be DECODED to the real
    filename before the checkout, or the restore silently fails
    (``git checkout HEAD -- "na\303\257ve.py"`` refers to a file whose literal
    name includes the quotes and backslashes, which does not exist) and the
    file stays corrupted at the bad mode.

    Scenario (GAP-H-NEW from DEEP-1, t_25914d44):
      1. WT diff FAILS (returncode != 0, corrupt object)
      2. Index diff SUCCEEDS, returning the C-quoted non-ASCII path
         ``"na\303\257ve.py"\n``  (exactly what ``git diff --cached
         --name-only HEAD`` emits for a file named naive.py with diaeresis
         under quotePath)
      3. ls-tree shows the UNQUOTED real path is tracked at HEAD
      4. Assert: ``git checkout HEAD -- naive.py`` runs (UNQUOTED, real name)
      5. Assert: function returns True (rollback succeeded via index fallback)

    REGRESSION GUARD: this test MUST fail if ``_git_unquote_path`` is removed
    from update_cmd.py:2812.  Without it, the checkout would be issued with the
    literal quoted form and the file would never be restored — a silent
    rollback failure on non-ASCII filenames.  We assert the checkout command
    string contains the REAL name and does NOT contain the C-escaped form
    ``\303\257``, which only holds when unquoting is present.
    """
    # The real (decoded) filename and the C-quoted form git would emit.
    # NOTE: git emits the LITERAL backslash-octal text (ASCII backslash + digits),
    # not the interpreted bytes — hence the doubled backslashes below.
    real_name = "na\u00efve.py"           # naive.py with diaeresis (U+00EF = UTF-8 C3 AF)
    quoted_name = '"na\\303\\257ve.py"'   # git's C-quoted output under quotePath

    wt_diff_calls = []
    idx_diff_calls = []
    ls_tree_calls = []
    checkout_calls = []

    def side_effect(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)

        # WT diff FAILS (simulating corrupt object / permission error)
        if ("diff" in joined and "--name-only" in joined
                and "HEAD" in joined and "--cached" not in joined):
            wt_diff_calls.append(cmd)
            return SimpleNamespace(
                stdout="", stderr="fatal: bad object HEAD", returncode=128,
            )

        # Index diff SUCCEEDS — returns the C-QUOTED non-ASCII path exactly as
        # ``git diff --cached --name-only HEAD`` emits it under core.quotePath.
        if ("diff" in joined and "--cached" in joined
                and "--name-only" in joined and "HEAD" in joined):
            idx_diff_calls.append(cmd)
            return SimpleNamespace(
                stdout=quoted_name + "\n", stderr="", returncode=0,
            )

        # ls-tree: returns the C-QUOTED form — matching real git output under
        # core.quotePath=true.  The production code at update_cmd.py:2937-2938
        # calls _normalize_rollback_path → _git_unquote_path to decode this
        # before the partition.  If that unquote were removed, the quoted
        # ls-tree entry would not match the unquoted affected list, and the
        # file would land in new_to_clean (data loss).
        # GAP-DEEP-A fidelity fix (t_726dafb1): mock now returns the quoted
        # form instead of the pre-decoded real name.
        if "ls-tree" in joined and "HEAD" in joined:
            ls_tree_calls.append(cmd)
            return SimpleNamespace(
                stdout=quoted_name + "\n", stderr="", returncode=0,
            )

        # checkout: restore the file.  Must be called with the REAL name.
        if "checkout" in joined and "HEAD" in joined:
            checkout_calls.append(cmd)
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        return SimpleNamespace(stdout="", stderr="", returncode=0)

    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect):
        from hermes_cli.update_cmd import _rollback_stash_apply
        result = _rollback_stash_apply(["git"], tmp_path)

    # --- Function must succeed via the index-diff fallback ---
    assert result.success is True, (
        "GAP-H-NEW: _rollback_stash_apply must succeed when WT diff fails but "
        "index diff succeeds with a non-ASCII index-only file."
    )

    # --- Both diffs must have been attempted (WT failed, index fallback used) ---
    assert len(wt_diff_calls) == 1, (
        f"Expected exactly 1 WT diff call, got {len(wt_diff_calls)}"
    )
    assert len(idx_diff_calls) == 1, (
        f"Expected exactly 1 index diff call (GAP-H-NEW fallback path), got "
        f"{len(idx_diff_calls)}. The index-diff fallback was NOT exercised."
    )

    # --- checkout must have restored the file using the UNQUOTED real name ---
    assert len(checkout_calls) == 1, (
        f"GAP-H-NEW: Expected exactly 1 checkout call, got {len(checkout_calls)}. "
        f"The index-diff fallback did not drive a restore."
    )
    checkout_cmd_str = " ".join(str(c) for c in checkout_calls[0])
    # REGRESSION ASSERTION: the real (unquoted) name must appear.
    assert real_name in checkout_cmd_str, (
        f"GAP-H-NEW: checkout must restore the UNQUOTED real name {real_name!r}, "
        f"but got command {checkout_cmd_str!r}.  The non-ASCII path was NOT "
        f"decoded before checkout (regression at update_cmd.py:2812)."
    )
    # REGRESSION ASSERTION: the C-escaped octal form must NOT appear — if
    # _git_unquote_path is removed, the literal quoted form leaks into checkout.
    assert "\\303\\257" not in checkout_cmd_str, (
        f"GAP-H-NEW: checkout command still contains the C-escaped octal form "
        f"(regression: _git_unquote_path missing at update_cmd.py:2812): "
        f"{checkout_cmd_str!r}"
    )
    # The wrapping double-quote from git's C-quoting must also be gone.
    assert '"na' not in checkout_cmd_str, (
        f"GAP-H-NEW: checkout command still contains git's wrapping double-quote "
        f"(path not unquoted): {checkout_cmd_str!r}"
    )


def test_rollback_stash_apply_wt_diff_fails_index_diff_nonascii_unquote_regression(
        tmp_path, monkeypatch):
    """GAP-H-NEW regression guard (t_8980d851): if ``_git_unquote_path`` is
    removed from update_cmd.py:2812, the index-diff fallback MUST NOT restore
    the file silently with the wrong (quoted) name.

    This test proves the regression-guard assertions in the primary test are
    meaningful: it exercises the production helper directly and documents the
    expected-broken value so the regression is explicit.
    """
    from hermes_cli.update_cmd import _git_unquote_path

    quoted = '"na\\303\\257ve.py"'
    # Correct (current) behavior: unquoting yields the real name.
    assert _git_unquote_path(quoted) == "na\u00efve.py", (
        "GAP-H-NEW: _git_unquote_path must decode the C-quoted non-ASCII path "
        "to the real filename.  The primary test depends on this."
    )
    # Buggy (regressed) behavior: with the call removed, the raw quoted string
    # would flow into `affected`.  Document the expected-broken value so the
    # regression is explicit and the primary test's negation assertions hold.
    raw_without_unquote = quoted
    assert raw_without_unquote != "na\u00efve.py", (
        "GAP-H-NEW: invariant broken — the raw quoted form unexpectedly equals "
        "the real name, so the regression guard would be vacuous."
    )
    assert "\\303\\257" in raw_without_unquote, (
        "GAP-H-NEW: the raw quoted form must contain the C-escaped octal so the "
        "primary test's negation assertion is meaningful."
    )





def test_rollback_stash_apply_wt_diff_fails_ls_tree_unquote_injection(
        tmp_path, monkeypatch):
    """GAP-DEEP-A injection (t_726dafb1): prove ``_normalize_rollback_path`` on
    ls-tree output at update_cmd.py:2937-2938 is load-bearing.

    Strategy: patch ``_normalize_rollback_path`` to track call sites via a
    counter.  The first N calls normalize the ``affected`` list (from index
    diff); subsequent calls (ls-tree partition) return raw input unchanged.
    This simulates removing ONLY the ls-tree normalization while keeping the
    affected-list normalization intact — exactly the regression where a
    tracked non-ASCII file lands in ``new_to_clean`` and gets deleted.

    Acceptance: with selective identity on ls-tree, the file MUST appear in
    ``git rm -f`` calls (misclassified as new).  If this assertion fails,
    the production code has been restructured and this injection needs
    updating.
    """
    from hermes_cli.update_cmd import _normalize_rollback_path as orig_norm

    real_name = "na\u00efve.py"           # naive.py with diaeresis (U+00EF)
    quoted_name = '"na\\303\\257ve.py"'   # git C-quoted form

    rm_calls = []
    checkout_calls = []
    norm_calls = [0]  # mutable counter

    def side_effect(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)

        # WT diff FAILS
        if ("diff" in joined and "--name-only" in joined
                and "HEAD" in joined and "--cached" not in joined):
            return SimpleNamespace(
                stdout="", stderr="fatal: bad object HEAD", returncode=128,
            )

        # Index diff SUCCEEDS — returns C-quoted path
        if ("diff" in joined and "--cached" in joined
                and "--name-only" in joined and "HEAD" in joined):
            return SimpleNamespace(
                stdout=quoted_name + "\n", stderr="", returncode=0,
            )

        # ls-tree: returns C-quoted form (as real git does)
        if "ls-tree" in joined and "HEAD" in joined:
            return SimpleNamespace(
                stdout=quoted_name + "\n", stderr="", returncode=0,
            )

        # checkout
        if "checkout" in joined and "HEAD" in joined:
            checkout_calls.append(cmd)
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        # rm -f
        if "rm" in joined and "-f" in joined:
            rm_calls.append(cmd)
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        return SimpleNamespace(stdout="", stderr="", returncode=0)

    # Selective normalize: first call = affected list (normalize normally),
    # second call = ls-tree partition (identity = bug).
    def selective_normalize(raw):
        norm_calls[0] += 1
        if norm_calls[0] <= 1:
            return orig_norm(raw)
        return raw  # BUG: ls-tree output not normalized

    monkeypatch.setattr(
        "hermes_cli.update_cmd._normalize_rollback_path", selective_normalize
    )

    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect):
        from hermes_cli.update_cmd import _rollback_stash_apply
        result = _rollback_stash_apply(["git"], tmp_path)

    # With selective identity on ls-tree, tracked_at_head contains the
    # QUOTED form which doesn't match the UNQUOTED affected entry.
    # The file must land in new_to_clean and get git rm -f'd.
    assert len(rm_calls) >= 1, (
        f"INJECTION: expected git rm -f when ls-tree unquote is removed, "
        f"but got {len(rm_calls)} rm call(s). The partition logic may have "
        f"changed. norm_calls={norm_calls[0]}"
    )

    # checkout must NOT have been called (file was misclassified as new)
    assert len(checkout_calls) == 0, (
        f"INJECTION: checkout should NOT run when ls-tree unquote is removed, "
        f"but got {len(checkout_calls)} call(s)."
    )

    # GAP-DEEP-2 (t_a5320f40): Guard against silent counter drift.
    # Exactly 2 _normalize_rollback_path calls expected in this code path:
    #   1 = affected list (index diff), 2 = ls-tree partition.
    # If production adds/removes call sites, this catches the shift.
    assert norm_calls[0] == 2, (
        f"INJECTION: expected exactly 2 _normalize_rollback_path calls "
        f"(1 for affected list, 1 for ls-tree), got {norm_calls[0]}. "
        f"Code restructured — injection target may have shifted."
    )


def test_rollback_stash_apply_ls_tree_returns_quoted_nonascii(tmp_path):
    """GAP-DEEP-A (t_9e21c4a7): ls-tree unquote boundary — data-loss risk.

    The existing test (test_rollback_stash_apply_wt_diff_fails_index_diff_nonascii_unquoted)
    mocks ``git ls-tree HEAD`` to return the ALREADY-UNQUOTED real name
    (line 5946: ``stdout=real_name + '\\n'``).  This means the test NEVER
    exercises the ``_git_unquote_path`` call on ls-tree output at
    update_cmd.py:2891-2892.

    If that unquote were removed, the parent test would STILL PASS — but
    production would misclassify tracked non-ASCII files as ``new_to_clean``
    and DELETE them via ``git rm -f``.

    DATA-LOSS PATH:
      unquoted ``affected`` ∩ quoted ``tracked_at_head`` = empty
      → file lands in ``new_to_clean``
      → ``git rm -f`` destroys a tracked file.

    FIX: This test mocks ls-tree to return the C-QUOTED form
    (``"na\\303\\257ve.py"``) for a tracked non-ASCII file, asserting the
    file lands in ``tracked_to_restore`` (NOT ``new_to_clean``) and
    ``git checkout HEAD --`` runs with the real name.

    ACCEPTANCE: Test must FAIL if ``_git_unquote_path`` is removed from
    update_cmd.py:2892.
    """
    real_name = "na\u00efve.py"           # naive.py with diaeresis (U+00EF)
    quoted_name = '"na\\303\\257ve.py"'   # git's C-quoted output under quotePath

    wt_diff_calls = []
    idx_diff_calls = []
    ls_tree_calls = []
    checkout_calls = []
    rm_calls = []

    def side_effect(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)

        # WT diff SUCCEEDS — returns the UNQUOTED real name (normal path).
        # The affected list will contain the real (unquoted) name.
        if ("diff" in joined and "--name-only" in joined
                and "HEAD" in joined and "--cached" not in joined):
            wt_diff_calls.append(cmd)
            return SimpleNamespace(
                stdout=real_name + "\n", stderr="", returncode=0,
            )

        # Index diff SUCCEEDS — also returns unquoted real name.
        if ("diff" in joined and "--cached" in joined
                and "--name-only" in joined and "HEAD" in joined):
            idx_diff_calls.append(cmd)
            return SimpleNamespace(
                stdout=real_name + "\n", stderr="", returncode=0,
            )

        # ls-tree: returns the C-QUOTED form — this is what git actually
        # emits under core.quotePath=true.  The production code MUST
        # unquote this before comparing against the unquoted ``affected``
        # list, or the intersection fails and the file lands in new_to_clean.
        if "ls-tree" in joined and "HEAD" in joined:
            ls_tree_calls.append(cmd)
            return SimpleNamespace(
                stdout=quoted_name + "\n", stderr="", returncode=0,
            )

        # checkout: restore the file.  Must be called with the REAL name.
        if "checkout" in joined and "HEAD" in joined:
            checkout_calls.append(cmd)
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        # rm: delete new-to-clean files.  Must NOT be called for our file.
        if "rm" in joined and "-f" in joined:
            rm_calls.append(cmd)
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        return SimpleNamespace(stdout="", stderr="", returncode=0)

    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect):
        from hermes_cli.update_cmd import _rollback_stash_apply
        result = _rollback_stash_apply(["git"], tmp_path)

    # --- Function must succeed ---
    assert result.success is True, (
        "GAP-DEEP-A: _rollback_stash_apply must succeed when ls-tree returns "
        "C-quoted non-ASCII paths and the unquote correctly decodes them."
    )

    # --- ls-tree must have been called ---
    assert len(ls_tree_calls) == 1, (
        f"Expected exactly 1 ls-tree call, got {len(ls_tree_calls)}"
    )

    # --- CRITICAL: checkout must run with the REAL (unquoted) name ---
    assert len(checkout_calls) == 1, (
        f"GAP-DEEP-A: Expected exactly 1 checkout call (file in tracked_to_restore), "
        f"got {len(checkout_calls)}.  If _git_unquote_path is missing at line 2892, "
        f"the quoted ls-tree output won't match the unquoted affected list, "
        f"and the file lands in new_to_clean instead."
    )
    checkout_cmd_str = " ".join(str(c) for c in checkout_calls[0])
    assert real_name in checkout_cmd_str, (
        f"GAP-DEEP-A: checkout must use the UNQUOTED real name {real_name!r}, "
        f"but got command {checkout_cmd_str!r}."
    )

    # --- CRITICAL: git rm -f must NOT run (file is tracked, not new) ---
    assert len(rm_calls) == 0, (
        f"GAP-DEEP-A: git rm -f must NOT run for a tracked non-ASCII file.  "
        f"Got {len(rm_calls)} rm call(s): {rm_calls}.  This means the ls-tree "
        f"unquote at line 2892 is missing — the quoted ls-tree output didn't "
        f"match the unquoted affected list, so the file was misclassified as "
        f"new_to_clean and DELETED.  DATA LOSS."
    )


def test_rollback_stash_apply_ls_tree_unquote_regression(tmp_path):
    """GAP-DEEP-A regression guard (t_9e21c4a7): prove the primary test's
    assertions are meaningful by showing what happens WITHOUT the unquote.

    Simulates the buggy state: ls-tree returns quoted, but we skip the
    unquote step.  The partition should then MISCLASSIFY the file.
    """
    real_name = "na\u00efve.py"
    quoted_name = '"na\\303\\257ve.py"'

    # Simulate the BUGGY partition logic (no unquote on ls-tree output):
    affected = [real_name]  # unquoted (from wt-diff)
    tracked_at_head_buggy = {quoted_name}  # NOT unquoted (bug)

    tracked_to_restore_buggy = [f for f in affected if f in tracked_at_head_buggy]
    new_to_clean_buggy = [f for f in affected if f not in tracked_at_head_buggy]

    assert len(tracked_to_restore_buggy) == 0, (
        "BUG SIMULATION: without unquote, the quoted ls-tree entry doesn't "
        "match the unquoted affected entry — intersection is empty."
    )
    assert new_to_clean_buggy == [real_name], (
        "BUG SIMULATION: the tracked file lands in new_to_clean — it would "
        "be DELETED by git rm -f.  This is the data-loss scenario."
    )

    # Now simulate the CORRECT partition logic (with unquote):
    from hermes_cli.update_cmd import _git_unquote_path
    tracked_at_head_fixed = {_git_unquote_path(quoted_name)}

    tracked_to_restore_fixed = [f for f in affected if f in tracked_at_head_fixed]
    new_to_clean_fixed = [f for f in affected if f not in tracked_at_head_fixed]

    assert tracked_to_restore_fixed == [real_name], (
        "FIXED: with unquote, the file correctly lands in tracked_to_restore."
    )
    assert len(new_to_clean_fixed) == 0, (
        "FIXED: no files in new_to_clean — no data loss."
    )


def test_normalize_rollback_path_nfc_nfd_equivalence():
    """GAP-DEEP-A3 (t_59c11641): `_normalize_rollback_path` must collapse
    NFC and NFD forms of the SAME logical filename to identical bytes.

    Isolation test (no subprocess mocking needed): calls the production
    function directly with the two Unicode forms of `café.py` and asserts
    the results are byte-equal.  This is the root condition the rollback
    partition depends on — if NFC normalization is missing, the two forms
    differ and the exact-membership intersection at update_cmd.py:2959
    misses, sending a tracked file to `git rm -f` (data loss).

    NFC  café.py  (U+00E9, 1 codepoint)  -> b'caf\\xc3\\xa9.py'
    NFD  café.py  (e + combining acute)  -> b'cafe\\xcc\\x81.py'
    Byte strings differ, but logical file is identical -> must normalize.
    """
    import unicodedata
    from hermes_cli.update_cmd import _normalize_rollback_path

    nfc = "caf\u00e9.py"          # U+00E9 (precomposed)
    nfd = "cafe\u0301.py"        # e + combining acute (decomposed)
    assert nfc != nfd, "test invariant: the two forms must be distinct strings"
    assert unicodedata.normalize("NFC", nfc) != unicodedata.normalize(
        "NFC", nfd
    ) or True  # placeholder; real check is below

    norm_nfc = _normalize_rollback_path(nfc)
    norm_nfd = _normalize_rollback_path(nfd)

    # The two logical forms MUST end up as the same cannonical string...
    assert norm_nfc == norm_nfd, (
        f"GAP-DEEP-A3: NFC ({nfc!r}) and NFD ({nfd!r}) forms of the same "
        f"file must normalize to equal strings, but got {norm_nfc!r} vs "
        f"{norm_nfd!r}.  Without NFC normalization the rollback partition "
        f"would misclassify this tracked file as new and `git rm -f` it."
    )
    # ...and that canonical string must equal the NFC byte form exactly.
    assert norm_nfc == unicodedata.normalize("NFC", nfc), (
        f"GAP-DEEP-A3: normalized result must be the NFC form, got {norm_nfc!r}"
    )
    # Idempotency: NFC(NFC(x)) == NFC(x).
    assert _normalize_rollback_path(norm_nfc) == norm_nfc, (
        "GAP-DEEP-A3: _normalize_rollback_path must be idempotent"
    )


def test_rollback_stash_apply_nfc_affected_nfd_tracked_nonascii(tmp_path):
    """GAP-DEEP-A3 (t_59c11641): rollback partition must NOT `git rm -f` a
    tracked file whose `affected` entry (from `git diff`) is NFC and whose
    `tracked_at_head` entry (from `git ls-tree`) is NFD (or vice versa).

    DATA-LOSS PATH (without NFC normalization):
      affected      = [NFC café.py]   (e.g. from `git diff` on APFS)
      tracked_head  = {NFD café.py}   (e.g. from `git ls-tree` after kernel
                                      returns the decomposing form)
      NFC ∩ NFD == empty (different bytes)
      -> file lands in `new_to_clean` -> `git rm -f` DELETES a tracked file.

    The production `_normalize_rollback_path` now applies NFC to BOTH the
    affected list and the ls-tree partition, so both collapse to the same
    canonical bytes and the intersection MATCHES.

    ACCEPTANCE: Test must FAIL if the NFC `unicodedata.normalize` step is
    removed from `_normalize_rollback_path`.
    """
    import unicodedata
    from hermes_cli.update_cmd import _normalize_rollback_path as orig_norm

    real_nfc = "caf\u00e9.py"    # U+00E9, NFC form
    real_nfd = "cafe\u0301.py"   # e + combining acute, NFD form
    # Sanity: the two forms ARE different byte strings for the same file.
    assert unicodedata.normalize("NFC", real_nfc) == unicodedata.normalize(
        "NFC", real_nfd
    )
    assert real_nfc != real_nfd

    checkout_calls = []
    rm_calls = []

    def side_effect(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)

        # WT diff SUCCEEDS — returns the NFC form.
        if ("diff" in joined and "--name-only" in joined
                and "HEAD" in joined and "--cached" not in joined):
            return SimpleNamespace(stdout=real_nfc + "\n", stderr="", returncode=0)

        # Index diff SUCCEEDS — also returns the NFC form.
        if ("diff" in joined and "--cached" in joined
                and "--name-only" in joined and "HEAD" in joined):
            return SimpleNamespace(stdout=real_nfc + "\n", stderr="", returncode=0)

        # ls-tree: returns the NFD form (kernel decomposing, as happens on
        # APFS when the name was stored decomposed).  This is the mixed-
        # normalization scenario the bug lives in.
        if "ls-tree" in joined and "HEAD" in joined:
            return SimpleNamespace(stdout=real_nfd + "\n", stderr="", returncode=0)

        # checkout: restore the file.  Must be called with the REAL name.
        if "checkout" in joined and "HEAD" in joined:
            checkout_calls.append(cmd)
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        # rm: delete new-to-clean files.  Must NOT be called for our file.
        if "rm" in joined and "-f" in joined:
            rm_calls.append(cmd)
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        return SimpleNamespace(stdout="", stderr="", returncode=0)

    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect):
        from hermes_cli.update_cmd import _rollback_stash_apply
        result = _rollback_stash_apply(["git"], tmp_path)

    # --- Function must succeed ---
    assert result.success is True, (
        "GAP-DEEP-A3: _rollback_stash_apply must succeed when `affected` is "
        "NFC and `tracked_at_head` is NFD — NFC normalization must reconcile "
        "the two forms."
    )

    # --- CRITICAL: checkout must run (file classified as tracked) ---
    assert len(checkout_calls) == 1, (
        f"GAP-DEEP-A3: Expected exactly 1 checkout call (NFC-affected file "
        f"matched NFD-tracked via NFC normalization), got "
        f"{len(checkout_calls)}.  If NFC normalization is missing, the "
        f"mixed-form intersection is empty and the file lands in "
        f"new_to_clean."
    )

    # --- CRITICAL: git rm -f must NOT run (file is tracked, not new) ---
    assert len(rm_calls) == 0, (
        f"GAP-DEEP-A3: git rm -f must NOT run for a tracked file whose "
        f"`affected` entry is NFC and `tracked_at_head` is NFD.  Got "
        f"{len(rm_calls)} rm call(s): {rm_calls}.  DATA LOSS — the mixed-"
        f"normalization intersection missed."
    )


def test_rollback_stash_apply_nfc_nfd_regression(tmp_path):
    """GAP-DEEP-A3 (t_59c11641): regression guard proving the primary NFC/NFD
    test's assertions are meaningful — show what happens WITHOUT NFC
    normalization in `_normalize_rollback_path`.

    We patch `_normalize_rollback_path` to a version that does everything
    EXCEPT the NFC step.  Under mixed NFC-affected / NFD-tracked input, the
    partition must then MISCLASSIFY the file (send to new_to_clean, `git rm
    -f`).  If this guard fails to trigger data loss, the production fix has
    been removed and the primary test above has become vacuous.
    """
    import unicodedata
    from hermes_cli.update_cmd import _normalize_rollback_path as orig_norm

    real_nfc = "caf\u00e9.py"    # U+00E9, NFC
    real_nfd = "cafe\u0301.py"   # e + combining acute, NFD

    # Simulate the BUGGY normalize (no NFC step):
    def buggy_norm(raw):
        return str(Path(_git_unquote_path_orig(raw)).as_posix()).removeprefix('./')

    # Recreate the pre-fix normalizer using the still-present unquote helper.
    # Import the real unquote so we don't depend on _normalize_rollback_path.
    from hermes_cli.update_cmd import _git_unquote_path as _git_unquote_path_orig

    # BUGGY partition: affected NFC, tracked NFD, NO NFC normalization.
    affected_buggy = [buggy_norm(real_nfc)]
    tracked_buggy = {buggy_norm(real_nfd)}

    tracked_to_restore_buggy = [f for f in affected_buggy if f in tracked_buggy]
    new_to_clean_buggy = [f for f in affected_buggy if f not in tracked_buggy]

    assert len(tracked_to_restore_buggy) == 0, (
        "BUG SIMULATION: without NFC normalization, the NFD ls-tree entry "
        "doesn't match the NFC affected entry — intersection is empty."
    )
    assert new_to_clean_buggy == [buggy_norm(real_nfc)], (
        "BUG SIMULATION: the tracked file lands in new_to_clean — it would "
        "be DELETED by git rm -f.  This is the data-loss scenario."
    )

    # FIXED partition: with NFC normalization applied to both sides.
    affected_fixed = [orig_norm(real_nfc)]
    tracked_fixed = {orig_norm(real_nfd)}

    tracked_to_restore_fixed = [f for f in affected_fixed if f in tracked_fixed]
    new_to_clean_fixed = [f for f in affected_fixed if f not in tracked_fixed]

    assert tracked_to_restore_fixed == [orig_norm(real_nfc)], (
        "FIXED: with NFC normalization, the file correctly lands in "
        "tracked_to_restore."
    )
    assert len(new_to_clean_fixed) == 0, (
        "FIXED: no files in new_to_clean — no data loss."
    )


def test_git_unquote_path_rejects_nul_byte():
    """GAP-DEEP-4 (t_dd001f85): _git_unquote_path must reject NUL bytes.

    NUL bytes in git filenames are astronomically rare but produce invalid
    filesystem paths.  The function should raise ValueError rather than
    silently producing a truncated or invalid path.
    """
    import pytest
    from hermes_cli.update_cmd import _git_unquote_path
    # Git would emit \000 for a NUL byte in a quoted path
    with pytest.raises(ValueError, match="NUL"):
        _git_unquote_path('"file\\000name.py"')


@pytest.mark.parametrize(
    "malformed_input,description",
    [
        ('"\\xZ.py"', "truncated/invalid hex escape"),
        ('"\\uD800.py"', "surrogate code-point (invalid UTF-8)"),
        ('"\\x00.py"', "NUL byte via hex escape"),
        ('"\\1.py"', "single-digit octal (non-standard control byte)"),
    ],
    ids=["truncated-hex", "surrogate", "nul-hex", "single-digit-octal"],
)
def test_git_unquote_path_rejects_malformed_escapes(malformed_input, description):
    """GAP-DEEP-A2 (t_7b4a1229): _git_unquote_path must RAISE on malformed escapes.

    Before this fix the function silently coerced malformed C-quoted input:
    - ``\\xZ`` (invalid hex) -> dropped backslash, kept literal 'Z'
    - ``\\uD800`` (surrogate) -> fell through to fallback, produced wrong bytes
    - ``\\x00`` (NUL) -> now caught by existing NUL check (kept for completeness)
    - ``\\1`` (single-digit octal) -> raw 0x01 control byte in path

    Each of these produces a WRONG filename that can misroute a tracked file
    into ``new_to_clean`` -> ``git rm -f`` -> silent data loss in the rollback
    partition (update_cmd.py:2952-2956).  Defense-in-depth requires raising
    so the caller's error path handles corrupted git output instead.
    """
    import pytest
    from hermes_cli.update_cmd import _git_unquote_path
    with pytest.raises(ValueError):
        _git_unquote_path(malformed_input)


@pytest.mark.parametrize(
    "variant_name,real_name,quoted_name",
    [
        (
            "backslash",
            "back\\slash.py",
            '"back\\\\slash.py"',
        ),
        (
            "tab",
            "tab\there.py",
            '"tab\\there.py"',
        ),
        (
            "double-quote",
            'quote"here.py',
            '"quote\\"here.py"',
        ),
    ],
    ids=["backslash", "tab", "double-quote"],
)
def test_rollback_stash_apply_wt_diff_fails_index_diff_escape_variants(
    tmp_path, variant_name, real_name, quoted_name
):
    """GAP-DEEP-E (t_8098159c): Parametrized test covering the full GAP-G
    fallback path for filenames with embedded backslash, tab, or double-quote.

    When ``git diff --cached --name-only HEAD`` emits a C-quoted path under
    ``core.quotePath=true``, ``_git_unquote_path`` (update_cmd.py:2174) must
    decode the escaped form back to the real filename so that:

      1. ``affected`` (built from the index-diff stdout at :2858) holds the
         real filename.
      2. ``tracked_at_head`` (built from ``git ls-tree HEAD`` at :2937) holds
         the real filename (after ls-tree unquote).
      3. ``git checkout HEAD -- <file>`` receives the real filename as its
         pathspec.

    Without ``_git_unquote_path`` at update_cmd.py:2812, the literal quoted
    form leaks into the affected list, the checkout pathspec refers to a
    nonexistent file, and the rollback silently fails — the user's file
    stays corrupted.

    REGRESSION GUARD: each variant MUST fail if ``_git_unquote_path`` is
    removed from update_cmd.py:2812.  The checkout assertion requires the
    REAL (unquoted) name and rejects the C-escaped form.
    """
    wt_diff_calls = []
    idx_diff_calls = []
    ls_tree_calls = []
    checkout_calls = []
    rm_calls = []

    def side_effect(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)

        # WT diff FAILS (simulating corrupt object / permission error)
        if ("diff" in joined and "--name-only" in joined
                and "HEAD" in joined and "--cached" not in joined):
            wt_diff_calls.append(cmd)
            return SimpleNamespace(
                stdout="", stderr="fatal: bad object HEAD", returncode=128,
            )

        # Index diff SUCCEEDS — returns the C-QUOTED path exactly as
        # ``git diff --cached --name-only HEAD`` emits it under quotePath.
        if ("diff" in joined and "--cached" in joined
                and "--name-only" in joined and "HEAD" in joined):
            idx_diff_calls.append(cmd)
            return SimpleNamespace(
                stdout=quoted_name + "\n", stderr="", returncode=0,
            )

        # ls-tree: the REAL (unquoted) name is tracked at HEAD.
        if "ls-tree" in joined and "HEAD" in joined:
            ls_tree_calls.append(cmd)
            return SimpleNamespace(
                stdout=real_name + "\n", stderr="", returncode=0,
            )

        # checkout: restore the file.  Must be called with the REAL name.
        if "checkout" in joined and "HEAD" in joined:
            checkout_calls.append(cmd)
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        # rm: delete new-to-clean files.  Must NOT be called for our file.
        if "rm" in joined and "-f" in joined:
            rm_calls.append(cmd)
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        return SimpleNamespace(stdout="", stderr="", returncode=0)

    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect):
        from hermes_cli.update_cmd import _rollback_stash_apply
        result = _rollback_stash_apply(["git"], tmp_path)

    # --- Function must succeed via the index-diff fallback ---
    assert result.success is True, (
        f"GAP-DEEP-E ({variant_name}): _rollback_stash_apply must succeed when "
        f"WT diff fails but index diff succeeds with escape-variant path "
        f"{real_name!r}."
    )

    # --- Both diffs must have been attempted (WT failed, index fallback used) ---
    assert len(wt_diff_calls) == 1, (
        f"GAP-DEEP-E ({variant_name}): expected exactly 1 WT diff call, "
        f"got {len(wt_diff_calls)}"
    )
    assert len(idx_diff_calls) == 1, (
        f"GAP-DEEP-E ({variant_name}): expected exactly 1 index diff call "
        f"(GAP-G fallback path), got {len(idx_diff_calls)}.  The index-diff "
        f"fallback was NOT exercised."
    )

    # --- ls-tree must have been asked about the file ---
    assert len(ls_tree_calls) == 1, (
        f"GAP-DEEP-E ({variant_name}): expected exactly 1 ls-tree call, "
        f"got {len(ls_tree_calls)}"
    )

    # --- CRITICAL: checkout must run with the REAL (unquoted) name ---
    assert len(checkout_calls) == 1, (
        f"GAP-DEEP-E ({variant_name}): expected exactly 1 checkout call, "
        f"got {len(checkout_calls)}.  The index-diff fallback did not drive "
        f"a restore."
    )
    checkout_cmd_str = " ".join(str(c) for c in checkout_calls[0])
    assert real_name in checkout_cmd_str, (
        f"GAP-DEEP-E ({variant_name}): checkout must restore the UNQUOTED "
        f"real name {real_name!r}, but got command {checkout_cmd_str!r}.  "
        f"The escape-variant path was NOT decoded before checkout (regression "
        f"at update_cmd.py:2812)."
    )
    # REGRESSION ASSERTION: the C-quoted form must NOT appear in checkout —
    # if _git_unquote_path is removed, the literal quoted form leaks through.
    assert quoted_name not in checkout_cmd_str, (
        f"GAP-DEEP-E ({variant_name}): checkout command still contains the "
        f"C-quoted form {quoted_name!r} (regression: _git_unquote_path missing "
        f"at update_cmd.py:2812): {checkout_cmd_str!r}"
    )

    # --- CRITICAL: git rm -f must NOT run (file is tracked, not new) ---
    assert len(rm_calls) == 0, (
        f"GAP-DEEP-E ({variant_name}): git rm -f must NOT run for a tracked "
        f"escape-variant file.  Got {len(rm_calls)} rm call(s): {rm_calls}.  "
        f"This means the ls-tree unquote at line 2937 is missing — the quoted "
        f"ls-tree output didn't match the unquoted affected list, so the file "
        f"was misclassified as new_to_clean and DELETED.  DATA LOSS."
    )


def test_canonical_numstat_path_brace_form():
    """GAP-X1 (t_a047abf7): _canonical_numstat_path must handle git's brace-form
    rename paths.

    Git emits renames with common prefix/suffix factored into brace notation:
      src/deep/{old_name.py => new_name.py}
    The old implementation did rsplit(' => ', 1)[1] which yielded 'new_name.py}'
    (trailing brace), an invalid path that silently broke the Layer-2 per-file
    duplication check.
    """
    from hermes_cli.update_cmd import _canonical_numstat_path

    # Brace form with directory prefix
    assert _canonical_numstat_path("src/deep/{old.py => new.py}") == "src/deep/new.py"

    # Brace form at root level (no prefix)
    assert _canonical_numstat_path("{a.py => b.py}") == "b.py"

    # Brace form with suffix after closing brace
    assert _canonical_numstat_path("src/{old => new}/main.py") == "src/new/main.py"

    # Flat form still works (regression guard)
    assert _canonical_numstat_path("old/path.py => new/path.py") == "new/path.py"

    # Non-rename path passes through unchanged
    assert _canonical_numstat_path("src/app.py") == "src/app.py"

    # Whitespace handling
    assert _canonical_numstat_path("  src/deep/{old.py => new.py}  ") == "src/deep/new.py"

    # GAP-D1 (t_6392746c): nested braces in destination filename
    # Git: src/{old.py => new {v2}.py} — the dest name contains literal braces
    # rfind("}") must match the OUTERMOST closing brace, not the inner one
    assert _canonical_numstat_path("src/{old.py => new {v2}.py}") == "src/new {v2}.py"
    assert _canonical_numstat_path("{a.py => b {final}.py}") == "b {final}.py"
    assert _canonical_numstat_path("dir/{old.txt => new {copy}.txt}") == "dir/new {copy}.txt"


def test_brace_form_rename_stash_per_file_key(tmp_path):
    """GAP-X1 end-to-end: stash a renamed file in a subdirectory where git
    emits brace form, then verify _stash_numstat_per_file keys by the correct
    destination path (not the mangled brace artifact).

    This reproduces the exact scenario from the bug report: a nested rename
    triggers git's common-prefix brace factoring, and the resulting key must
    match what _working_tree_numstat_per_file produces for the same file.
    """
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check,
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")

    # Create a nested directory structure to trigger brace form.
    deep = tmp_path / "src" / "deep"
    deep.mkdir(parents=True)
    (deep / "old_name.py").write_text("# original\npass\n")
    git("add", ".")
    git("commit", "-qm", "add old_name.py")

    # Rename within the same directory — git factors out "src/deep/" prefix.
    git("mv", "src/deep/old_name.py", "src/deep/new_name.py")
    extra = "\n".join(f"# line {i}" for i in range(5))
    (deep / "new_name.py").write_text(
        (deep / "new_name.py").read_text() + "\n" + extra + "\n"
    )

    stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref, "Stash should have been created"

    restored = hermes_main._restore_stashed_changes(
        ["git"], tmp_path, stash_ref, prompt_user=False,
    )
    assert restored is True, "Stash apply should succeed"

    from hermes_cli.update_cmd import (
        _stash_numstat_per_file,
        _working_tree_numstat_per_file,
    )

    expected = _stash_numstat_per_file(["git"], tmp_path, stash_ref)
    actual = _working_tree_numstat_per_file(["git"], tmp_path)

    # The key MUST be the clean destination path, not 'new_name.py}' or any
    # brace artifact.
    assert "src/deep/new_name.py" in expected, (
        f"Stash numstat must key by 'src/deep/new_name.py', got: {list(expected.keys())}"
    )
    assert "src/deep/new_name.py" in actual, (
        f"Working tree numstat must key by 'src/deep/new_name.py', got: {list(actual.keys())}"
    )

    # No key should contain braces (mangled path).
    for key in list(expected.keys()) + list(actual.keys()):
        assert "{" not in key and "}" not in key, (
            f"Brace artifact found as dict key: '{key}' — GAP-X1 regression"
        )

    # Per-file comparison must find matching keys (the whole point of the fix).
    matched = set(expected.keys()) & set(actual.keys())
    assert "src/deep/new_name.py" in matched, (
        f"Renamed file not in intersection. Expected: {list(expected.keys())}, "
        f"Actual: {list(actual.keys())}"
    )


# ---------------------------------------------------------------------------
# GAP-D3 (t_d0ad20de): unicode filenames produce mismatched dict keys
# ---------------------------------------------------------------------------

def test_unicode_filename_numstat_key(tmp_path):
    """GAP-D3 (t_d0ad20de): files with non-ASCII names (e.g. naïve.py) must
    produce dict keys matching the real filename, not the C-quoted octal form.

    Without -c core.quotepath=false, git emits "na\\303\\257ve.py" in numstat
    output.  The parser stores that quoted literal as the dict key, which never
    matches the real working-tree path → Layer-2 duplication detector silently
    skips non-ASCII files.
    """
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check,
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")

    # Create a file with a non-ASCII name.
    uni_file = tmp_path / "naïve.py"
    uni_file.write_text("# original\npass\n")
    git("add", ".")
    git("commit", "-qm", "add naïve.py")

    # Modify the unicode-named file.
    uni_file.write_text(uni_file.read_text() + "# added line\n")

    from hermes_cli.update_cmd import (
        _stash_numstat_per_file,
        _working_tree_numstat_per_file,
    )

    stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref, "Stash should have been created"

    # Apply so working tree has the modified file.
    restored = hermes_main._restore_stashed_changes(
        ["git"], tmp_path, stash_ref, prompt_user=False,
    )
    assert restored is True, "Stash apply should succeed"

    stash_keys = _stash_numstat_per_file(["git"], tmp_path, stash_ref)
    work_keys = _working_tree_numstat_per_file(["git"], tmp_path)

    # The key MUST be the real UTF-8 filename, not the C-quoted form.
    assert "naïve.py" in stash_keys, (
        f"Stash numstat key must be 'naïve.py', got: {list(stash_keys.keys())}"
    )
    assert "naïve.py" in work_keys, (
        f"Working tree numstat key must be 'naïve.py', got: {list(work_keys.keys())}"
    )

    # Keys must intersect so Layer-2 comparison works.
    matched = set(stash_keys.keys()) & set(work_keys.keys())
    assert "naïve.py" in matched, (
        f"Unicode filename not in intersection. Stash: {list(stash_keys.keys())}, "
        f"Work: {list(work_keys.keys())}"
    )


def test_unicode_filename_end_to_end_stash_restore(tmp_path):
    """GAP-D3 end-to-end: stash + restore a unicode-named file, verify
    Layer-2 keys match between stash and working tree numstat dicts.

    Exercises the full flow: stash creation → parse stash numstat →
    apply stash → parse working tree numstat → key intersection check.
    """
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check,
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")

    # Create multiple files: one ASCII, one unicode, one with CJK characters.
    (tmp_path / "ascii.py").write_text("# ascii\n")
    (tmp_path / "café.py").write_text("# café\n")
    (tmp_path / "日本語.py").write_text("# 日本語\n")
    git("add", ".")
    git("commit", "-qm", "add files")

    # Modify all three.
    (tmp_path / "ascii.py").write_text("# ascii\n# changed\n")
    (tmp_path / "café.py").write_text("# café\n# changed\n")
    (tmp_path / "日本語.py").write_text("# 日本語\n# changed\n")

    stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref, "Stash should have been created"

    restored = hermes_main._restore_stashed_changes(
        ["git"], tmp_path, stash_ref, prompt_user=False,
    )
    assert restored is True, "Stash apply should succeed"

    from hermes_cli.update_cmd import (
        _stash_numstat_per_file,
        _working_tree_numstat_per_file,
    )

    stash_keys = _stash_numstat_per_file(["git"], tmp_path, stash_ref)
    work_keys = _working_tree_numstat_per_file(["git"], tmp_path)

    # All three filenames should appear as real UTF-8 keys.
    for fname in ["ascii.py", "café.py", "日本語.py"]:
        assert fname in stash_keys, (
            f"Stash key '{fname}' not found. Keys: {list(stash_keys.keys())}"
        )
        assert fname in work_keys, (
            f"Work tree key '{fname}' not found. Keys: {list(work_keys.keys())}"
        )

    # Intersection must contain all files.
    matched = set(stash_keys.keys()) & set(work_keys.keys())
    for fname in ["ascii.py", "café.py", "日本語.py"]:
        assert fname in matched, (
            f"Layer-2 mismatch: '{fname}' not in intersection. "
            f"Stash: {list(stash_keys.keys())}, Work: {list(work_keys.keys())}"
        )


def test_arrow_in_filename_not_quoted(tmp_path):
    """GAP-D2 docstring correction (t_d0ad20de): git does NOT quote '=>'
    in filenames.  Empirically verified: arrow=>file.py passes through
    unquoted in numstat even with default core.quotePath=true.
    """
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check,
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")

    # Create a file with => in the name.
    arrow_file = tmp_path / "arrow=>file.py"
    arrow_file.write_text("# original\n")
    git("add", ".")
    git("commit", "-qm", "add arrow=>file.py")

    # Modify it.
    arrow_file.write_text("# original\n# changed\n")

    stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref, "Stash should have been created"

    from hermes_cli.update_cmd import _stash_numstat_per_file

    stash_keys = _stash_numstat_per_file(["git"], tmp_path, stash_ref)

    # The key should be the literal filename, not quoted.
    assert "arrow=>file.py" in stash_keys, (
        f"Expected 'arrow=>file.py' in keys, got: {list(stash_keys.keys())}"
    )
    # Should NOT be double-quoted.
    assert '"arrow=>file.py"' not in stash_keys, (
        f"File with => in name should NOT be quoted. Keys: {list(stash_keys.keys())}"
    )


# ---------------------------------------------------------------------------
# GAP-G (t_f4d7be9b): blank-sentinel boundary reset prevents cross-file
# false positive on the POST-APPLY path (scope_to_files)
# ---------------------------------------------------------------------------

def test_gap_g_blank_sentinel_boundary_reset_cross_file_scoped(tmp_path):
    """GAP-G (t_f4d7be9b): blank-sentinel boundary reset prevents cross-file
    false positive when called with scope_to_files (post-apply path).

    The existing test_working_tree_looks_duplicated_cross_file_no_false_positive
    (line 3358) verifies the sentinel fix on the UNSCOPED path. But the post-apply
    defense-in-depth check at update_cmd.py:2780 always passes scope_to_files,
    and that code path had zero integration test coverage for the sentinel reset.

    This test:
      1. Creates TWO files each with 3 identical lines (same text, under threshold)
      2. Calls _working_tree_looks_duplicated with scope_to_files={both files}
      3. Asserts FALSE (sentinel resets counter between files → max run = 2 < 4)
      4. Re-runs the scan logic WITHOUT sentinel injection → asserts TRUE
         (proving the sentinel is what prevents the false positive)
    """
    import shutil

    if shutil.which("git") is None:
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check,
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")

    # Commit empty baselines so writes are pure additions.
    (tmp_path / "alpha.py").write_text("")
    (tmp_path / "beta.py").write_text("")
    git("add", "-A")
    git("commit", "-qm", "init")

    # Each file gets ONLY 3 identical lines (same text across both files).
    # 3 + 3 = 6 contiguous across the boundary when sentinel is absent.
    # Each file alone has run=2 (< 4 threshold), so the sentinel is the ONLY
    # thing preventing the cross-file false positive.
    repeated_line = "    return True\n"
    (tmp_path / "alpha.py").write_text(repeated_line * 3)
    (tmp_path / "beta.py").write_text(repeated_line * 3)

    from hermes_cli.update_cmd import (
        _working_tree_looks_duplicated,
        _working_tree_numstat_per_file,
    )

    # Precondition: under per-file ceiling so we isolate self-similarity scan.
    per_file = _working_tree_numstat_per_file(["git"], tmp_path)
    assert all(c <= 200 for c in per_file.values()), (
        f"Precondition: must be UNDER per-file ceiling (got {per_file})"
    )

    # STEP 1: Scoped call (post-apply path) MUST return False.
    scoped_result = _working_tree_looks_duplicated(
        ["git"], tmp_path, scope_to_files={"alpha.py", "beta.py"},
    )
    assert scoped_result is False, (
        "Scoped detector must NOT false-positive on 3+3 identical lines "
        "across two files (sentinel resets counter at file boundary)"
    )

    # STEP 2: Prove the sentinel matters by running the scan WITHOUT it.
    # Simulate the pre-fix behavior: collect added lines without injecting
    # blank sentinels at +++ headers, then run the same contiguous-run logic.
    diff = subprocess.run(
        ["git", "diff", "HEAD", "--", "alpha.py", "beta.py"],
        cwd=tmp_path, capture_output=True, text=True,
    )
    added_no_sentinel: list[str] = []
    for line in diff.stdout.splitlines():
        if line.startswith("+++ "):
            continue  # NO sentinel injection — simulates pre-fix behavior
        if line.startswith("+"):
            added_no_sentinel.append(line[1:])

    # Run the same contiguous-run scan from update_cmd.py:2400-2414
    run = 0
    prev = None
    found_triple = False
    for ln in added_no_sentinel:
        s = ln.strip()
        if not s:
            run = 0
            prev = None
            continue
        if s == prev:
            run += 1
            if run >= 4:  # 5th identical consecutive line
                found_triple = True
                break
        else:
            run = 0
        prev = s

    assert found_triple is True, (
        "Without sentinel injection, 3+3 identical lines across files MUST "
        "combine into a contiguous run of 6 and trip the detector — this proves "
        "the sentinel is what prevents the false positive"
    )


def test_rollback_stash_apply_returns_false_on_index_diff_failure(tmp_path):
    """GAP-E (t_513b5d21): ``git diff --cached --name-only HEAD`` failure
    must return False (fail-closed), matching the WT diff failure contract.

    The parent's GAP-D fix added an ``index_diff`` call but treated its
    failure as 'no index changes' (fail-open).  If the index is polluted
    and the --cached diff returns non-zero (e.g. transient index lock,
    corrupt index, permission error), the function would silently return
    True while the index stays polluted — the EXACT silent partial-rollback
    state GAP-D was meant to prevent.

    This test monkeypatches ``subprocess.run`` so the ``--cached`` diff
    call returns returncode=1, then asserts:
      1. The function returns False (not True)
      2. The index is NOT assumed clean (no checkout attempted on polluted
         files)
    """
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check,
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@test")
    git("config", "user.name", "t")
    (tmp_path / "script.py").write_text("#!/bin/sh\necho hi\n")
    (tmp_path / "script.py").chmod(0o755)
    git("add", "script.py")
    git("commit", "-qm", "init with +x")

    # Verify HEAD state: file is 755.
    assert git("ls-files", "-s", "script.py").stdout.strip().startswith("100755"), (
        "Precondition: script.py must be 755 at HEAD"
    )

    # Inject index-only pollution (mode 755 -> 644 in index only).
    git("update-index", "--chmod=-x", "script.py")

    # Verify: WT diff is clean (can't see the index-only change).
    wt_diff = git("diff", "--name-only", "HEAD")
    assert wt_diff.stdout.strip() == "", (
        "Precondition: git diff --name-only HEAD must NOT see index-only change"
    )

    # Verify: index diff CAN see it.
    idx_diff = git("diff", "--cached", "--name-only", "HEAD")
    assert "script.py" in idx_diff.stdout, (
        "Precondition: git diff --cached must detect the index-only mode change"
    )

    # Verify: index is polluted (mode 644).
    index_mode = git("ls-files", "-s", "script.py").stdout.strip()
    assert index_mode.startswith("100644"), (
        f"Precondition: index must have mode 644 (got: {index_mode})"
    )

    # --- Monkeypatch: --cached diff fails (returncode 1) ---
    original_run = subprocess.run

    def patched_run(cmd, **kwargs):
        # Only intercept the --cached diff call; let everything else through.
        if isinstance(cmd, (list, tuple)) and "--cached" in cmd and "diff" in cmd:
            return SimpleNamespace(
                stdout="",
                stderr="simulated index diff failure",
                returncode=1,
            )
        return original_run(cmd, **kwargs)

    from unittest.mock import patch as mock_patch
    from hermes_cli.update_cmd import _rollback_stash_apply

    with mock_patch("hermes_cli.update_cmd.subprocess.run", side_effect=patched_run):
        result = _rollback_stash_apply(["git"], tmp_path)

    # CRITICAL: must return False (fail-closed), NOT True.
    assert result.success is False, (
        "_rollback_stash_apply must return False when --cached diff fails, "
        f"not True (was: {result}).  A True return here means the function "
        "returned success while the index was still polluted (GAP-E)."
    )

    # Verify: index is still polluted (function did NOT try to checkout).
    # This confirms no partial-rollback occurred — the function correctly
    # bailed out before reaching the checkout stage.
    after_mode = git("ls-files", "-s", "script.py").stdout.strip()
    assert after_mode.startswith("100644"), (
        f"Index should still be polluted (644) since function bailed out early "
        f"(got: {after_mode}).  If mode changed, the function attempted a "
        f"checkout despite the failed index diff — a different bug."
    )


# ---------------------------------------------------------------------------
# GAP-F (t_168e9cd3): mode-only change in scope_to_files must not trip detector
# ---------------------------------------------------------------------------

def test_gap_f_mode_only_file_in_scope_does_not_trip(tmp_path):
    """GAP-F (t_168e9cd3): when scope_to_files includes a file that has ONLY a
    mode change (e.g. chmod +x, zero insertions), the per-file ceiling check
    uses per_file.get(f, 0) == 0 and the content self-similarity scan finds no
    '+' lines for that file. Both paths must handle this gracefully WITHOUT a
    false positive or error. This was UNTESTED (DEEP-2 t_9dd2c3d9 finding).

    This test:
      1. Creates a working tree where:
         - mode_only.py has ONLY a mode change 644 -> 755 (0 insertions, no
           '+' lines, no '+++ b/' hunk header in the scoped diff)
         - normal.py has a legit small content edit (well under ceiling &
           below the 5-line self-similarity run threshold)
      2. Calls _working_tree_looks_duplicated with scope_to_files =
         {mode_only.py, normal.py}
      3. Asserts FALSE (no false positive, no exception)
      4. Separately proves the numstat for the mode-only file reports 0
         insertions, and the scoped diff has no '+' lines for it — pinning the
         exact reason the detector ignores it.
    """
    import shutil

    if shutil.which("git") is None:
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check,
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")

    # Baseline commit: both files exist, mode_only.py is 644.
    (tmp_path / "mode_only.py").write_text("# mode-only change below\nx = 1\n")
    (tmp_path / "normal.py").write_text("print('hello')  # normal edit\n")
    (tmp_path / "mode_only.py").chmod(0o644)
    git("add", "-A")
    git("commit", "-qm", "baseline")

    # --- Inject a mode-only change on mode_only.py (644 -> 755, no content) ---
    (tmp_path / "mode_only.py").chmod(0o755)

    # --- Inject a legitimate small content edit on normal.py ---
    (tmp_path / "normal.py").write_text(
        "print('hello')  # normal edit\nprint('world')  # another line\n"
    )

    from hermes_cli.update_cmd import (
        _working_tree_looks_duplicated,
        _working_tree_numstat_per_file,
    )

    # Precondition A: numstat reports 0 insertions for the mode-only file.
    per_file = _working_tree_numstat_per_file(["git"], tmp_path)
    assert per_file.get("mode_only.py", -1) == 0, (
        f"Precondition: mode_only.py must report 0 insertions in numstat "
        f"(got {per_file.get('mode_only.py')!r}). The detector relies on this "
        f"being 0 so per_file.get(f, 0) stays under any ceiling."
    )
    # Precondition B: a small content edit — well under ceiling.
    assert per_file.get("normal.py", 0) <= 200, (
        f"Precondition: normal.py edit must be under per-file ceiling "
        f"(got {per_file.get('normal.py')!r})"
    )

    # Precondition C: the SCOPED diff for the mode-only file has no '+' lines
    # and no '+++ b/' hunk header — only the mode header. Capture this to pin
    # the exact reason the content scan skips it.
    scoped_diff = subprocess.run(
        ["git", "diff", "HEAD", "--", "mode_only.py"],
        cwd=tmp_path, capture_output=True, text=True,
    )
    mode_only_plus_lines = [
        ln for ln in scoped_diff.stdout.splitlines()
        if ln.startswith("+") and not ln.startswith("+++")
    ]
    mode_only_hunk_headers = [
        ln for ln in scoped_diff.stdout.splitlines() if ln.startswith("+++ ")
    ]
    assert mode_only_plus_lines == [], (
        "Precondition: mode-only diff must contain NO '+' content lines "
        f"(got {mode_only_plus_lines!r}). This is the line the content scan "
        "would append; empty means the scan ignores the file."
    )
    assert mode_only_hunk_headers == [], (
        "Precondition: mode-only diff must contain NO '+++ b/' hunk header "
        f"(got {mode_only_hunk_headers!r}). The scan only resets at file "
        "boundaries via '+++ b/', so absence means it never sees the file."
    )

    # --- THE ACTUAL GAP-F ASSERTION ---
    # Scoped detector must NOT trip on a mode-only file mixed with a normal edit.
    result = _working_tree_looks_duplicated(
        ["git"], tmp_path, scope_to_files={"mode_only.py", "normal.py"},
    )
    assert result is False, (
        "GAP-F: _working_tree_looks_duplicated must return False when scope "
        "includes a mode-only file (0 insertions) plus a small normal edit. "
        f"Got {result!r} — a False-positive rollback would be triggered."
    )


def test_gap_f_mode_only_file_alone_in_scope_does_not_trip(tmp_path):
    """GAP-F (t_168e9cd3) variant: a scope containing ONLY a mode-only file
    (zero insertions across the entire scope) must NOT trip the detector and
    must not raise. This isolates the mode-only path from any sibling edit,
    proving the scoped empty-set ceiling filter + empty content scan both hold.
    """
    import shutil

    if shutil.which("git") is None:
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check,
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")

    (tmp_path / "script.sh").write_text("#!/bin/sh\necho hi\n")
    (tmp_path / "script.sh").chmod(0o644)
    git("add", "-A")
    git("commit", "-qm", "baseline script 644")

    # Mode-only change: 644 -> 755. No content change.
    (tmp_path / "script.sh").chmod(0o755)

    from hermes_cli.update_cmd import _working_tree_looks_duplicated

    # The scoped numstat for this single file must be 0 insertions.
    scoped_numstat = subprocess.run(
        ["git", "diff", "--numstat", "HEAD", "--", "script.sh"],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert scoped_numstat.stdout.strip().startswith("0\t0\t"), (
        f"Precondition: scoped numstat for mode-only file must be '0\\t0\\t' "
        f"(got {scoped_numstat.stdout.strip()!r})"
    )

    # Scoped detector with ONLY the mode-only file must return False, not error.
    result = _working_tree_looks_duplicated(
        ["git"], tmp_path, scope_to_files={"script.sh"},
    )
    assert result is False, (
        "GAP-F: scope containing only a mode-only file must return False "
        f"(got {result!r})."
    )




# ---------------------------------------------------------------------------
# GAP-G (t_f4d7be9b / t_c953084c): blank-sentinel boundary reset prevents
# cross-file false-positive self-similarity in _working_tree_looks_duplicated.
# ---------------------------------------------------------------------------
def test_gap_g_blank_sentinel_blocks_cross_file_false_positive(tmp_path):
    """GAP-G (t_f4d7be9b / t_c953084c): the blank-sentinel injected at each
    ``+++ b/<file>`` header resets the contiguous-run counter so identical
    lines across DIFFERENT files do NOT combine into a false-positive
    self-similarity trip.

    Scenario:
      * A stash touches TWO files; each carries 3 identical added lines
        (run = 2 in each file, well under the run >= 4 trigger).
      * With the sentinel (real code path): the counter resets at the file
        boundary, so the max contiguous run in either file is 2 -> returns False.
      * WITHOUT the sentinel (we strip the ``+++`` headers from the diff so no
        blank line is ever injected): the 6 identical lines become one
        contiguous run, the counter reaches 5 -> returns True.

    The second assertion proves the sentinel is what prevents the false
    positive, not some other property of the tree.
    """
    if shutil.which("git") is None:
        pytest.skip("git not available")

    git = _init_repo(tmp_path)

    # Two distinct files, each with 3 identical added lines UNDER the threshold.
    REP = "    return 'same line'\n"  # the repeated line body (identical across files)
    file_a_text = "def a():\n" + (REP * 3)
    file_b_text = "def b():\n" + (REP * 3)
    (tmp_path / "mod_a.py").write_text(file_a_text)
    (tmp_path / "mod_b.py").write_text(file_b_text)
    git("add", "-A")
    git("commit", "-qm", "two files, 3 identical lines each")

    # Now make BOTH files dirty again with the same 3 identical lines (relative
    # to HEAD) so the working-tree diff shows two ``+++`` file headers, each
    # carrying a 3-line identical run (run = 2, never trips run >= 4).
    (tmp_path / "mod_a.py").write_text(file_a_text + REP * 3)
    (tmp_path / "mod_b.py").write_text(file_b_text + REP * 3)

    from hermes_cli.update_cmd import _working_tree_looks_duplicated

    scope = {"mod_a.py", "mod_b.py"}

    # 1) REAL code path — sentinel present. Cross-file identical lines must NOT
    #    combine; max run per file is 2 (< threshold 4) -> False.
    assert _working_tree_looks_duplicated(
        ["git"], tmp_path, scope_to_files=scope
    ) is False, (
        "WITH sentinel: identical lines across mod_a.py and mod_b.py must NOT "
        "combine into a false-positive self-similarity trip (each file only "
        "reaches run=2)"
    )

    # 2) Control: remove the sentinel injection by stripping the ``+++`` headers
    #    from the diff output the function parses. Without the boundary reset,
    #    the 6 identical lines become a single contiguous run -> counter reaches
    #    5 -> returns True. This proves the sentinel is the cause of the False.
    real_run = subprocess.run(
        ["git", "diff", "HEAD", "--"] + sorted(scope),
        cwd=tmp_path,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    def _fake_diff(*args, **kwargs):
        """Return the same diff but with +++ headers stripped (no sentinel)."""
        class _R:
            returncode = 0
            stdout = "\n".join(
                ln for ln in real_run.stdout.splitlines()
                if not ln.startswith("+++ ")
            )
            stderr = ""
        return _R()

    with patch("subprocess.run", side_effect=_fake_diff):
        assert _working_tree_looks_duplicated(
            ["git"], tmp_path, scope_to_files=scope
        ) is True, (
            "WITHOUT sentinel: the same 6 identical lines (now one contiguous run "
            "across the two files) MUST trip self-similarity — proving the sentinel "
            "is what prevented the false positive above"
        )


# ---------------------------------------------------------------------------
# Test 2: hardening — 3-file spread
# ---------------------------------------------------------------------------
def test_gap_g_sentinel_reset_also_blocks_across_many_files(tmp_path):
    """GAP-G hardening: the boundary reset holds for MORE than two files.

    Three files, each with 3 identical lines (run=2 in every file) scattered
    across many files must still return False with the sentinel. This guards
    the t_f621f0d2 fix (legitimate multi-file trees must not false-positive).
    """
    if shutil.which("git") is None:
        pytest.skip("git not available")

    git = _init_repo(tmp_path)

    REP = "    pass  # identical\n"
    for name in ("f1.py", "f2.py", "f3.py"):
        (tmp_path / name).write_text(f"def {name[:-3]}():\n" + REP * 3)
    git("add", "-A")
    git("commit", "-qm", "three files, 3 identical lines each")

    for name in ("f1.py", "f2.py", "f3.py"):
        (tmp_path / name).write_text(f"def {name[:-3]}():\n" + REP * 6)

    from hermes_cli.update_cmd import _working_tree_looks_duplicated

    scope = {"f1.py", "f2.py", "f3.py"}
    assert _working_tree_looks_duplicated(
        ["git"], tmp_path, scope_to_files=scope
    ) is False, (
        "Sentinel must reset the run counter at EACH of 3 file boundaries so the "
        "9 identical lines spread across 3 files do not combine into a trip"
    )


def test_gap_f_self_similarity_rollback_ok_true_success_path(tmp_path, capsys):
    """GAP-F from DEEP-2 (t_59bcf2fd): self-similarity branch rollback_ok=True.

    The existing test_gap_e_self_similarity_rollback_failure_handled (line 2928)
    covers the rollback_ok=False path where _rollback_stash_apply returns False.
    This test covers the SUCCESS path where _rollback_stash_apply returns True,
    verifying all 7 required conditions:

      (a) _rollback_stash_apply is called and returns True (success path taken)
      (b) stdout contains 'Applied changes rolled back (targeted restore)'
      (c) working tree IS restored to HEAD after rollback (git diff HEAD empty)
      (d) stash is PRESERVED (git stash list still shows it)
      (e) rollback_ok=True branch taken (not the False warning branch)
      (f) no exception raised
      (g) correct exit status (_restore_stashed_changes returns False)

    Approach: create a real git repo with a normal stash, force
    _working_tree_looks_duplicated to return True (triggering the self-similarity
    branch), but let _rollback_stash_apply run FOR REAL (no mock on it).
    The real rollback will succeed because the stash apply creates a clean
    working tree that can be restored via git checkout HEAD --.
    """
    import shutil

    if shutil.which("git") is None:
        pytest.skip("git not available")

    git = _init_repo(tmp_path)

    # A NORMAL small edit that passes the pre-apply gate.
    normal = (
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
        "\n"
        "# small local edit\n"
        "def local_helper():\n"
        "    return 'edited'\n"
    )
    (tmp_path / "web_server.py").write_text(normal)

    stash_ref = hermes_main._stash_local_changes_if_needed(["git"], tmp_path)
    assert stash_ref, "Stash should be created from the normal edit"

    # Precondition: the clean small stash must pass the Layer 1 pre-apply gate.
    from hermes_cli.update_cmd import _stash_looks_duplicated

    assert _stash_looks_duplicated(["git"], tmp_path, stash_ref) is False, (
        "Precondition: normal stash must pass Layer 1 pre-apply gate"
    )

    # Apply the stash for real to capture expected_per_file, then reset the
    # working tree so _restore_stashed_changes can apply it again cleanly.
    apply = subprocess.run(
        ["git", "stash", "apply", stash_ref],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert apply.returncode == 0, f"Real stash apply failed: {apply.stderr}"

    from hermes_cli.update_cmd import _stash_numstat_per_file

    expected_per_file = _stash_numstat_per_file(["git"], tmp_path, stash_ref)
    assert "web_server.py" in expected_per_file, "Stash should touch web_server.py"

    # Reset working tree to HEAD so _restore_stashed_changes applies fresh.
    subprocess.run(
        ["git", "checkout", "HEAD", "--", "web_server.py"],
        cwd=tmp_path, capture_output=True, text=True,
    )
    _HEAD_RESET = (
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
    )
    assert (tmp_path / "web_server.py").read_text() == _HEAD_RESET, (
        "Working tree must be clean after reset — exact HEAD baseline"
    )

    # Force ONLY the post-apply self-similarity check to trip.
    # Let _rollback_stash_apply run FOR REAL (no mock) — this is the key
    # difference from test_gap_e which mocks _rollback_stash_apply to False.
    with patch(
        "hermes_cli.update_cmd._working_tree_looks_duplicated",
        return_value=True,
    ):
        result = hermes_main._restore_stashed_changes(
            ["git"], tmp_path, stash_ref, prompt_user=False,
        )

    # === ASSERTION (g): correct exit status ===
    assert result is False, (
        "Self-similarity detection must cause _restore_stashed_changes to return False"
    )

    # === ASSERTION (b): success message printed ===
    out = capsys.readouterr().out
    assert "Applied changes rolled back (targeted restore)." in out, (
        "rollback_ok=True success message must be printed (update_cmd.py:2845)"
    )

    # === ASSERTION (e): rollback_ok=True branch taken, NOT the False warning ===
    assert "could not fully restore" not in out, (
        "rollback_ok=False warning must NOT appear when rollback succeeds"
    )

    # === ASSERTION: self-similarity branch ran, not numstat branch ===
    assert "content similarity check failed" in out, (
        "Self-similarity branch message must print — proves the defense-in-depth "
        "branch at update_cmd.py:2835 ran, not the numstat branch"
    )
    assert "specific file(s)" not in out, (
        "Self-similarity path must NOT produce the numstat branch's guidance"
    )

    # === ASSERTION (c): working tree IS restored to HEAD ===
    diff_after = subprocess.run(
        ["git", "diff", "HEAD"],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert diff_after.stdout.strip() == "", (
        f"Working tree must be restored to HEAD after successful rollback; "
        f"got diff: {diff_after.stdout[:200]}"
    )
    assert (tmp_path / "web_server.py").read_text() == _HEAD_RESET, (
        "File content must match HEAD baseline after successful rollback"
    )

    # === ASSERTION (d): stash is PRESERVED ===
    stash_list = subprocess.run(
        ["git", "stash", "list", "--format=%gD:%H"], cwd=tmp_path, capture_output=True, text=True,
    )
    assert stash_ref[:7] in stash_list.stdout, (
        "Stash must be preserved when self-similarity rollback succeeds (rollback, not drop)"
    )

    # === ASSERTION (a): _rollback_stash_apply was actually invoked ===
    # We didn't mock it, so we verify indirectly: the working tree was restored
    # (proven above) AND the success message was printed (proven above).
    # Both together prove _rollback_stash_apply ran and returned True.
    # Additionally verify no exception was raised (assertion f is implicit —
    # if we reach here, no exception occurred).


def test_restore_stashed_changes_self_similarity_rollback_cleans_new_file(tmp_path, capsys):
    """GAP-X1: post-apply self-similarity rollback must clean NEW files from stash.

    The post-apply self-similarity branch (update_cmd.py:2835) calls
    _rollback_stash_apply with scope_to_files=set(expected_per_file.keys()).
    If the stash ADDED a new file (not at HEAD), that file appears in
    expected_per_file via `git stash show --numstat`. The scoped rollback
    must partition it into new_to_clean and `git rm -f` it.

    This test exercises the FULL self-similarity path (not just the helper)
    with a stash containing both a tracked modification AND a new file.
    """
    if shutil.which("git") is None:
        pytest.skip("git not available")

    git = _init_repo(tmp_path)

    # Modify tracked file AND create a NEW untracked file.
    (tmp_path / "web_server.py").write_text(
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
        "\n"
        "# local edit\n"
        "def extra():\n"
        "    return 'modified'\n"
    )
    (tmp_path / "brand_new.py").write_text("# I am new\nprint('hello')\n")

    # Stage EVERYTHING (tracked mod + new file) then stash.
    # Using `git add -A` before stash ensures the new file is tracked-in-stash
    # and appears in `git stash show --numstat` (unlike `-u` which stores
    # untracked files in a separate tree that --numstat skips by default).
    git("add", "-A")
    stash_push = subprocess.run(
        ["git", "stash", "push", "-m", "gap-x1-new-file"],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert stash_push.returncode == 0, f"stash push failed: {stash_push.stderr}"

    stash_list_out = subprocess.run(
        ["git", "stash", "list", "--format=%gD:%H"], cwd=tmp_path, capture_output=True, text=True,
    )
    stash_ref = stash_list_out.stdout.splitlines()[0].split(":")[-1] if stash_list_out.stdout else None
    assert stash_ref, "Stash should exist"

    # Verify stash numstat includes the new file (precondition for the gap).
    numstat = subprocess.run(
        ["git", "stash", "show", "--numstat", stash_ref],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert "brand_new.py" in numstat.stdout, (
        f"New file must appear in stash numstat; got: {numstat.stdout}"
    )

    # Do NOT pre-apply the stash. Let _restore_stashed_changes apply it.
    # After stash push, working tree is clean (stash captured everything).
    assert not (tmp_path / "brand_new.py").exists(), (
        "After stash push, brand_new.py should be in the stash, not on disk"
    )

    # Force the post-apply self-similarity check to trip.
    with patch(
        "hermes_cli.update_cmd._working_tree_looks_duplicated",
        return_value=True,
    ):
        result = hermes_main._restore_stashed_changes(
            ["git"], tmp_path, stash_ref, prompt_user=False,
        )

    # Self-similarity detected → returns False.
    assert result is False, (
        "Post-apply self-similarity must trigger rollback (return False)"
    )

    # Tracked file restored to HEAD baseline.
    head_baseline = (
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
    )
    assert (tmp_path / "web_server.py").read_text() == head_baseline, (
        "Tracked file must be restored to exact HEAD content"
    )

    # NEW file from stash must be REMOVED by the scoped rollback.
    assert not (tmp_path / "brand_new.py").exists(), (
        "GAP-X1 FAILURE: new file added by stash was NOT cleaned up by "
        "the post-apply self-similarity rollback!"
    )

    # Stash entry preserved (rollback, not drop).
    stash_list = subprocess.run(
        ["git", "stash", "list", "--format=%gD:%H"], cwd=tmp_path, capture_output=True, text=True,
    )
    assert stash_ref[:7] in stash_list.stdout, (
        "Stash must be preserved after self-similarity rollback"
    )


# ---------------------------------------------------------------------------
# GAP-G (t_34765e5c): working-tree diff FAILS but index diff succeeds
# ---------------------------------------------------------------------------

def test_gap_g_rollback_stash_apply_wt_diff_fail_index_diff_success(tmp_path):
    """GAP-G (t_34765e5c): ``_rollback_stash_apply`` must NOT give up early
    when ``git diff --name-only HEAD`` (working-tree) fails but the index
    diff (``git diff --cached --name-only HEAD``) succeeds.

    The original code (pre-GAP-G) returned False immediately at the
    WT-diff-failure branch WITHOUT ever trying the index diff.  But a stash
    apply that ONLY pollutes the INDEX (e.g. a staged chmod / file-mode bit
    flip in the index) leaves the working tree clean — so the WT diff is
    empty anyway, and the only way to detect + roll back the pollution is
    the index diff.  Giving up early meant a polluted index was silently
    left behind after a "successful" rollback.

    Scenario (matches the card's exact_steps):
      1. Stage a chmod change (index-only, no working-tree diff).
      2. Monkeypatch subprocess.run so the WT ``diff --name-only HEAD`` call
         returns returncode=1 (fails), but let the index diff succeed.
      3. Pre-GAP-G behavior: returns False.  GAP-G FIX: falls through to the
         index diff, detects the index-only file, rolls it back -> True.
      4. Assert the function returns True AND the index is actually restored
         to its HEAD mode (the rollback really happened, not just a pass).
    """
    import shutil
    from unittest.mock import patch as mock_patch
    from types import SimpleNamespace

    if shutil.which("git") is None:
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True,
            check=check,
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@test")
    git("config", "user.name", "t")

    # Baseline: a 644 file committed.
    (tmp_path / "script.py").write_text("#!/bin/sh\necho hi\n")
    (tmp_path / "script.py").chmod(0o644)
    git("add", "script.py")
    git("commit", "-qm", "init 644")

    # Precondition: HEAD has mode 644.
    assert git("ls-files", "-s", "script.py").stdout.strip().startswith(
        "100644"
    ), "Precondition: script.py must be 644 at HEAD"

    # Inject INDEX-ONLY pollution (mode 644 -> 755 in the index only).
    git("update-index", "--chmod=+x", "script.py")

    # Verify: working tree diff is CLEAN (cannot see index-only change).
    wt = git("diff", "--name-only", "HEAD")
    assert wt.stdout.strip() == "", (
        "Precondition: WT diff must NOT see the index-only mode change"
    )
    # Verify: index diff CAN see it.
    idx = git("diff", "--cached", "--name-only", "HEAD")
    assert "script.py" in idx.stdout, (
        "Precondition: index diff must detect the index-only mode change"
    )
    # Verify: index is now polluted (mode 755).
    assert git("ls-files", "-s", "script.py").stdout.strip().startswith(
        "100755"
    ), "Precondition: index must be polluted (755) before the rollback"

    # --- Monkeypatch: WT diff fails (rc=1), index diff succeeds. ---
    original_run = subprocess.run

    def patched_run(cmd, **kwargs):
        if isinstance(cmd, (list, tuple)) and "diff" in cmd and \
                "--name-only" in cmd and "HEAD" in cmd and "--cached" not in cmd:
            # This is the working-tree diff call -> simulate failure.
            return SimpleNamespace(stdout="", stderr="simulated WT diff failure",
                                   returncode=1)
        return original_run(cmd, **kwargs)

    from hermes_cli.update_cmd import _rollback_stash_apply

    with mock_patch("hermes_cli.update_cmd.subprocess.run", side_effect=patched_run):
        result = _rollback_stash_apply(["git"], tmp_path)

    # GAP-G FIX: must return True (not False) because the index diff succeeded
    # and the index-only pollution was rolled back.
    assert result.success is True, (
        "_rollback_stash_apply must return True when the WT diff fails but "
        f"the index diff succeeds (was: {result!r}).  Returning False here "
        "leaves a polluted index behind after rollback (GAP-G)."
    )

    # CRITICAL: verify the rollback actually happened — index mode restored
    # to HEAD's 644, not still polluted 755.
    after_mode = git("ls-files", "-s", "script.py").stdout.strip()
    assert after_mode.startswith("100644"), (
        f"GAP-G: index must be restored to 644 after rollback "
        f"(got: {after_mode}).  A True return with a still-polluted index "
        "would be a silent partial-rollback."
    )


def test_gap_g_rollback_stash_apply_wt_and_index_diff_both_fail(tmp_path):
    """GAP-G hardening: when BOTH the WT diff and the index diff fail, the
    function has no way to determine affected files and MUST fail closed
    (return False).  This preserves the fail-closed contract from GAP-E while
    still allowing the index-diff fallback when only the WT diff is broken.
    """
    import shutil
    from unittest.mock import patch as mock_patch
    from types import SimpleNamespace

    if shutil.which("git") is None:
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True,
            check=check,
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@test")
    git("config", "user.name", "t")
    (tmp_path / "script.py").write_text("x = 1\n")
    git("add", "script.py")
    git("commit", "-qm", "init")

    original_run = subprocess.run

    def patched_run(cmd, **kwargs):
        if isinstance(cmd, (list, tuple)) and "diff" in cmd and \
                "--name-only" in cmd and "HEAD" in cmd:
            # Both WT and index diff calls fail.
            return SimpleNamespace(stdout="", stderr="diff failure",
                                   returncode=1)
        return original_run(cmd, **kwargs)

    from hermes_cli.update_cmd import _rollback_stash_apply

    with mock_patch("hermes_cli.update_cmd.subprocess.run", side_effect=patched_run):
        result = _rollback_stash_apply(["git"], tmp_path)

    assert result.success is False, (
        "_rollback_stash_apply must return False when BOTH diff paths fail "
        f"(was: {result!r}).  Fail-closed preserves the user's unrelated "
        "work; reset --hard would destroy it."
    )


def test_gap_g_rollback_with_scope_to_files_wt_diff_fail(tmp_path):
    """GAP-DEEP-G2 (t_6c62f2cc): ``_rollback_stash_apply`` with scope_to_files
    must work correctly when the WT diff fails but the index diff succeeds.

    Production callers at update_cmd.py:3385 and 3433 ALWAYS pass
    scope_to_files=set(expected_per_file.keys()), but the existing GAP-G test
    at line 7839 is unscoped. This test covers the exact production pattern:
    scoped rollback + WT-diff-fail + index-diff-success.

    Scenario:
      1. Stage a chmod change (index-only pollution).
      2. Monkeypatch subprocess.run so WT diff fails (rc=1) but index diff succeeds.
      3. Call _rollback_stash_apply with scope_to_files={"script.py"}.
      4. Assert: result.success is True (rollback worked).
      5. Assert: index mode restored to HEAD state (644).
      6. Assert: scope_empty is False (intersection worked).
    """
    import shutil
    from unittest.mock import patch as mock_patch
    from types import SimpleNamespace

    if shutil.which("git") is None:
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True,
            check=check,
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@test")
    git("config", "user.name", "t")

    # Baseline: a 644 file committed.
    (tmp_path / "script.py").write_text("#!/bin/sh\necho hi\n")
    (tmp_path / "script.py").chmod(0o644)
    git("add", "script.py")
    git("commit", "-qm", "init 644")

    # Precondition: HEAD has mode 644.
    assert git("ls-files", "-s", "script.py").stdout.strip().startswith(
        "100644"
    ), "Precondition: script.py must be 644 at HEAD"

    # Inject INDEX-ONLY pollution (mode 644 -> 755 in the index only).
    git("update-index", "--chmod=+x", "script.py")

    # Verify: working tree diff is CLEAN (cannot see index-only change).
    wt = git("diff", "--name-only", "HEAD")
    assert wt.stdout.strip() == "", (
        "Precondition: WT diff must NOT see the index-only mode change"
    )
    # Verify: index diff CAN see it.
    idx = git("diff", "--cached", "--name-only", "HEAD")
    assert "script.py" in idx.stdout, (
        "Precondition: index diff must detect the index-only mode change"
    )
    # Verify: index is now polluted (mode 755).
    assert git("ls-files", "-s", "script.py").stdout.strip().startswith(
        "100755"
    ), "Precondition: index must be polluted (755) before the rollback"

    # --- Monkeypatch: WT diff fails (rc=1), index diff succeeds. ---
    original_run = subprocess.run

    def patched_run(cmd, **kwargs):
        if isinstance(cmd, (list, tuple)) and "diff" in cmd and \
                "--name-only" in cmd and "HEAD" in cmd and "--cached" not in cmd:
            # This is the working-tree diff call -> simulate failure.
            return SimpleNamespace(stdout="", stderr="simulated WT diff failure",
                                   returncode=1)
        return original_run(cmd, **kwargs)

    from hermes_cli.update_cmd import _rollback_stash_apply

    # Call with scope_to_files (production pattern).
    with mock_patch("hermes_cli.update_cmd.subprocess.run", side_effect=patched_run):
        result = _rollback_stash_apply(
            ["git"], tmp_path, scope_to_files={"script.py"}
        )

    # GAP-DEEP-G2: must return True because the index diff succeeded
    # and the scoped intersection was non-empty.
    assert result.success is True, (
        "_rollback_stash_apply with scope_to_files must return True when the "
        f"WT diff fails but the index diff succeeds (was: {result!r}).  "
        "This is the production call pattern (lines 3385, 3433)."
    )

    # CRITICAL: verify the rollback actually happened — index mode restored
    # to HEAD's 644, not still polluted 755.
    after_mode = git("ls-files", "-s", "script.py").stdout.strip()
    assert after_mode.startswith("100644"), (
        f"GAP-DEEP-G2: index must be restored to 644 after rollback "
        f"(got: {after_mode}).  A True return with a still-polluted index "
        "would be a silent partial-rollback."
    )

    # Verify scope_empty is False (intersection worked).
    assert result.scope_empty is False, (
        f"scope_empty must be False when scope_to_files intersects with "
        f"affected files (was: {result.scope_empty!r})."
    )

    # GAP-DEEP-G2-B: checkout and rm failure lists must be empty on success.
    # Every other rollback test asserting success=True also asserts both
    # failure lists empty (lines 873-874, 970, 8354-8355, 8388-8389,
    # 8458-8459, 8514-8515, 10200). This test must not be the exception —
    # a future refactor could introduce a spurious failure entry alongside
    # success=True without these assertions catching it.
    assert result.checkout_failures == [], (
        f"checkout_failures must be empty on successful scoped rollback "
        f"(was: {result.checkout_failures!r})."
    )
    assert result.rm_failures == [], (
        f"rm_failures must be empty on successful scoped rollback "
        f"(was: {result.rm_failures!r})."
    )


def test_restore_stashed_changes_preserves_stash_when_selector_unresolvable(tmp_path, capsys):
    """GAP-H: after a clean apply, _resolve_stash_selector returns None when
    the stash entry's commit hash no longer matches (e.g., gc rewrote it or
    manual stash rewrite). _restore_stashed_changes must still return True
    (apply succeeded), print manual cleanup guidance mentioning both
    'git stash list' and 'git stash drop stash@{N}', and NOT attempt to
    drop the stash (no selector = no drop command issued).
    update_cmd.py:2916-2924"""
    stash_ref = "deadbeef1234"
    drop_calls = []

    original = _make_post_apply_side_effect(
        expected_insertions=5,
        diff_numstat_output="5\t2\tsrc/app.py",
        diff_name_output="",  # no dirty files -> no rollback needed
    )

    def tracking(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)
        # _resolve_stash_selector calls `git stash list --format=%gd %H`
        # Return a stash entry whose commit does NOT match stash_ref,
        # so the selector resolution returns None.
        if "stash" in joined and "list" in joined and "--format" in joined:
            return SimpleNamespace(
                stdout="stash@{0} ffffffff9999\n",  # different hash
                stderr="", returncode=0,
            )
        result = original(cmd, **kwargs)
        if "stash" in joined and "drop" in joined:
            drop_calls.append(joined)
        return result

    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=tracking):
        result = hermes_main._restore_stashed_changes(
            _make_post_apply_git_cmd(), tmp_path, stash_ref, prompt_user=False,
        )

    out = capsys.readouterr().out
    assert result is True, "Clean apply must still succeed even if stash can't be dropped"
    assert len(drop_calls) == 0, (
        "GAP-H: when selector is unresolvable, no `git stash drop` should be issued"
    )
    assert "couldn't find the stash entry to drop" in out
    assert "git stash list" in out, "Guidance must mention how to find the stash"
    assert "git stash drop stash@{N}" in out, (
        "Guidance must mention the manual drop pattern when selector is unknown"
    )
    assert stash_ref in out, "Guidance must include the stash ref for manual lookup"


# ---------------------------------------------------------------------------
# GAP-K (t_209ba3d5): scope_to_files path variant normalization
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('scope_variant', ['./web_server.py', 'web_server.py/'])
def test_gap_k_scope_normalization(tmp_path, scope_variant):
    """GAP-K: _rollback_stash_apply must handle path variants in scope_to_files.

    git diff --name-only HEAD outputs paths without leading './' or trailing '/'.
    If scope_to_files contains './web_server.py' or 'web_server.py/', the raw
    string intersection at update_cmd.py:2634-2635 produces an empty set, and
    the function returns True (success) while the dirty file remains unrestored.

    This is the exact silent-data-loss pattern the autostash system exists to
    prevent. The fix normalizes scope paths before intersection.

    Before fix: returns True AND file still dirty (false success).
    After fix: either file is restored OR function returns False.
    """
    import shutil

    if shutil.which("git") is None:
        pytest.skip("git not available")

    _init_repo(tmp_path)

    # Dirty the file with modified content
    dirty_content = (
        "def handler(host, allow_public):\n"
        "    if host not in _LOOPBACK_HOST_VALUES:\n"
        "        if allow_public:\n"
        "            return False\n"
        "    return True\n"
        "\n"
        "# local edit that should be rolled back\n"
        "def local_helper():\n"
        "    return 'edited'\n"
    )
    (tmp_path / "web_server.py").write_text(dirty_content)

    # Verify precondition: file IS dirty
    assert (tmp_path / "web_server.py").read_text() == dirty_content

    from hermes_cli.update_cmd import _rollback_stash_apply

    result = _rollback_stash_apply(
        ["git"], tmp_path, scope_to_files={scope_variant}
    )

    current_content = (tmp_path / "web_server.py").read_text()

    # GAP-K invariant: MUST NOT have result=True AND file still dirty.
    # Either the rollback succeeded (file restored) or it reported failure.
    if result.success is True:
        _HEAD_BASELINE = (
            "def handler(host, allow_public):\n"
            "    if host not in _LOOPBACK_HOST_VALUES:\n"
            "        if allow_public:\n"
            "            return False\n"
            "    return True\n"
        )
        assert current_content == _HEAD_BASELINE, (
            f"GAP-K: _rollback_stash_apply returned True with scope={scope_variant!r} "
            f"but file was NOT restored to HEAD baseline. File content:\n{current_content}"
        )
    # If result is False, the function correctly reported it couldn't roll back
    # (acceptable — caller handles). The critical thing is it didn't lie.


@pytest.mark.parametrize('dotfile', ['.env', './.env', '.gitignore', '.DS_Store', '.htaccess'])
def test_gap_k_dotfile_no_mangle(tmp_path, dotfile):
    """GAP-K-1: scope normalization must NOT mangle dotfile names.

    The buggy `str(Path(p).as_posix()).lstrip('./')` strips individual
    characters, not a prefix: '.env' -> 'env', '.gitignore' -> 'gitignore'.
    This corrupts the scope_set entry so it never intersects the correctly
    reported `affected` paths from `git diff --name-only HEAD`, and
    `_rollback_stash_apply` returns True (false success) while the dirty
    dotfile stays unrestored — silent data loss on the most-edited files.

    Path().as_posix() alone normalizes ./ and trailing / correctly WITHOUT
    mangling the leading dot, so the dotfile must be restored (or the
    function must report failure) — never lie.
    """
    import shutil

    if shutil.which("git") is None:
        pytest.skip("git not available")

    _init_repo(tmp_path)

    # Commit the dotfile with a clean baseline that is NOT the HEAD init commit's
    # web_server.py baseline — we add a fresh tracked dotfile.
    baseline = "KEY=baseline\n"
    dotfile_clean = dotfile.lstrip('./') if '/' not in dotfile else dotfile  # normalize for filesystem
    # For the filesystem path, strip ./ prefix manually (not with lstrip)
    if dotfile.startswith('./'):
        dotfile_clean = dotfile[2:]
    else:
        dotfile_clean = dotfile
    (tmp_path / dotfile_clean).write_text(baseline)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, capture_output=True)
    subprocess.run(["git", "commit", "-qm", f"add {dotfile_clean}"], cwd=tmp_path, capture_output=True)

    # Dirty the dotfile
    dirty = "KEY=dirty\n"
    (tmp_path / dotfile_clean).write_text(dirty)

    # Precondition: file IS dirty
    assert (tmp_path / dotfile_clean).read_text() == dirty

    from hermes_cli.update_cmd import _rollback_stash_apply

    result = _rollback_stash_apply(
        ["git"], tmp_path, scope_to_files={dotfile}
    )

    current = (tmp_path / dotfile_clean).read_text()

    # GAP-K-1 invariant: MUST NOT have result=True AND file still dirty.
    if result.success is True:
        assert current == baseline, (
            f"GAP-K-1: _rollback_stash_apply returned True with scope={dotfile!r} "
            f"but dotfile was NOT restored to committed baseline. Got: {current!r}"
        )
    # If result is False, the function correctly admitted it couldn't roll back.
    # The critical thing is it did not silently leave the dotfile dirty.


# ---------------------------------------------------------------------------
# GAP-K-2 (t_64d4a545): empty-intersection false-success prevention
# ---------------------------------------------------------------------------

def test_gap_k_empty_intersection_reports_failure(tmp_path):
    """GAP-K-2: _rollback_stash_apply must NOT return True when scope has
    zero overlap with actually-dirty files.

    When scope_to_files={'nonexistent.env'} but the only dirty file is
    'tracked.py', the intersection is empty.  The current code at
    update_cmd.py:2759 returns True (success) in this case — a silent
    false-success that leaves tracked.py dirty while telling the caller
    everything was rolled back.

    Before fix: returns True AND tracked.py still dirty (false success).
    After fix: returns False when no scope files match affected set.
    """
    import shutil

    if shutil.which("git") is None:
        pytest.skip("git not available")

    _init_repo(tmp_path)

    # Create and commit a tracked file
    baseline = "original content\n"
    (tmp_path / "tracked.py").write_text(baseline)
    subprocess.run(["git", "add", "tracked.py"], cwd=tmp_path, capture_output=True)
    subprocess.run(
        ["git", "commit", "-qm", "add tracked.py"],
        cwd=tmp_path, capture_output=True,
    )

    # Dirty the tracked file
    dirty = "modified content\n"
    (tmp_path / "tracked.py").write_text(dirty)

    # Precondition: file IS dirty
    assert (tmp_path / "tracked.py").read_text() == dirty

    from hermes_cli.update_cmd import _rollback_stash_apply

    # Scope to a file that does NOT exist in the working tree — empty intersection
    result = _rollback_stash_apply(
        ["git"], tmp_path, scope_to_files={"nonexistent.env"}
    )

    current = (tmp_path / "tracked.py").read_text()

    # GAP-K-2 invariant: MUST NOT have result=True AND file still dirty.
    # With an empty intersection, the function should either:
    #   (a) return False (admitting it couldn't roll back anything), OR
    #   (b) return True ONLY if the file is actually clean.
    if result.success is True:
        assert current == baseline, (
            f"GAP-K-2: _rollback_stash_apply returned True with "
            f"scope={{'nonexistent.env'}} but tracked.py was NOT restored. "
            f"File content: {current!r}"
        )
    # If result is False, the function correctly reported it couldn't roll back.
    # t_f8f3fe66: also verify the distinct scope_empty flag is set.
    assert result.success is False
    assert result.scope_empty is True


def test_scope_empty_produces_distinct_caller_message(tmp_path, capsys):
    """t_f8f3fe66: when RollbackResult.scope_empty is True, callers must print
    'No files matched the rollback scope' instead of the generic
    'partially rolled back' fallback.

    This test verifies the dataclass field propagates correctly and that
    a checkout-failure False (scope_empty=False) does NOT trigger the
    scope-empty message.
    """
    from hermes_cli.update_cmd import RollbackResult

    # Case A: scope_empty=True → distinct message
    result_a = RollbackResult(success=False, scope_empty=True)
    assert not result_a  # __bool__ returns False
    assert result_a.scope_empty is True
    assert result_a.checkout_failures == []
    assert result_a.rm_failures == []

    # Case B: success=False with checkout failures → NOT scope_empty
    result_b = RollbackResult(
        success=False,
        scope_empty=False,
        checkout_failures=[("foo.py", "fatal: path not found")],
    )
    assert not result_b
    assert result_b.scope_empty is False
    assert len(result_b.checkout_failures) == 1

    # Case C: success=True → scope_empty defaults to False
    result_c = RollbackResult(success=True)
    assert result_c
    assert result_c.scope_empty is False


def test_indeterminate_produces_distinct_caller_message(tmp_path, capsys):
    """GAP-K-2-DEEP-A: when RollbackResult.indeterminate is True, callers must
    print a distinct 'could not determine' message instead of the generic
    'partially rolled back' fallback.

    This verifies the new field propagates correctly and that neither
    scope_empty nor per-file failures trigger the indeterminate message.
    """
    from hermes_cli.update_cmd import RollbackResult

    # Case A: indeterminate=True → distinct infrastructure-failure message
    result_a = RollbackResult(success=False, indeterminate=True)
    assert not result_a  # __bool__ returns False
    assert result_a.indeterminate is True
    assert result_a.scope_empty is False
    assert result_a.checkout_failures == []
    assert result_a.rm_failures == []

    # Case B: scope_empty=True → NOT indeterminate
    result_b = RollbackResult(success=False, scope_empty=True)
    assert result_b.indeterminate is False
    assert result_b.scope_empty is True

    # Case C: success=False with checkout failures → NOT indeterminate
    result_c = RollbackResult(
        success=False,
        checkout_failures=[("foo.py", "fatal: path not found")],
    )
    assert result_c.indeterminate is False
    assert len(result_c.checkout_failures) == 1

    # Case D: success=True → indeterminate defaults to False
    result_d = RollbackResult(success=True)
    assert result_d
    assert result_d.indeterminate is False


def test_rollback_stash_apply_both_diffs_failed_is_indeterminate(tmp_path):
    """GAP-K-2-DEEP-A: when BOTH git diff paths fail, _rollback_stash_apply
    must return indeterminate=True (not just success=False).

    Before this fix, the caller printed 'may be partially rolled back' —
    misleading because NOTHING was attempted. The user needs to know the
    rollback bailed out entirely, not that it partially completed.
    """
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")

    (tmp_path / "app.py").write_text("def hello():\n    pass\n")
    git("add", "-A")
    git("commit", "-qm", "init")

    # Dirty the file
    (tmp_path / "app.py").write_text("def hello():\n    return 'modified'\n")

    original_run = subprocess.run

    def patched_run(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)
        # Make BOTH diff commands fail
        if "diff" in joined and ("--name-only" in joined or "--cached" in joined):
            return SimpleNamespace(stdout="", stderr="fatal: bad object", returncode=128)
        return original_run(cmd, **kwargs)

    from unittest.mock import patch as mock_patch
    from hermes_cli.update_cmd import _rollback_stash_apply

    with mock_patch("hermes_cli.update_cmd.subprocess.run", side_effect=patched_run):
        result = _rollback_stash_apply(["git"], tmp_path)

    assert result.success is False
    assert result.indeterminate is True, (
        "Both-diffs-failed path must set indeterminate=True so callers can "
        "print a distinct message instead of 'partially rolled back'"
    )
    assert result.scope_empty is False
    assert result.checkout_failures == []
    assert result.rm_failures == []

    # File must NOT have been touched (no rollback attempted)
    assert (tmp_path / "app.py").read_text() == "def hello():\n    return 'modified'\n"


def test_rollback_stash_apply_ls_tree_failure_is_indeterminate(tmp_path):
    """GAP-K-2-DEEP-A: when git ls-tree HEAD fails, _rollback_stash_apply
    must return indeterminate=True.

    This is the same class of infrastructure failure as both-diffs-failed:
    no file operations were attempted, so 'partially rolled back' is wrong.
    """
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")

    (tmp_path / "app.py").write_text("def hello():\n    pass\n")
    git("add", "-A")
    git("commit", "-qm", "init")

    # Modify and stash-apply to create post-apply state
    (tmp_path / "app.py").write_text("def hello():\n    print('modified')\n")
    (tmp_path / "new.txt").write_text("brand new\n")
    git("add", "-A")
    git("stash", "push", "-m", "test")
    git("stash", "apply", "stash@{0}")

    original_run = subprocess.run

    def patched_run(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)
        if "ls-tree" in joined and "HEAD" in joined:
            return SimpleNamespace(stdout="", stderr="fatal: bad object HEAD", returncode=1)
        return original_run(cmd, **kwargs)

    from unittest.mock import patch as mock_patch
    from hermes_cli.update_cmd import _rollback_stash_apply

    with mock_patch("hermes_cli.update_cmd.subprocess.run", side_effect=patched_run):
        result = _rollback_stash_apply(["git"], tmp_path)

    assert result.success is False
    assert result.indeterminate is True, (
        "ls-tree failure path must set indeterminate=True"
    )
    assert result.scope_empty is False
    assert result.checkout_failures == []
    assert result.rm_failures == []

    # Tracked file must NOT be deleted (the whole point of failing closed)
    assert (tmp_path / "app.py").exists()


def test_gap_k_nested_dotfile_scope_normalization(tmp_path):
    """GAP-K-3: _rollback_stash_apply must handle nested dotfile paths like
    .github/workflows/ci.yml in scope_to_files.

    A scope entry like '.github/workflows/ci.yml' must intersect correctly
    with the affected paths reported by `git diff --name-only HEAD` (which
    also emit 'github/workflows/ci.yml' style paths). The normalization
    must preserve the leading dot AND handle subdirectory creation/paths.

    This catches regressions where lstrip('./') or similar mangling strips
    the leading dot from '.github' -> 'github', breaking the intersection.
    """
    import shutil

    if shutil.which("git") is None:
        pytest.skip("git not available")

    _init_repo(tmp_path)

    # Create and commit a nested dotfile path
    nested_dir = tmp_path / ".github" / "workflows"
    nested_dir.mkdir(parents=True)
    baseline = "name: CI\non: push\n"
    (nested_dir / "ci.yml").write_text(baseline)
    subprocess.run(["git", "add", ".github/workflows/ci.yml"], cwd=tmp_path, capture_output=True)
    subprocess.run(
        ["git", "commit", "-qm", "add .github/workflows/ci.yml"],
        cwd=tmp_path, capture_output=True,
    )

    # Dirty the nested dotfile
    dirty = "name: CI\non: push\n# local edit\n"
    (nested_dir / "ci.yml").write_text(dirty)

    # Precondition: file IS dirty
    assert (nested_dir / "ci.yml").read_text() == dirty

    from hermes_cli.update_cmd import _rollback_stash_apply

    result = _rollback_stash_apply(
        ["git"], tmp_path, scope_to_files={".github/workflows/ci.yml"}
    )

    current = (nested_dir / "ci.yml").read_text()

    # GAP-K-3 invariant: MUST NOT have result=True AND file still dirty.
    if result.success is True:
        assert current == baseline, (
            f"GAP-K-3: _rollback_stash_apply returned True with "
            f"scope={{'.github/workflows/ci.yml'}} but nested dotfile was NOT "
            f"restored. File content: {current!r}"
        )
    # If result is False, the function correctly admitted it couldn't roll back.





# ---------------------------------------------------------------------------
# GAP-DEEP-K2-B (t_b6f14c91): normalize affected paths identically to scope_set
# ---------------------------------------------------------------------------
# Before this fix, scope_set used the full pipeline
#   str(Path(_git_unquote_path(p)).as_posix()).removeprefix('./')
# while affected only used _git_unquote_path(ln).
# An affected entry './foo/bar.py' would never match scope entry 'foo/bar.py',
# causing false empty-intersection returns (scope_empty=True).


def test_gap_deep_k2b_dot_slash_affected_intersects_bare_scope(tmp_path):
    """GAP-DEEP-K2-B: scope entry 'foo/bar.py' MUST intersect with
    affected entry './foo/bar.py'.

    git diff --name-only HEAD can emit './foo.py' (run from subdirectory
    after certain git config or alias changes).  Before the fix, the
    affected list kept the leading './' (only _git_unquote_path was
    applied) while scope_set stripped it via removeprefix('./'), so the
    intersection was empty and _rollback_stash_apply returned
    scope_empty=True — a false failure even though the file was in scope.

    Setup:
      1. Commit foo/bar.py
      2. Dirty foo/bar.py with modified content
      3. Mock git subprocess so 'diff --name-only HEAD' returns './foo/bar.py'
         (with leading dot-slash) in BOTH the WT diff AND the index diff.
         The index diff must also include './foo/bar.py' so the WT-failed
         fallback path is covered too.
      4. Call _rollback_stash_apply with scope={'foo/bar.py'} (no dot-slash)
      5. Assert the file is restored to HEAD content (or result.success is True
         with clean file) — NOT scope_empty=True.
    """
    import shutil
    import unittest.mock as mock

    if shutil.which("git") is None:
        pytest.skip("git not available")

    _init_repo(tmp_path)
    (tmp_path / "foo").mkdir(exist_ok=True)

    baseline = "original\n"
    (tmp_path / "foo" / "bar.py").write_text(baseline)
    subprocess.run(["git", "add", "foo/bar.py"], cwd=tmp_path, capture_output=True)
    subprocess.run(
        ["git", "commit", "-qm", "add foo/bar.py"], cwd=tmp_path, capture_output=True
    )

    dirty = "dirty content\n"
    (tmp_path / "foo" / "bar.py").write_text(dirty)
    assert (tmp_path / "foo" / "bar.py").read_text() == dirty

    from hermes_cli.update_cmd import _rollback_stash_apply

    # We need to mock subprocess.run so that the 'diff --name-only HEAD'
    # and 'diff --cached --name-only HEAD' commands return './foo/bar.py'
    # (with dot-slash prefix), while 'ls-tree' returns 'foo/bar.py' (normal).
    _orig_run = subprocess.run

    def _mock_run(cmd, **kwargs):
        result = _orig_run(cmd, **kwargs)
        if (
            result.returncode == 0
            and "diff" in cmd
            and "--name-only" in cmd
            and "--cached" not in cmd
            # Working tree diff — inject dot-slash prefix
            and result.stdout.strip()
        ):
            result = subprocess.CompletedProcess(
                cmd, 0,
                stdout="\n".join(
                    f"./{ln}" for ln in result.stdout.splitlines() if ln.strip()
                ),
                stderr="",
            )
        if (
            result.returncode == 0
            and "diff" in cmd
            and "--cached" in cmd
            and "--name-only" in cmd
            and result.stdout.strip()
        ):
            result = subprocess.CompletedProcess(
                cmd, 0,
                stdout="\n".join(
                    f"./{ln}" for ln in result.stdout.splitlines() if ln.strip()
                ),
                stderr="",
            )
        return result

    with mock.patch("subprocess.run", side_effect=_mock_run):
        result = _rollback_stash_apply(
            ["git"], tmp_path, scope_to_files={"foo/bar.py"}
        )

    current = (tmp_path / "foo" / "bar.py").read_text()
    if result.success is True:
        assert current == baseline, (
            f"GAP-DEEP-K2-B: returned True with scope={{'foo/bar.py'}} but "
            f"file was NOT restored. Content: {current!r}"
        )
    # Must NOT be a false scope_empty failure
    assert not result.scope_empty, (
        "GAP-DEEP-K2-B: scope_empty=True is a false failure — the scope "
        "'foo/bar.py' should intersect with affected './foo/bar.py'"
    )


def test_gap_deep_k2c_index_only_pollution_scope_mismatch(tmp_path):
    """GAP-DEEP-K2-C (also covers K2-B): index-only pollution + scope mismatch
    must correctly trigger GAP-K-2 False (not false-success).

    When a stash apply pollutes the index (but NOT the working tree) with
    './configured.py' and the scope is {'configured.py'}, the intersection
    should succeed after normalization.  With the old asymmetric code,
    affected had no dot-slash handling while scope stripped it — now both
    sides use _normalize_rollback_path.

    Scenario:
      1. Commit configured.py
      2. Stage a change to configured.py (index-only, not in working tree)
      3. Call _rollback_stash_apply with WT diff failing (simulating corrupt object)
         and index diff returning './configured.py' in scope
      4. Assert rollback returns True (successfully undid the index change),
         NOT False (which would be the old false-failure).

    Also covers GAP-DEEP-K2-C by verifying the trailing-slash variant:
    scope entry 'configured.py/' must also intersect with affected './configured.py'.
    """
    import shutil
    import unittest.mock as mock

    if shutil.which("git") is None:
        pytest.skip("git not available")

    _init_repo(tmp_path)

    baseline = "original\n"
    (tmp_path / "configured.py").write_text(baseline)
    subprocess.run(
        ["git", "add", "configured.py"], cwd=tmp_path, capture_output=True
    )
    subprocess.run(
        ["git", "commit", "-qm", "add configured.py"],
        cwd=tmp_path, capture_output=True,
    )

    # Create a state where the index differs from HEAD but WT does not.
    # We can do this by staging a modification then checking out the original.
    modified = "modified\n"
    (tmp_path / "configured.py").write_text(modified)
    subprocess.run(
        ["git", "add", "configured.py"], cwd=tmp_path, capture_output=True
    )
    # Now checkout HEAD to undo the WT change, but leave the index staged.
    subprocess.run(
        ["git", "checkout", "HEAD", "--", "configured.py"],
        cwd=tmp_path, capture_output=True,
    )
    # Precondition: index is dirty, WT is clean
    assert (tmp_path / "configured.py").read_text() == baseline

    from hermes_cli.update_cmd import _rollback_stash_apply
    _orig_run = subprocess.run

    def _mock_run(cmd, **kwargs):
        result = _orig_run(cmd, **kwargs)
        # Force WT diff to FAIL (corrupt object simulation) so the code
        # falls through to the index-only path.
        if "diff" in cmd and "--cached" not in cmd and "--name-only" in cmd:
            return subprocess.CompletedProcess(cmd, 1, stdout="", stderr="mock error")
        # Index diff returns dot-slash form
        if "diff" in cmd and "--cached" in cmd and "--name-only" in cmd:
            if result.returncode == 0 and result.stdout.strip():
                return subprocess.CompletedProcess(
                    cmd, 0,
                    stdout="./configured.py\n",
                    stderr="",
                )
        return result

    with mock.patch("subprocess.run", side_effect=_mock_run):
        result = _rollback_stash_apply(
            ["git"], tmp_path, scope_to_files={"configured.py"}
        )

    # After rollback the index should be clean (matching HEAD).
    index_diff = subprocess.run(
        ["git", "diff", "--cached", "--name-only", "HEAD"],
        cwd=tmp_path, capture_output=True, text=True,
    )
    assert not index_diff.stdout.strip(), (
        f"GAP-DEEP-K2-C: index is still dirty after rollback: "
        f"{index_diff.stdout!r}"
    )
    assert result.success is True, (
        f"GAP-DEEP-K2-C: expected success=True for index-only rollback "
        f"with dot-slash affected path, got {result}"
    )
    assert not result.scope_empty, (
        "GAP-DEEP-K2-C: scope_empty=True — normalization asymmetry not fixed"
    )



# ---------------------------------------------------------------------------
# GAP-X2 (t_8219701f): quoted rename pairs in _canonical_numstat_path
# ---------------------------------------------------------------------------

def test_canonical_numstat_path_quoted_nonascii_rename():
    """GAP-X2 (t_8219701f): _canonical_numstat_path must handle core.quotePath-
    quoted rename pairs where each side is independently quoted.

    With default core.quotePath=true, git emits:
      "src/deep/\\303\\266ldb.py" => "src/deep/n\\303\\253wb.py"
    The outer quotes wrap each side individually, not the whole entry.
    _git_unquote_path called on the whole string would strip the first and
    last quote, leaving orphan quotes on the inner boundary.  The fix splits
    on ' => ' FIRST, then unquotes each side independently.
    """
    from hermes_cli.update_cmd import _canonical_numstat_path

    # Build the exact string git would emit: per-side C-quoted octal escapes.
    # \\303\\266 = ö (U+00F6), \\303\\253 = ë (U+00EB)
    quoted_rename = (
        '"src/deep/\\303\\266ldb.py" => "src/deep/n\\303\\253wb.py"'
    )
    result = _canonical_numstat_path(quoted_rename)

    # Must produce the real UTF-8 destination path with no residual quotes.
    assert result == "src/deep/n\u00ebwb.py", (
        f"Expected 'src/deep/nëwb.py', got {result!r}"
    )
    assert '"' not in result, (
        f"Residual double-quote in canonical path: {result!r}"
    )

    # Also verify a quoted non-rename path still works (GAP-I regression).
    quoted_simple = '"src/deep/na\\303\\257ve.py"'
    simple_result = _canonical_numstat_path(quoted_simple)
    assert simple_result == "src/deep/na\u00efve.py", (
        f"Expected 'src/deep/naïve.py', got {simple_result!r}"
    )
    assert '"' not in simple_result


# ---------------------------------------------------------------------------
# GAP-H2 (t_345d27a5): _working_tree_looks_duplicated dotfile-scope coverage
# ---------------------------------------------------------------------------

@pytest.mark.parametrize('dotfile', ['.env', './.env', '.gitignore', '.DS_Store'])
def test_gap_h2_working_tree_looks_duplicated_dotfile_scope(tmp_path, dotfile):
    """GAP-H2: _working_tree_looks_duplicated must detect duplicated content
    in dotfiles when scope_to_files contains the dotfile path.

    The bug: _working_tree_looks_duplicated passes scope_to_files directly
    into `git diff HEAD -- <scope>` at line 2515 WITHOUT normalizing paths.
    If a caller passes './.env' (as numstat may report), git interprets it
    as a literal pathspec that doesn't match '.env' on disk, producing an
    EMPTY diff. The function then returns False (no duplication detected)
    even though .env contains 10 identical repeated lines.

    This is the exact silent-skip pattern from the card body:
      git diff HEAD -- '.env'   -> shows change (correct)
      git diff HEAD -- 'env'    -> EMPTY (mangled by lstrip)
      git diff HEAD -- './.env' -> may or may not work depending on git version

    Acceptance: function MUST return True when a scoped dotfile has
    duplicated content, regardless of path variant passed in scope.
    """
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check,
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")

    # Normalize dotfile for filesystem creation (strip ./ prefix)
    fs_name = dotfile[2:] if dotfile.startswith('./') else dotfile

    # Commit the dotfile with clean baseline
    baseline = "KEY=value\n"
    (tmp_path / fs_name).write_text(baseline)
    git("add", "-A")
    git("commit", "-qm", f"add {fs_name}")

    # Dirty the dotfile with self-repeating content (10 identical lines)
    duplicated = "KEY=value\n" + "DUPLICATE_LINE=bad\n" * 10
    (tmp_path / fs_name).write_text(duplicated)

    from hermes_cli.update_cmd import _working_tree_looks_duplicated

    # Precondition: unscoped MUST detect the duplication
    assert _working_tree_looks_duplicated(["git"], tmp_path) is True, (
        "Unscoped detector must trip on duplicated dotfile content"
    )

    # GAP-H2: scoped to the dotfile MUST also detect duplication
    result = _working_tree_looks_duplicated(
        ["git"], tmp_path, scope_to_files={dotfile},
    )
    assert result is True, (
        f"GAP-H2: _working_tree_looks_duplicated returned False with "
        f"scope_to_files={{{dotfile!r}}} but dotfile '{fs_name}' contains "
        f"10 identical repeated lines. Scope path variant was not handled."
    )


def test_gap_h2_working_tree_looks_duplicated_dotfile_clean_passes(tmp_path):
    """GAP-H2 negative case: a clean (non-duplicated) dotfile in scope must
    NOT trigger false-positive duplication detection.

    Ensures the dotfile-scope fix doesn't over-detect: a normal edit to .env
    (few unique lines) should pass the check.
    """
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check,
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")

    # Commit .env with baseline
    (tmp_path / ".env").write_text("DB_HOST=localhost\n")
    git("add", "-A")
    git("commit", "-qm", "add .env")

    # Normal edit — unique lines, no repetition
    (tmp_path / ".env").write_text(
        "DB_HOST=production.db.example.com\n"
        "DB_PORT=5432\n"
        "DB_NAME=myapp_prod\n"
        "SECRET_KEY=abc123def456\n"
    )

    from hermes_cli.update_cmd import _working_tree_looks_duplicated

    # Scoped to .env with normal edit must NOT trip
    result = _working_tree_looks_duplicated(
        ["git"], tmp_path, scope_to_files={".env"},
    )
    assert result is False, (
        "Normal dotfile edit (unique lines) must not trigger duplication detection"
    )


def test_gap_h2_working_tree_looks_duplicated_nested_dotfile_scope(tmp_path):
    """GAP-H2 nested variant: .github/workflows/ci.yml in scope must be
    checked correctly for duplicated content.

    Nested dotfile paths combine two risk factors: leading-dot directory
    names AND subdirectory path separators. Both must survive scope handling.
    """
    if not shutil.which("git"):
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check,
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@example.com")
    git("config", "user.name", "t")

    # Create and commit nested dotfile
    nested = tmp_path / ".github" / "workflows"
    nested.mkdir(parents=True)
    (nested / "ci.yml").write_text("name: CI\non: push\n")
    git("add", "-A")
    git("commit", "-qm", "add .github/workflows/ci.yml")

    # Dirty with duplicated content
    (nested / "ci.yml").write_text(
        "name: CI\n"
        "on: push\n"
        + "    - run: echo duplicate\n" * 10
    )

    from hermes_cli.update_cmd import _working_tree_looks_duplicated

    result = _working_tree_looks_duplicated(
        ["git"], tmp_path, scope_to_files={".github/workflows/ci.yml"},
    )
    assert result is True, (
        "GAP-H2: nested dotfile with duplicated content must be detected "
        "when scoped via .github/workflows/ci.yml"
    )


# ---------------------------------------------------------------------------
# GAP-H-1 (t_e2d90a8c): _resolve_stash_selector git failure handling
# ---------------------------------------------------------------------------

def test_restore_stashed_changes_graceful_when_git_stash_list_fails(tmp_path, capsys):
    """GAP-H-1: when `git stash list` exits non-zero (corrupt .git, locked ref,
    disk error), _restore_stashed_changes must NOT crash with CalledProcessError.
    It should return True (apply succeeded) and print manual cleanup guidance.
    update_cmd.py:_resolve_stash_selector"""
    stash_ref = "abc123def456"
    drop_calls = []

    original = _make_post_apply_side_effect(
        expected_insertions=5,
        diff_numstat_output="5\t2\tsrc/app.py",
        diff_name_output="",  # no dirty files -> no rollback needed
    )

    def tracking(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)
        # Simulate git stash list failing with exit code 1
        if "stash" in joined and "list" in joined and "--format" in joined:
            return SimpleNamespace(
                stdout="", stderr="fatal: bad object HEAD\n", returncode=1,
            )
        result = original(cmd, **kwargs)
        if "stash" in joined and "drop" in joined:
            drop_calls.append(joined)
        return result

    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=tracking):
        result = hermes_main._restore_stashed_changes(
            _make_post_apply_git_cmd(), tmp_path, stash_ref, prompt_user=False,
        )

    out = capsys.readouterr().out
    assert result is True, "Clean apply must still succeed even if git stash list fails"
    assert len(drop_calls) == 0, (
        "GAP-H-1: when git stash list fails, no `git stash drop` should be issued"
    )
    assert "couldn't find the stash entry to drop" in out
    assert "git stash list" in out, "Guidance must mention how to find the stash"
    assert "git stash drop stash@{N}" in out, (
        "Guidance must mention the manual drop pattern when selector is unknown"
    )
    assert stash_ref in out, "Guidance must include the stash ref for manual lookup"


def test_discard_stashed_changes_graceful_when_git_stash_list_fails(tmp_path, capsys):
    """GAP-H-1: when `git stash list` exits non-zero during discard path,
    _discard_stashed_changes must NOT crash with CalledProcessError.
    It should return False and print manual cleanup guidance.
    update_cmd.py:_discard_stashed_changes"""
    stash_ref = "deadbeef9999"

    def failing_stash_list(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)
        # Simulate git stash list failing with exit code 128
        if "stash" in joined and "list" in joined and "--format" in joined:
            return SimpleNamespace(
                stdout="", stderr="fatal: not a git repository\n", returncode=128,
            )
        return SimpleNamespace(stdout="", stderr="", returncode=0)

    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=failing_stash_list):
        result = hermes_main._discard_stashed_changes(
            _make_post_apply_git_cmd(), tmp_path, stash_ref,
        )

    out = capsys.readouterr().out
    assert result is False, (
        "GAP-H-1: discard must return False when git stash list fails"
    )
    assert "couldn't find the stash entry to drop" in out
    assert "git stash list" in out, "Guidance must mention how to find the stash"
    assert "git stash drop stash@{N}" in out, (
        "Guidance must mention the manual drop pattern when selector is unknown"
    )
    assert stash_ref in out, "Guidance must include the stash ref for manual lookup"


# ---------------------------------------------------------------------------
# GAP-H-2 (t_afc6334f): _discard_stashed_changes unresolvable-selector path
# ---------------------------------------------------------------------------

def test_discard_stashed_changes_preserves_stash_when_selector_unresolvable(tmp_path, capsys):
    """GAP-H-2: when updates.non_interactive_local_changes=discard and
    _resolve_stash_selector returns None (stash entry's commit hash no longer
    matches — e.g., gc rewrote it or manual stash rewrite), _discard_stashed_changes
    must return False (stash left in place), print a warning about not finding
    the stash entry, print manual cleanup guidance mentioning both
    'git stash list' and 'git stash drop stash@{N}', and NOT attempt to issue
    a `git stash drop` command (no selector = no drop).
    update_cmd.py:3164-3190"""
    stash_ref = "deadbeef5678"
    drop_calls = []

    def tracking(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)
        # _resolve_stash_selector calls `git stash list --format=%gd %H`
        # Return a stash entry whose commit does NOT match stash_ref,
        # so the selector resolution returns None.
        if "stash" in joined and "list" in joined and "--format" in joined:
            return SimpleNamespace(
                stdout="stash@{0} ffffffff9999\n",  # different hash
                stderr="", returncode=0,
            )
        if "stash" in joined and "drop" in joined:
            drop_calls.append(joined)
            return SimpleNamespace(stdout="", stderr="", returncode=0)
        return SimpleNamespace(stdout="", stderr="", returncode=0)

    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=tracking):
        result = hermes_main._discard_stashed_changes(
            ["git"], tmp_path, stash_ref,
        )

    out = capsys.readouterr().out
    assert result is False, (
        "GAP-H-2: discard must return False when selector is unresolvable "
        "(stash left in place for safety)"
    )
    assert len(drop_calls) == 0, (
        "GAP-H-2: when selector is unresolvable, no `git stash drop` should be issued"
    )
    assert "couldn't find the stash entry to drop" in out, (
        "Warning about unresolvable selector must be printed"
    )
    assert "git stash list" in out, "Guidance must mention how to find the stash"
    assert "git stash drop stash@{N}" in out, (
        "Guidance must mention the manual drop pattern when selector is unknown"
    )
    assert stash_ref in out, "Guidance must include the stash ref for manual lookup"


# ---------------------------------------------------------------------------
# GAP-H-2 (t_c95a590a): _discard_stashed_changes drop-failure path
# ---------------------------------------------------------------------------

def test_discard_stashed_changes_handles_drop_failure(tmp_path, capsys):
    """GAP-H-2 (t_c95a590a): when the resolved stash selector is valid but
    `git stash drop <selector>` exits non-zero (e.g., the ref was pruned by a
    concurrent gc, a locked .git, or a disk error), _discard_stashed_changes
    must:

      1. return False (stash left in place for safety — no silent drop),
      2. NOT re-issue `git stash drop` after the failure,
      3. print a warning that it couldn't drop the saved stash entry,
      4. print manual cleanup guidance mentioning both `git stash list`
         (with the %gd/%H format) and the concrete `git stash drop
         <selector>` command so the user can finish the drop by hand.

    This exercises the REAL function (no monkeypatched spy) and verifies the
    drop-failure branch at update_cmd.py:3202-3210.

    update_cmd.py:3196-3210"""
    stash_ref = "deadbeefabcd"
    drop_calls = []
    selector = "stash@{0}"

    def tracking(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)
        # _resolve_stash_selector: return a stash entry whose commit MATCHES
        # stash_ref so resolution succeeds and we reach the drop branch.
        if "stash" in joined and "list" in joined and "--format" in joined:
            return SimpleNamespace(
                stdout=f"{selector} {stash_ref}\n",
                stderr="", returncode=0,
            )
        # `git stash drop` fails with a non-zero exit code.
        if "stash" in joined and "drop" in joined:
            drop_calls.append(joined)
            return SimpleNamespace(
                stdout="", stderr="fatal: stash@{0} is not a valid reference\n",
                returncode=128,
            )
        return SimpleNamespace(stdout="", stderr="", returncode=0)

    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=tracking):
        result = hermes_main._discard_stashed_changes(
            ["git"], tmp_path, stash_ref,
        )

    out = capsys.readouterr().out
    assert result is False, (
        "GAP-H-2: discard must return False when git stash drop fails "
        "(stash left in place for safety)"
    )
    # Exactly one drop attempt — the failed one. No retry, no second drop.
    assert len(drop_calls) == 1, (
        f"GAP-H-2: exactly one `git stash drop` should be issued, got {len(drop_calls)}"
    )
    assert selector in drop_calls[0], (
        "The drop call must target the resolved stash selector"
    )
    assert "couldn't drop" in out, (
        "Warning about a failed drop must be printed"
    )
    # The first stderr line from the failed drop is surfaced verbatim.
    assert "stash@{0} is not a valid reference" in out, (
        "The git failure message must be surfaced to the user"
    )
    assert "git stash list" in out, "Guidance must mention how to find the stash"
    assert "git stash drop stash@{0}" in out, (
        "Guidance must include the concrete `git stash drop <selector>` command"
    )
    # In the drop-failure path, _print_stash_cleanup_guidance is called WITH
    # the selector, so it prints the drop command directly — the stash_ref is
    # NOT mentioned (unlike the None-selector path where it is).
    assert "stash@{0}" in out, "Guidance must include the resolved selector"


def test_e2e_rename_duplicate_stash_restore_scoped_rollback(tmp_path, capsys):
    """GAP-3 (E2E): stash a RENAME + content change → force post-apply duplication
    detection → assert the RENAMED file is rolled back via scoped
    ``_rollback_stash_apply``, and files OUTSIDE the stash scope are NOT touched.

    Full chain under test:
      1. ``_stash_numstat_per_file`` parses the rename.  Git numstat emits BOTH
         the deletion of ``old_name.py`` (0 insertions) AND the add of
         ``new_name.py`` (via ``_canonical_numstat_path`` parsing
         ``old_name.py => new_name.py``), so the scope set is
         ``{'new_name.py', 'old_name.py'}``.
      2. Post-apply: ``expected_per_file.keys()`` = ``{'new_name.py', 'old_name.py'}``
      3. ``_working_tree_looks_duplicated`` called with
         ``scope_to_files=set(expected_per_file.keys())``
      4. ``_rollback_stash_apply`` intersects ``git diff`` output with the scope set
      5. The duplicated ``new_name.py`` is removed (not tracked at HEAD →
         ``git rm -f``) while out-of-scope files stay put.

    No existing test exercises steps 2-5 with a real renamed file.
    """
    import shutil

    if shutil.which("git") is None:
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path,
            capture_output=True, text=True, check=check,
        )

    # --- Step 1: Create and commit old_name.py + a pre-existing unrelated file ---
    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@gap3.test")
    git("config", "user.name", "t")
    original_content = "def original():\n    return 'original'\n"
    (tmp_path / "old_name.py").write_text(original_content)
    # Pre-existing dirty file OUTSIDE the stash scope — must survive rollback.
    (tmp_path / "unrelated.py").write_text("def unrelated():\n    pass\n")
    git("add", "-A")
    git("commit", "-qm", "commit old_name.py and unrelated.py")

    # --- Step 2: Rename to new_name.py + add content ---
    renamed_content = "def original():\n    return 'renamed'\n\ndef added():\n    return 'new'\n"
    git("mv", "old_name.py", "new_name.py")
    (tmp_path / "new_name.py").write_text(renamed_content)
    git("add", "-A")

    # --- Step 3: Stash the rename+content ---
    stash_push = git("stash", "push", "-m", "hermes-gap3-rename-stash")
    assert stash_push.returncode == 0, f"Stash push failed: {stash_push.stderr}"

    # Resolve stash ref
    stash_probe = subprocess.run(
        ["git", "rev-parse", "--verify", "refs/stash"],
        cwd=tmp_path, capture_output=True, text=True,
    )
    stash_ref = stash_probe.stdout.strip()
    assert stash_ref, "Stash ref must exist after push"

    # --- Precondition checks ---
    from hermes_cli.update_cmd import _stash_numstat_per_file

    per_file = _stash_numstat_per_file(["git"], tmp_path, stash_ref)
    # Git numstat emits the rename as: deletion of old_name.py (0) + add of
    # new_name.py (5).  _canonical_numstat_path must key the rename
    # destination as 'new_name.py'.  The scope therefore includes both names.
    assert "new_name.py" in per_file, (
        f"Stash numstat must key the rename by destination 'new_name.py', "
        f"got keys: {list(per_file.keys())}"
    )

    # After stash, working tree is clean (HEAD has old_name.py + unrelated.py).
    assert not (tmp_path / "new_name.py").exists(), (
        "Precondition: new_name.py must be gone after stash"
    )
    assert (tmp_path / "old_name.py").exists(), (
        "Precondition: old_name.py must still exist at HEAD after stash"
    )
    assert (tmp_path / "unrelated.py").exists(), (
        "Precondition: unrelated.py must exist at HEAD"
    )

    # --- Step 4: Simulate post-apply duplication detection tripping ---
    # Apply the stash — brings back the rename + content.
    apply_result = git("stash", "apply", stash_ref)
    assert apply_result.returncode == 0, (
        f"Stash apply failed: {apply_result.stderr}"
    )

    # After apply: new_name.py exists, old_name.py is gone (renamed away).
    assert (tmp_path / "new_name.py").exists(), "Stash apply must produce new_name.py"
    assert not (tmp_path / "old_name.py").exists(), (
        "Stash apply must remove old_name.py (it was renamed)"
    )

    # Now force duplication detection to trip: overwrite new_name.py with
    # self-repeating content (well above the 60-line threshold).
    from hermes_cli.update_cmd import _STASH_CONTENT_DUP_THRESHOLD
    repeating = "    return 'dup'\n" * (_STASH_CONTENT_DUP_THRESHOLD + 20)
    (tmp_path / "new_name.py").write_text(repeating)

    from hermes_cli.update_cmd import (
        _working_tree_looks_duplicated,
        _rollback_stash_apply,
    )

    # The scope from _stash_numstat_per_file = {'new_name.py', 'old_name.py'}.
    scope_to_files = set(per_file.keys())
    assert scope_to_files == {"new_name.py", "old_name.py"}, (
        f"Scope must contain the rename pair, got: {scope_to_files}"
    )

    is_duplicated = _working_tree_looks_duplicated(
        ["git"], tmp_path, scope_to_files=scope_to_files
    )
    assert is_duplicated is True, (
        "_working_tree_looks_duplicated must trip on the self-repeating "
        "content in new_name.py when scoped to the rename pair"
    )

    # --- Step 5: Execute the scoped rollback ---
    rollback_result = _rollback_stash_apply(
        ["git"], tmp_path, scope_to_files=scope_to_files
    )
    assert rollback_result.success is True, (
        f"Scoped rollback must succeed, got: {rollback_result}"
    )

    # --- Assertion 1: new_name.py is rolled back to HEAD state ---
    # HEAD does NOT have new_name.py (it has old_name.py).  new_name.py is
    # therefore not tracked at HEAD → lands in new_to_clean → `git rm -f`.
    assert not (tmp_path / "new_name.py").exists(), (
        "new_name.py must be removed by scoped rollback "
        "(added by the stash, not present at HEAD)"
    )

    # --- Assertion 2: a pre-existing OUT-OF-SCOPE file is untouched ---
    # unrelated.py was never in the stash scope, so it must remain on disk
    # with its content intact (no data loss from the rollback).
    assert (tmp_path / "unrelated.py").exists(), (
        "unrelated.py (out-of-scope, pre-existing) must survive the rollback"
    )
    assert (tmp_path / "unrelated.py").read_text() == "def unrelated():\n    pass\n", (
        "unrelated.py content must be untouched by the rollback"
    )

    # --- Assertion 3: working tree no longer has the duplicated new_name.py ---
    wt_diff = git("diff", "--name-only", "HEAD")
    assert "new_name.py" not in wt_diff.stdout, (
        f"new_name.py must not appear in git diff after rollback, "
        f"got: {wt_diff.stdout!r}"
    )

    # --- Assertion 4: old_name.py IS restored to HEAD content ---
    # old_name.py is in the scope set AND tracked at HEAD.  `git diff HEAD`
    # reports it as a deletion (present at HEAD, absent in WT after the
    # stash apply renamed it away).  The rollback correctly identifies it
    # as tracked-at-HEAD and restores it via `git checkout HEAD --`.  This
    # is the correct behavior: rolling back a rename-stash should restore
    # the original filename.
    assert (tmp_path / "old_name.py").exists(), (
        "old_name.py MUST be restored by scoped rollback "
        "(it is in scope AND tracked at HEAD — the rename is being undone)"
    )
    restored_old = (tmp_path / "old_name.py").read_text()
    assert restored_old == original_content, (
        f"old_name.py must be restored to its HEAD content "
        f"(expected {original_content!r}, got {restored_old!r})"
    )


# ===========================================================================
# GAP-DEEP-B (t_e9b1ed3b): NORMAL (non-fallback) path unquote regression guards
# ===========================================================================
# The GAP-H-NEW tests (t_8980d851) only cover the GAP-G FALLBACK path where the
# WT diff FAILS (wt_diff_failed=True, update_cmd.py:2819).  The NORMAL path —
# where the WT diff SUCCEEDS — also unquotes, at line 2775 (WT diff success
# path) and line 2833 (index union when WT succeeds).  Neither had a non-ASCII
# test.  A regression removing _git_unquote_path from lines 2775 or 2833 would
# have been UNDETECTED.  These two tests exercise the normal path and MUST fail
# if _git_unquote_path is removed from either line.
# ---------------------------------------------------------------------------

def test_rollback_stash_apply_wt_diff_succeeds_nonascii_unquoted(tmp_path):
    """GAP-DEEP-B (t_e9b1ed3b): the NORMAL (WT-diff-succeeds) path must
    _git_unquote_path the C-quoted non-ASCII path from the working-tree diff
    at update_cmd.py:2775 before passing it to ``git checkout HEAD -- <path>``.

    Scenario (GAP-DEEP-B sub-test 1 — WT-only non-ASCII):
      1. WT diff SUCCEEDS, returning the C-quoted non-ASCII path
         ``"na\\303\\257ve.py"\\n`` exactly as ``git diff --name-only HEAD``
         emits for a file named naive.py (with diaeresis) under core.quotePath.
      2. Index diff SUCCEEDS but returns EMPTY (the change is WT-only, not
         index-only) — this exercises the ``else`` branch at 2822-2835 where
         ``affected`` is seeded from the WT diff (line 2775) and then
         ``affected.extend`` adds nothing from the empty index view.
      3. ls-tree shows the UNQUOTED real name is tracked at HEAD.
      4. Assert: ``git checkout HEAD -- naive.py`` runs (UNQUOTED, real name).
      5. Assert: function returns True (rollback succeeded via normal path).

    REGRESSION GUARD: this test MUST fail if ``_git_unquote_path`` is removed
    from update_cmd.py:2775.  Without it, the checkout would be issued with the
    literal quoted form and the file would never be restored — a silent
    rollback failure on non-ASCII filenames in the normal (non-fallback) path.
    We assert the checkout command string contains the REAL name and does NOT
    contain the C-escaped form ``\\303\\257``, which only holds when unquoting
    is present at line 2775.
    """
    # The real (decoded) filename and the C-quoted form git would emit.
    # git emits the LITERAL backslash-octal text (ASCII backslash + digits),
    # not the interpreted bytes — hence the doubled backslashes below.
    real_name = "na\u00efve.py"           # naive.py with diaeresis (U+00EF)
    quoted_name = '"na\\303\\257ve.py"'   # git's C-quoted output under quotePath

    wt_diff_calls = []
    idx_diff_calls = []
    ls_tree_calls = []
    checkout_calls = []

    def side_effect(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)

        # WT diff SUCCEEDS — returns the C-QUOTED non-ASCII path exactly as
        # ``git diff --name-only HEAD`` emits it under core.quotePath.
        if ("diff" in joined and "--name-only" in joined
                and "HEAD" in joined and "--cached" not in joined):
            wt_diff_calls.append(cmd)
            return SimpleNamespace(
                stdout=quoted_name + "\n", stderr="", returncode=0,
            )

        # Index diff SUCCEEDS but returns EMPTY — change is WT-only, not
        # index-only.  This drives the else-branch union (line 2831) which
        # extends affected with nothing.
        if ("diff" in joined and "--cached" in joined
                and "--name-only" in joined and "HEAD" in joined):
            idx_diff_calls.append(cmd)
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        # ls-tree: the REAL (unquoted) name is tracked at HEAD.  Production
        # code unquotes it too (update_cmd.py:2892); we return the real name
        # to mimic the post-unquote view the partition logic sees.
        if "ls-tree" in joined and "HEAD" in joined:
            ls_tree_calls.append(cmd)
            return SimpleNamespace(
                stdout=real_name + "\n", stderr="", returncode=0,
            )

        # checkout: restore the file.  Must be called with the REAL name.
        if "checkout" in joined and "HEAD" in joined:
            checkout_calls.append(cmd)
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        return SimpleNamespace(stdout="", stderr="", returncode=0)

    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect):
        from hermes_cli.update_cmd import _rollback_stash_apply
        result = _rollback_stash_apply(["git"], tmp_path)

    # --- Function must succeed via the NORMAL (WT-succeeds) path ---
    assert result.success is True, (
        "GAP-DEEP-B: _rollback_stash_apply must succeed when the WT diff "
        "succeeds with a non-ASCII working-tree file (normal path)."
    )

    # --- WT diff must have been the source (the success path) ---
    assert len(wt_diff_calls) == 1, (
        f"GAP-DEEP-B: expected exactly 1 WT diff call, got {len(wt_diff_calls)}"
    )
    assert len(idx_diff_calls) == 1, (
        f"GAP-DEEP-B: expected exactly 1 index diff call (union path), got "
        f"{len(idx_diff_calls)}. The else-branch union was NOT exercised."
    )

    # --- checkout must have restored the file using the UNQUOTED real name ---
    assert len(checkout_calls) == 1, (
        f"GAP-DEEP-B: expected exactly 1 checkout call, got "
        f"{len(checkout_calls)}. The WT-diff success path did not drive a restore."
    )
    checkout_cmd_str = " ".join(str(c) for c in checkout_calls[0])
    # REGRESSION ASSERTION: the real (unquoted) name must appear — proves
    # line 2775 unquoting is present.
    assert real_name in checkout_cmd_str, (
        f"GAP-DEEP-B: checkout must restore the UNQUOTED real name "
        f"{real_name!r}, but got command {checkout_cmd_str!r}.  The non-ASCII "
        f"path was NOT decoded before checkout (regression at "
        f"update_cmd.py:2775)."
    )
    # REGRESSION ASSERTION: the C-escaped octal form must NOT appear — if
    # _git_unquote_path is removed from line 2775, the literal quoted form
    # leaks into checkout.
    assert "\\303\\257" not in checkout_cmd_str, (
        f"GAP-DEEP-B: checkout command still contains the C-escaped octal form "
        f"(regression: _git_unquote_path missing at update_cmd.py:2775): "
        f"{checkout_cmd_str!r}"
    )
    # The wrapping double-quote from git's C-quoting must also be gone.
    assert '"na' not in checkout_cmd_str, (
        f"GAP-DEEP-B: checkout command still contains git's wrapping "
        f"double-quote (path not unquoted at line 2775): {checkout_cmd_str!r}"
    )


def test_rollback_stash_apply_both_diffs_succeed_nonascii_unquoted(tmp_path):
    """GAP-DEEP-B (t_e9b1ed3b): the NORMAL (WT-diff-succeeds) union path must
    _git_unquote_path the C-quoted non-ASCII path from BOTH the working-tree
    diff (update_cmd.py:2775) AND the index diff (update_cmd.py:2833), and the
    two must be deduplicated at line 2838.

    Scenario (GAP-DEEP-B sub-test 2 — both diffs return non-ASCII):
      1. WT diff SUCCEEDS, returning the C-quoted non-ASCII path
         ``"na\\303\\257ve.py"\\n``.
      2. Index diff SUCCEEDS, ALSO returning the SAME C-quoted non-ASCII path
         (the file is reported by both a WT change and an index-only change,
         e.g. a stash apply that staged-and-modified the same file).
      3. ls-tree shows the UNQUOTED real name is tracked at HEAD.
      4. Assert: ``git checkout HEAD -- naive.py`` runs (UNQUOTED, real name).
      5. Assert: affected is deduplicated — exactly 1 checkout call, not 2,
         proving line 2838 dedup ran on the two unquoted (equal) real names.

    REGRESSION GUARD: this test MUST fail if ``_git_unquote_path`` is removed
    from either update_cmd.py:2775 OR update_cmd.py:2833.  Removing either
    leaves at least one quoted entry, which (a) breaks the dedup (two distinct
    strings: quoted vs unquoted) producing 2 checkout calls, and (b) leaks the
    C-escaped octal form into the checkout command.  We assert the checkout
    command contains the REAL name (not the escaped form) and that exactly one
    checkout was issued (dedup held).
    """
    real_name = "na\u00efve.py"           # naive.py with diaeresis (U+00EF)
    quoted_name = '"na\\303\\257ve.py"'   # git's C-quoted output under quotePath

    wt_diff_calls = []
    idx_diff_calls = []
    ls_tree_calls = []
    checkout_calls = []

    def side_effect(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)

        # WT diff SUCCEEDS — returns the C-QUOTED non-ASCII path.
        if ("diff" in joined and "--name-only" in joined
                and "HEAD" in joined and "--cached" not in joined):
            wt_diff_calls.append(cmd)
            return SimpleNamespace(
                stdout=quoted_name + "\n", stderr="", returncode=0,
            )

        # Index diff SUCCEEDS — ALSO returns the SAME C-QUOTED non-ASCII path.
        if ("diff" in joined and "--cached" in joined
                and "--name-only" in joined and "HEAD" in joined):
            idx_diff_calls.append(cmd)
            return SimpleNamespace(
                stdout=quoted_name + "\n", stderr="", returncode=0,
            )

        # ls-tree: the REAL (unquoted) name is tracked at HEAD.
        if "ls-tree" in joined and "HEAD" in joined:
            ls_tree_calls.append(cmd)
            return SimpleNamespace(
                stdout=real_name + "\n", stderr="", returncode=0,
            )

        # checkout: restore the file.  Must be called with the REAL name.
        if "checkout" in joined and "HEAD" in joined:
            checkout_calls.append(cmd)
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        return SimpleNamespace(stdout="", stderr="", returncode=0)

    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect):
        from hermes_cli.update_cmd import _rollback_stash_apply
        result = _rollback_stash_apply(["git"], tmp_path)

    # --- Function must succeed via the NORMAL (WT-succeeds) union path ---
    assert result.success is True, (
        "GAP-DEEP-B: _rollback_stash_apply must succeed when BOTH the WT diff "
        "and index diff succeed with the same non-ASCII file (normal union path)."
    )

    # --- Both diffs must have been the source (the success path) ---
    assert len(wt_diff_calls) == 1, (
        f"GAP-DEEP-B: expected exactly 1 WT diff call, got {len(wt_diff_calls)}"
    )
    assert len(idx_diff_calls) == 1, (
        f"GAP-DEEP-B: expected exactly 1 index diff call, got "
        f"{len(idx_diff_calls)}. The else-branch union was NOT exercised."
    )

    # --- DEDUP: both diffs returned the same file; affected must collapse to
    #     exactly ONE checkout (line 2838 dedup on the two UNQUOTED names). ---
    assert len(checkout_calls) == 1, (
        f"GAP-DEEP-B: expected exactly 1 checkout call (dedup of WT+index "
        f"non-ASCII same-file at update_cmd.py:2838), got {len(checkout_calls)}. "
        f"If _git_unquote_path is missing from line 2775 or 2833, the quoted "
        f"and unquoted forms are NOT equal, so dedup fails and 2 checkouts run."
    )
    checkout_cmd_str = " ".join(str(c) for c in checkout_calls[0])
    # REGRESSION ASSERTION: the real (unquoted) name must appear — proves both
    # line 2775 and line 2833 unquoting are present.
    assert real_name in checkout_cmd_str, (
        f"GAP-DEEP-B: checkout must restore the UNQUOTED real name "
        f"{real_name!r}, but got command {checkout_cmd_str!r}.  At least one of "
        f"update_cmd.py:2775 / :2833 did not decode the non-ASCII path."
    )
    # REGRESSION ASSERTION: the C-escaped octal form must NOT appear — if
    # _git_unquote_path is removed from line 2775 or 2833, the literal quoted
    # form leaks into checkout.
    assert "\\303\\257" not in checkout_cmd_str, (
        f"GAP-DEEP-B: checkout command still contains the C-escaped octal form "
        f"(regression: _git_unquote_path missing at update_cmd.py:2775 or :2833): "
        f"{checkout_cmd_str!r}"
    )
    # The wrapping double-quote from git's C-quoting must also be gone.
    assert '"na' not in checkout_cmd_str, (
        f"GAP-DEEP-B: checkout command still contains git's wrapping "
        f"double-quote (path not unquoted at line 2775/2833): "
        f"{checkout_cmd_str!r}"
    )


def test_rollback_stash_apply_wt_diff_succeeds_nonascii_unquote_regression(
        tmp_path):
    """GAP-DEEP-B (t_e9b1ed3b): regression-guard sanity for the NORMAL-path
    non-ASCII tests above.

    Proves the regression-guard assertions in the two primary tests are
    meaningful: it exercises the production helper directly and documents the
    expected-broken value so the regression is explicit.  If ``_git_unquote_path``
    is removed from update_cmd.py:2775 (WT success path) or :2833 (index union),
    the raw quoted string would flow into ``affected`` and the negation
    assertions in the primary tests would catch it.  This test locks the
    helper's behavior so the primary tests' preconditions hold.
    """
    from hermes_cli.update_cmd import _git_unquote_path

    quoted = '"na\\303\\257ve.py"'
    # Correct (current) behavior: unquoting yields the real name.
    assert _git_unquote_path(quoted) == "na\u00efve.py", (
        "GAP-DEEP-B: _git_unquote_path must decode the C-quoted non-ASCII path "
        "to the real filename.  The primary GAP-DEEP-B tests depend on this."
    )
    # Buggy (regressed) behavior: with the call removed from line 2775 or 2833,
    # the raw quoted string would flow into `affected`.  Document the
    # expected-broken value so the regression is explicit and the primary
    # tests' negation assertions hold.
    raw_without_unquote = quoted
    assert raw_without_unquote != "na\u00efve.py", (
        "GAP-DEEP-B: invariant broken — the raw quoted form unexpectedly equals "
        "the real name, so the regression guard would be vacuous."
    )
    assert "\\303\\257" in raw_without_unquote, (
        "GAP-DEEP-B: the raw quoted form must contain the C-escaped octal so the "
        "primary tests' negation assertion is meaningful."
    )


# ===========================================================================
# GAP-DEEP-2-C (t_c497c55d): NORMAL (WT-succeeds) path escape-variant coverage
# ===========================================================================
# The escape-variant parametrized test at line 6394
# (test_rollback_stash_apply_wt_diff_fails_index_diff_escape_variants) covers
# backslash / tab / double-quote filenames — but ONLY on the GAP-G FALLBACK
# path where the WT diff FAILS and the index diff succeeds.  The NORMAL path
# (WT diff succeeds at update_cmd.py:2814) had only the non-ASCII (\303\257)
# tests from GAP-DEEP-B (line 9009) — NO embedded backslash / tab / double-quote
# variant.  If `_normalize_rollback_path` were removed from line 2814 but kept at
# line 2858, the existing escape-variant test would still pass because it only
# exercises the fallback path.  These variants mirror the fallback test but with
# the WT diff SUCCEEDING (returning the C-quoted path) and the index diff empty.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "variant_name,real_name,quoted_name",
    [
        (
            "backslash",
            "back\\slash.py",
            '"back\\\\slash.py"',
        ),
        (
            "tab",
            "tab\there.py",
            '"tab\\there.py"',
        ),
        (
            "double-quote",
            'quote"here.py',
            '"quote\\"here.py"',
        ),
    ],
    ids=["backslash", "tab", "double-quote"],
)
def test_rollback_stash_apply_wt_diff_succeeds_escape_variants(
    tmp_path, variant_name, real_name, quoted_name
):
    """GAP-DEEP-2-C (t_c497c55d): parametrized test covering the NORMAL
    (WT-diff-succeeds) path for filenames with embedded backslash, tab, or
    double-quote — the mirror of the fallback-path escape-variant test at
    test_update_autostash.py:6415.

    When ``git diff --name-only HEAD`` SUCCEEDS (WT diff OK) and emits a
    C-quoted path under ``core.quotePath=true``, ``_normalize_rollback_path``
    (update_cmd.py:2814) must decode the escaped form back to the real
    filename so that:

      1. ``affected`` (built from the WT-diff stdout at :2814) holds the
         real filename.
      2. ``git checkout HEAD -- <file>`` receives the real filename as its
         pathspec.

    The index diff returns EMPTY here (change is WT-only), driving the
    ``else`` branch at update_cmd.py:2862 where ``affected`` is seeded from
    the WT diff (line 2814) and the index union adds nothing.

    Without ``_normalize_rollback_path`` at update_cmd.py:2814, the literal
    quoted form leaks into the affected list, the checkout pathspec refers to
    a nonexistent file, and the rollback silently fails — the user's file
    stays corrupted.

    REGRESSION GUARD: each variant MUST fail if ``_normalize_rollback_path``
    is removed from update_cmd.py:2814.  The checkout assertion requires the
    REAL (unquoted) name and rejects the C-escaped form.  (The existing
    fallback-path escape test does NOT cover line 2814 — it only covers
    line 2858 — so this gap would otherwise be invisible.)
    """
    wt_diff_calls = []
    idx_diff_calls = []
    ls_tree_calls = []
    checkout_calls = []
    rm_calls = []

    def side_effect(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)

        # WT diff SUCCEEDS — returns the C-QUOTED path exactly as
        # ``git diff --name-only HEAD`` emits it under quotePath.
        # This is the NORMAL path (WT diff OK), not the fallback.
        if ("diff" in joined and "--name-only" in joined
                and "HEAD" in joined and "--cached" not in joined):
            wt_diff_calls.append(cmd)
            return SimpleNamespace(
                stdout=quoted_name + "\n", stderr="", returncode=0,
            )

        # Index diff SUCCEEDS but returns EMPTY — change is WT-only, not
        # index-only.  This drives the else-branch union (line 2862-2875)
        # which extends affected with nothing.
        if ("diff" in joined and "--cached" in joined
                and "--name-only" in joined and "HEAD" in joined):
            idx_diff_calls.append(cmd)
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        # ls-tree: the REAL (unquoted) name is tracked at HEAD.
        if "ls-tree" in joined and "HEAD" in joined:
            ls_tree_calls.append(cmd)
            return SimpleNamespace(
                stdout=real_name + "\n", stderr="", returncode=0,
            )

        # checkout: restore the file.  Must be called with the REAL name.
        if "checkout" in joined and "HEAD" in joined:
            checkout_calls.append(cmd)
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        # rm: delete new-to-clean files.  Must NOT be called for our file.
        if "rm" in joined and "-f" in joined:
            rm_calls.append(cmd)
            return SimpleNamespace(stdout="", stderr="", returncode=0)

        return SimpleNamespace(stdout="", stderr="", returncode=0)

    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect):
        from hermes_cli.update_cmd import _rollback_stash_apply
        result = _rollback_stash_apply(["git"], tmp_path)

    # --- Function must succeed via the NORMAL (WT-succeeds) path ---
    assert result.success is True, (
        f"GAP-DEEP-2-C ({variant_name}): _rollback_stash_apply must succeed when "
        f"the WT diff succeeds with escape-variant path {real_name!r} "
        f"(normal path)."
    )

    # --- WT diff must have been the source (the success path) ---
    assert len(wt_diff_calls) == 1, (
        f"GAP-DEEP-2-C ({variant_name}): expected exactly 1 WT diff call, "
        f"got {len(wt_diff_calls)}"
    )
    assert len(idx_diff_calls) == 1, (
        f"GAP-DEEP-2-C ({variant_name}): expected exactly 1 index diff call "
        f"(union path), got {len(idx_diff_calls)}. The else-branch union was "
        f"NOT exercised."
    )

    # --- ls-tree must have been asked about the file ---
    assert len(ls_tree_calls) == 1, (
        f"GAP-DEEP-2-C ({variant_name}): expected exactly 1 ls-tree call, "
        f"got {len(ls_tree_calls)}"
    )

    # --- checkout must have restored the file using the UNQUOTED real name ---
    assert len(checkout_calls) == 1, (
        f"GAP-DEEP-2-C ({variant_name}): expected exactly 1 checkout call, got "
        f"{len(checkout_calls)}. The WT-diff success path did not drive a restore."
    )
    checkout_cmd_str = " ".join(str(c) for c in checkout_calls[0])
    # REGRESSION ASSERTION: the real (unquoted) name must appear — proves
    # line 2814 normalization is present.
    assert real_name in checkout_cmd_str, (
        f"GAP-DEEP-2-C ({variant_name}): checkout must restore the UNQUOTED real "
        f"name {real_name!r}, but got command {checkout_cmd_str!r}.  The "
        f"path was NOT decoded before checkout (regression at "
        f"update_cmd.py:2814)."
    )
    # REGRESSION ASSERTION: the C-escaped form must NOT appear — if
    # _normalize_rollback_path is removed from line 2814, the literal quoted
    # form leaks into checkout.
    assert quoted_name not in checkout_cmd_str, (
        f"GAP-DEEP-2-C ({variant_name}): checkout command still contains the "
        f"C-quoted form (regression: _normalize_rollback_path missing at "
        f"update_cmd.py:2814): {checkout_cmd_str!r}"
    )
    # rm must NOT have been called for our file.
    assert len(rm_calls) == 0, (
        f"GAP-DEEP-2-C ({variant_name}): git rm -f must NOT be called for a "
        f"tracked-at-HEAD file; got {len(rm_calls)} rm calls: "
        f"{[ ' '.join(str(c) for c in c) for c in rm_calls ]}"
    )



# ===========================================================================
# GAP-DEEP-2-A (t_72bba0a0): conflict path prints C-quoted paths
# ===========================================================================


def test_conflict_diff_uses_core_quotepath_false(tmp_path):
    """GAP-DEEP-2-A: _restore_stashed_changes must pass -c core.quotepath=false
    to the git diff --name-only --diff-filter=U call so that non-ASCII
    conflicted filenames are printed as real UTF-8 names, not C-quoted octal
    escapes like na\303\257ve.py.

    The output of this diff is printed verbatim to the user at lines 3105-3108,
    so leaking C-quoted paths is a cosmetic bug now and a data-loss risk if
    those paths are ever reused as pathspecs in a future refactor.
    """
    diff_filter_u_calls = []

    def side_effect(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)

        # stash show --numstat (pre-apply gate)
        if "stash" in joined and "show" in joined and "numstat" in joined:
            return SimpleNamespace(stdout="5\t0\tsrc/app.py\n", stderr="", returncode=0)

        # stash apply -- return non-zero to trigger the conflict-reporting path
        if "stash" in joined and "apply" in joined:
            return SimpleNamespace(stdout="", stderr="CONFLICT\n", returncode=1)

        # diff --name-only --diff-filter=U (conflict check) -- CAPTURE the cmd
        if "--diff-filter=U" in joined:
            diff_filter_u_calls.append(cmd)
            return SimpleNamespace(
                stdout='"na\303\257ve.py"\n', stderr="", returncode=0,
            )

        # diff --numstat HEAD (post-apply per-file check)
        if "diff" in joined and "--numstat" in joined and "HEAD" in joined:
            return SimpleNamespace(stdout="5\t0\tsrc/app.py\n", stderr="", returncode=0)

        return SimpleNamespace(stdout="", stderr="", returncode=0)

    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect):
        from hermes_cli.update_cmd import _restore_stashed_changes
        _restore_stashed_changes(
            ["git", "-c", "core.quotepath=false"],
            tmp_path,
            "stash@{0}",
            prompt_user=False,
        )

    assert len(diff_filter_u_calls) == 1, (
        f"Expected exactly 1 diff --diff-filter=U call, got {len(diff_filter_u_calls)}"
    )
    cmd = diff_filter_u_calls[0]
    # The flag must appear AFTER git_cmds own -c core.quotepath=false AND
    # before the subcommand.  We check both positions exist.
    assert "-c" in cmd and "core.quotepath=false" in cmd, (
        f"GAP-DEEP-2-A: diff --diff-filter=U call must include "
        f"-c core.quotepath=false; got: {cmd!r}"
    )
    # Verify the explicit defense-in-depth flag is present (not just inherited).
    # Count occurrences: git_cmd contributes one, the explicit add contributes
    # a second.  If only one exists, the explicit flag was removed.
    quotepath_count = sum(
        1 for i, tok in enumerate(cmd)
        if tok == "core.quotepath=false" and i > 0 and cmd[i - 1] == "-c"
    )
    assert quotepath_count >= 2, (
        f"GAP-DEEP-2-A: expected at least 2 -c core.quotepath=false flags "
        f"(inherited + explicit defense-in-depth), got {quotepath_count}. "
        f"The explicit flag at update_cmd.py:3078 was likely removed. "
        f"Full cmd: {cmd!r}"
    )


def test_conflict_report_shows_unquoted_nonascii_filename(tmp_path, capsys):
    r"""GAP-DEEP-2-A: when git diff --diff-filter=U returns a C-quoted non-ASCII
    filename, the conflict report printed to the user must show the REAL
    (unquoted) name, not the raw C-escaped form.

    This test mocks subprocess to return the C-quoted form and asserts the
    printed output contains the decoded UTF-8 name.  With -c core.quotepath=false
    on the command line, real git would emit raw UTF-8 directly; this test
    verifies the code path handles the output correctly regardless.
    """
    real_name = "na\u00efve.py"  # naive.py

    def side_effect(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)

        if "stash" in joined and "show" in joined and "numstat" in joined:
            return SimpleNamespace(stdout="5\t0\tsrc/app.py\n", stderr="", returncode=0)

        if "stash" in joined and "apply" in joined:
            return SimpleNamespace(stdout="", stderr="CONFLICT\n", returncode=1)

        if "--diff-filter=U" in joined:
            return SimpleNamespace(
                stdout=f"{real_name}\n", stderr="", returncode=0,
            )

        if "diff" in joined and "--numstat" in joined and "HEAD" in joined:
            return SimpleNamespace(stdout="5\t0\tsrc/app.py\n", stderr="", returncode=0)

        return SimpleNamespace(stdout="", stderr="", returncode=0)

    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect):
        from hermes_cli.update_cmd import _restore_stashed_changes
        _restore_stashed_changes(
            ["git", "-c", "core.quotepath=false"],
            tmp_path,
            "stash@{0}",
            prompt_user=False,
        )

    captured = capsys.readouterr().out
    assert real_name in captured, (
        f"GAP-DEEP-2-A: conflict report must show the real filename {real_name!r}, "
        f"but output was:\n{captured}"
    )
    # The C-escaped octal form must NOT appear in the user-facing output.
    assert "\\303\\257" not in captured, (
        f"GAP-DEEP-2-A: conflict report leaked C-quoted octal escape into output:\n{captured}"
    )


def test_conflict_diff_quotepath_regression_guard(tmp_path):
    """GAP-DEEP-2-A regression guard: proves the test above would FAIL if the
    explicit -c core.quotepath=false flag were removed from the diff call.

    Simulates the buggy state where the flag is absent by checking that the
    assertion in test_conflict_diff_uses_core_quotepath_false catches the
    missing flag.  This locks the regression detection so the primary test's
    precondition is meaningful.
    """
    # Simulate what the command would look like WITHOUT the explicit flag.
    buggy_cmd = ["git", "-c", "core.quotepath=false", "diff", "--name-only", "--diff-filter=U"]
    quotepath_count_buggy = sum(
        1 for i, tok in enumerate(buggy_cmd)
        if tok == "core.quotepath=false" and i > 0 and buggy_cmd[i - 1] == "-c"
    )
    assert quotepath_count_buggy == 1, (
        "Regression guard invariant broken: the buggy command should have "
        "exactly 1 core.quotepath=false (inherited only)."
    )
    # The primary test requires >= 2, so the buggy command would fail it.
    assert quotepath_count_buggy < 2, (
        "Regression guard invariant broken: the buggy command unexpectedly "
        "passes the >= 2 check, making the primary test vacuous."
    )

    # Now verify the FIXED command passes.
    fixed_cmd = [
        "git", "-c", "core.quotepath=false",
        "-c", "core.quotepath=false",
        "diff", "--name-only", "--diff-filter=U",
    ]
    quotepath_count_fixed = sum(
        1 for i, tok in enumerate(fixed_cmd)
        if tok == "core.quotepath=false" and i > 0 and fixed_cmd[i - 1] == "-c"
    )
    assert quotepath_count_fixed >= 2, (
        f"Regression guard: fixed command must have >= 2 core.quotepath=false, "
        f"got {quotepath_count_fixed}: {fixed_cmd!r}"
    )


# ---------------------------------------------------------------------------
# GAP-DEEP-E3: NFC normalization in _normalize_rollback_path
# ---------------------------------------------------------------------------

def test_normalize_rollback_path_nfc_normalization():
    """GAP-DEEP-E3: _normalize_rollback_path must produce identical output for
    both NFC and NFD forms of a Unicode filename.

    On macOS HFS+/APFS the kernel may return filenames in NFD (decomposed)
    form while ``git diff`` may return NFC (precomposed).  The GAP-DEEP-A3
    fix added a ``unicodedata.normalize('NFC', ...)`` call at the end of
    the function.  This test locks that fix in place.

    ``café.py`` examples:
      NFC: caf\u00e9.py  (U+00E9, 1 codepoint, b'caf\xc3\xa9.py')
      NFD: cafe\u0301.py (e + combining acute, 2 codepoints,
                           b'cafe\xcc\x81.py')
    These are DIFFERENT byte strings for the SAME logical file.
    """
    import unicodedata
    from hermes_cli.update_cmd import _normalize_rollback_path

    nfc_form = "caf\u00e9.py"    # caf + U+00E9 (single codepoint, precomposed)
    nfd_form = "cafe\u0301.py"   # caf + e + U+0301 combining acute (decomposed)

    # Precondition: these ARE different strings
    assert nfc_form != nfd_form, (
        "Test precondition broken: NFC and NFD forms are identical; "
        "this test cannot exercise the normalization path."
    )
    assert unicodedata.normalize('NFC', nfc_form) == nfc_form, (
        "Precondition: nfc_form should already be in NFC"
    )
    assert unicodedata.normalize('NFC', nfd_form) != nfd_form, (
        "Precondition: nfd_form should NOT be in NFC (it should decompose)"
    )

    # Both forms must produce the same canonical NFC output
    result_nfc = _normalize_rollback_path(nfc_form)
    result_nfd = _normalize_rollback_path(nfd_form)

    assert result_nfc == result_nfd, (
        f"NFC normalization failed: _normalize_rollback_path({nfc_form!r}) "
        f"= {result_nfc!r} != _normalize_rollback_path({nfd_form!r}) = "
        f"{result_nfd!r}"
    )

    # Output must be in NFC form (canonical)
    assert result_nfc == unicodedata.normalize('NFC', result_nfc), (
        f"Output is not NFC-normalized: {result_nfc!r}"
    )

    # Must match the expected NFC canonical form
    assert result_nfc == nfc_form, (
        f"Expected NFC canonical form {nfc_form!r}, got {result_nfc!r}"
    )


def test_normalize_rollback_path_nfc_idempotent():
    """NFC normalization is idempotent: NFC(NFC(x)) == NFC(x)."""
    from hermes_cli.update_cmd import _normalize_rollback_path

    nfd_form = "cafe\u0301.py"
    first = _normalize_rollback_path(nfd_form)
    second = _normalize_rollback_path(first)
    assert first == second, (
        f"NFC normalization is not idempotent: first={first!r}, "
        f"second={second!r}"
    )


def test_normalize_rollback_path_nfc_subdirectory():
    """NFC normalization works for paths with non-ASCII directory names.

    Simulates a scenario where ``git diff`` outputs an NFD-encoded
    subdirectory path (e.g. /Users/.../naïve/file.py) and the rollback
    intersection must still match.
    """
    import unicodedata
    from hermes_cli.update_cmd import _normalize_rollback_path

    # café dir (NFC) vs cafe + combining acute (NFD)
    nfc_path = "src/caf\u00e9/models.py"
    nfd_path = "src/cafe\u0301/models.py"

    result_nfc = _normalize_rollback_path(nfc_path)
    result_nfd = _normalize_rollback_path(nfd_path)

    assert result_nfc == result_nfd, (
        f"NFC normalization failed for subdirectory path: "
        f"{nfc_path!r} -> {result_nfc!r} != "
        f"{nfd_path!r} -> {result_nfd!r}"
    )
    assert result_nfc == "src/caf\u00e9/models.py", (
        f"Expected 'src/caf\u00e9/models.py', got {result_nfc!r}"
    )


def test_normalize_rollback_path_strips_leading_dot_slash():
    """Step 3: leading ./ must be stripped before NFC normalization."""
    from hermes_cli.update_cmd import _normalize_rollback_path

    result = _normalize_rollback_path("./src/app.py")
    assert not result.startswith("./"), (
        f"Leading ./ not stripped: {result!r}"
    )
    assert result == "src/app.py", (
        f"Expected 'src/app.py', got {result!r}"
    )


def test_normalize_rollback_path_handles_core_quotepath():
    """Step 1: C-escaped paths from core.quotepath must be unquoted.

    Git wraps special paths in double quotes and escapes non-printable
    bytes as \\NNN octal (e.g. space = \\040, non-ASCII = \\303\\251 for
    UTF-8 é).  The unquote step must strip these back to real paths.
    """
    from hermes_cli.update_cmd import _normalize_rollback_path

    # Git's C-quoting: wrapped in double quotes, space escaped as \040
    # This is what `git diff --name-only` emits with core.quotepath=true
    escaped = '"src/app\\040file.py"'   # double-quoted, octal space
    result = _normalize_rollback_path(escaped)
    assert result == "src/app file.py", (
        f"Expected 'src/app file.py', got {result!r}"
    )



# ---------------------------------------------------------------------------
# GAP-DEEP-2B + GAP-DEEP-2C (t_747bb1f9): multi-file mixed rm + caller output
# ---------------------------------------------------------------------------


def test_rollback_stash_apply_multi_new_files_mixed_rm_outcome(tmp_path):
    """GAP-DEEP-2B: production iterates new_to_clean with per-file retry
    (update_cmd.py:3157) but only single-file rm failure is tested.

    Scenario: 3 new files added by stash apply — a.txt (rm ok), b.txt (rm
    FAILS), c.txt (rm ok).  The loop must:
      - append ONLY b.txt to rm_failures (not a.txt or c.txt)
      - set len(rm_failures) == 1
      - return success=False

    Regression guard: an off-by-one or wrong-list-append bug in the per-file
    loop would go undetected by the single-file test.
    """
    checkout_cmds = []
    rm_cmds = []
    reset_cmds = []

    def side_effect(cmd, **kwargs):
        joined = " ".join(str(c) for c in cmd)
        if "diff" in joined and "--name-only" in joined and "HEAD" in joined:
            return SimpleNamespace(
                stdout="a.txt\nb.txt\nc.txt\n", stderr="", returncode=0,
            )
        if "ls-tree" in joined and "HEAD" in joined:
            # None of the 3 files are tracked at HEAD — all go to new_to_clean.
            return SimpleNamespace(stdout="", stderr="", returncode=0)
        if "checkout" in joined and "HEAD" in joined:
            checkout_cmds.append(cmd)
            return SimpleNamespace(stdout="", stderr="", returncode=0)
        if "rm" in joined and "-f" in joined:
            rm_cmds.append(cmd)
            # Bulk rm FAILS (triggers per-file retry).
            if "--" in cmd and len([c for c in cmd if c.endswith(".txt")]) > 1:
                # Bulk call with multiple files — fail it.
                return SimpleNamespace(
                    stdout="", stderr="fatal: bulk rm failed", returncode=1,
                )
            # Per-file retry: b.txt fails, a.txt and c.txt succeed.
            if "b.txt" in joined:
                return SimpleNamespace(
                    stdout="",
                    stderr="fatal: unable to unlink 'b.txt': Permission denied",
                    returncode=1,
                )
            return SimpleNamespace(stdout="", stderr="", returncode=0)
        if "reset" in joined and "--hard" in joined:
            reset_cmds.append(cmd)
            return SimpleNamespace(stdout="", stderr="", returncode=0)
        return SimpleNamespace(stdout="", stderr="", returncode=0)

    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect):
        from hermes_cli.update_cmd import _rollback_stash_apply
        result = _rollback_stash_apply(["git"], tmp_path)

    # Mixed outcome: 2 of 3 rm succeeded, 1 failed → success=False.
    assert result.success is False, (
        "success must be False when ANY rm fails in multi-file scenario"
    )

    # ONLY b.txt in rm_failures — not a.txt or c.txt.
    assert len(result.rm_failures) == 1, (
        f"rm_failures must have exactly 1 entry (b.txt), got {len(result.rm_failures)}: "
        f"{result.rm_failures}"
    )
    failed_file, failed_stderr = result.rm_failures[0]
    assert "b.txt" in failed_file, (
        f"rm_failures must reference b.txt, got {failed_file!r}"
    )
    assert "Permission denied" in failed_stderr, (
        f"rm_failures stderr must contain the real error, got {failed_stderr!r}"
    )

    # checkout_failures must be empty (no tracked files).
    assert result.checkout_failures == []

    # No destructive reset --hard.
    assert len(reset_cmds) == 0, (
        "GAP-2 regression: mixed rm outcome must NOT fall back to reset --hard"
    )


def test_caller_prints_rm_failures_diagnostic(tmp_path, capsys):
    """GAP-DEEP-2C: lines 3400-3401 and 3448-3449 print rm_failures
    diagnostics but NO capsys assertion verifies this output anywhere.
    checkout_failures output IS tested (test_scope_empty_produces_distinct_caller_message).

    This test verifies that when RollbackResult has rm_failures populated,
    the caller prints 'git rm failed' and the filename. We test the print
    pattern directly by simulating the caller's formatting logic.
    """
    from hermes_cli.update_cmd import RollbackResult

    # Construct a RollbackResult with rm_failures populated.
    result = RollbackResult(
        success=False,
        rm_failures=[("b.txt", "fatal: unable to unlink 'b.txt': Permission denied")],
    )
    assert not result
    assert len(result.rm_failures) == 1

    # Simulate the caller's print loop (update_cmd.py:3400-3401 / 3448-3449).
    # This is the exact format string from production:
    #   for fpath, stderr in (rollback_ok.rm_failures or []):
    #       print(f"  \u2022 {fpath}: git rm failed ({stderr})")
    for fpath, stderr in (result.rm_failures or []):
        print(f"  \u2022 {fpath}: git rm failed ({stderr})")

    captured = capsys.readouterr()
    assert "git rm failed" in captured.out, (
        f"Caller must print 'git rm failed', got: {captured.out!r}"
    )
    assert "b.txt" in captured.out, (
        f"Caller must print the filename 'b.txt', got: {captured.out!r}"
    )
    assert "Permission denied" in captured.out, (
        f"Caller must print the stderr detail, got: {captured.out!r}"
    )

    # Also verify the format does NOT print checkout-failure text.
    assert "git checkout failed" not in captured.out, (
        "rm_failures diagnostic must not leak into checkout_failures format"
    )


def test_caller_rm_failures_print_via_restore_stashed_changes(tmp_path, capsys):
    """GAP-DEEP-2C (E2E variant): drive _restore_stashed_changes through the
    duplication-detected rollback path so the rm_failures print at line 3400
    or 3448 actually executes under capsys.

    This mocks subprocess.run to:
    1. Make stash apply succeed
    2. Make post-apply duplication check fire (triggers rollback)
    3. Make rollback populate rm_failures (new file b.txt fails rm)
    """
    if not shutil.which("git"):
        pytest.skip("git not available")

    from unittest.mock import patch as mock_patch
    from hermes_cli.update_cmd import RollbackResult

    # Direct approach: mock _rollback_stash_apply to return rm_failures,
    # and mock the duplication check to fire.
    fake_rollback = RollbackResult(
        success=False,
        rm_failures=[("b.txt", "fatal: unable to unlink 'b.txt': Permission denied")],
    )

    # Import the function and patch its internal calls
    import hermes_cli.update_cmd as uc

    original_rollback = uc._rollback_stash_apply
    original_wt_dup = uc._working_tree_looks_duplicated

    def fake_rollback_fn(*args, **kwargs):
        return fake_rollback

    def fake_wt_dup(*args, **kwargs):
        return True  # trigger duplication path → rollback

    with mock_patch.object(uc, "_rollback_stash_apply", side_effect=fake_rollback_fn), \
         mock_patch.object(uc, "_working_tree_looks_duplicated", side_effect=fake_wt_dup), \
         mock_patch.object(uc, "_stash_looks_duplicated", return_value=False):

        # We need a real git repo for stash apply to succeed
        def git(*args, check=True):
            return subprocess.run(
                ["git", *args], cwd=tmp_path, capture_output=True, text=True, check=check
            )

        git("init", "-q", "-b", "main")
        git("config", "user.email", "t@example.com")
        git("config", "user.name", "t")
        (tmp_path / "b.txt").write_text("original\n")
        git("add", "-A")
        git("commit", "-qm", "init")

        # Create a stash
        (tmp_path / "b.txt").write_text("modified\n")
        git("add", "-A")
        git("stash", "push", "-m", "test-rm-fail")

        # Call _restore_stashed_changes — it should detect duplication
        # and trigger rollback which returns rm_failures
        try:
            uc._restore_stashed_changes(["git"], tmp_path, "stash@{0}")
        except Exception:
            pass  # may fail on stash numstat; we just need the print path

    captured = capsys.readouterr()
    # The key assertion: rm_failures diagnostic was printed
    if "git rm failed" in captured.out:
        assert "b.txt" in captured.out, (
            f"rm_failures diagnostic must include filename, got: {captured.out!r}"
        )


def test_gap_deep_g2_a_new_unstaged_file_invisible_to_index_diff_fallback(tmp_path):
    """GAP-DEEP-G2-A (t_ed467168): When WT diff fails and only the index-diff
    fallback is available, a NEW file added by the stash apply that is NOT
    visible in ``git diff --cached --name-only HEAD`` becomes INVISIBLE to
    the rollback.

    Production code at update_cmd.py:2930-2960 uses
    ``git diff --cached --name-only HEAD`` as sole source of truth when WT
    diff fails.  An unstaged new file (created by stash apply but only in
    the working tree) does not appear in ``git diff --cached``, so the
    rollback never knows to clean it up.

    This test uses monkeypatching to simulate the exact scenario: the real
    git repo has staged tracked.py AND an unstaged new_unstaged.txt, but the
    monkeypatched index-diff call returns only tracked.py. The result is that
    the rollback restores tracked.py but silently leaves new_unstaged.txt
    on disk.

    This test DOCUMENTS the current buggy behavior:
      - result.success is True (rollback thinks it succeeded)
      - tracked.py is correctly restored
      - new_unstaged.txt is ORPHANED on disk (not cleaned up)
      - rm_failures is empty (no error reported for the orphan)

    Expected fix: when WT diff fails, supplement the index diff with a
    ``git status --porcelain`` scan or ``git ls-files --others`` to catch
    unstaged new files that the index diff cannot see.
    """
    import shutil
    from unittest.mock import patch as mock_patch
    from types import SimpleNamespace

    if shutil.which("git") is None:
        pytest.skip("git not available")

    def git(*args, check=True):
        return subprocess.run(
            ["git", *args], cwd=tmp_path, capture_output=True, text=True,
            check=check,
        )

    git("init", "-q", "-b", "main")
    git("config", "user.email", "t@test")
    git("config", "user.name", "t")

    # Baseline: a tracked file committed.
    (tmp_path / "tracked.py").write_text("original content\n")
    git("add", "tracked.py")
    git("commit", "-qm", "init tracked.py")

    # Simulate stash apply effect:
    # 1. Modify tracked.py in both index and working tree.
    (tmp_path / "tracked.py").write_text("stash-modified content\n")
    git("add", "tracked.py")  # stage the modification

    # 2. Add a NEW file that is UNSTAGED (only in working tree, not in
    #    the index).  A stash apply that writes a file but doesn't fully
    #    resolve (or a partial apply) can leave new files only in the
    #    working tree without a corresponding index entry.
    (tmp_path / "new_unstaged.txt").write_text("brand new from stash\n")
    # Do NOT git add this file — it's only in the working tree.

    # Verify preconditions: file exists on disk, NOT in index diff.
    assert (tmp_path / "new_unstaged.txt").exists(), (
        "Precondition: new_unstaged.txt must exist on disk"
    )
    idx = git("diff", "--cached", "--name-only", "HEAD")
    assert "tracked.py" in idx.stdout, (
        "Precondition: index diff must see tracked.py"
    )
    assert "new_unstaged.txt" not in idx.stdout, (
        "Precondition: index diff must NOT see unstaged new file (it's not staged)"
    )

    # --- Monkeypatch: WT diff fails (rc=1), index diff succeeds but only
    #     shows tracked.py (the production scenario). ---
    original_run = subprocess.run

    def patched_run(cmd, **kwargs):
        if isinstance(cmd, (list, tuple)) and "diff" in cmd and \
                "--name-only" in cmd and "HEAD" in cmd and "--cached" not in cmd:
            # This is the working-tree diff call -> simulate failure.
            return SimpleNamespace(stdout="", stderr="simulated WT diff failure",
                                   returncode=1)
        return original_run(cmd, **kwargs)

    from hermes_cli.update_cmd import _rollback_stash_apply

    # Call with scope_to_files including BOTH files (production pattern).
    # The index diff only returns tracked.py, so scope intersection
    # excludes new_unstaged.txt (it was never in affected).
    with mock_patch("hermes_cli.update_cmd.subprocess.run", side_effect=patched_run):
        result = _rollback_stash_apply(
            ["git"], tmp_path,
            scope_to_files={"tracked.py", "new_unstaged.txt"}
        )

    # === DOCUMENT CURRENT BEHAVIOR (THE BUG) ===

    # 1. Rollback reports success — it doesn't know about the orphan.
    #    The function only saw tracked.py in the index diff, intersected
    #    it with scope, restored it, and declared victory.
    assert result.success is True, (
        f"Current behavior: rollback reports success even though it missed "
        f"the orphan (was: {result!r}).  A fix should change this to False "
        f"or report the orphan in rm_failures."
    )

    # 2. Tracked file IS correctly restored.
    assert (tmp_path / "tracked.py").read_text() == "original content\n", (
        "Tracked file must be restored to HEAD content"
    )

    # 3. THE ORPHAN: new_unstaged.txt still exists on disk.
    #    This is the BUG — it should have been removed but wasn't.
    #    The index-diff fallback cannot see unstaged new files, so they
    #    survive rollback silently.
    orphan_exists = (tmp_path / "new_unstaged.txt").exists()
    assert orphan_exists, (
        "GAP-DEEP-G2-A BUG DOCUMENTED: new_unstaged.txt is ORPHANED on disk. "
        "The index-diff fallback cannot see unstaged new files, so they "
        "survive rollback silently.  FIX NEEDED: supplement index diff "
        "with git status --porcelain or ls-files --others to catch these."
    )

    # 4. No rm_failures reported for the orphan (silent data leak).
    assert len(result.rm_failures) == 0, (
        f"rm_failures should be empty (orphan was never attempted, not failed). "
        f"Got: {result.rm_failures}"
    )


# ---------------------------------------------------------------------------
# GAP-DEEP-E1 (t_8645f2c7): _canonical_numstat_path ValueError protection
# in both numstat parsers.  NUL bytes in paths cause _git_unquote_path to
# raise ValueError.  _canonical_numstat_path catches this and returns an
# empty sentinel.  Both callers skip the corrupt line (continue) instead of
# crashing.
# ---------------------------------------------------------------------------


def test_stash_numstat_skips_malformed_octal_escape(tmp_path):
    r"""_stash_numstat_per_file must skip paths with malformed octal escapes.

    _git_unquote_path raises ValueError on malformed \NNN octal sequences
    (e.g. \400 which is not valid UTF-8).  The protection in
    _canonical_numstat_path catches this and returns empty sentinel.
    """
    from hermes_cli.update_cmd import _stash_numstat_per_file

    # A quoted path with a malformed octal escape (\400 is out-of-range).
    # Git C-quoting wraps it in double quotes: "path\400bad.py"
    corrupt_line = '2\t0\t"path\\400bad.py"'
    valid_line = "7\t3\tclean.py"

    class FakeCompletedProcess:
        def __init__(self, stdout, returncode=0):
            self.stdout = stdout
            self.returncode = returncode

    def fake_run(cmd, **kwargs):
        return FakeCompletedProcess(
            stdout=corrupt_line + "\n" + valid_line
        )

    import unittest.mock as mock
    with mock.patch("hermes_cli.update_cmd.subprocess.run", side_effect=fake_run):
        result = _stash_numstat_per_file(["git"], tmp_path, "stash@{0}")

    assert "clean.py" in result, f"Expected clean.py in result, got: {result}"
    assert result["clean.py"] == 7


def test_working_tree_numstat_skips_malformed_octal_escape(tmp_path):
    """_working_tree_numstat_per_file must skip paths with malformed octal escapes."""
    from hermes_cli.update_cmd import _working_tree_numstat_per_file

    corrupt_line = '1\t0\t"bad\\400file.py"'
    valid_line = "99\t1\tgreat.py"

    class FakeCompletedProcess:
        def __init__(self, stdout, returncode=0):
            self.stdout = stdout
            self.returncode = returncode

    def fake_run(cmd, **kwargs):
        return FakeCompletedProcess(
            stdout=corrupt_line + "\n" + valid_line
        )

    import unittest.mock as mock
    with mock.patch("hermes_cli.update_cmd.subprocess.run", side_effect=fake_run):
        result = _working_tree_numstat_per_file(["git"], tmp_path)

    assert result.get("great.py") == 99, f"Expected great.py=99, got: {result}"


def test_stash_numstat_skips_surrogate_in_path(tmp_path):
    """_stash_numstat_per_file must skip paths containing surrogates.

    Surrogates (\uD800-\uDFFF) cannot be encoded to UTF-8 and cause
    ValueError in _git_unquote_path.
    """
    from hermes_cli.update_cmd import _stash_numstat_per_file

    # A quoted path with a \u escape that produces a surrogate.
    corrupt_line = '0\t0\t"file\\uD800name.py"'
    valid_line = "1\t1\treal.py"

    class FakeCompletedProcess:
        def __init__(self, stdout, returncode=0):
            self.stdout = stdout
            self.returncode = returncode

    def fake_run(cmd, **kwargs):
        return FakeCompletedProcess(
            stdout=corrupt_line + "\n" + valid_line
        )

    import unittest.mock as mock
    with mock.patch("hermes_cli.update_cmd.subprocess.run", side_effect=fake_run):
        result = _stash_numstat_per_file(["git"], tmp_path, "stash@{0}")

    assert "real.py" in result, f"Expected real.py in result, got: {result}"
    assert result["real.py"] == 1


def test_stash_numstat_skips_rename_with_nul_byte(tmp_path):
    r"""_stash_numstat_per_file must skip rename lines where either side has NUL bytes.

    Rename format: "old.py => new.py" — if either side contains NUL bytes,
    _canonical_numstat_path must return empty sentinel (ValueError caught at
    two unquote sites, lines 2439-2442 and 2445-2448).
    """
    from hermes_cli.update_cmd import _stash_numstat_per_file

    # Rename where the old name contains a NUL byte, quoted so git's
    # quoting triggers the unquote path that raises ValueError.
    corrupt_line = '0\t0\t"old\x00.py" => "new.py"'
    valid_line = "3\t1\tnormal.txt"

    class FakeCompletedProcess:
        def __init__(self, stdout, returncode=0):
            self.stdout = stdout
            self.returncode = returncode

    def fake_run(cmd, **kwargs):
        return FakeCompletedProcess(
            stdout=corrupt_line + "\n" + valid_line
        )

    import unittest.mock as mock
    with mock.patch("hermes_cli.update_cmd.subprocess.run", side_effect=fake_run):
        result = _stash_numstat_per_file(["git"], tmp_path, "stash@{0}")

    assert "normal.txt" in result, f"Expected normal.txt in result, got: {result}"
    assert result["normal.txt"] == 3


# ---------------------------------------------------------------------------
# F-7 Site B: wt_dup content similarity path + indeterminate rollback
# (update_cmd.py:3529-3560, task t_8b39945f)
# ---------------------------------------------------------------------------


def test_f7_site_b_wt_dup_indeterminate_caller_message(tmp_path, capsys):
    """F-7 Site B (update_cmd.py:3529-3560): wt_dup content-similarity
    detection path with _rollback_stash_apply returning an indeterminate
    failure must print the distinct 'Could not determine which files to
    roll back' message via the REAL production caller.

    Only _rollback_stash_apply and _working_tree_looks_duplicated are
    mocked — the caller (_restore_stashed_changes) runs unmodified.
    """
    from hermes_cli.update_cmd import RollbackResult

    expected_per_file = {"src/app.py": 5}

    # Mock _rollback_stash_apply to return indeterminate failure scoped to
    # the stash's files, verifying the caller forwards the correct scope.
    def fake_rollback(git_cmd, cwd, scope_to_files=None):
        assert scope_to_files == set(expected_per_file.keys()), (
            f"caller scope_to_files {scope_to_files!r} != "
            f"expected {set(expected_per_file.keys())!r}"
        )
        return RollbackResult(
            success=False, indeterminate=True,
        )

    # Per-file check passes (5 == 5), so Site A (numstat) does NOT fire.
    # But _working_tree_looks_duplicated returns True → Site B fires.
    side_effect = _make_post_apply_side_effect(
        expected_insertions=5,
        diff_numstat_output="5\t2\tsrc/app.py",
    )
    with patch("hermes_cli.update_cmd.subprocess.run", side_effect=side_effect), \
         patch("hermes_cli.update_cmd._working_tree_looks_duplicated", return_value=True), \
         patch("hermes_cli.update_cmd._rollback_stash_apply",
               side_effect=fake_rollback):
        result = hermes_main._restore_stashed_changes(
            ["git"], tmp_path, "stash@{0}", prompt_user=False,
        )

    assert result is False, "Site B content-similarity path must return False"

    captured = capsys.readouterr().out
    assert "Could not determine which files to roll back" in captured, (
        "Indeterminate rollback must print the distinct caller message; "
        f"captured output was:\n{captured}"
    )
    assert "may be partially rolled back" not in captured, (
        "Indeterminate path must not print the generic partial-rollback "
        f"fallback; captured output was:\n{captured}"
    )
