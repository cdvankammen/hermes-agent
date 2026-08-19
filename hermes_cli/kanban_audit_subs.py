"""Read-only subscription coverage audit for kanban boards.

Enumerates every live card (triage/todo/ready/running/blocked), fetches
each card's notify subscriptions, and compares them to a canonical
binding. Reports missing and invalid subscriptions as JSON (stdout)
and a human summary (stderr). Makes zero mutations.

See SUBSCRIPTION_AUDIT_SPEC.md for the full contract.
"""

from __future__ import annotations

import json
import sys
import time
from datetime import datetime, timezone
from typing import Any, Optional


# Live-card statuses per spec section 1.
LIVE_STATUSES = frozenset({"triage", "todo", "ready", "running", "blocked"})


def run_audit(
    conn,
    *,
    board: str,
    canonical_platform: str = "discord",
    canonical_chat_id: str = "1512401115608518707",
    canonical_thread_id: str = "1538224761245536266",
) -> dict[str, Any]:
    """Run a read-only subscription coverage audit.

    Returns a dict matching the JSON output schema from the spec.
    Makes ZERO mutations to the database.
    """
    # Fetch all live cards
    placeholders = ",".join("?" for _ in LIVE_STATUSES)
    live_cards = conn.execute(
        f"SELECT id, title, status FROM tasks "
        f"WHERE status IN ({placeholders}) "
        f"ORDER BY status, created_at",
        list(LIVE_STATUSES),
    ).fetchall()

    missing = []
    invalid = []
    fully_subscribed = 0
    worst_by_status: dict[str, int] = {s: 0 for s in LIVE_STATUSES}

    for card in live_cards:
        task_id = card["id"]
        title = card["title"]
        status = card["status"]

        # Fetch all subscriptions for this card
        all_subs = conn.execute(
            "SELECT * FROM kanban_notify_subs WHERE task_id = ?",
            (task_id,),
        ).fetchall()

        # Check for canonical subscription
        has_canonical = False
        discord_subs = []
        for sub in all_subs:
            if (sub["platform"] == canonical_platform
                    and sub["chat_id"] == canonical_chat_id
                    and sub["thread_id"] == canonical_thread_id):
                has_canonical = True
                break
            # Collect discord subs for invalid detection
            if sub["platform"] == canonical_platform:
                discord_subs.append(dict(sub))

        if has_canonical:
            fully_subscribed += 1
            continue

        # Check for invalid subscriptions (discord but wrong channel/thread)
        invalid_subs = []
        for sub in discord_subs:
            if (sub["chat_id"] != canonical_chat_id
                    or sub["thread_id"] != canonical_thread_id):
                invalid_subs.append({
                    "platform": sub["platform"],
                    "chat_id": sub["chat_id"],
                    "thread_id": sub.get("thread_id") or None,
                    "delivery_mode": sub.get("delivery_mode") or "notify",
                })

        if invalid_subs:
            invalid.append({
                "task_id": task_id,
                "title": title,
                "status": status,
                "current_subscriptions": invalid_subs,
            })
            worst_by_status[status] = worst_by_status.get(status, 0) + 1
        else:
            # No canonical sub and no invalid discord sub = missing
            all_subs_list = [dict(s) for s in all_subs]
            for s in all_subs_list:
                if "delivery_metadata" in s and s["delivery_metadata"]:
                    try:
                        s["delivery_metadata"] = json.loads(s["delivery_metadata"])
                    except (json.JSONDecodeError, TypeError):
                        pass
            missing.append({
                "task_id": task_id,
                "title": title,
                "status": status,
                "current_subscriptions": all_subs_list,
            })
            worst_by_status[status] = worst_by_status.get(status, 0) + 1

    live_total = len(live_cards)
    coverage_pct = round(
        (fully_subscribed / live_total * 100) if live_total > 0 else 100.0, 2
    )

    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    return {
        "board": board,
        "canonical_binding": {
            "platform": canonical_platform,
            "chat_id": canonical_chat_id,
            "thread_id": canonical_thread_id,
        },
        "timestamp": timestamp,
        "summary": {
            "live_cards_total": live_total,
            "fully_subscribed": fully_subscribed,
            "missing_canonical": len(missing),
            "invalid_canonical": len(invalid),
            "coverage_pct": coverage_pct,
        },
        "missing": missing,
        "invalid": invalid,
        "worst_offenders": {
            "by_status": worst_by_status,
        },
    }


def format_human_summary(result: dict[str, Any]) -> str:
    """Format the audit result as a human-readable summary for stderr."""
    s = result["summary"]
    binding = result["canonical_binding"]
    canonical_str = f"{binding['platform']}:{binding['chat_id']}:{binding['thread_id']}"

    lines = [
        "=== Kanban Subscription Audit ===",
        f"Board: {result['board']}",
        f"Canonical: {canonical_str}",
    ]

    if s["missing_canonical"] == 0 and s["invalid_canonical"] == 0:
        lines.append(f"Live cards: {s['live_cards_total']} | All subscribed \u2713")
        lines.append(f"Coverage: {s['coverage_pct']:.2f}%")
    else:
        lines.append(
            f"Live cards: {s['live_cards_total']} | "
            f"Subscribed: {s['fully_subscribed']} | "
            f"Missing: {s['missing_canonical']} | "
            f"Invalid: {s['invalid_canonical']}"
        )
        lines.append(f"Coverage: {s['coverage_pct']:.2f}%")

        if result["missing"]:
            lines.append(f"\nMissing ({len(result['missing'])}):")
            for card in result["missing"]:
                lines.append(
                    f"  [{card['status']:10s}] {card['task_id']} \u2014 {card['title']}"
                )

        if result["invalid"]:
            lines.append(f"\nInvalid ({len(result['invalid'])}):")
            for card in result["invalid"]:
                lines.append(
                    f"  [{card['status']:10s}] {card['task_id']} \u2014 {card['title']}"
                )

        by_status = result["worst_offenders"]["by_status"]
        worst_col = max(by_status, key=by_status.get) if by_status else None
        if worst_col and by_status.get(worst_col, 0) > 0:
            lines.append(f"\nWorst column: {worst_col} ({by_status[worst_col]} gaps)")

        lines.append("\nRun with --fix to subscribe missing cards.")

    lines.append("================================")
    return "\n".join(lines)
