"""Shared card fixtures for the card_similarity engine test suite.

Checked-in fixture data (no network, no live board dependency):

* NEAR_DUP_PAIR  — a known near-duplicate pair: an indexed card and a
  candidate with the same title/body and only minor wording changes.
  Expected behaviour: find_near_duplicates returns the existing card id
  with a score >= DEFAULT_THRESHOLD (0.60).
* NEAR_DUP_VARIANT — a stronger paraphrase of the same card; still a match.
* DISTINCT_PAIR  — an indexed card and a candidate on an unrelated topic.
  Expected behaviour: find_near_duplicates returns [].
* THRESHOLD_PAIR — a *weak* overlap pair whose score sits between 0.40 and
  0.60, used to prove a lowered threshold admits it and a raised threshold
  rejects it.
* STATUS_CARDS   — one card per status bucket used to verify the index only
  ingests live statuses (triage/todo/ready/running) and skips done/blocked.

All carts are self-contained; nothing here is read from the real board.
"""

from __future__ import annotations

# --- Near-duplicate pair ---------------------------------------------------

NEAR_DUP_CARD_ID = "t_near_orig"

NEAR_DUP_CARD = {
    "id": NEAR_DUP_CARD_ID,
    "title": "Migrate backups to ZFS snapshots",
    "body": (
        "Move the nightly rsync backup job to periodic ZFS snapshots. "
        "Keep retention for 30 days and verify the restore procedure "
        "once a month on the pmox host."
    ),
    "status": "ready",
}

# Same topic, only minor wording changes (the classic "rephrased duplicate").
NEAR_DUP_CANDIDATE = {
    "title": "Migrate backups to ZFS snapshots",
    "body": (
        "Move the nightly rsync backup job to periodic ZFS snapshots. "
        "Keep retention for 30 days and verify the restore procedure "
        "once a month on the pmox host."
    ),
}

# Stronger paraphrase: same facts, different word order/choices.
NEAR_DUP_VARIANT = {
    "title": "Move nightly backups onto ZFS snapshots",
    "body": (
        "Replace the nightly rsync job with ZFS snapshot scheduling. "
        "Retain 30 days and run a monthly restore verification."
    ),
}

# --- Distinct pair ---------------------------------------------------------

DISTINCT_CARD_ID = "t_prometheus"

DISTINCT_CARD = {
    "id": DISTINCT_CARD_ID,
    "title": "Set up Prometheus monitoring for the fleet",
    "body": (
        "Install prometheus and node_exporter on all hosts, add "
        "dashboards and alerting rules, and ship metrics to Grafana."
    ),
    "status": "todo",
}

DISTINCT_CANDIDATE = {
    "title": "Order catering for the office team lunch",
    "body": (
        "Pizza, salad, and drinks for 20 people on Friday. Collect "
        "dietary preferences and book the conference room."
    ),
}

# --- Threshold probe pair ---------------------------------------------------
# Jaccard overlap is weak: shared tokens are "dashboard", "nginx", "502",
# "upstream", "restart" — sits roughly between 0.40 and 0.60 depending on
# stopword removal. Used to verify a *lowered* threshold admits it and a
# *raised* threshold rejects it.

THRESHOLD_PROBE_CARD_ID = "t_nginx_a"

THRESHOLD_PROBE_CARD = {
    "id": THRESHOLD_PROBE_CARD_ID,
    "title": "Fix nginx 502 on the dashboard",
    "body": (
        "The kanban dashboard returns 502 behind nginx. Investigate the "
        "upstream configuration and restart the service."
    ),
    "status": "todo",
}

THRESHOLD_PROBE_CANDIDATE = {
    "title": "Fix the dashboard 502 from nginx",
    "body": (
        "Dashboard 502s through nginx. Check upstream and restart the "
        "service process."
    ),
}

# --- Status coverage --------------------------------------------------------

STATUS_CARDS = [
    {"id": "t_live_triage", "title": "Triage candidate card", "body": "needs triage", "status": "triage"},
    {"id": "t_live_todo", "title": "Todo card A", "body": "backend work", "status": "todo"},
    {"id": "t_live_ready", "title": "Ready card B", "body": "frontend work", "status": "ready"},
    {"id": "t_live_running", "title": "Running card C", "body": "in progress now", "status": "running"},
    {"id": "t_dead_done", "title": "Done card D", "body": "finished long ago", "status": "done"},
    {"id": "t_dead_blocked", "title": "Blocked card E", "body": "cannot proceed", "status": "blocked"},
    {"id": "t_dead_archived", "title": "Archived card F", "body": "old and archived", "status": "archived"},
]

LIVE_STATUSES = ("triage", "todo", "ready", "running")


def as_db_rows(cards):
    """Convert list of card dicts to (id, title, body, status) tuples."""
    return [(c["id"], c["title"], c["body"], c["status"]) for c in cards]