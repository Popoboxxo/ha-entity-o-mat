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

_UNAVAILABLE = frozenset({"unavailable", "unknown"})

_UNIT_FACTORS: dict[tuple[str, str], float] = {
    ("W", "kW"): 0.001,
    ("kW", "W"): 1000.0,
    ("kW", "MW"): 0.001,
    ("MW", "kW"): 1000.0,
    ("Wh", "kWh"): 0.001,
    ("kWh", "Wh"): 1000.0,
    ("kWh", "MWh"): 0.001,
    ("MWh", "kWh"): 1000.0,
    ("Pa", "hPa"): 0.01,
    ("hPa", "Pa"): 100.0,
}


def unit_factor(source_unit: str | None, target_unit: str | None) -> float | None:
    """Return the factor converting ``source_unit`` into ``target_unit``."""
    if not source_unit or not target_unit or source_unit == target_unit:
        return 1.0
    return _UNIT_FACTORS.get((source_unit, target_unit))


def scale_snapshot(snapshot: Snapshot, factor: float) -> Snapshot:
    """Scale numeric states, statistics and short-term rows by ``factor``."""
    if factor == 1.0:
        return snapshot

    def scale_value(value: str) -> str:
        try:
            number = float(value)
        except ValueError:
            return value
        precision = len(value.split(".", 1)[1]) if "." in value else 0
        return f"{number * factor:.{precision}f}"

    def scale_rows(rows: tuple[StatisticsRecord, ...]) -> tuple[StatisticsRecord, ...]:
        return tuple(
            StatisticsRecord(
                ts=row.ts,
                mean=None if row.mean is None else row.mean * factor,
                min=None if row.min is None else row.min * factor,
                max=None if row.max is None else row.max * factor,
                state=None if row.state is None else row.state * factor,
                sum=None if row.sum is None else row.sum * factor,
                mean_weight=row.mean_weight,
            )
            for row in rows
        )

    return Snapshot(
        meta=snapshot.meta,
        window=snapshot.window,
        states=tuple(
            StateRecord(record.ts, scale_value(record.state), record.attributes)
            for record in snapshot.states
        ),
        statistics=scale_rows(snapshot.statistics),
        short_term=scale_rows(snapshot.short_term),
        statistics_meta=snapshot.statistics_meta,
        restore_state=snapshot.restore_state,
    )


@dataclass(frozen=True, slots=True)
class SpliceResult:
    snapshot: Snapshot
    strategy: Strategy
    source_states: int
    source_statistics: int
    source_short_term: int = 0
    added_states: int = 0
    added_statistics: int = 0
    added_short_term: int = 0
    changed_states: int = 0
    changed_statistics: int = 0
    changed_short_term: int = 0
    dropped_target_states: int = 0
    dropped_target_statistics: int = 0
    dropped_target_short_term: int = 0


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
    source_short_term = tuple(
        record for record in source.short_term if window.start <= record.ts <= window.end
    )

    target_states = {record.ts: record for record in target.states}
    target_statistics = {record.ts: record for record in target.statistics}
    target_short_term = {record.ts: record for record in target.short_term}
    added_states = added_statistics = added_short_term = 0
    changed_states = changed_statistics = changed_short_term = 0
    dropped_states = dropped_statistics = dropped_short_term = 0

    if strategy == "overwrite":
        for ts in list(target_states):
            if window.start <= ts <= window.end:
                del target_states[ts]
                dropped_states += 1
        for ts in list(target_statistics):
            if window.start <= ts <= window.end:
                del target_statistics[ts]
                dropped_statistics += 1
        for ts in list(target_short_term):
            if window.start <= ts <= window.end:
                del target_short_term[ts]
                dropped_short_term += 1
        for record in source_states:
            target_states[record.ts] = record
            added_states += 1
        for record in source_statistics:
            target_statistics[record.ts] = record
            added_statistics += 1
        for record in source_short_term:
            target_short_term[record.ts] = record
            added_short_term += 1
    else:
        for record in source_states:
            existing = target_states.get(record.ts)
            if existing is None:
                target_states[record.ts] = record
                added_states += 1
            elif strategy == "gap_fill" and existing.state in _UNAVAILABLE:
                target_states[record.ts] = record
                changed_states += 1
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
        for record in source_short_term:
            existing = target_short_term.get(record.ts)
            if existing is None:
                target_short_term[record.ts] = record
                added_short_term += 1
            elif strategy == "additive":
                target_short_term[record.ts] = _add_statistics(existing, record)
                changed_short_term += 1

    merged_window = Window(
        min(target.window.start, window.start),
        max(target.window.end, window.end),
    )
    merged = Snapshot(
        meta=target.meta,
        window=merged_window,
        states=tuple(target_states.values()),
        statistics=tuple(target_statistics.values()),
        short_term=tuple(target_short_term.values()),
        statistics_meta=_statistics_meta_union(target, source),
        restore_state=target.restore_state,
    )
    return SpliceResult(
        snapshot=merged,
        strategy=strategy,
        source_states=len(source_states),
        source_statistics=len(source_statistics),
        source_short_term=len(source_short_term),
        added_states=added_states,
        added_statistics=added_statistics,
        added_short_term=added_short_term,
        changed_states=changed_states,
        changed_statistics=changed_statistics,
        changed_short_term=changed_short_term,
        dropped_target_states=dropped_states,
        dropped_target_statistics=dropped_statistics,
        dropped_target_short_term=dropped_short_term,
    )
