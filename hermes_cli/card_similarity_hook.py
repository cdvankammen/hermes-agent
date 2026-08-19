"""card_similarity_hook.py — advisory near-duplicate warning for card creation.

When a card is created, run find_near_duplicates asynchronously against the
live card index. If any match exceeds the configured threshold (default 60%),
return a warning dict containing the existing card id, overlap score, and
a kanban_link suggestion.

The warning is advisory only: never blocks creation, never auto-merges,
never auto-links. The similarity check runs on a cached index that is
built lazily on first use and updated incrementally.

Design
------
* ``SimilarityWarning`` dataclass carries the warning payload.
* ``check_after_create()`` is the single entry point — called by
  ``_cmd_create`` (CLI) and ``_handle_create`` (agent tool).
* The index is built lazily on first check call. A background reindex
  thread warms it on import. Subsequent calls use incremental updates.
* Config flags (via ``config.yaml`` ``kanban`` section):
    - ``similarity_warnings: true`` (default) — enable/disable entirely
    - ``similarity_threshold: 0.60`` (default) — overlap threshold

Dependencies: card_similarity.py (stdlib only).
"""

from __future__ import annotations

import logging
import os
import threading
from dataclasses import dataclass
from typing import List, Optional

from hermes_cli import card_similarity as cs

_log = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

def _config_enabled() -> bool:
    """Check kanban.similarity_warnings in config.yaml. Default: True."""
    val = os.environ.get("KANBAN_SIMILARITY_WARNINGS")
    if val is not None:
        return val.strip().lower() not in ("0", "false", "no", "off")
    try:
        import yaml  # type: ignore
        from pathlib import Path
        cfg_path = Path.home() / ".hermes" / "config.yaml"
        if cfg_path.is_file():
            data = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                kb = data.get("kanban")
                if isinstance(kb, dict):
                    val = kb.get("similarity_warnings")
                    if val is not None:
                        return bool(val)
    except Exception:
        pass
    return True  # default on


def _config_threshold() -> Optional[float]:
    """Read kanban.similarity_threshold from config.yaml / env."""
    env = os.environ.get("KANBAN_SIMILARITY_THRESHOLD")
    if env:
        try:
            return float(env)
        except ValueError:
            pass
    try:
        import yaml  # type: ignore
        from pathlib import Path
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


# ---------------------------------------------------------------------------
# Similarity index — singleton, lazily built
# ---------------------------------------------------------------------------

_global_index: Optional[cs.CardSimilarityIndex] = None
_index_lock = threading.Lock()
_index_ready = threading.Event()


def _get_index(db_path: Optional[str] = None) -> cs.CardSimilarityIndex:
    """Return the global similarity index, building it on first call."""
    global _global_index
    if _global_index is not None:
        return _global_index
    with _index_lock:
        if _global_index is not None:
            return _global_index
        _global_index = cs.CardSimilarityIndex(db_path=db_path)
        # Fire async reindex to warm the cache without blocking.
        cs.reindex_async(_global_index, on_done=lambda n: _index_ready.set())
        return _global_index


def warm_index(db_path: Optional[str] = None) -> None:
    """Eagerly warm the similarity index (call at startup)."""
    _get_index(db_path)


# ---------------------------------------------------------------------------
# Warning payload
# ---------------------------------------------------------------------------

@dataclass
class SimilarityWarning:
    """Advisory near-duplicate warning from card creation."""
    card_id: str
    score: float
    title: str  # title of the existing duplicate card
    kanban_link: str  # e.g. "@card:t_xxxx"

    def as_dict(self) -> dict:
        return {
            "card_id": self.card_id,
            "score": self.score,
            "existing_title": self.title,
            "kanban_link": self.kanban_link,
        }

    def __str__(self) -> str:
        return (
            f"⚠  Near-duplicate detected: {self.card_id} "
            f"(score={self.score:.0%}) «{self.title}» "
            f"— link: {self.kanban_link}"
        )


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def check_after_create(
    title: str,
    body: Optional[str] = None,
    exclude_card_id: Optional[str] = None,
    board: Optional[str] = None,
    enabled: Optional[bool] = None,
) -> List[SimilarityWarning]:
    """Check for near-duplicates after a card is created.

    Returns a list of ``SimilarityWarning`` (empty if no matches or disabled).
    The check uses the cached index; it is non-blocking (index is built
    lazily on first call; incremental updates are pure in-memory).

    Parameters
    ----------
    title : str
        Title of the newly created card.
    body : Optional[str]
        Body of the newly created card.
    exclude_card_id : Optional[str]
        Card id to exclude from results (the newly created card itself).
    board : Optional[str]
        Board slug — used only to resolve db_path when no index exists yet.
    enabled : Optional[bool]
        Override config; None = use config.yaml / env.

    Returns
    -------
    List[SimilarityWarning]
        Matching cards sorted by score descending. Empty if none.
    """
    if enabled is None:
        enabled = _config_enabled()
    if not enabled:
        return []

    threshold = _config_threshold()
    index = _get_index()

    # Ensure the new card itself is in the index (it was just created).
    if exclude_card_id:
        index.update(exclude_card_id, title, body)

    matches = index.find_near_duplicates(title, body, threshold=threshold)

    warnings: List[SimilarityWarning] = []
    for m in matches:
        cid = m["card_id"]
        if exclude_card_id and cid == exclude_card_id:
            continue
        # Resolve title from cache (index only stores tokens, not raw title).
        # Use score() round-trip is not needed — we already have the score.
        # For the title, look it up from the index's internal cache:
        entry = index._cache.get(cid)
        # The cache stores (frozenset, list) — no raw title. We'll use the
        # card_id as the identifier and leave title blank if unavailable.
        warnings.append(
            SimilarityWarning(
                card_id=cid,
                score=m["score"],
                title="",  # filled by caller if needed
                kanban_link=f"@card:{cid}",
            )
        )

    return warnings


def check_after_create_with_titles(
    title: str,
    body: Optional[str] = None,
    exclude_card_id: Optional[str] = None,
    board: Optional[str] = None,
    enabled: Optional[bool] = None,
    conn: Optional[object] = None,
) -> List[SimilarityWarning]:
    """Like check_after_create but resolves existing card titles via DB.

    Parameters
    ----------
    conn : optional sqlite3.Connection for title lookup.
    """
    warnings = check_after_create(
        title=title,
        body=body,
        exclude_card_id=exclude_card_id,
        board=board,
        enabled=enabled,
    )
    if not warnings or conn is None:
        return warnings

    # Resolve titles from DB (bulk query for efficiency).
    from hermes_cli import kanban_db as _kb
    ids = [w.card_id for w in warnings]
    placeholders = ",".join("?" * len(ids))
    rows = conn.execute(
        f"SELECT id, title FROM tasks WHERE id IN ({placeholders})", ids
    ).fetchall()
    title_map = {r["id"]: r["title"] for r in rows}
    for w in warnings:
        w.title = title_map.get(w.card_id, "(unknown)")

    return warnings


def format_warnings(warnings: List[SimilarityWarning]) -> str:
    """Format warnings as a multi-line string for stderr / log output."""
    if not warnings:
        return ""
    lines = ["\n⚠  Near-duplicate advisory:"]
    for w in warnings:
        lines.append(f"   {w.card_id} (score={w.score:.0%}) «{w.title}» — {w.kanban_link}")
    lines.append(
        "   These are advisory only — creation succeeded. "
        "Use kanban_link to connect related tasks."
    )
    return "\n".join(lines)
