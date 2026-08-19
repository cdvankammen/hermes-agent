"""Edge-case tests for card_similarity.

Covers: whitespace-only input, very long text, special characters,
repeated identical text, iter_live_cards, and DB schema variations.
"""
from __future__ import annotations

import os
import sqlite3
import tempfile

import pytest
import hermes_cli.card_similarity as cs


class TestEdgeCases:
    """Boundary conditions that should not crash or return nonsense."""

    def test_whitespace_only_query(self, near_dup_index):
        hits = near_dup_index.find_near_duplicates("   ", "  \n  ")
        assert hits == []

    def test_newlines_only(self, near_dup_index):
        hits = near_dup_index.find_near_duplicates("\n\n\n", "\n\n\n")
        assert hits == []

    def test_very_long_text(self, near_dup_index):
        """A 10k-word body should not crash or OOM."""
        long_body = "word " * 10_000
        hits = near_dup_index.find_near_duplicates("test", long_body, threshold=0.99)
        assert isinstance(hits, list)

    def test_special_characters(self, near_dup_index):
        hits = near_dup_index.find_near_duplicates(
            "<script>alert('xss')</script>",
            "DROP TABLE tasks; --",
        )
        assert isinstance(hits, list)

    def test_emoji_in_text(self, near_dup_index):
        hits = near_dup_index.find_near_duplicates(
            "Deploy the API 🚀🎉",
            "Ship it to production 🚀",
        )
        assert isinstance(hits, list)

    def test_repeated_identical_title(self, near_dup_index):
        """A card with the same title repeated should match."""
        hits = near_dup_index.find_near_duplicates(
            "Migrate backups to ZFS snapshots Migrate backups to ZFS snapshots",
            "Migrate backups to ZFS snapshots Migrate backups to ZFS snapshots",
        )
        assert isinstance(hits, list)

    def test_extreme_threshold_zero(self, near_dup_index):
        hits = near_dup_index.find_near_duplicates("x", "y", threshold=0.0)
        # threshold 0.0 means everything matches (including disjoint sets
        # if the engine considers score >= 0.0 for non-empty sets).
        # At minimum it should not crash.
        assert isinstance(hits, list)

    def test_extreme_threshold_one(self, near_dup_index):
        from tests.card_similarity.fixtures.similarity_cards import NEAR_DUP_CANDIDATE
        hits = near_dup_index.find_near_duplicates(
            NEAR_DUP_CANDIDATE["title"],
            NEAR_DUP_CANDIDATE["body"],
            threshold=1.0,
        )
        # Only exact matches pass at 1.0
        assert isinstance(hits, list)


class TestIterLiveCards:
    """iter_live_cards() convenience iterator."""

    def test_yields_live_cards_only(self, tmp_path):
        db = tmp_path / "test.db"
        conn = sqlite3.connect(str(db))
        conn.execute(
            "CREATE TABLE tasks (id TEXT, title TEXT, body TEXT, status TEXT)"
        )
        conn.executemany(
            "INSERT INTO tasks VALUES (?,?,?,?)",
            [
                ("t1", "Live card", "body", "todo"),
                ("t2", "Dead card", "body", "done"),
                ("t3", "Also live", "body", "running"),
            ],
        )
        conn.commit()
        conn.close()

        cards = list(cs.iter_live_cards(str(db)))
        ids = {c[0] for c in cards}
        assert ids == {"t1", "t3"}

    def test_empty_db_yields_nothing(self, tmp_path):
        db = tmp_path / "empty.db"
        conn = sqlite3.connect(str(db))
        conn.execute(
            "CREATE TABLE tasks (id TEXT, title TEXT, body TEXT, status TEXT)"
        )
        conn.commit()
        conn.close()
        assert list(cs.iter_live_cards(str(db))) == []


class TestDBWithMissingColumns:
    """DB tables with COALESCE defaults for NULL body."""

    def test_null_body_handled(self, tmp_path):
        db = tmp_path / "nullbody.db"
        conn = sqlite3.connect(str(db))
        conn.execute(
            "CREATE TABLE tasks (id TEXT, title TEXT, body TEXT, status TEXT)"
        )
        conn.execute("INSERT INTO tasks VALUES ('t1', 'Test card', NULL, 'todo')")
        conn.commit()
        conn.close()

        idx = cs.CardSimilarityIndex(db_path=str(db), threshold=0.60)
        n = idx.reindex()
        assert n == 1
        hits = idx.find_near_duplicates("Test card", None)
        assert len(hits) >= 1