"""Recorder adapter — the only place that knows about recorder row shapes.

Invariant I1 says: no database work outside ``async_add_executor_job()``.
This module therefore separates two concerns:

* **pure mappers** (:func:`state_record_from_row`, :func:`statistics_record_from_row`)
  turn recorder-shaped mappings into the normalized :mod:`snapshot` model and
  are fully unit-testable without Home Assistant,
* **async orchestration** (:func:`async_load_entity`) runs a caller-supplied
  :class:`RecorderReader` in the executor and never touches the session itself.

The concrete SQL/ORM reader is intentionally *not* part of this module yet:
the recorder schema differs between Home Assistant releases and the target
version is still an open question (chapter 10 of the architecture concept).
A reader implementation only has to satisfy :class:`RecorderReader`.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable

from .snapshot import (
    SnapshotMeta,
    SnapshotStatisticsMeta,
    StateRecord,
    StatisticsRecord,
    Window,
    to_iso_z,
)


@runtime_checkable
class RecorderReader(Protocol):
    """Synchronous recorder access, always executed inside the executor."""

    def fetch_states(self, entity_id: str, window: Window) -> Sequence[Mapping[str, Any]]:
        """Return ``states`` rows for ``entity_id`` inside ``window``."""

    def fetch_statistics(self, statistic_id: str, window: Window) -> Sequence[Mapping[str, Any]]:
        """Return ``statistics`` rows for ``statistic_id`` inside ``window``."""

    def fetch_statistics_meta(self, statistic_id: str) -> Mapping[str, Any] | None:
        """Return the ``statistics_meta`` row, or ``None`` when unknown."""


@dataclass(frozen=True, slots=True)
class EntityTimeline:
    """Everything the engine needs to build a snapshot for one entity."""

    entity_id: str
    states: tuple[StateRecord, ...] = ()
    statistics: tuple[StatisticsRecord, ...] = ()
    statistics_meta: tuple[SnapshotStatisticsMeta, ...] = ()
    restore_state: StateRecord | None = None


def _timestamp(row: Mapping[str, Any]) -> str:
    for key in ("last_changed_ts", "start_ts", "ts", "last_changed", "start"):
        if key in row and row[key] is not None:
            return to_iso_z(row[key])
    raise ValueError(f"row has no supported timestamp column: {sorted(row)}")


def _attributes(row: Mapping[str, Any]) -> dict[str, Any]:
    raw = row.get("attributes")
    if raw is None:
        raw = row.get("shared_attrs")
    if raw is None:
        return {}
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return {}
        return dict(parsed) if isinstance(parsed, Mapping) else {}
    if isinstance(raw, Mapping):
        return dict(raw)
    return {}


def state_record_from_row(row: Mapping[str, Any]) -> StateRecord:
    """Map one recorder ``states`` row to a normalized state record."""
    state = row.get("state")
    if state is None:
        raise ValueError("states row has no 'state' value")
    return StateRecord(ts=_timestamp(row), state=str(state), attributes=_attributes(row))


def statistics_record_from_row(row: Mapping[str, Any]) -> StatisticsRecord:
    """Map one recorder ``statistics`` row to a normalized statistics record."""

    def _float(key: str) -> float | None:
        value = row.get(key)
        return None if value is None else float(value)

    return StatisticsRecord(
        ts=_timestamp(row),
        mean=_float("mean"),
        min=_float("min"),
        max=_float("max"),
        state=_float("state"),
        sum=_float("sum"),
    )


def statistics_meta_from_row(statistic_id: str, row: Mapping[str, Any]) -> SnapshotStatisticsMeta:
    """Map one recorder ``statistics_meta`` row to the snapshot meta model."""
    return SnapshotStatisticsMeta(
        statistic_id=str(row.get("statistic_id", statistic_id)),
        unit_of_measurement=row.get("unit_of_measurement"),
        has_sum=bool(row.get("has_sum", False)),
        source=row.get("source"),
    )


def meta_from_registry_entry(entity_id: str, entry: Mapping[str, Any] | None) -> SnapshotMeta:
    """Build snapshot meta from an entity-registry-shaped mapping."""
    entry = entry or {}
    return SnapshotMeta(
        entity_id=entity_id,
        unique_id=entry.get("unique_id"),
        name=entry.get("name") or entry.get("original_name"),
        area_id=entry.get("area_id"),
        unit_of_measurement=entry.get("unit_of_measurement"),
        device_class=entry.get("device_class"),
    )


def _rows_to_states(rows: Sequence[Mapping[str, Any]], window: Window) -> tuple[StateRecord, ...]:
    records = (state_record_from_row(row) for row in rows)
    return tuple(record for record in records if window.start <= record.ts <= window.end)


def _rows_to_statistics(
    rows: Sequence[Mapping[str, Any]], window: Window
) -> tuple[StatisticsRecord, ...]:
    records = (statistics_record_from_row(row) for row in rows)
    return tuple(record for record in records if window.start <= record.ts <= window.end)


async def async_load_entity(
    hass: Any,
    reader: RecorderReader,
    *,
    entity_id: str,
    window: Window,
    statistic_id: str | None = None,
    restore_state: StateRecord | None = None,
) -> EntityTimeline:
    """Load one entity's timeline through the recorder, off the event loop.

    ``hass.async_add_executor_job`` is the only execution path (I1).  The
    reader performs the actual database access.
    """
    statistic_id = statistic_id or entity_id

    state_rows, statistic_rows, statistics_meta_row = await hass.async_add_executor_job(
        _fetch_all, reader, entity_id, statistic_id, window
    )

    statistics_meta = (
        ()
        if statistics_meta_row is None
        else (statistics_meta_from_row(statistic_id, statistics_meta_row),)
    )
    return EntityTimeline(
        entity_id=entity_id,
        states=_rows_to_states(state_rows, window),
        statistics=_rows_to_statistics(statistic_rows, window),
        statistics_meta=statistics_meta,
        restore_state=restore_state,
    )


def _fetch_all(
    reader: RecorderReader,
    entity_id: str,
    statistic_id: str,
    window: Window,
) -> tuple[
    Sequence[Mapping[str, Any]],
    Sequence[Mapping[str, Any]],
    Mapping[str, Any] | None,
]:
    """Run all reads in a single executor hop (no partial event-loop returns)."""
    return (
        reader.fetch_states(entity_id, window),
        reader.fetch_statistics(statistic_id, window),
        reader.fetch_statistics_meta(statistic_id),
    )


def recorder_epoch_to_iso(value: float) -> str:
    """Convert a recorder epoch timestamp (UTC seconds) to canonical ISO-8601."""
    return to_iso_z(datetime.fromtimestamp(value, tz=UTC))
