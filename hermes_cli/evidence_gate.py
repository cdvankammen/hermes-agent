"""evidence_gate.py — Dispatcher-side enforcement for card body contracts.

When a board's description declares a CARD BODY CONTRACT (V2 Execution
Packet), this module validates that each card's body contains the required
fields.  Cards missing required fields are auto-routed to 'review' with a
reason listing which fields are missing — a human reviews and decides
whether to fix the body or exempt the card.

Design principles
-----------------
* Board-scoped: reads the contract from the board.json description.
  Different boards can have different contracts.
* Configurable: ``kanban.evidence_gate.enabled`` (default True) and
  ``kanban.evidence_gate.required_fields`` (override the default list).
* Non-destructive: moves to 'review' with a reason event; never deletes
  or mutates the body.
* Fast: regex-based field detection against markdown body (no NLP).
"""
from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from typing import Any, List, Optional, Sequence

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Default V2 Execution Packet required fields
# ---------------------------------------------------------------------------

DEFAULT_REQUIRED_FIELDS = [
    "packet_id",
    "parent_epic",
    "purpose",
    "implementation_anchors",
    "exact_steps",
    "verification_steps",
    "evidence_required",
    "expected_failure_modes",
    "next_if_pass",
    "next_if_fail",
    "definition_of_done",
]


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class EvidenceGateResult:
    """Result of evidence gate validation for a single task."""
    task_id: str
    passed: bool
    missing_fields: List[str]
    reason: str = ""


# ---------------------------------------------------------------------------
# Config helpers
# ---------------------------------------------------------------------------

def _is_enabled(board_slug: Optional[str] = None) -> bool:
    """Check if evidence gate is enabled via env var or config."""
    env_val = os.environ.get("HERMES_EVIDENCE_GATE", "1")
    if env_val in ("0", "false", "False", "no", "No"):
        return False
    try:
        from hermes_cli.config import load_config
        cfg = load_config()
        if cfg and hasattr(cfg, "get"):
            kanban_cfg = cfg.get("kanban", {})
            if isinstance(kanban_cfg, dict):
                return kanban_cfg.get("evidence_gate", {}).get("enabled", True)
    except Exception:
        pass
    return True


def _get_required_fields(board_slug: Optional[str] = None) -> List[str]:
    """Return the list of required fields, checking config override first."""
    try:
        from hermes_cli.config import load_config
        cfg = load_config()
        if cfg and hasattr(cfg, "get"):
            kanban_cfg = cfg.get("kanban", {})
            if isinstance(kanban_cfg, dict):
                eg = kanban_cfg.get("evidence_gate", {})
                if isinstance(eg, dict) and "required_fields" in eg:
                    return list(eg["required_fields"])
    except Exception:
        pass
    return list(DEFAULT_REQUIRED_FIELDS)


# ---------------------------------------------------------------------------
# Body field detection
# ---------------------------------------------------------------------------

def _detect_fields(body: str, required_fields: Sequence[str]) -> List[str]:
    """Check which required fields are present in a markdown card body.

    Detection strategies (in order):
    1. **Bold key**: ``**field_name**:`` or ``**field_name:**``
    2. **Markdown heading**: ``### field_name`` or ``## field_name``
    3. **Bullet key**: ``- field_name:`` or ``* field_name:``
    4. **Plain key**: ``field_name:`` (case-insensitive, word-boundary)
    5. **BRACKETED KEY** (YAML frontmatter-style): ``[FIELD_NAME]``
    """
    body_lower = body.lower()
    missing = []
    for field in required_fields:
        fl = field.lower()
        found = False
        # Strategy 1: **field** or **field:** or **field**: (colon either
        # inside or immediately after the closing ** marker)
        if re.search(r"\*\*\s*" + re.escape(fl) + r"\s*:?\s*\*\*\s*[:：]?", body_lower):
            found = True
        # Strategy 2: ### field or ## field
        elif re.search(r"^#{1,6}\s+" + re.escape(fl) + r"\b", body_lower, re.MULTILINE):
            found = True
        # Strategy 3: - field: or * field:
        elif re.search(r"^[\-\*]\s+" + re.escape(fl) + r"\s*[:：]", body_lower, re.MULTILINE):
            found = True
        # Strategy 4: field: (plain, with word boundary before it)
        elif re.search(r"(?:^|\n)\s*" + re.escape(fl) + r"\s*[:：]", body_lower):
            found = True
        # Strategy 5: [FIELD_NAME]
        elif re.search(r"\[" + re.escape(field.upper()) + r"\]", body):
            found = True
        if not found:
            missing.append(field)
    return missing


# ---------------------------------------------------------------------------
# Board contract extraction
# ---------------------------------------------------------------------------

def _extract_contract_from_board_desc(description: str) -> Optional[List[str]]:
    """Try to parse required fields from a board.json description.

    Looks for lines like:
      Every card must have: field1, field2, ...
    or:
      Required fields: field1, field2, ...

    Returns None if no contract is found (board doesn't define one).
    """
    patterns = [
        r"every card must have[:\s]+(.+)",
        r"required fields?[:\s]+(.+)",
        r"card body contract.*?must have[:\s]+(.+)",
    ]
    for pat in patterns:
        m = re.search(pat, description, re.IGNORECASE)
        if m:
            raw = m.group(1)
            # Split on commas, strip, lowercase
            fields = [f.strip().strip('.').lower() for f in re.split(r"[,;]", raw) if f.strip()]
            return fields if fields else None
    return None


def get_board_required_fields(board_slug: Optional[str] = None) -> List[str]:
    """Resolve required fields: config override > board contract > defaults."""
    # Config override takes priority
    config_fields = _get_required_fields(board_slug)
    if config_fields != DEFAULT_REQUIRED_FIELDS:
        return config_fields
    # Try to extract from board description
    try:
        from hermes_cli.kanban_db import get_board
        board = get_board(board_slug)
        if board and board.get("description"):
            contract_fields = _extract_contract_from_board_desc(board["description"])
            if contract_fields:
                return contract_fields
    except Exception:
        pass
    return config_fields


def get_grace_epoch(board_slug: Optional[str] = None) -> Optional[int]:
    """Return the evidence gate grace epoch (Unix ts).

    Tasks created before this epoch are exempt from gate enforcement.
    Set via ``kanban.evidence_gate.grace_epoch`` (Unix timestamp) in
    config.yaml.  This lets operators onboard without blocking all
    existing legacy cards.
    """
    # Path 1: go through the canonical loader
    try:
        from hermes_cli.config import load_config
        cfg = load_config()
        if cfg and hasattr(cfg, "get"):
            kanban_cfg = cfg.get("kanban", {})
            if isinstance(kanban_cfg, dict):
                eg = kanban_cfg.get("evidence_gate", {})
                if isinstance(eg, dict):
                    ep = eg.get("grace_epoch")
                    if ep is not None:
                        return int(ep)
    except Exception:
        pass
    # Path 2: direct YAML read fallback — covers the case where
    # load_config's deep-merge / schema-validation drops the nested key
    # (evidence_gate is not in config_defaults, so some loader paths
    # prune it).  The on-disk YAML is the source of truth.
    try:
        import yaml
        from hermes_cli.config import get_config_path
        cfg_path = get_config_path()
        if cfg_path and os.path.exists(cfg_path):
            with open(cfg_path, "r") as f:
                raw = yaml.safe_load(f) or {}
            ep = (raw.get("kanban") or {}).get("evidence_gate", {}).get("grace_epoch")
            if ep is not None:
                return int(ep)
    except Exception:
        pass
    # Path 3: env override (HERMES_EVIDENCE_GATE_GRACE_EPOCH)
    try:
        env_ep = os.environ.get("HERMES_EVIDENCE_GATE_GRACE_EPOCH")
        if env_ep:
            return int(env_ep)
    except Exception:
        pass
    return None


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def check_card_body(
    task_id: str,
    body: str,
    board_slug: Optional[str] = None,
    required_fields: Optional[Sequence[str]] = None,
) -> EvidenceGateResult:
    """Validate a card's body against the evidence gate contract.

    Returns an EvidenceGateResult with passed=True if all required fields
    are present, or passed=False with a list of missing fields.
    """
    if required_fields is None:
        required_fields = get_board_required_fields(board_slug)

    missing = _detect_fields(body or "", required_fields)
    if not missing:
        return EvidenceGateResult(
            task_id=task_id,
            passed=True,
            missing_fields=[],
        )

    reason = (
        f"Evidence gate: card body missing required fields: "
        f"{', '.join(missing)}. "
        f"See board.json CARD BODY CONTRACT for the V2 Execution Packet spec."
    )
    return EvidenceGateResult(
        task_id=task_id,
        passed=False,
        missing_fields=missing,
        reason=reason,
    )


def check_and_route_to_review(
    conn: Any,
    task_id: str,
    body: str,
    board_slug: Optional[str] = None,
    dry_run: bool = False,
) -> Optional[EvidenceGateResult]:
    """Check a card body and route to 'review' if validation fails.

    Returns the EvidenceGateResult (always).  When validation fails and
    dry_run is False, the task is moved to 'review' status with an event
    and comment explaining what's missing — a human reviews and decides
    whether to fix the body or exempt the card.

    This is the primary integration point for the dispatcher.
    """
    result = check_card_body(task_id, body, board_slug=board_slug)
    if result.passed:
        return result

    if dry_run:
        return result

    # Route to review for human inspection
    try:
        from hermes_cli.kanban_db import write_txn, _append_event
        with write_txn(conn):
            # Record why we routed it to review
            _append_event(
                conn, task_id, "evidence_gate_review",
                {
                    "missing_fields": result.missing_fields,
                    "reason": result.reason,
                },
            )
            # Add a human-visible comment so the reviewer knows what to fix
            _append_event(
                conn, task_id, "comment",
                {
                    "author": "evidence-gate",
                    "body": (
                        f"⚠️ **Evidence Gate**: Card body missing required V2 "
                        f"contract fields:\n\n"
                        + "\n".join(f"- `{f}`" for f in result.missing_fields)
                        + "\n\nPlease add these fields per the board's CARD "
                        "BODY CONTRACT, or exempt this card if legacy."
                    ),
                },
            )
            # Set status to review
            conn.execute(
                "UPDATE tasks SET status = 'review' WHERE id = ? "
                "AND status IN ('todo', 'ready', 'running')",
                (task_id,),
            )
        logger.info(
            "evidence_gate: routed %s to review (missing: %s)",
            task_id, ", ".join(result.missing_fields),
        )
    except Exception as e:
        logger.error(
            "evidence_gate: failed to route %s to review: %s", task_id, e,
            exc_info=True,
        )

    return result
