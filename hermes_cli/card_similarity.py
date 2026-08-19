"""card_similarity.py — token-overlap near-duplicate detection for kanban cards.

Indexes live cards (status IN triage/todo/ready/running) by tokenized
title+body and scores candidate cards against the index using Jaccard
(symmetric) or cosine (weighted) token-set overlap.

Design notes
------------
* Reads cards straight from the board's SQLite DB (kanban.db, tasks table),
  reusing the existing storage layer instead of adding a second store.
* The index is cached in memory (dict: card_id -> frozenset of tokens) and
  built incrementally: `update(card)` adds/refreshes a single card,
  `reindex()` rebuilds the whole set (call it in the background).
* Scoring is `find_near_duplicates(title, body, threshold=None)`; threshold
  defaults to the module/env/config value.
* Threshold is configurable via:
    1. KANBAN_SIMILARITY_THRESHOLD env var (float string)
    2. config.yaml key  kanban.similarity_threshold
    3. find_near_duplicates(threshold=...) argument
  Priority: argument > env > config file > default 0.60.
* Index update is non-blocking by design: the module never writes to the DB,
  and `reindex` can run on a thread (see `reindex_async`).

API
---
    index = CardSimilarityIndex(db_path=None, threshold=None, stopwords=True)
    index.reindex()                       # load all live cards
    index.update(card_id, title, body)    # incremental upsert
    index.remove(card_id)                 # drop card (e.g. completed)
    index.find_near_duplicates(title, body, threshold=None)
        -> list[dict(card_id, score)] sorted desc, score >= threshold
    index.score(title, body, card_id)     # score against one known card
    reindex_async(db_path, ...)           # thread-based rebuild helper

Dependencies: Python stdlib only (sqlite3, re, threading).
"""

from __future__ import annotations

import os
import re
import sqlite3
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, FrozenSet, Iterable, Iterator, List, Optional, Tuple

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------

DEFAULT_THRESHOLD = 0.60

# Stopwords removed when stopwords=True (task-language aware: includes the
# boilerplate words that dominate card text but carry no signal).
_STOPWORDS: FrozenSet[str] = frozenset(
    """
    a an and are as at be by for from in is it of on or that the this to was
    with will would should can could do does done has have had its their
    them they we you your our not no so if then than when where which who
    whom what how why also into over under about after before during while
    using used use via per each any all both other such same more most some
    task card body title id parent child work works working build built make
    make sure ensure must need needs needed new create created update
    updated add added set sets list lists info information data let go get
    done complete completed complete the follow follow follow-up followups
    """.split()
)

_DEFAULT_DB_CANDIDATES = (
    Path(os.environ.get("HERMES_KANBAN_DB", "")),
    Path.home() / ".hermes" / "kanban.db",
)


def _default_db_path() -> Optional[str]:
    """Resolve the board DB: $HERMES_KANBAN_DB, else ~/.hermes/kanban.db."""
    for cand in _DEFAULT_DB_CANDIDATES:
        if cand and cand.is_file():
            return str(cand)
    return None


def _load_config_threshold() -> Optional[float]:
    """Read kanban.similarity_threshold from ~/.hermes/config.yaml if present."""
    try:
        import yaml  # type: ignore

        cfg_path = Path.home() / ".hermes" / "config.yaml"
        if cfg_path.is_file():
            data = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                kb = data.get("kanban")
                if isinstance(kb, dict):
                    val = kb.get("similarity_threshold")
                    return float(val) if val is not None else None
    except Exception:
        pass
    return None


def resolve_threshold(
    explicit: Optional[float] = None,
    default: float = DEFAULT_THRESHOLD,
) -> float:
    """Resolve threshold: argument > env > config.yaml > default."""
    if explicit is not None:
        return float(explicit)
    env = os.environ.get("KANBAN_SIMILARITY_THRESHOLD")
    if env:
        try:
            return float(env)
        except ValueError:
            pass
    cfg = _load_config_threshold()
    if cfg is not None:
        return cfg
    return default


# ---------------------------------------------------------------------------
# Tokenization
# ---------------------------------------------------------------------------

_TOKEN_RE = re.compile(r"[a-z0-9]+", re.IGNORECASE)
# Strip common markdown/formatting artefacts before tokenizing.
_STRIP_RE = re.compile(r"[`*_#>|\[\](){}~]+")


def tokenize(text: str, stopwords: bool = True) -> List[str]:
    """Lowercase, strip punctuation, optional stopword removal.

    Returns a list of tokens (duplicates preserved — the caller decides
    between set-based Jaccard and multiset cosine).
    """
    text = _STRIP_RE.sub(" ", text or "")
    tokens = [t.lower() for t in _TOKEN_RE.findall(text)]
    if stopwords:
        tokens = [t for t in tokens if t not in _STOPWORDS]
    return tokens


def token_set(text: str, stopwords: bool = True) -> FrozenSet[str]:
    """Token set (deduplicated) for Jaccard scoring."""
    return frozenset(tokenize(text, stopwords=stopwords))


# ---------------------------------------------------------------------------
# Similarity measures
# ---------------------------------------------------------------------------

def jaccard(a: FrozenSet[str], b: FrozenSet[str]) -> float:
    """|A ∩ B| / |A ∪ B|. 0 if either set is empty."""
    if not a or not b:
        return 0.0
    inter = len(a & b)
    return inter / (len(a) + len(b) - inter)


def cosine_multiset(a: List[str], b: List[str]) -> float:
    """Cosine similarity over term frequencies (multiset vectors).

    Handles repeated words better than set Jaccard — a card that says
    "disk full disk full disk full" twice matches another mentioning it
    once with a graded score instead of a hard 0/1.
    """
    if not a or not b:
        return 0.0
    counts_a: Dict[str, int] = {}
    for t in a:
        counts_a[t] = counts_a.get(t, 0) + 1
    counts_b: Dict[str, int] = {}
    for t in b:
        counts_b[t] = counts_b.get(t, 0) + 1
    dot = 0
    for t, ca in counts_a.items():
        cb = counts_b.get(t)
        if cb:
            dot += ca * cb
    norm_a = sum(c * c for c in counts_a.values()) ** 0.5
    norm_b = sum(c * c for c in counts_b.values()) ** 0.5
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


# ---------------------------------------------------------------------------
# Index
# ---------------------------------------------------------------------------

@dataclass
class CardSimilarityIndex:
    """In-memory token index over live kanban cards."""

    db_path: Optional[str] = None
    threshold: Optional[float] = None
    stopwords: bool = True
    # cache: card_id -> (token set, token multiset)
    _cache: Dict[str, Tuple[FrozenSet[str], List[str]]] = field(default_factory=dict)
    _lock: threading.RLock = field(default_factory=threading.RLock)

    # -- lifecycle ----------------------------------------------------------

    def __post_init__(self) -> None:
        if self.db_path is None:
            self.db_path = _default_db_path()
        if self.threshold is None:
            self.threshold = resolve_threshold(None)

    def _connect(self) -> sqlite3.Connection:
        if not self.db_path:
            raise RuntimeError(
                "No kanban DB found: set HERMES_KANBAN_DB or pass db_path="
            )
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    # -- indexing -----------------------------------------------------------

    @staticmethod
    def _live_statuses() -> Tuple[str, ...]:
        return ("triage", "todo", "ready", "running")

    def reindex(self) -> int:
        """Load/refresh the index from the DB (live statuses only).

        Returns the number of cards indexed.
        """
        with self._lock:
            conn = self._connect()
            placeholders = ",".join("?" * len(self._live_statuses()))
            rows = conn.execute(
                f"SELECT id, title, COALESCE(body,'') AS body "
                f"FROM tasks WHERE status IN ({placeholders})",
                self._live_statuses(),
            ).fetchall()
            conn.close()
            cache: Dict[str, Tuple[FrozenSet[str], List[str]]] = {}
            for row in rows:
                doc = f"{row['title']}\n{row['body']}"
                toks = tokenize(doc, stopwords=self.stopwords)
                cache[row["id"]] = (frozenset(toks), toks)
            self._cache = cache
            return len(cache)

    def update(self, card_id: str, title: str, body: Optional[str] = None) -> None:
        """Incremental upsert — add or refresh a single card. Non-blocking
        (pure in-memory, no I/O beyond tokenization)."""
        doc = f"{title}\n{body or ''}"
        toks = tokenize(doc, stopwords=self.stopwords)
        with self._lock:
            self._cache[card_id] = (frozenset(toks), toks)

    def remove(self, card_id: str) -> None:
        """Drop a card from the index (e.g. it moved to done/archive)."""
        with self._lock:
            self._cache.pop(card_id, None)

    def __len__(self) -> int:
        with self._lock:
            return len(self._cache)

    # -- scoring ------------------------------------------------------------

    def score(self, title: str, body: Optional[str], card_id: str) -> float:
        """Jaccard score of a candidate (title, body) against ONE indexed card."""
        doc = f"{title}\n{body or ''}"
        toks = tokenize(doc, stopwords=self.stopwords)
        cand_set = frozenset(toks)
        with self._lock:
            entry = self._cache.get(card_id)
        if entry is None:
            return 0.0
        return jaccard(cand_set, entry[0])

    def find_near_duplicates(
        self,
        title: str,
        body: Optional[str] = None,
        threshold: Optional[float] = None,
        metric: str = "jaccard",
    ) -> List[dict]:
        """Score a candidate against the index; return matches at/above
        threshold as [{"card_id": str, "score": float}], descending score.

        metric: "jaccard" (set) or "cosine" (multiset term frequencies).
        """
        thr = resolve_threshold(threshold, default=self.threshold or DEFAULT_THRESHOLD)
        doc = f"{title}\n{body or ''}"
        toks = tokenize(doc, stopwords=self.stopwords)
        cand_set = frozenset(toks)
        cand_multiset = toks

        results: List[dict] = []
        with self._lock:
            items = list(self._cache.items())
        for cid, (cand, cms) in items:
            if metric == "cosine":
                score = cosine_multiset(cand_multiset, cms)
            else:
                score = jaccard(cand_set, cand)
            if score >= thr:
                results.append({"card_id": cid, "score": round(score, 4)})
        results.sort(key=lambda r: (-r["score"], r["card_id"]))
        return results


# ---------------------------------------------------------------------------
# Async helper
# ---------------------------------------------------------------------------

def reindex_async(
    index: CardSimilarityIndex,
    on_done: Optional[callable] = None,
) -> threading.Thread:
    """Rebuild the index on a background thread so callers (e.g. card
    creation handlers) never block. Returns the thread.

    Usage:
        idx = CardSimilarityIndex()
        t = reindex_async(idx)          # fire and forget
        idx.update(new_id, title, body) # incremental, non-blocking
        matches = idx.find_near_duplicates(title, body)
    """
    def _run() -> None:
        try:
            n = index.reindex()
            if on_done:
                on_done(n)
        except Exception as exc:  # honest failure surfacing
            if on_done:
                on_done(-1, exc)

    t = threading.Thread(target=_run, daemon=True, name="card-sim-reindex")
    t.start()
    return t


def iter_live_cards(db_path: Optional[str] = None) -> Iterator[Tuple[str, str, str]]:
    """Yield (id, title, body) for all live cards — convenience for callers
    that want to feed their own pipeline."""
    if db_path is None:
        db_path = _default_db_path()
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    rows = conn.execute(
        "SELECT id, title, COALESCE(body,'') AS body FROM tasks "
        "WHERE status IN ('triage','todo','ready','running')"
    ).fetchall()
    conn.close()
    for row in rows:
        yield row["id"], row["title"], row["body"]