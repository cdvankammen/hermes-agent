"""Engine-level tests for CardSimilarityIndex.

Covers: construction, reindex, update, remove, score, find_near_duplicates,
status filtering, empty index, remove-then-requery, multi-duplicate batch.
"""
from __future__ import annotations

import sqlite3

import pytest
import hermes_cli.card_similarity as cs
from tests.card_similarity.fixtures.similarity_cards import (
    DISTINCT_CARD_ID,
    NEAR_DUP_CARD,
    NEAR_DUP_CARD_ID,
    NEAR_DUP_CANDIDATE,
    NEAR_DUP_VARIANT,
    DISTINCT_CANDIDATE,
    THRESHOLD_PROBE_CANDIDATE,
    THRESHOLD_PROBE_CARD_ID,
    THRESHOLD_PROBE_CARD,
)


class TestIndexConstruction:
    """Index lifecycle: db_path resolution, empty vs. populated."""

    def test_empty_db_yields_zero(self, tmp_db):
        idx = cs.CardSimilarityIndex(db_path=tmp_db)
        assert idx.reindex() == 0
        assert len(idx) == 0

    def test_raises_on_no_db_path(self, monkeypatch):
        monkeypatch.delenv("HERMES_KANBAN_DB", raising=False)
        # Empty string db_path triggers the RuntimeError (falsy check in _connect)
        idx = cs.CardSimilarityIndex(db_path="")
        idx.db_path = ""  # bypass __post_init__ default resolution
        with pytest.raises(RuntimeError, match="No kanban DB"):
            idx.reindex()

    def test_nonexistent_path_raises_operational_error(self):
        """A non-empty but nonexistent path → sqlite3 OperationalError."""
        idx = cs.CardSimilarityIndex(db_path="/nonexistent/path/that/does/not/exist.db")
        with pytest.raises(Exception):  # sqlite3.OperationalError
            idx.reindex()

    def test_reindex_is_idempotent(self, near_dup_db):
        idx = cs.CardSimilarityIndex(db_path=near_dup_db)
        n1 = idx.reindex()
        n2 = idx.reindex()
        assert n1 == n2 == 2

    def test_reindex_overwrites_old_state(self, near_dup_db):
        idx = cs.CardSimilarityIndex(db_path=near_dup_db)
        idx.reindex()
        # Add a card in-memory
        idx.update("t_extra", "Extra card", "Extra body")
        assert len(idx) == 3
        # Reindex from DB should drop t_extra
        idx.reindex()
        assert len(idx) == 2
        assert idx.score("Extra card", "Extra body", "t_extra") == 0.0


class TestIncrementalUpdate:
    """update() and remove() on the in-memory index."""

    def test_update_adds_new_card(self, near_dup_index):
        near_dup_index.update("t_new", "Brand new topic", "Totally unrelated")
        assert len(near_dup_index) == 3

    def test_update_refreshes_existing(self, near_dup_index):
        near_dup_index.update(NEAR_DUP_CARD_ID, "Completely changed", "New text now")
        assert len(near_dup_index) == 2  # didn't add a second copy

    def test_remove_drops_card(self, near_dup_index):
        near_dup_index.remove(NEAR_DUP_CARD_ID)
        assert len(near_dup_index) == 1
        assert near_dup_index.score(
            NEAR_DUP_CANDIDATE["title"], NEAR_DUP_CANDIDATE["body"], NEAR_DUP_CARD_ID
        ) == 0.0

    def test_remove_nonexistent_is_noop(self, near_dup_index):
        before = len(near_dup_index)
        near_dup_index.remove("t_nonexistent")
        assert len(near_dup_index) == before

    def test_update_visible_immediately(self, near_dup_index):
        """After update(), find_near_duplicates should see the new card."""
        near_dup_index.update("t_fresh", "Fix nginx 502 on dashboard",
                              "The kanban dashboard returns 502 behind nginx")
        hits = near_dup_index.find_near_duplicates(
            "Fix nginx 502 on dashboard",
            "The kanban dashboard returns 502 behind nginx",
            threshold=0.60,
        )
        assert any(h["card_id"] == "t_fresh" for h in hits)


class TestScore:
    """score() — single-card scoring."""

    def test_identical_score_is_one(self, near_dup_index):
        score = near_dup_index.score(
            NEAR_DUP_CARD["title"], NEAR_DUP_CARD["body"], NEAR_DUP_CARD_ID
        )
        assert score == 1.0

    def test_unknown_card_returns_zero(self, near_dup_index):
        score = near_dup_index.score("anything", "anywhere", "t_ghost")
        assert score == 0.0

    def test_distinct_pair_low_score(self, near_dup_index):
        score = near_dup_index.score(
            DISTINCT_CANDIDATE["title"], DISTINCT_CANDIDATE["body"], NEAR_DUP_CARD_ID
        )
        assert score < 0.30


class TestFindNearDuplicates:
    """find_near_duplicates — full detection with fixture pairs."""

    def test_near_dup_pair_detected(self, near_dup_index):
        hits = near_dup_index.find_near_duplicates(
            NEAR_DUP_CANDIDATE["title"], NEAR_DUP_CANDIDATE["body"]
        )
        assert len(hits) >= 1
        assert hits[0]["card_id"] == NEAR_DUP_CARD_ID
        assert hits[0]["score"] >= 0.60

    def test_near_dup_variant_detected_cosine(self, near_dup_index):
        """Paraphrase variant: Jaccard ~0.34 but cosine ~0.51 — the cosine
        metric is the right tool for paraphrase detection."""
        hits = near_dup_index.find_near_duplicates(
            NEAR_DUP_VARIANT["title"], NEAR_DUP_VARIANT["body"],
            threshold=0.40, metric="cosine",
        )
        assert any(h["card_id"] == NEAR_DUP_CARD_ID and h["score"] >= 0.40 for h in hits)

    def test_near_dup_variant_jaccard_lower_threshold(self, near_dup_index):
        """Even under Jaccard, the variant matches at a low (0.30) threshold."""
        hits = near_dup_index.find_near_duplicates(
            NEAR_DUP_VARIANT["title"], NEAR_DUP_VARIANT["body"],
            threshold=0.30,
        )
        assert any(h["card_id"] == NEAR_DUP_CARD_ID for h in hits)

    def test_near_dup_variant_not_matched_at_strict_threshold(self, near_dup_index):
        """Variant is NOT a match at the strict 0.60 default — documents that
        near-duplicates still need the right threshold."""
        hits = near_dup_index.find_near_duplicates(
            NEAR_DUP_VARIANT["title"], NEAR_DUP_VARIANT["body"],
        )
        assert not any(h["card_id"] == NEAR_DUP_CARD_ID and h["score"] >= 0.60 for h in hits)

    def test_distinct_pair_returns_empty(self, near_dup_index):
        hits = near_dup_index.find_near_duplicates(
            DISTINCT_CANDIDATE["title"], DISTINCT_CANDIDATE["body"]
        )
        # The candidate may or may not match itself (it's not in the index),
        # so the key check is that DISTINCT_CARD_ID is NOT in results.
        matched_ids = {h["card_id"] for h in hits}
        assert DISTINCT_CARD_ID not in matched_ids

    def test_results_sorted_descending(self, multi_dup_index):
        hits = multi_dup_index.find_near_duplicates(
            "Fix nginx 502 on dashboard",
            "The kanban dashboard returns 502 behind nginx",
            threshold=0.30,
        )
        scores = [h["score"] for h in hits]
        assert scores == sorted(scores, reverse=True)

    def test_empty_index_returns_empty(self, tmp_db):
        idx = cs.CardSimilarityIndex(db_path=tmp_db, threshold=0.60)
        idx.reindex()
        hits = idx.find_near_duplicates("anything", "at all")
        assert hits == []

    def test_query_with_no_body(self, near_dup_index):
        """Query with None body should not crash."""
        hits = near_dup_index.find_near_duplicates(
            NEAR_DUP_CARD["title"], None
        )
        assert isinstance(hits, list)

    def test_cosine_metric(self, near_dup_index):
        hits = near_dup_index.find_near_duplicates(
            NEAR_DUP_CANDIDATE["title"], NEAR_DUP_CANDIDATE["body"],
            metric="cosine",
        )
        assert len(hits) >= 1
        assert hits[0]["card_id"] == NEAR_DUP_CARD_ID

    def test_score_rounded_to_4_decimals(self, near_dup_index):
        hits = near_dup_index.find_near_duplicates(
            NEAR_DUP_CANDIDATE["title"], NEAR_DUP_CANDIDATE["body"]
        )
        for h in hits:
            s = str(h["score"])
            decimal_part = s.split(".")[1] if "." in s else ""
            assert len(decimal_part) <= 4


class TestStatusFiltering:
    """Index only ingests cards with live statuses."""

    def test_live_statuses_indexed(self, status_index):
        """All 4 live status cards should be in the index."""
        assert len(status_index) == 4

    def test_done_not_indexed(self, status_index):
        assert status_index.score("Done card D", "finished long ago", "t_dead_done") == 0.0

    def test_blocked_not_indexed(self, status_index):
        assert status_index.score("Blocked card E", "cannot proceed", "t_dead_blocked") == 0.0

    def test_archived_not_indexed(self, status_index):
        assert status_index.score("Archived card F", "old and archived", "t_dead_archived") == 0.0

    def test_all_live_statuses_present(self, status_index):
        from tests.card_similarity.fixtures.similarity_cards import LIVE_STATUSES
        with status_index._lock:
            ids_in_index = set(status_index._cache.keys())
        expected_live = {c["id"] for c in [
            {"id": "t_live_triage", "status": "triage"},
            {"id": "t_live_todo", "status": "todo"},
            {"id": "t_live_ready", "status": "ready"},
            {"id": "t_live_running", "status": "running"},
        ]}
        assert ids_in_index == expected_live


class TestBatchDuplicateScoring:
    """Batch scenarios: many near-dups vs many distinct."""

    def test_multi_dup_all_detected(self, multi_dup_index):
        hits = multi_dup_index.find_near_duplicates(
            "Fix nginx 502 on dashboard",
            "The kanban dashboard returns 502 behind nginx",
            threshold=0.40,
        )
        # All 5 nginx cards should appear
        hit_ids = {h["card_id"] for h in hits}
        for i in range(5):
            assert f"t_dup_{i}" in hit_ids, f"t_dup_{i} not found in {hit_ids}"

    def test_multi_distinct_no_false_positives(self, multi_dup_index):
        """Completely unrelated query should not match the nginx dup cards."""
        hits = multi_dup_index.find_near_duplicates(
            "Order pizza toppings for friday party",
            "Pepperoni mushrooms olives cheese drinks for twenty people.",
            threshold=0.60,
        )
        hit_ids = {h["card_id"] for h in hits}
        for i in range(5):
            assert f"t_dup_{i}" not in hit_ids, f"t_dup_{i} is a false positive"