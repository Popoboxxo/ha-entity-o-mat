"""Timeline sanitization: spike/dropout removal, scaling, sum recalibration.

Pure functions on a :class:`~.snapshot.Snapshot`; the service layer pairs the
result with ``apply_replace`` and a receipt, so every change is reversible.
"""

from __future__ import annotations

import statistics
from dataclasses import dataclass
from typing import Literal

from .analysis import detect_spikes
from .snapshot import Snapshot, StateRecord, StatisticsRecord

SpikeReplacement = Literal["drop", "interpolate"]

_UNAVAILABLE = frozenset({"unavailable", "unknown"})


@dataclass(frozen=True, slots=True)
class SanitizeOptions:
    remove_spikes: bool = False
    spike_factor: float = 4.0
    spike_replacement: SpikeReplacement = "interpolate"
    remove_dropouts: bool = False
    scale: float | None = None
    recalibrate_sum: bool = False
    downsample_seconds: int | None = None


@dataclass(frozen=True, slots=True)
class SanitizeResult:
    snapshot: Snapshot
    removed_spikes: int
    removed_dropouts: int
    scaled_states: int
    scaled_statistics: int
    recalibrated: int
    downsampled: int = 0


def _numeric(value: str) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _precision(records: list[StateRecord]) -> int:
    decimals = [
        len(record.state.split(".", 1)[1])
        for record in records
        if "." in record.state and _numeric(record.state) is not None
    ]
    return max(decimals) if decimals else 3


def _spike_timestamps(records: list[StateRecord], factor: float) -> set[str]:
    entity = "sensor._sanitize"
    events = detect_spikes(entity, records, spike_factor=factor)
    covered: set[str] = set()
    for event in events:
        covered.add(event.at)
        if event.until is not None:
            # The detector collapses adjacent high rows; mark every row between
            # the first and the last timestamp of the burst.
            in_burst = False
            for record in records:
                if record.ts == event.at:
                    in_burst = True
                if in_burst:
                    covered.add(record.ts)
                if record.ts == event.until:
                    break
    return covered


def _interpolate(records: list[StateRecord], spikes: set[str]) -> list[StateRecord]:
    precision = _precision([record for record in records if record.ts not in spikes])
    result: list[StateRecord] = []
    index = 0
    while index < len(records):
        record = records[index]
        if record.ts not in spikes or _numeric(record.state) is None:
            result.append(record)
            index += 1
            continue

        start = index
        while index < len(records) and records[index].ts in spikes:
            index += 1
        before = next(
            (_numeric(item.state) for item in reversed(result) if _numeric(item.state) is not None),
            None,
        )
        after = next(
            (_numeric(item.state) for item in records[index:] if _numeric(item.state) is not None),
            None,
        )
        span = index - start + 1
        for offset in range(index - start):
            if before is None or after is None:
                value = before if after is None else after
            else:
                step = (after - before) / span
                value = before + step * (offset + 1)
            original = records[start + offset]
            result.append(
                StateRecord(
                    ts=original.ts,
                    state=f"{value:.{precision}f}",
                    attributes=original.attributes,
                )
            )
        # Any non-numeric spike rows were already appended by the fallback.
    return result


def _recalibrate(
    statistics_rows: list[StatisticsRecord],
) -> tuple[list[StatisticsRecord], int]:
    rows = sorted(statistics_rows, key=lambda item: item.ts)
    if not rows:
        return rows, 0

    running = rows[0].sum if rows[0].sum is not None else 0.0
    previous_state = rows[0].state
    result = [
        StatisticsRecord(
            ts=rows[0].ts,
            mean=rows[0].mean,
            min=rows[0].min,
            max=rows[0].max,
            state=rows[0].state,
            sum=running,
        )
    ]
    changed = 0
    for row in rows[1:]:
        value = row.state if row.state is not None else row.mean
        if previous_state is not None and value is not None and value >= previous_state:
            running += value - previous_state
        # A reset (value < previous_state) adds nothing but keeps the sum
        # monotonic, so `statistics.sum` never goes backwards (I7).
        if row.sum != running:
            changed += 1
        result.append(
            StatisticsRecord(
                ts=row.ts,
                mean=row.mean,
                min=row.min,
                max=row.max,
                state=row.state,
                sum=running,
            )
        )
        if value is not None:
            previous_state = value
    return result, changed


def sanitize_snapshot(snapshot: Snapshot, options: SanitizeOptions) -> SanitizeResult:
    """Return a sanitized copy of ``snapshot`` plus change counters."""
    records = list(snapshot.states)
    statistics_rows = list(snapshot.statistics)
    short_term_rows = list(snapshot.short_term)
    removed_spikes = 0
    removed_dropouts = 0
    scaled_states = 0
    scaled_statistics = 0
    downsampled = 0

    if options.downsample_seconds and options.downsample_seconds > 0:
        records, downsampled = _downsample(records, options.downsample_seconds)

    if options.remove_spikes:
        spikes = _spike_timestamps(records, options.spike_factor)
        removed_spikes = len(spikes)
        if options.spike_replacement == "drop":
            records = [record for record in records if record.ts not in spikes]
        else:
            records = _interpolate(records, spikes)

    if options.remove_dropouts:
        before = len(records)
        records = [record for record in records if record.state not in _UNAVAILABLE]
        removed_dropouts = before - len(records)

    if options.scale is not None and options.scale != 1.0:
        factor = options.scale
        scaled: list[StateRecord] = []
        for record in records:
            value = _numeric(record.state)
            if value is None:
                scaled.append(record)
                continue
            precision = len(record.state.split(".", 1)[1]) if "." in record.state else 0
            scaled.append(
                StateRecord(
                    ts=record.ts,
                    state=f"{value * factor:.{precision}f}",
                    attributes=record.attributes,
                )
            )
            scaled_states += 1
        records = scaled

        def _scale_rows(rows: list[StatisticsRecord]) -> list[StatisticsRecord]:
            return [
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
            ]

        statistics_rows = _scale_rows(statistics_rows)
        short_term_rows = _scale_rows(short_term_rows)
        scaled_statistics = len(statistics_rows) + len(short_term_rows)

    recalibrated = 0
    if options.recalibrate_sum:
        statistics_rows, recalibrated = _recalibrate(statistics_rows)
        short_term_rows, recalibrated_short = _recalibrate(short_term_rows)
        recalibrated += recalibrated_short

    sanitized = Snapshot(
        meta=snapshot.meta,
        window=snapshot.window,
        states=tuple(records),
        statistics=tuple(statistics_rows),
        short_term=tuple(short_term_rows),
        statistics_meta=snapshot.statistics_meta,
        restore_state=snapshot.restore_state,
    )
    return SanitizeResult(
        snapshot=sanitized,
        removed_spikes=removed_spikes,
        removed_dropouts=removed_dropouts,
        scaled_states=scaled_states,
        scaled_statistics=scaled_statistics,
        recalibrated=recalibrated,
        downsampled=downsampled,
    )


def _downsample(records: list[StateRecord], interval_s: int) -> tuple[list[StateRecord], int]:
    """Aggregate states into ``interval_s`` buckets (numeric mean)."""
    from datetime import UTC, datetime

    from .snapshot import to_iso_z  # noqa: PLC0415

    buckets: dict[int, list[StateRecord]] = {}
    for record in records:
        moment = datetime.fromisoformat(record.ts.replace("Z", "+00:00"))
        key = int(moment.timestamp()) // interval_s * interval_s
        buckets.setdefault(key, []).append(record)

    result: list[StateRecord] = []
    for key in sorted(buckets):
        rows = buckets[key]
        numeric = [_numeric(row.state) for row in rows]
        values = [value for value in numeric if value is not None]
        if values:
            precision = max(
                (len(row.state.split(".", 1)[1]) for row in rows if "." in row.state),
                default=0,
            )
            state = f"{sum(values) / len(values):.{precision}f}"
        else:
            state = rows[0].state
        result.append(
            StateRecord(
                ts=to_iso_z(datetime.fromtimestamp(key, tz=UTC)),
                state=state,
                attributes=rows[0].attributes,
            )
        )
    return result, len(records) - len(result)


def infer_state_interval(records: list[StateRecord]) -> float | None:
    """Median spacing of the timeline in seconds (used by forensic gaps)."""
    if len(records) < 2:
        return None
    from .analysis import event_distance_s  # noqa: PLC0415

    deltas = [
        event_distance_s(left.ts, right.ts)
        for left, right in zip(records, records[1:], strict=False)
    ]
    positive = [delta for delta in deltas if delta > 0]
    return statistics.median(positive) if positive else None
