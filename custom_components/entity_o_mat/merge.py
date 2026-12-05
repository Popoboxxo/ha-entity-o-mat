"""Timeline splicing: merge a source snapshot into a target timeline.

Strategies (``docs/architekturkonzept.md`` chapter 5):

* ``gap_fill``  — only insert source rows whose timestamp the target does not
  already have; never touch existing rows.
* ``overwrite`` — inside the window the source timeline wins completely; target
  rows in that window are dropped.
* ``additive``  — keep target rows, add numeric values on collisions and add
  statistics sums (for counter migrations).

The result is a normal :class:`~.snapshot.Snapshot`, so it can be previewed with
``diff_snapshots`` and written with ``apply_replace``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .snapshot import (
    Snapshot,
    SnapshotStatisticsMeta,
    StateRecord,
    StatisticsRecord,
    Window,
    to_iso_z,
)

Strategy = Literal["gap_fill", "overwrite", "additive"]


@dataclass(frozen=True, slots=True)
class SpliceResult:
    snapshot: Snapshot
    strategy: Strategy
    source_states: int
    source_statistics: int
    added_states: int
    added_statistics: int
    changed_states: int
    changed_statistics: int
    dropped_target_states: int
    dropped_target_statistics: int


def _numeric(value: str) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _add_state(left: StateRecord, right: StateRecord) -> StateRecord:
    left_value = _numeric(left.state)
    right_value = _numeric(right.state)
    if left_value is None or right_value is None:
        return left
    precision = max(_decimals(left.state), _decimals(right.state))
    return StateRecord(
        ts=left.ts,
        state=f"{left_value + right_value:.{precision}f}",
        attributes=left.attributes,
    )


def _add_statistics(left: StatisticsRecord, right: StatisticsRecord) -> StatisticsRecord:
    def add(a: float | None, b: float | None) -> float | None:
        if a is None:
            return b
        if b is None:
            return a
        return a + b

    left_weight = left.mean_weight if left.mean_weight is not None else 1.0
    right_weight = right.mean_weight if right.mean_weight is not None else 1.0
    if left.mean is not None and right.mean is not None:
        total_weight = left_weight + right_weight
        mean = (left.mean * left_weight + right.mean * right_weight) / total_weight
        mean_weight = total_weight
    else:
        mean = left.mean if left.mean is not None else right.mean
        mean_weight = left.mean_weight if left.mean is not None else right.mean_weight
    return StatisticsRecord(
        ts=left.ts,
        mean=mean,
        min=_min_optional(left.min, right.min),
        max=_max_optional(left.max, right.max),
        state=add(left.state, right.state),
        sum=add(left.sum, right.sum),
        mean_weight=mean_weight,
    )


def _min_optional(a: float | None, b: float | None) -> float | None:
    values = [value for value in (a, b) if value is not None]
    return min(values) if values else None


def _max_optional(a: float | None, b: float | None) -> float | None:
    values = [value for value in (a, b) if value is not None]
    return max(values) if values else None


def _decimals(value: str) -> int:
    if "." not in value:
        return 0
    return len(value.split(".", 1)[1])


def _statistics_meta_union(
    target: Snapshot, source: Snapshot
) -> tuple[SnapshotStatisticsMeta, ...]:
    merged = {entry.statistic_id: entry for entry in target.statistics_meta}
    for entry in source.statistics_meta:
        merged.setdefault(entry.statistic_id, entry)
    return tuple(sorted(merged.values(), key=lambda entry: entry.statistic_id))


def splice_snapshots(
    source: Snapshot,
    target: Snapshot,
    *,
    start: str | None = None,
    end: str | None = None,
    strategy: Strategy = "gap_fill",
) -> SpliceResult:
    """Merge ``source`` into ``target`` inside ``[start, end]``."""
    window = Window(
        to_iso_z(start) if start else source.window.start,
        to_iso_z(end) if end else source.window.end,
    )
    if window.start > window.end:
        raise ValueError("splice start is after end")

    source_states = tuple(
        record for record in source.states if window.start <= record.ts <= window.end
    )
    source_statistics = tuple(
        record for record in source.statistics if window.start <= record.ts <= window.end
    )

    target_states = {record.ts: record for record in target.states}
    target_statistics = {record.ts: record for record in target.statistics}
    added_states = added_statistics = changed_states = changed_statistics = 0
    dropped_states = dropped_statistics = 0

    if strategy == "overwrite":
        for ts in list(target_states):
            if window.start <= ts <= window.end:
                del target_states[ts]
                dropped_states += 1
        for ts in list(target_statistics):
            if window.start <= ts <= window.end:
                del target_statistics[ts]
                dropped_statistics += 1
        for record in source_states:
            target_states[record.ts] = record
            added_states += 1
        for record in source_statistics:
            target_statistics[record.ts] = record
            added_statistics += 1
    else:
        for record in source_states:
            existing = target_states.get(record.ts)
            if existing is None:
                target_states[record.ts] = record
                added_states += 1
            elif strategy == "additive":
                target_states[record.ts] = _add_state(existing, record)
                changed_states += 1
        for record in source_statistics:
            existing = target_statistics.get(record.ts)
            if existing is None:
                target_statistics[record.ts] = record
                added_statistics += 1
            elif strategy == "additive":
                target_statistics[record.ts] = _add_statistics(existing, record)
                changed_statistics += 1

    merged_window = Window(
        min(target.window.start, window.start),
        max(target.window.end, window.end),
    )
    merged = Snapshot(
        meta=target.meta,
        window=merged_window,
        states=tuple(target_states.values()),
        statistics=tuple(target_statistics.values()),
        statistics_meta=_statistics_meta_union(target, source),
        restore_state=target.restore_state,
    )
    return SpliceResult(
        snapshot=merged,
        strategy=strategy,
        source_states=len(source_states),
        source_statistics=len(source_statistics),
        added_states=added_states,
        added_statistics=added_statistics,
        changed_states=changed_states,
        changed_statistics=changed_statistics,
        dropped_target_states=dropped_states,
        dropped_target_statistics=dropped_statistics,
    )
