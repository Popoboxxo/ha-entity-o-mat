"""Phase 2: anomaly scanner used as the ground-truth consumer.

The scanner is deliberately small and deterministic: it detects the three
event classes the simulator injects (spike, dropout, counter reset).  The
scenario module compares its findings with the injected ground truth, which is
the roadmap's phase-2 exit criterion ("firmware_spike" found 100 %).
"""

from __future__ import annotations

import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from .snapshot import StateRecord

EventKind = Literal["spike", "dropout", "reset"]

_UNAVAILABLE = frozenset({"unavailable", "unknown"})
_COUNTER_STATE_CLASSES = frozenset({"total", "total_increasing"})


@dataclass(frozen=True, slots=True)
class DetectedEvent:
    kind: EventKind
    entity_id: str
    at: str
    until: str | None = None
    value: float | None = None


def _parse_ts(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed


def event_distance_s(left: str, right: str) -> float:
    """Absolute distance between two ISO-8601 timestamps in seconds."""
    return abs((_parse_ts(left) - _parse_ts(right)).total_seconds())


def _numeric(record: StateRecord) -> float | None:
    if record.state in _UNAVAILABLE:
        return None
    try:
        return float(record.state)
    except (TypeError, ValueError):
        return None


def _is_counter(records: Sequence[StateRecord]) -> bool:
    return any(
        record.attributes.get("state_class") in _COUNTER_STATE_CLASSES
        for record in records
        if isinstance(record.attributes, Mapping)
    )


def detect_spikes(
    entity_id: str,
    records: Sequence[StateRecord],
    *,
    spike_factor: float = 4.0,
) -> list[DetectedEvent]:
    """Flag values that exceed a robust median/MAD threshold."""
    pairs = [(record, value) for record in records if (value := _numeric(record)) is not None]
    if len(pairs) < 3:
        return []

    values = [value for _, value in pairs]
    median = statistics.median(values)
    deviations = [abs(value - median) for value in values]
    mad = statistics.median(deviations)
    threshold = median + max(spike_factor * 1.4826 * mad, 0.5 * abs(median), 1e-9)

    events: list[DetectedEvent] = []
    previous_flagged: int | None = None
    for index, (record, value) in enumerate(pairs):
        if value <= threshold:
            previous_flagged = None
            continue
        if previous_flagged is not None and previous_flagged == index - 1:
            last = events[-1]
            events[-1] = DetectedEvent(
                kind="spike",
                entity_id=entity_id,
                at=last.at,
                until=record.ts,
                value=max(last.value or value, value),
            )
        else:
            events.append(
                DetectedEvent(kind="spike", entity_id=entity_id, at=record.ts, value=value)
            )
        previous_flagged = index
    return events


def detect_dropouts(entity_id: str, records: Sequence[StateRecord]) -> list[DetectedEvent]:
    """Collapse consecutive ``unavailable``/``unknown`` rows into one event."""
    events: list[DetectedEvent] = []
    run_start: str | None = None
    run_end: str | None = None

    for record in records:
        if record.state in _UNAVAILABLE:
            if run_start is None:
                run_start = record.ts
            run_end = record.ts
        elif run_start is not None:
            events.append(
                DetectedEvent(kind="dropout", entity_id=entity_id, at=run_start, until=run_end)
            )
            run_start = run_end = None

    if run_start is not None:
        events.append(
            DetectedEvent(kind="dropout", entity_id=entity_id, at=run_start, until=run_end)
        )
    return events


def detect_resets(entity_id: str, records: Sequence[StateRecord]) -> list[DetectedEvent]:
    """Flag decreases in a ``total``/``total_increasing`` counter."""
    if not _is_counter(records):
        return []

    events: list[DetectedEvent] = []
    previous: tuple[StateRecord, float] | None = None
    for record in records:
        value = _numeric(record)
        if value is None:
            continue
        if previous is not None and value < previous[1]:
            events.append(
                DetectedEvent(kind="reset", entity_id=entity_id, at=record.ts, value=value)
            )
        previous = (record, value)
    return events


def scan_states(
    entity_id: str,
    records: Sequence[StateRecord],
    *,
    spike_factor: float = 4.0,
) -> tuple[DetectedEvent, ...]:
    """Run every detector and return the events sorted by time."""
    detected = [
        *detect_spikes(entity_id, records, spike_factor=spike_factor),
        *detect_dropouts(entity_id, records),
        *detect_resets(entity_id, records),
    ]
    return tuple(sorted(detected, key=lambda event: (event.at, event.kind)))


def scan_timelines(
    timelines: Mapping[str, Sequence[StateRecord]],
    *,
    spike_factor: float = 4.0,
) -> tuple[DetectedEvent, ...]:
    """Scan a whole scenario payload at once."""
    events: list[DetectedEvent] = []
    for entity_id, records in timelines.items():
        events.extend(scan_states(entity_id, records, spike_factor=spike_factor))
    return tuple(sorted(events, key=lambda event: (event.entity_id, event.at, event.kind)))


def events_as_dicts(events: Sequence[DetectedEvent]) -> list[dict[str, Any]]:
    """Serialize detections for a service response."""
    return [
        {
            "kind": event.kind,
            "entity_id": event.entity_id,
            "at": event.at,
            "until": event.until,
            "value": event.value,
        }
        for event in events
    ]
