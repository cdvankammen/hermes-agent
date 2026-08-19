"""Threshold configuration tests.

Verifies: argument > env > config.yaml > default (0.60), and that
changing the threshold actually gates results differently.
"""
from __future__ import annotations

import os

import pytest
import hermes_cli.card_similarity as cs
from tests.card_similarity.fixtures.similarity_cards import (
    THRESHOLD_PROBE_CANDIDATE,
    THRESHOLD_PROBE_CARD_ID,
)


class TestResolveThreshold:
    """resolve_threshold() priority chain."""

    def test_explicit_wins(self, clean_env):
        assert cs.resolve_threshold(explicit=0.80) == 0.80

    def test_env_fallback(self, clean_env, monkeypatch):
        monkeypatch.setenv("KANBAN_SIMILARITY_THRESHOLD", "0.75")
        assert cs.resolve_threshold() == 0.75

    def test_default_fallback(self, clean_env):
        assert cs.resolve_threshold() == cs.DEFAULT_THRESHOLD

    def test_invalid_env_falls_back(self, clean_env, monkeypatch):
        monkeypatch.setenv("KANBAN_SIMILARITY_THRESHOLD", "not_a_number")
        assert cs.resolve_threshold() == cs.DEFAULT_THRESHOLD

    def test_explicit_beats_env(self, clean_env, monkeypatch):
        monkeypatch.setenv("KANBAN_SIMILARITY_THRESHOLD", "0.99")
        assert cs.resolve_threshold(explicit=0.50) == 0.50

    def test_default_constant(self):
        assert cs.DEFAULT_THRESHOLD == 0.60


class TestThresholdGating:
    """Threshold changes actually alter find_near_duplicates results."""

    def test_high_threshold_rejects_weak_overlap(self, threshold_db):
        idx = cs.CardSimilarityIndex(db_path=threshold_db, threshold=0.99)
        idx.reindex()
        hits = idx.find_near_duplicates(
            THRESHOLD_PROBE_CANDIDATE["title"],
            THRESHOLD_PROBE_CANDIDATE["body"],
        )
        # Weak overlap pair should NOT match at 0.99
        assert not any(h["card_id"] == THRESHOLD_PROBE_CARD_ID for h in hits)

    def test_low_threshold_admits_weak_overlap(self, threshold_db):
        idx = cs.CardSimilarityIndex(db_path=threshold_db, threshold=0.40)
        idx.reindex()
        hits = idx.find_near_duplicates(
            THRESHOLD_PROBE_CANDIDATE["title"],
            THRESHOLD_PROBE_CANDIDATE["body"],
        )
        # Weak overlap should match at 0.40
        assert any(h["card_id"] == THRESHOLD_PROBE_CARD_ID for h in hits)

    def test_env_threshold_changes_results(self, threshold_db, monkeypatch):
        monkeypatch.setenv("KANBAN_SIMILARITY_THRESHOLD", "0.99")
        idx_high = cs.CardSimilarityIndex(db_path=threshold_db, threshold=None)
        idx_high.reindex()
        hits_high = idx_high.find_near_duplicates(
            THRESHOLD_PROBE_CANDIDATE["title"],
            THRESHOLD_PROBE_CANDIDATE["body"],
        )
        assert not any(h["card_id"] == THRESHOLD_PROBE_CARD_ID for h in hits_high)

        monkeypatch.setenv("KANBAN_SIMILARITY_THRESHOLD", "0.40")
        idx_low = cs.CardSimilarityIndex(db_path=threshold_db, threshold=None)
        idx_low.reindex()
        hits_low = idx_low.find_near_duplicates(
            THRESHOLD_PROBE_CANDIDATE["title"],
            THRESHOLD_PROBE_CANDIDATE["body"],
        )
        assert any(h["card_id"] == THRESHOLD_PROBE_CARD_ID for h in hits_low)

    def test_per_query_threshold_overrides_index(self, threshold_db):
        """Calling find_near_duplicates(threshold=...) overrides the index default."""
        idx = cs.CardSimilarityIndex(db_path=threshold_db, threshold=0.99)
        idx.reindex()
        # Default threshold is 0.99 → empty
        hits_strict = idx.find_near_duplicates(
            THRESHOLD_PROBE_CANDIDATE["title"],
            THRESHOLD_PROBE_CANDIDATE["body"],
        )
        assert not any(h["card_id"] == THRESHOLD_PROBE_CARD_ID for h in hits_strict)

        # Per-query override at 0.40 → match
        hits_loose = idx.find_near_duplicates(
            THRESHOLD_PROBE_CANDIDATE["title"],
            THRESHOLD_PROBE_CANDIDATE["body"],
            threshold=0.40,
        )
        assert any(h["card_id"] == THRESHOLD_PROBE_CARD_ID for h in hits_loose)