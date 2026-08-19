"""Integration tests for the creation-time advisory warning.

Verifies that the card creation hook (card_similarity_hook) emits an
advisory warning for near-duplicate cards and stays silent for distinct
cards.  Tests use a real in-memory SQLite DB seeded with cards — no
live network, no real kanban board.

Acceptance criteria (from task body):
  A1  Near-duplicate card produces a warning with card_id, score, kanban_link
  A2  Distinct card produces no warnings
  A3  Warning never blocks creation (advisory only)
  A4  Config disable (KANBAN_SIMILARITY_WARNINGS=false) silences warnings
  A5  check_after_create_with_titles resolves existing card titles via DB
  A6  exclude_card_id prevents self-matching
  A7  format_warnings returns empty string for empty warning list
  A8  format_warnings returns formatted multi-line string for warnings
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import List

import pytest

from hermes_cli import kanban_db as kb
from hermes_cli.card_similarity import CardSimilarityIndex, tokenize, jaccard
from hermes_cli.card_similarity_hook import (
    SimilarityWarning,
    check_after_create,
    check_after_create_with_titles,
    format_warnings,
    _config_enabled,
)

# Canonical near-duplicate card (identical title+body in the seed).
# The engine scores identical docs at 1.0 — this is the strongest
# near-dup signal, same as the parent task's live verification.
NEAR_DUP_TITLE = "Fix SSH authentication timeout on mini2"
NEAR_DUP_BODY = "SSH to mini2 keeps timing out; use the hostname alias."
# A card that shares no tokens with NEAR_DUP_*.
DISTINCT_TITLE = "Deploy ComfyUI checkpoint to pmox"
DISTINCT_BODY = "Download the new WAN model and place it in storage."


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------

@pytest.fixture(autouse=True)
def _reset_similarity_index():
    """Reset the global similarity index singleton between tests.

    The hook module caches a process-global CardSimilarityIndex. Without
    resetting it, the first test to build the index points it at whatever
    DB path was current, and all subsequent tests reuse that stale index
    instead of the per-test tmp_path DB.
    """
    import hermes_cli.card_similarity_hook as hook_mod
    hook_mod._global_index = None
    yield
    # Also clear after the test so no leakage into non-hook tests.
    hook_mod._global_index = None


@pytest.fixture()
def kanban_home(tmp_path, monkeypatch):
    """Isolated HERMES_HOME with a fresh kanban DB."""
    home = tmp_path / ".hermes"
    home.mkdir()
    monkeypatch.setenv("HERMES_HOME", str(home))
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    kb.init_db()
    # Pin HERMES_KANBAN_DB so card_similarity._default_db_path() finds
    # the test DB instead of falling back to ~/.hermes/kanban.db.
    db_path = str(kb.kanban_db_path())
    monkeypatch.setenv("HERMES_KANBAN_DB", db_path)
    # _DEFAULT_DB_CANDIDATES is evaluated at module import time (before
    # the fixture sets HERMES_KANBAN_DB), so it contains Path("") for the
    # env entry. Patch it to point at the test DB.
    import hermes_cli.card_similarity as cs_mod
    monkeypatch.setattr(
        cs_mod, "_DEFAULT_DB_CANDIDATES",
        (Path(db_path),),
    )
    return home


@pytest.fixture()
def seeded_board(kanban_home):
    """Seed a board with a distinct card and an exact near-dup pair.

    The two near-dup cards share identical title+body (score 1.0), and the
    distinct card shares no tokens with them. Returns the DB connection
    for further queries.
    """
    conn = kb.connect()
    # ── distinct card ──
    kb.create_task(
        conn,
        title=DISTINCT_TITLE,
        body=DISTINCT_BODY,
        assignee="worker",
    )
    # ── near-duplicate pair (identical) ──
    kb.create_task(
        conn,
        title=NEAR_DUP_TITLE,
        body=NEAR_DUP_BODY,
        assignee="worker",
    )
    kb.create_task(
        conn,
        title=NEAR_DUP_TITLE,
        body=NEAR_DUP_BODY,
        assignee="worker",
    )
    # Pre-warm the singleton index synchronously so check_after_create
    # sees the seeded cards immediately (reindex_async is racy in tests).
    import hermes_cli.card_similarity_hook as hook_mod
    hook_mod._global_index = None  # force rebuild
    idx = hook_mod._get_index()
    idx.reindex()  # synchronous warm
    return conn


# ---------------------------------------------------------------------------
# A1: Near-duplicate produces a warning with card_id, score, kanban_link
# ---------------------------------------------------------------------------

class TestNearDuplicateWarning:
    """Core: near-duplicate cards produce advisory warnings."""

    def test_identical_title_warns(self, seeded_board, monkeypatch):
        """Identical title+body should produce a warning with score=1.0."""
        monkeypatch.setenv("KANBAN_SIMILARITY_WARNINGS", "true")
        warnings = check_after_create(
            title=NEAR_DUP_TITLE,
            body=NEAR_DUP_BODY,
            exclude_card_id="new_card_001",
            enabled=True,
        )
        assert len(warnings) >= 1
        # All warnings have required fields
        for w in warnings:
            assert isinstance(w, SimilarityWarning)
            assert w.card_id.startswith("t_")
            assert isinstance(w.score, float)
            assert w.kanban_link.startswith("@card:")
            assert w.score >= 0.6

    def test_warning_fields_populated(self, seeded_board, monkeypatch):
        """Warning object exposes card_id, score, title, kanban_link."""
        monkeypatch.setenv("KANBAN_SIMILARITY_WARNINGS", "true")
        warnings = check_after_create(
            title=NEAR_DUP_TITLE,
            body=NEAR_DUP_BODY,
            exclude_card_id="new_card_002",
            enabled=True,
        )
        assert len(warnings) >= 1
        w = warnings[0]
        assert w.card_id
        assert w.score > 0
        assert w.kanban_link == f"@card:{w.card_id}"

    def test_near_dup_at_threshold_warns(self, seeded_board, monkeypatch):
        """Cards above the similarity threshold produce warnings."""
        monkeypatch.setenv("KANBAN_SIMILARITY_WARNINGS", "true")
        monkeypatch.setenv("KANBAN_SIMILARITY_THRESHOLD", "0.3")
        # Exact match at a low threshold should definitely match
        warnings = check_after_create(
            title=NEAR_DUP_TITLE,
            body=NEAR_DUP_BODY,
            exclude_card_id="new_card_003",
            enabled=True,
        )
        assert len(warnings) >= 1


# ---------------------------------------------------------------------------
# A2: Distinct cards produce no warnings
# ---------------------------------------------------------------------------

class TestDistinctCardsSilent:
    """Distinct cards must not trigger warnings."""

    def test_unrelated_card_silent(self, seeded_board, monkeypatch):
        """A completely unrelated card should produce zero warnings."""
        monkeypatch.setenv("KANBAN_SIMILARITY_WARNINGS", "true")
        warnings = check_after_create(
            title="Buy groceries for dinner tonight",
            body="Need milk, eggs, bread, and butter.",
            exclude_card_id="new_card_004",
            enabled=True,
        )
        assert warnings == []


# ---------------------------------------------------------------------------
# A3: Warning never blocks creation (advisory only)
# ---------------------------------------------------------------------------

class TestAdvisoryOnly:
    """Warnings are advisory — they never raise or block creation."""

    def test_check_never_raises(self, seeded_board, monkeypatch):
        """check_after_create must always return a list, never raise."""
        monkeypatch.setenv("KANBAN_SIMILARITY_WARNINGS", "true")
        result = check_after_create(
            title=NEAR_DUP_TITLE,
            body=NEAR_DUP_BODY,
            exclude_card_id="new_card_006",
            enabled=True,
        )
        assert isinstance(result, list)

    def test_creation_always_succeeds(self, seeded_board):
        """Simulate a full create flow: warning check + DB insert.
        The warning does NOT prevent the DB write."""
        tid = kb.create_task(
            seeded_board,
            title=NEAR_DUP_TITLE,
            body=NEAR_DUP_BODY,
            assignee="worker",
        )
        row = seeded_board.execute(
            "SELECT id, title FROM tasks WHERE id = ?", (tid,)
        ).fetchone()
        assert row is not None
        assert row["title"] == NEAR_DUP_TITLE


# ---------------------------------------------------------------------------
# A4: Config disable silences warnings
# ---------------------------------------------------------------------------

class TestConfigDisable:
    """KANBAN_SIMILARITY_WARNINGS=false silences all warnings."""

    def test_env_false_silences(self, seeded_board, monkeypatch):
        monkeypatch.setenv("KANBAN_SIMILARITY_WARNINGS", "false")
        warnings = check_after_create(
            title=NEAR_DUP_TITLE,
            body=NEAR_DUP_BODY,
            exclude_card_id="new_card_007",
            enabled=None,
        )
        assert warnings == []

    def test_env_0_silences(self, seeded_board, monkeypatch):
        monkeypatch.setenv("KANBAN_SIMILARITY_WARNINGS", "0")
        warnings = check_after_create(
            title=NEAR_DUP_TITLE,
            body=NEAR_DUP_BODY,
            exclude_card_id="new_card_008",
            enabled=None,
        )
        assert warnings == []

    def test_env_off_silences(self, seeded_board, monkeypatch):
        monkeypatch.setenv("KANBAN_SIMILARITY_WARNINGS", "off")
        warnings = check_after_create(
            title=NEAR_DUP_TITLE,
            body=NEAR_DUP_BODY,
            exclude_card_id="new_card_009",
            enabled=None,
        )
        assert warnings == []

    def test_enabled_param_overrides_env(self, seeded_board, monkeypatch):
        """enabled=True overrides KANBAN_SIMILARITY_WARNINGS=false."""
        monkeypatch.setenv("KANBAN_SIMILARITY_WARNINGS", "false")
        warnings = check_after_create(
            title=NEAR_DUP_TITLE,
            body=NEAR_DUP_BODY,
            exclude_card_id="new_card_010",
            enabled=True,
        )
        assert isinstance(warnings, list)
        assert len(warnings) >= 1

    def test_enabled_false_overrides_env(self, seeded_board, monkeypatch):
        """enabled=False silences even when env=true."""
        monkeypatch.setenv("KANBAN_SIMILARITY_WARNINGS", "true")
        warnings = check_after_create(
            title=NEAR_DUP_TITLE,
            body=NEAR_DUP_BODY,
            exclude_card_id="new_card_011",
            enabled=False,
        )
        assert warnings == []

    def test_config_enabled_reads_env(self, monkeypatch):
        """_config_enabled() reads KANBAN_SIMILARITY_WARNINGS env var."""
        monkeypatch.setenv("KANBAN_SIMILARITY_WARNINGS", "false")
        assert _config_enabled() is False

        monkeypatch.setenv("KANBAN_SIMILARITY_WARNINGS", "true")
        assert _config_enabled() is True

        monkeypatch.delenv("KANBAN_SIMILARITY_WARNINGS")
        # Default is True
        assert _config_enabled() is True


# ---------------------------------------------------------------------------
# A5: check_after_create_with_titles resolves titles via DB
# ---------------------------------------------------------------------------

class TestWithTitleResolution:
    """check_after_create_with_titles resolves existing card titles."""

    def test_resolves_title_from_db(self, seeded_board, monkeypatch):
        """Warning includes the existing card's title from DB lookup."""
        monkeypatch.setenv("KANBAN_SIMILARITY_WARNINGS", "true")
        warnings = check_after_create_with_titles(
            title=NEAR_DUP_TITLE,
            body=NEAR_DUP_BODY,
            exclude_card_id="new_card_012",
            enabled=True,
            conn=seeded_board,
        )
        assert len(warnings) >= 1
        # At least one should have a resolved title
        titled = [w for w in warnings if w.title and w.title != "(unknown)"]
        assert len(titled) >= 1
        titles_text = " ".join(w.title for w in titled)
        assert "SSH" in titles_text or "ssh" in titles_text.lower()

    def test_without_conn_titles_empty(self, seeded_board, monkeypatch):
        """Without a DB connection, titles remain empty."""
        monkeypatch.setenv("KANBAN_SIMILARITY_WARNINGS", "true")
        warnings = check_after_create(
            title=NEAR_DUP_TITLE,
            body=NEAR_DUP_BODY,
            exclude_card_id="new_card_013",
            enabled=True,
        )
        assert len(warnings) >= 1
        for w in warnings:
            assert w.title == ""


# ---------------------------------------------------------------------------
# A6: exclude_card_id prevents self-matching
# ---------------------------------------------------------------------------

class TestSelfExclude:
    """exclude_card_id prevents the new card from matching itself."""

    def test_self_excluded(self, seeded_board, monkeypatch):
        """A card that was just added to the index should not match itself."""
        monkeypatch.setenv("KANBAN_SIMILARITY_WARNINGS", "true")
        tid = kb.create_task(
            seeded_board,
            title="Unique one-off title for self-exclude test xyzzy",
            body="This card should not match itself xyzzy.",
            assignee="worker",
        )
        # Add to index
        import hermes_cli.card_similarity_hook as hook_mod
        idx = hook_mod._get_index()
        idx.update(tid, "Unique one-off title for self-exclude test xyzzy",
                   "This card should not match itself xyzzy.")
        warnings = check_after_create(
            title="Unique one-off title for self-exclude test xyzzy",
            body="This card should not match itself xyzzy.",
            exclude_card_id=tid,
            enabled=True,
        )
        matching = [w for w in warnings if w.card_id == tid]
        assert len(matching) == 0

    def test_without_exclude_matches_self(self, seeded_board, monkeypatch):
        """Without exclude_card_id, the card can match itself."""
        monkeypatch.setenv("KANBAN_SIMILARITY_WARNINGS", "true")
        tid = kb.create_task(
            seeded_board,
            title="Self match test card for exclusion verification plugh",
            body="This card should match itself without exclusion plugh.",
            assignee="worker",
        )
        import hermes_cli.card_similarity_hook as hook_mod
        idx = hook_mod._get_index()
        idx.update(tid, "Self match test card for exclusion verification plugh",
                   "This card should match itself without exclusion plugh.")
        warnings = check_after_create(
            title="Self match test card for exclusion verification plugh",
            body="This card should match itself without exclusion plugh.",
            exclude_card_id=None,
            enabled=True,
        )
        matching = [w for w in warnings if w.card_id == tid]
        assert len(matching) == 1


# ---------------------------------------------------------------------------
# A7-A8: format_warnings output
# ---------------------------------------------------------------------------

class TestFormatWarnings:
    """format_warnings produces correct output."""

    def test_empty_list_returns_empty(self):
        """Empty warning list produces empty string."""
        assert format_warnings([]) == ""

    def test_single_warning_formats(self):
        """A single warning produces a formatted multi-line string."""
        w = SimilarityWarning(
            card_id="t_test1234",
            score=0.85,
            title="Fix SSH timeout",
            kanban_link="@card:t_test1234",
        )
        result = format_warnings([w])
        assert "Near-duplicate" in result
        assert "t_test1234" in result
        assert "85%" in result
        assert "@card:t_test1234" in result

    def test_multiple_warnings(self):
        """Multiple warnings each appear in the formatted output."""
        warnings = [
            SimilarityWarning("t_aaa", 0.9, "Card A", "@card:t_aaa"),
            SimilarityWarning("t_bbb", 0.7, "Card B", "@card:t_bbb"),
        ]
        result = format_warnings(warnings)
        assert "t_aaa" in result
        assert "t_bbb" in result
        assert "advisory" in result.lower()

    def test_format_str_method(self):
        """SimilarityWarning.__str__ produces human-readable output."""
        w = SimilarityWarning("t_xxx", 0.75, "Test Card", "@card:t_xxx")
        s = str(w)
        assert "t_xxx" in s
        assert "75%" in s


# ---------------------------------------------------------------------------
# SimilarityWarning dataclass
# ---------------------------------------------------------------------------

class TestSimilarityWarningDataclass:
    """SimilarityWarning as_dict and __str__."""

    def test_as_dict(self):
        w = SimilarityWarning(
            card_id="t_abc",
            score=0.65,
            title="Some title",
            kanban_link="@card:t_abc",
        )
        d = w.as_dict()
        assert d == {
            "card_id": "t_abc",
            "score": 0.65,
            "existing_title": "Some title",
            "kanban_link": "@card:t_abc",
        }

    def test_as_dict_with_empty_title(self):
        w = SimilarityWarning("t_000", 0.5, "", "@card:t_000")
        d = w.as_dict()
        assert d["existing_title"] == ""


# ---------------------------------------------------------------------------
# Index integration (verify the singleton index works end-to-end)
# ---------------------------------------------------------------------------

class TestIndexIntegration:
    """Verify the similarity index works with seeded card data."""

    def test_index_reindexes(self, seeded_board, kanban_home):
        """CardSimilarityIndex can reindex from the test DB."""
        idx = CardSimilarityIndex(db_path=str(kb.kanban_db_path()))
        count = idx.reindex()
        assert count >= 3  # We seeded 3 cards

    def test_find_near_duplicates(self, seeded_board, kanban_home):
        """find_near_duplicates finds near-duplicate cards."""
        idx = CardSimilarityIndex(
            db_path=str(kb.kanban_db_path()),
            threshold=0.3,
        )
        idx.reindex()
        matches = idx.find_near_duplicates(
            NEAR_DUP_TITLE, NEAR_DUP_BODY,
            threshold=0.3,
        )
        assert len(matches) >= 1
        scores = [m["score"] for m in matches]
        assert all(s >= 0.3 for s in scores)

    def test_no_false_positives_for_distinct(self, seeded_board, kanban_home):
        """Distinct cards score below threshold."""
        idx = CardSimilarityIndex(
            db_path=str(kb.kanban_db_path()),
            threshold=0.5,
        )
        idx.reindex()
        matches = idx.find_near_duplicates(
            "Buy milk from the grocery store",
            threshold=0.5,
        )
        assert len(matches) == 0
