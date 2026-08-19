"""Shared pytest fixtures for card_similarity engine tests.

Provides temporary SQLite DBs pre-populated with fixture cards, an
in-memory index factory, and monkeypatch helpers for env/config testing.
"""
from __future__ import annotations

import os
import sqlite3
import tempfile
from pathlib import Path
from typing import List, Tuple

import pytest

import hermes_cli.card_similarity as cs
from tests.card_similarity.fixtures.similarity_cards import (
    DISTINCT_CARD,
    DISTINCT_CANDIDATE,
    NEAR_DUP_CARD,
    NEAR_DUP_CARD_ID,
    NEAR_DUP_CANDIDATE,
    NEAR_DUP_VARIANT,
    STATUS_CARDS,
    THRESHOLD_PROBE_CARD,
    THRESHOLD_PROBE_CARD_ID,
    THRESHOLD_PROBE_CANDIDATE,
    as_db_rows,
)


# ---------------------------------------------------------------------------
# In-memory DB helpers
# ---------------------------------------------------------------------------

def _create_tasks_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        "CREATE TABLE tasks ("
        "  id TEXT PRIMARY KEY,"
        "  title TEXT NOT NULL,"
        "  body TEXT,"
        "  status TEXT NOT NULL"
        ")"
    )


@pytest.fixture()
def tmp_db(tmp_path: Path) -> str:
    """Return an empty DB path (no rows)."""
    db = tmp_path / "board.db"
    conn = sqlite3.connect(str(db))
    _create_tasks_table(conn)
    conn.close()
    return str(db)


@pytest.fixture()
def near_dup_db(tmp_path: Path) -> str:
    """DB with a known near-duplicate pair and a distinct card."""
    db = tmp_path / "board.db"
    conn = sqlite3.connect(str(db))
    _create_tasks_table(conn)
    conn.executemany(
        "INSERT INTO tasks VALUES (?,?,?,?)",
        [
            (NEAR_DUP_CARD["id"], NEAR_DUP_CARD["title"], NEAR_DUP_CARD["body"], NEAR_DUP_CARD["status"]),
            (DISTINCT_CARD["id"], DISTINCT_CARD["title"], DISTINCT_CARD["body"], DISTINCT_CARD["status"]),
        ],
    )
    conn.commit()
    conn.close()
    return str(db)


@pytest.fixture()
def threshold_db(tmp_path: Path) -> str:
    """DB with the threshold-probe pair (weak overlap ~0.40-0.60)."""
    db = tmp_path / "board.db"
    conn = sqlite3.connect(str(db))
    _create_tasks_table(conn)
    conn.executemany(
        "INSERT INTO tasks VALUES (?,?,?,?)",
        [
            (THRESHOLD_PROBE_CARD["id"], THRESHOLD_PROBE_CARD["title"],
             THRESHOLD_PROBE_CARD["body"], THRESHOLD_PROBE_CARD["status"]),
            (DISTINCT_CARD["id"], DISTINCT_CARD["title"],
             DISTINCT_CARD["body"], DISTINCT_CARD["status"]),
        ],
    )
    conn.commit()
    conn.close()
    return str(db)


@pytest.fixture()
def status_db(tmp_path: Path) -> str:
    """DB with one card per status (live + dead)."""
    db = tmp_path / "board.db"
    conn = sqlite3.connect(str(db))
    _create_tasks_table(conn)
    conn.executemany("INSERT INTO tasks VALUES (?,?,?,?)", as_db_rows(STATUS_CARDS))
    conn.commit()
    conn.close()
    return str(db)


@pytest.fixture()
def multi_dup_db(tmp_path: Path) -> str:
    """DB with 5 similar cards + 5 distinct cards — used for batch scoring."""
    db = tmp_path / "board.db"
    conn = sqlite3.connect(str(db))
    _create_tasks_table(conn)
    dup_rows = []
    for i in range(5):
        dup_rows.append((
            f"t_dup_{i}",
            f"Fix nginx 502 on dashboard variant {i}",
            f"The kanban dashboard returns 502 behind nginx variant {i}. "
            "Investigate upstream and restart.",
            "todo",
        ))
    distinct_rows = []
    for i in range(5):
        distinct_rows.append((
            f"t_dist_{i}",
            f"Order supplies for office letter {i}",
            f"Paper pens and staples for office letter {i}.",
            "ready",
        ))
    conn.executemany("INSERT INTO tasks VALUES (?,?,?,?)", dup_rows + distinct_rows)
    conn.commit()
    conn.close()
    return str(db)


# ---------------------------------------------------------------------------
# Index factories
# ---------------------------------------------------------------------------

@pytest.fixture()
def near_dup_index(near_dup_db: str) -> cs.CardSimilarityIndex:
    """Index seeded with the near-duplicate + distinct fixture pair."""
    idx = cs.CardSimilarityIndex(db_path=near_dup_db, threshold=0.60)
    idx.reindex()
    return idx


@pytest.fixture()
def status_index(status_db: str) -> cs.CardSimilarityIndex:
    """Index seeded with the status coverage fixture."""
    idx = cs.CardSimilarityIndex(db_path=status_db, threshold=0.60)
    idx.reindex()
    return idx


@pytest.fixture()
def multi_dup_index(multi_dup_db: str) -> cs.CardSimilarityIndex:
    """Index seeded with the batch dup/distinct fixture."""
    idx = cs.CardSimilarityIndex(db_path=multi_dup_db, threshold=0.60)
    idx.reindex()
    return idx


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

@pytest.fixture()
def clean_env(monkeypatch):
    """Remove all similarity env vars so config tests start clean."""
    monkeypatch.delenv("KANBAN_SIMILARITY_THRESHOLD", raising=False)
    monkeypatch.delenv("HERMES_KANBAN_DB", raising=False)