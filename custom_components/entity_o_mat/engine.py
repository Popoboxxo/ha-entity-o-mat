"""Toolbox core engine: plan -> dry-run -> commit -> journal.

Phase 1 keeps the engine deliberately pure: it never touches Home Assistant
state or the recorder database itself.  The adapter layer feeds a normalized
:class:`~.recorder_adapter.EntityTimeline` in, the engine produces a
:class:`Plan` with the exact expected result, and ``commit`` returns that
result plus a journal entry.

This is what makes the round-trip invariant I4 testable without a running
Home Assistant: ``commit(plan_restore(snapshot))`` must yield a snapshot with
the identical content hash.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import Any, Literal

from .recorder_adapter import EntityTimeline
from .snapshot import (
    Snapshot,
    SnapshotMeta,
    Window,
    snapshot_hash,
    to_iso_z,
)

Action = Literal[
    "snapshot", "restore", "diff", "analyze", "splice", "sanitize", "undo", "clone", "simulate"
]
ChangeKind = Literal["noop", "create", "update", "replace"]


@dataclass(frozen=True, slots=True)
class JournalEntry:
    """Audit record for one committed operation (invariant I2)."""

    ts: str
    action: Action
    entity_id: str
    snapshot_hash: str
    dry_run: bool
    change_reason: str = ""
    details: dict[str, Any] | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "ts": self.ts,
            "action": self.action,
            "entity_id": self.entity_id,
            "snapshot_hash": self.snapshot_hash,
            "dry_run": self.dry_run,
            "change_reason": self.change_reason,
            "details": self.details,
        }


@dataclass(slots=True)
class Journal:
    """Append-only in-memory journal; persistence lands with the config entry."""

    entries: list[JournalEntry] = field(default_factory=list)

    def append(self, entry: JournalEntry) -> JournalEntry:
        self.entries.append(entry)
        return entry

    def __iter__(self) -> Iterator[JournalEntry]:
        return iter(self.entries)

    def __len__(self) -> int:
        return len(self.entries)


@dataclass(frozen=True, slots=True)
class Plan:
    """Dry-run result: what *would* be written, and why."""

    action: Action
    entity_id: str
    expected: Snapshot
    change: ChangeKind
    dry_run: bool = True
    warnings: tuple[str, ...] = ()
    change_reason: str = ""

    @property
    def snapshot_hash(self) -> str:
        return snapshot_hash(self.expected)

    def describe(self) -> str:
        mode = "DRY-RUN" if self.dry_run else "COMMIT"
        return (
            f"[{mode}] {self.action} {self.entity_id}: {self.change}, "
            f"{len(self.expected.states)} states, "
            f"{len(self.expected.statistics)} statistics, "
            f"hash={self.snapshot_hash[:12]}"
        )


@dataclass(frozen=True, slots=True)
class CommitResult:
    snapshot: Snapshot
    journal: JournalEntry
    plan: Plan


@dataclass(frozen=True, slots=True)
class SnapshotDiff:
    """Structural difference between two snapshots of the same entity."""

    entity_id: str
    entity_b: str | None = None
    states_added: int = 0
    states_removed: int = 0
    states_changed: int = 0
    statistics_added: int = 0
    statistics_removed: int = 0
    statistics_changed: int = 0
    short_term_added: int = 0
    short_term_removed: int = 0
    short_term_changed: int = 0

    @property
    def identical(self) -> bool:
        return not any(
            (
                self.states_added,
                self.states_removed,
                self.states_changed,
                self.statistics_added,
                self.statistics_removed,
                self.statistics_changed,
                self.short_term_added,
                self.short_term_removed,
                self.short_term_changed,
            )
        )


def timeline_to_snapshot(
    timeline: EntityTimeline,
    window: Window,
    *,
    meta: SnapshotMeta | None = None,
) -> Snapshot:
    """Assemble a snapshot from an adapter timeline (pure function)."""
    return Snapshot(
        meta=meta or SnapshotMeta(entity_id=timeline.entity_id),
        window=window,
        states=timeline.states,
        statistics=timeline.statistics,
        short_term=timeline.short_term,
        statistics_meta=timeline.statistics_meta,
        restore_state=timeline.restore_state,
    )


def plan_snapshot(
    timeline: EntityTimeline,
    window: Window,
    *,
    meta: SnapshotMeta | None = None,
    dry_run: bool = True,
) -> Plan:
    """Plan a snapshot operation (no writes, ``dry_run`` defaults to True, I3)."""
    snapshot = timeline_to_snapshot(timeline, window, meta=meta)
    warnings = tuple(_coverage_warnings(snapshot))
    return Plan(
        action="snapshot",
        entity_id=snapshot.entity_id,
        expected=snapshot,
        change="create",
        dry_run=dry_run,
        warnings=warnings,
    )


def plan_restore(
    snapshot: Snapshot,
    *,
    target_entity_id: str | None = None,
    current: Snapshot | None = None,
    dry_run: bool = True,
    change_reason: str = "",
) -> Plan:
    """Plan restoring a snapshot onto a target entity.

    ``current`` is the present state of the target, if known; it only decides
    whether the plan reports ``create``, ``update`` or ``noop``.  The expected
    result is always the source timeline retargeted onto ``target_entity_id``.
    """
    target = target_entity_id or snapshot.entity_id

    if target == snapshot.entity_id:
        expected = snapshot
    else:
        expected = replace(snapshot, meta=_retarget_meta(snapshot.meta, target))

    if current is None:
        change: ChangeKind = "create"
    elif snapshot_hash(current) == snapshot_hash(expected):
        change = "noop"
    else:
        change = "update"

    return Plan(
        action="restore",
        entity_id=target,
        expected=expected,
        change=change,
        dry_run=dry_run,
        warnings=tuple(_coverage_warnings(expected)),
        change_reason=change_reason,
    )


def commit(plan: Plan, *, journal: Journal | None = None) -> CommitResult:
    """Execute a plan.

    Phase 1 does not write to the recorder; the "commit" materializes the
    expected snapshot and records the journal entry.  The adapter that applies
    the payload to the database is added in a later step and will reuse the
    same plan object, so the call sites stay stable.
    """
    entry = JournalEntry(
        ts=to_iso_z(datetime.now(tz=UTC)),
        action=plan.action,
        entity_id=plan.entity_id,
        snapshot_hash=plan.snapshot_hash,
        dry_run=plan.dry_run,
        change_reason=plan.change_reason,
    )
    if journal is not None:
        journal.append(entry)
    return CommitResult(snapshot=plan.expected, journal=entry, plan=plan)


def diff_snapshots(left: Snapshot, right: Snapshot) -> SnapshotDiff:
    """Compare two snapshots by timestamp key.

    Different entity IDs are allowed on purpose: comparing a clone against its
    source is how the restore/clone round trip is verified.
    """
    left_states = {record.ts: record for record in left.states}
    right_states = {record.ts: record for record in right.states}
    added, removed, changed = _diff_maps(left_states, right_states, lambda a, b: a == b)

    left_stats = {record.ts: record for record in left.statistics}
    right_stats = {record.ts: record for record in right.statistics}
    stats_added, stats_removed, stats_changed = _diff_maps(
        left_stats, right_stats, lambda a, b: a == b
    )

    left_short = {record.ts: record for record in left.short_term}
    right_short = {record.ts: record for record in right.short_term}
    short_added, short_removed, short_changed = _diff_maps(
        left_short, right_short, lambda a, b: a == b
    )

    return SnapshotDiff(
        entity_id=left.entity_id,
        entity_b=None if left.entity_id == right.entity_id else right.entity_id,
        states_added=added,
        states_removed=removed,
        states_changed=changed,
        statistics_added=stats_added,
        statistics_removed=stats_removed,
        statistics_changed=stats_changed,
        short_term_added=short_added,
        short_term_removed=short_removed,
        short_term_changed=short_changed,
    )


def _diff_maps(
    left: dict[str, Any],
    right: dict[str, Any],
    equal: Any,
) -> tuple[int, int, int]:
    left_keys = set(left)
    right_keys = set(right)
    added = len(right_keys - left_keys)
    removed = len(left_keys - right_keys)
    changed = sum(1 for key in left_keys & right_keys if not equal(left[key], right[key]))
    return added, removed, changed


def _retarget_meta(meta: SnapshotMeta, entity_id: str) -> SnapshotMeta:
    # A clone/restore target keeps the payload but gets its own identity; the
    # unique_id is deliberately cleared so the caller must assign a fresh one.
    return replace(meta, entity_id=entity_id, unique_id=None)


def _coverage_warnings(snapshot: Snapshot) -> Iterator[str]:
    if not snapshot.states:
        yield "snapshot contains no states"
    if not snapshot.statistics:
        yield "snapshot contains no statistics"
    if snapshot.restore_state is None:
        yield "snapshot contains no restore state"
