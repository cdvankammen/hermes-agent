# EP8-05-GAP: In-Place Recurrence Design Document

**Task:** t_6cfea7e4
**Status:** REVIEW REQUIRED
**Date:** 2026-08-19
**Author:** default (architect run)

---

## 1. Overview

In-place recurrence allows a kanban task to automatically re-enqueue itself upon
successful completion with updated parameters, creating a chain of related task
instances that preserve thread context and provenance. This is distinct from cron:
cron handles wall-clock schedules ("every Monday at 9am"), while recurrence handles
completion-relative schedules ("run again N days after this finishes").

### Motivation

EP6-13 C2 identified that cron-spawned cards lose continuity between runs. Each
cron tick creates an independent card with no link to prior instances. In-place
recurrence solves this by:

- Preserving the parent-child chain across iterations
- Maintaining comment/event history visibility
- Enabling self-adjusting cadence (next run scheduled relative to completion,
  not wall clock)
- Avoiding card proliferation from orphaned cron outputs

### Scope

**IN SCOPE:**
- Recurrence rule declaration in task metadata
- Clone-on-completion with parameter updates
- Recurrence chain visibility in event log
- Kill switch via archive or explicit disable
- Failure handling (no clone on failure by default)
- Backward compatibility with existing tasks

**OUT OF SCOPE:**
- Wall-clock scheduling (use cron)
- Catch-up/skip logic for missed runs (EP8-05 C3)
- `--at` flag for deferred scheduling (EP8-05 C1)
- Replacing cron entirely

---

## 2. Data Model Changes

### 2.1 New Column: `recurrence_rule`

Add to `tasks` table:

```sql
ALTER TABLE tasks ADD COLUMN recurrence_rule TEXT;
```

Stored as JSON string. Schema:

```json
{
  "enabled": true,
  "interval_days": 7,
  "max_iterations": null,
  "update_params": {
    "report_date": "+7d",
    "iteration": "+1"
  },
  "on_failure": "stop"
}
```

Fields:
- `enabled` (bool): kill switch; false = stop cloning
- `interval_days` (int|null): days to add to completion timestamp for next run;
  null means immediate re-enqueue
- `max_iterations` (int|null): cap on total clones; null = unlimited
- `update_params` (dict): parameter substitution rules applied to body/metadata
  on each clone. Values are expressions like `"+7d"` (date offset) or `"+1"`
  (increment). Keys are dot-paths into metadata or special body placeholders.
- `on_failure` (enum: "stop"|"retry"|"clone"): behavior when the completing run
  failed. Default "stop" — only successful completions trigger recurrence.

### 2.2 New Column: `recurrence_parent_id`

```sql
ALTER TABLE tasks ADD COLUMN recurrence_parent_id TEXT;
```

Points to the original task that spawned this clone. NULL for non-recurring tasks
and for the first task in a recurrence chain. Enables chain traversal without
overloading `task_links` (which has parent→child dependency semantics, not
iteration semantics).

### 2.3 New Column: `recurrence_iteration`

```sql
ALTER TABLE tasks ADD COLUMN recurrence_iteration INTEGER NOT NULL DEFAULT 0;
```

Zero-indexed iteration counter. The originating task is iteration 0. Each clone
increments by 1. Used for `max_iterations` enforcement and display.

### 2.4 Migration

All three columns are nullable/additive. Existing tasks get NULL/0 defaults.
No data migration needed. Schema version bump in `SCHEMA_VERSION` constant.

---

## 3. Recurrence Rule Declaration

### 3.1 Via `kanban_create`

New optional parameter `recurrence_rule` (dict or JSON string):

```python
kanban_create(
    title="Weekly digest",
    assignee="reporter",
    recurrence_rule={
        "enabled": True,
        "interval_days": 7,
        "update_params": {"report_date": "+7d", "iteration": "+1"},
    },
)
```

### 3.2 Via Task Metadata

Workers can declare recurrence in their completion metadata:

```python
kanban_complete(
    summary="Digest delivered",
    metadata={
        "recurrence_rule": {
            "enabled": True,
            "interval_days": 7,
            "update_params": {"report_date": "+7d"},
        }
    },
)
```

If both task-level and completion-metadata rules exist, the completion-metadata
rule takes precedence (allows workers to adjust cadence dynamically).

### 3.3 Validation

On write, validate:
- `enabled` is bool
- `interval_days` is non-negative int or null
- `max_iterations` is positive int or null
- `on_failure` is one of "stop", "retry", "clone"
- `update_params` values match known expression syntax

Reject malformed rules with a clear error rather than silently ignoring.

---

## 4. Clone-on-Completion Flow

### 4.1 Trigger Point

Recurrence evaluation happens inside `complete_task()`, AFTER the task is marked
`done` and BEFORE `_cleanup_workspace()`. This ensures:

1. The completing task is durably terminal (no half-done clones)
2. Workspace artifacts are still available for copying to the clone
3. `kick_dispatcher()` at the end of `complete_task` picks up the new clone

### 4.2 Pseudocode

```python
def _maybe_recur(conn, task_id, completed_metadata):
    rule = _resolve_recurrence_rule(conn, task_id, completed_metadata)
    if rule is None or not rule.get("enabled"):
        return None

    # Check max_iterations
    current_iter = _get_recurrence_iteration(conn, task_id)
    if rule.get("max_iterations") and current_iter >= rule["max_iterations"] - 1:
        _append_event(conn, task_id, "recurrence_exhausted", {
            "iteration": current_iter,
            "max": rule["max_iterations"],
        })
        return None

    # Check failure policy
    run_outcome = _get_current_run_outcome(conn, task_id)
    if run_outcome != "completed" and rule.get("on_failure", "stop") == "stop":
        _append_event(conn, task_id, "recurrence_skipped_failure", {
            "outcome": run_outcome,
        })
        return None

    # Build clone
    clone_id = _create_recurrence_clone(conn, task_id, rule, current_iter + 1)
    _append_event(conn, task_id, "recurred", {
        "clone_id": clone_id,
        "iteration": current_iter + 1,
        "next_scheduled": _compute_next_time(rule),
    })
    _append_event(conn, clone_id, "recurrence_created", {
        "parent_id": task_id,
        "iteration": current_iter + 1,
    })
    return clone_id
```

### 4.3 Clone Creation Details

`_create_recurrence_clone` does:

1. Read the source task row
2. Generate a new task ID (`t_<hex>`)
3. Apply `update_params` substitutions to body and metadata:
   - `"+7d"` → current date + 7 days (ISO format)
   - `"+1"` → increment numeric value
   - `"{{prev_value}}"` → literal copy from source
4. Insert new task with:
   - Same `title`, `assignee`, `workspace_kind`, `skills`, `model_override`,
     `provider_override`, `reasoning_effort`, `goal_mode`, `goal_max_turns`
   - Fresh `status='ready'` (no parents to gate on)
   - `recurrence_parent_id = source_task_id`
   - `recurrence_iteration = source_iteration + 1`
   - `recurrence_rule = rule` (carried forward)
   - `created_by = "recurrence"`
   - Updated body/metadata with substituted params
5. Copy notification subscriptions from source task
6. Do NOT copy comments, events, runs, or attachments (those belong to the
   specific iteration)

### 4.4 Workspace Handling

Clones always get a fresh scratch workspace. Worktree/dir workspaces are NOT
inherited — each iteration works in isolation. If the completing task produced
artifacts the next iteration needs, the worker should reference them by absolute
path in the body or attach them before completion.

---

## 5. Recurrence Chain Visibility

### 5.1 Event Log Events

New event kinds:

| Kind | Payload | When |
|------|---------|------|
| `recurred` | `{clone_id, iteration, next_scheduled}` | Source task completes and spawns clone |
| `recurrence_created` | `{parent_id, iteration}` | Clone is created |
| `recurrence_exhausted` | `{iteration, max}` | max_iterations reached |
| `recurrence_skipped_failure` | `{outcome}` | on_failure=stop and run failed |
| `recurrence_disabled` | `{by, reason}` | Explicit disable via update |

### 5.2 Chain Traversal API

New helper functions:

```python
def recurrence_chain(conn, task_id) -> list[str]:
    """Return ordered list of task IDs in the recurrence chain containing task_id."""

def recurrence_ancestors(conn, task_id) -> list[str]:
    """Walk recurrence_parent_id upward to the chain root."""

def recurrence_descendants(conn, task_id) -> list[str]:
    """Find all tasks whose recurrence_parent_id traces back to task_id."""
```

### 5.3 Dashboard / CLI Display

`kanban_show` output gains a `recurrence` section:

```
Recurrence: iteration 3/∞, parent=t_a1b2c3d4, next in 5d
Chain: t_orig → t_iter1 → t_iter2 → t_iter3 (current) → ...
```

---

## 6. Kill Switch Behavior

### 6.1 Archive

Archiving a recurring task sets `recurrence_rule.enabled = false` implicitly.
The `archive_task()` function already calls `_cleanup_workspace` and
`recompute_ready`; add a step to emit `recurrence_disabled` event with
`{"by": "archive"}`.

Archiving does NOT delete existing clones already in the pipeline. Those
continue to their natural completion or own archive.

### 6.2 Explicit Disable

New tool/API call:

```python
kanban_update(task_id, recurrence_rule={"enabled": False})
```

Or via metadata patch. Emits `recurrence_disabled` event with
`{"by": "explicit", "reason": ...}`.

### 6.3 Max Iterations

When `max_iterations` is reached, emit `recurrence_exhausted` and stop.
The last task in the chain completes normally but produces no clone.

---

## 7. Failure Handling and Backoff

### 7.1 Default Policy: Stop on Failure

If the completing run's outcome is not `"completed"`, recurrence is skipped
(`on_failure: "stop"`). The task stays in its terminal state (blocked/done/
whatever the failure path set). A human can manually unblock and re-enable.

### 7.2 Retry Policy

`on_failure: "retry"` — treat the failure as a signal to re-enqueue the SAME
task (not a clone) with incremented `consecutive_failures`. This uses the
existing retry machinery; recurrence just opts the task back into the dispatch
queue instead of leaving it blocked.

### 7.3 Clone-on-Failure Policy

`on_failure: "clone"` — create the next iteration regardless of outcome. Use
with caution (e.g., monitoring tasks where "failure" is a valid data point).

### 7.4 No Backoff Built In

Backoff is out of scope for v1. If a recurring task fails repeatedly, the
existing `consecutive_failures` circuit breaker applies. Future enhancement
could add exponential backoff to `interval_days` on consecutive failures.

---

## 8. Edge Cases

### 8.1 Concurrent Completion

Two workers completing the same task simultaneously: the existing
`expected_run_id` guard in `complete_task` prevents double-completion.
Recurrence evaluation is inside the same write txn, so only one clone is created.

### 8.2 Recurrence Rule Changed Mid-Chain

A worker can override the recurrence rule in completion metadata. The new rule
applies to the NEXT clone, not retroactively. The event log records which rule
was active for each clone.

### 8.3 Circular Recurrence

Impossible by construction: `recurrence_parent_id` is strictly forward-pointing.
A clone cannot point back to a descendant. The creation function enforces this.

### 8.4 Board Boundaries

Clones are created on the SAME board as the source task. Cross-board recurrence
is not supported (would require cross-DB transactions).

### 8.5 Notification Subscriptions

Clones inherit the source task's notification subscriptions so the same Discord
thread / chat channel receives updates for every iteration. New subscribers can
be added per-iteration.

### 8.6 Idempotency

If `complete_task` is retried (e.g., network timeout after DB write), the
recurrence check must be idempotent. Solution: check if a clone with
`recurrence_parent_id = task_id` and `recurrence_iteration = N+1` already exists
before creating. Use `INSERT OR IGNORE` with a unique constraint on
`(recurrence_parent_id, recurrence_iteration)`.

### 8.7 Scratch Cleanup Ordering

The clone is created BEFORE `_cleanup_workspace()` runs on the source task.
If the clone needs source artifacts, they're still on disk. The clone gets its
own fresh workspace; artifact references are by absolute path.

---

## 9. Backward Compatibility

- All new columns are nullable with safe defaults
- Existing tasks have `recurrence_rule = NULL` → no recurrence
- `create_task()` signature gains optional `recurrence_rule` param; existing
  callers unaffected
- `complete_task()` checks for recurrence rule before doing anything new;
  no-op for non-recurring tasks
- Event log gains new event kinds; existing consumers ignore unknown kinds
- `kanban_show` gracefully handles NULL recurrence fields
- No changes to `task_links` semantics; recurrence uses its own column

---

## 10. API Changes Summary

### kanban_create

New optional parameter:
- `recurrence_rule: Optional[dict]` — recurrence configuration

### kanban_complete

Metadata key recognized:
- `metadata.recurrence_rule` — overrides task-level rule for next clone

### kanban_show

New response fields:
- `recurrence_rule: Optional[dict]`
- `recurrence_parent_id: Optional[str]`
- `recurrence_iteration: int`
- `recurrence_chain: list[str]` (ordered ancestor→descendant)

### New Helper Functions (kanban_db.py)

- `_maybe_recur(conn, task_id, metadata) -> Optional[str]`
- `_create_recurrence_clone(conn, source_id, rule, iteration) -> str`
- `_resolve_recurrence_rule(conn, task_id, metadata) -> Optional[dict]`
- `recurrence_chain(conn, task_id) -> list[str]`
- `recurrence_ancestors(conn, task_id) -> list[str]`
- `recurrence_descendants(conn, task_id) -> list[str]`

### New Event Kinds

- `recurred`, `recurrence_created`, `recurrence_exhausted`,
  `recurrence_skipped_failure`, `recurrence_disabled`

---

## 11. Acceptance Criteria Mapping

| Criterion | Implementation |
|-----------|---------------|
| Task can declare recurrence rule in body/metadata | §3: `recurrence_rule` column + metadata override |
| On completion, dispatcher clones task with updated params | §4: `_maybe_recur` in `complete_task`, param substitution |
| Recurrence chain visible in event log | §5: 5 new event kinds + chain traversal API |
| Kill switch: archive stops recurrence | §6.1: archive disables rule + emits event |
| Kill switch: explicit disable stops recurrence | §6.2: `kanban_update` with enabled=false |
| Failure does not clone by default | §7.1: on_failure default "stop" |
| Backward compatible | §9: all additive, nullable columns |
| Not a cron replacement | §1: explicitly scoped to completion-relative only |

---

## 12. Implementation Notes for t_64fed2e3

1. Add schema migration in `_ensure_schema()` around line 2748
2. Add `recurrence_rule` to `Task` dataclass (~line 1200)
3. Add `recurrence_rule` param to `create_task()` (~line 3315)
4. Implement `_maybe_recur()` near `complete_task()` (~line 5780)
5. Call `_maybe_recur()` in `complete_task()` after status update, before cleanup
6. Add chain traversal helpers near `parent_ids()` (~line 4093)
7. Update `kanban_show` / `build_worker_context` to include recurrence info
8. Update `tools/kanban_tools.py` to expose `recurrence_rule` in create/complete
9. Tests in `tests/hermes_cli/test_kanban_recurrence.py`

Estimated effort: 1-2 days implementation + 1 day tests.
