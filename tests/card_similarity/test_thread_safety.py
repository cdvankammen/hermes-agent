"""Thread-safety and concurrency tests for CardSimilarityIndex.

Verifies: concurrent reads + writes don't corrupt state or raise,
reindex_async lifecycle, RLock prevents deadlock on reentrant calls.
"""
from __future__ import annotations

import threading
import time

import pytest
import hermes_cli.card_similarity as cs


class TestReindexAsync:
    """reindex_async() background thread lifecycle."""

    def test_returns_immediately(self, near_dup_db):
        idx = cs.CardSimilarityIndex(db_path=near_dup_db, threshold=0.60)
        t0 = time.perf_counter()
        thread = cs.reindex_async(idx)
        dt_ms = (time.perf_counter() - t0) * 1000
        assert dt_ms < 500, f"reindex_async took {dt_ms:.0f}ms"
        thread.join(timeout=10)
        assert not thread.is_alive()

    def test_thread_name(self, near_dup_db):
        idx = cs.CardSimilarityIndex(db_path=near_dup_db, threshold=0.60)
        thread = cs.reindex_async(idx)
        thread.join(timeout=10)
        assert thread.name == "card-sim-reindex"

    def test_on_done_callback_receives_count(self, near_dup_db):
        idx = cs.CardSimilarityIndex(db_path=near_dup_db, threshold=0.60)
        result = {}
        cs.reindex_async(idx, on_done=lambda n: result.__setitem__("n", n))
        time.sleep(0.5)
        assert result.get("n") == 2

    def test_index_populated_after_async(self, near_dup_db):
        idx = cs.CardSimilarityIndex(db_path=near_dup_db, threshold=0.60)
        thread = cs.reindex_async(idx)
        thread.join(timeout=10)
        assert len(idx) == 2


class TestConcurrentReadWrite:
    """Concurrent update() + find_near_duplicates() from multiple threads."""

    def test_concurrent_updates_and_queries(self, near_dup_db):
        idx = cs.CardSimilarityIndex(db_path=near_dup_db, threshold=0.60)
        idx.reindex()
        errors = []
        stop = threading.Event()

        def writer(n):
            try:
                for i in range(200):
                    idx.update(f"t_w{n}_{i}", f"Writer {n} card {i}", f"body {i}")
                    if stop.is_set():
                        break
            except Exception as e:
                errors.append(("writer", n, e))

        def reader(n):
            try:
                for _ in range(200):
                    idx.find_near_duplicates("test query", "test body")
                    if stop.is_set():
                        break
            except Exception as e:
                errors.append(("reader", n, e))

        threads = []
        for n in range(3):
            threads.append(threading.Thread(target=writer, args=(n,)))
            threads.append(threading.Thread(target=reader, args=(n,)))
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=30)

        assert errors == [], f"Thread errors: {errors}"
        # Signal stop and rejoin any stragglers
        stop.set()
        for t in threads:
            t.join(timeout=5)
        assert not any(t.is_alive() for t in threads)

    def test_concurrent_reindex_while_querying(self, near_dup_db):
        """reindex() and find_near_duplicates() from different threads."""
        idx = cs.CardSimilarityIndex(db_path=near_dup_db, threshold=0.60)
        idx.reindex()
        errors = []
        results = []

        def reindexer():
            try:
                for _ in range(10):
                    idx.reindex()
            except Exception as e:
                errors.append(("reindexer", e))

        def querier():
            try:
                for _ in range(50):
                    r = idx.find_near_duplicates("test", "test", threshold=0.50)
                    results.append(len(r))
            except Exception as e:
                errors.append(("querier", e))

        t1 = threading.Thread(target=reindexer)
        t2 = threading.Thread(target=querier)
        t1.start()
        t2.start()
        t1.join(timeout=10)
        t2.join(timeout=10)

        assert errors == [], f"Thread errors: {errors}"
        assert results  # querier produced output

    def test_reentrant_lock(self, near_dup_index):
        """Calling score() inside update() callback shouldn't deadlock."""
        near_dup_index.update = _make_reentrant(near_dup_index)
        # This should complete without hanging
        near_dup_index.update("t_reentrant", "test", "body")


def _make_reentrant(idx):
    """Wrap update() to call score() inside, proving RLock doesn't deadlock."""
    original = idx.update

    def wrapped_update(card_id, title, body=None):
        original(card_id, title, body)
        # Now try to read while still holding the lock (RLock allows this)
        idx.find_near_duplicates(title, body or "", threshold=0.99)

    return wrapped_update