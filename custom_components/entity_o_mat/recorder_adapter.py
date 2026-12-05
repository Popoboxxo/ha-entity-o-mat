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
    short_term: tuple[StatisticsRecord, ...] = ()
    statistics_meta: tuple[SnapshotStatisticsMeta, ...] = ()
    restore_state: StateRecord | None = None


def _timestamp(row: Mapping[str, Any]) -> str:
    for key in (
        "last_updated_ts",
        "last_changed_ts",
        "start_ts",
        "ts",
        "last_updated",
        "last_changed",
        "start",
    ):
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
        mean_weight=_float("mean_weight"),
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
    labels = entry.get("labels") or ()
    if isinstance(labels, str):
        labels = (labels,)
    return SnapshotMeta(
        entity_id=entity_id,
        unique_id=entry.get("unique_id"),
        name=entry.get("name") or entry.get("original_name"),
        area_id=entry.get("area_id"),
        unit_of_measurement=entry.get("unit_of_measurement"),
        device_class=entry.get("device_class"),
        state_class=entry.get("state_class"),
        original_name=entry.get("original_name"),
        icon=entry.get("icon"),
        device_id=entry.get("device_id"),
        entity_category=entry.get("entity_category"),
        disabled_by=entry.get("disabled_by"),
        hidden_by=entry.get("hidden_by"),
        platform=entry.get("platform"),
        config_entry_id=entry.get("config_entry_id"),
        labels=tuple(sorted(str(label) for label in labels)),
        capabilities=dict(entry.get("capabilities") or {}),
    )


def _rows_to_states(rows: Sequence[Mapping[str, Any]], window: Window) -> tuple[StateRecord, ...]:
    records = (state_record_from_row(row) for row in rows)
    return tuple(record for record in records if window.start <= record.ts <= window.end)


def _rows_to_statistics(
    rows: Sequence[Mapping[str, Any]], window: Window
) -> tuple[StatisticsRecord, ...]:
    records = (statistics_record_from_row(row) for row in rows)
    return tuple(record for record in records if window.start <= record.ts <= window.end)


def recorder_executor(hass: Any) -> Any:
    """Return the recorder's DB executor when available (preferred by HA).

    Home Assistant's recorder pool warns (and opens a slower extra connection)
    when SQLAlchemy is used from an arbitrary executor thread.  The recorder's
    own executor keeps the work on its dedicated DB thread.
    """
    try:
        from homeassistant.components.recorder import (  # noqa: PLC0415
            get_instance,
        )

        return get_instance(hass).async_add_executor_job
    except Exception:  # recorder not set up (or HA-free tests)
        return hass.async_add_executor_job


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

    ``recorder_executor(hass)`` keeps the DB work on the recorder's dedicated
    executor thread (I1); the HA-free tests fall back to ``hass``'s executor.
    """
    statistic_id = statistic_id or entity_id

    (
        state_rows,
        statistic_rows,
        short_term_rows,
        statistics_meta_row,
    ) = await recorder_executor(hass)(_fetch_all, reader, entity_id, statistic_id, window)

    statistics_meta = (
        ()
        if statistics_meta_row is None
        else (statistics_meta_from_row(statistic_id, statistics_meta_row),)
    )
    return EntityTimeline(
        entity_id=entity_id,
        states=_rows_to_states(state_rows, window),
        statistics=_rows_to_statistics(statistic_rows, window),
        short_term=_rows_to_statistics(short_term_rows, window),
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
    Sequence[Mapping[str, Any]],
    Mapping[str, Any] | None,
]:
    """Run all reads in a single executor hop (no partial event-loop returns)."""
    return (
        reader.fetch_states(entity_id, window),
        reader.fetch_statistics(statistic_id, window),
        reader.fetch_short_term(statistic_id, window),
        reader.fetch_statistics_meta(statistic_id),
    )


def recorder_epoch_to_iso(value: float) -> str:
    """Convert a recorder epoch timestamp (UTC seconds) to canonical ISO-8601."""
    return to_iso_z(datetime.fromtimestamp(value, tz=UTC))


def _window_epochs(window: Window) -> tuple[float, float]:
    start = datetime.fromisoformat(window.start.replace("Z", "+00:00"))
    end = datetime.fromisoformat(window.end.replace("Z", "+00:00"))
    return start.timestamp(), end.timestamp()


class SqliteRecorderReader:
    """Concrete reader against the Home Assistant 2026.11 recorder schema.

    All imports of Home Assistant and SQLAlchemy happen lazily so the module
    stays importable in the HA-free unit-test environment.  Every method is
    synchronous and must be called from inside ``async_add_executor_job``
    (invariant I1); :func:`async_load_entity` is the supported entry point.
    """

    def __init__(self, hass: Any) -> None:
        self._hass = hass

    @staticmethod
    def _models() -> tuple[Any, Any, Any, Any, Any]:
        from homeassistant.components.recorder.db_schema import (  # noqa: PLC0415
            StateAttributes,
            States,
            StatesMeta,
            Statistics,
            StatisticsMeta,
        )

        return States, StateAttributes, StatesMeta, Statistics, StatisticsMeta

    def _session(self) -> Any:
        from homeassistant.helpers.recorder import session_scope  # noqa: PLC0415

        return session_scope(hass=self._hass, read_only=True)

    def fetch_states(self, entity_id: str, window: Window) -> Sequence[Mapping[str, Any]]:
        from sqlalchemy import select  # noqa: PLC0415

        States, StateAttributes, StatesMeta, _, _ = self._models()
        start_ts, end_ts = _window_epochs(window)
        stmt = (
            select(
                States.state,
                States.last_updated_ts,
                States.last_changed_ts,
                StateAttributes.shared_attrs,
            )
            .join(StatesMeta, States.metadata_id == StatesMeta.metadata_id)
            .outerjoin(StateAttributes, States.attributes_id == StateAttributes.attributes_id)
            .where(
                StatesMeta.entity_id == entity_id,
                States.last_updated_ts >= start_ts,
                States.last_updated_ts <= end_ts,
            )
            .order_by(States.last_updated_ts)
        )
        with self._session() as session:
            return [dict(row._mapping) for row in session.execute(stmt)]

    def fetch_statistics(self, statistic_id: str, window: Window) -> Sequence[Mapping[str, Any]]:
        from sqlalchemy import select  # noqa: PLC0415

        _, _, _, Statistics, StatisticsMeta = self._models()
        start_ts, end_ts = _window_epochs(window)
        stmt = (
            select(
                Statistics.start_ts,
                Statistics.mean,
                Statistics.min,
                Statistics.max,
                Statistics.state,
                Statistics.sum,
                Statistics.mean_weight,
            )
            .join(StatisticsMeta, Statistics.metadata_id == StatisticsMeta.id)
            .where(
                StatisticsMeta.statistic_id == statistic_id,
                Statistics.start_ts >= start_ts,
                Statistics.start_ts <= end_ts,
            )
            .order_by(Statistics.start_ts)
        )
        with self._session() as session:
            return [dict(row._mapping) for row in session.execute(stmt)]

    def fetch_short_term(self, statistic_id: str, window: Window) -> Sequence[Mapping[str, Any]]:
        from sqlalchemy import select  # noqa: PLC0415

        _, _, _, _, StatisticsMeta = self._models()
        from homeassistant.components.recorder.db_schema import (  # noqa: PLC0415
            StatisticsShortTerm,
        )

        start_ts, end_ts = _window_epochs(window)
        stmt = (
            select(
                StatisticsShortTerm.start_ts,
                StatisticsShortTerm.mean,
                StatisticsShortTerm.min,
                StatisticsShortTerm.max,
                StatisticsShortTerm.state,
                StatisticsShortTerm.sum,
                StatisticsShortTerm.mean_weight,
            )
            .join(
                StatisticsMeta,
                StatisticsShortTerm.metadata_id == StatisticsMeta.id,
            )
            .where(
                StatisticsMeta.statistic_id == statistic_id,
                StatisticsShortTerm.start_ts >= start_ts,
                StatisticsShortTerm.start_ts <= end_ts,
            )
            .order_by(StatisticsShortTerm.start_ts)
        )
        with self._session() as session:
            return [dict(row._mapping) for row in session.execute(stmt)]

    def fetch_footprint(self, entity_id: str, statistic_id: str | None = None) -> dict[str, Any]:
        """Exact-ish database footprint (rows and attribute bytes)."""
        from sqlalchemy import func, select  # noqa: PLC0415

        States, StateAttributes, StatesMeta, Statistics, StatisticsMeta = self._models()
        statistic_id = statistic_id or entity_id
        with self._session() as session:
            states_meta_id = session.execute(
                select(StatesMeta.metadata_id).where(StatesMeta.entity_id == entity_id)
            ).scalar_one_or_none()
            state_count = 0
            attribute_bytes = 0
            if states_meta_id is not None:
                state_count = session.execute(
                    select(func.count())
                    .select_from(States)
                    .where(States.metadata_id == states_meta_id)
                ).scalar_one()
                attribute_bytes = session.execute(
                    select(func.coalesce(func.sum(func.length(StateAttributes.shared_attrs)), 0))
                    .select_from(States)
                    .join(
                        StateAttributes,
                        States.attributes_id == StateAttributes.attributes_id,
                    )
                    .where(States.metadata_id == states_meta_id)
                ).scalar_one()
            statistics_meta_id = session.execute(
                select(StatisticsMeta.id).where(StatisticsMeta.statistic_id == statistic_id)
            ).scalar_one_or_none()
            statistics_count = 0
            short_term_count = 0
            if statistics_meta_id is not None:
                statistics_count = session.execute(
                    select(func.count())
                    .select_from(Statistics)
                    .where(Statistics.metadata_id == statistics_meta_id)
                ).scalar_one()
                from homeassistant.components.recorder.db_schema import (  # noqa: PLC0415
                    StatisticsShortTerm,
                )

                short_term_count = session.execute(
                    select(func.count())
                    .select_from(StatisticsShortTerm)
                    .where(StatisticsShortTerm.metadata_id == statistics_meta_id)
                ).scalar_one()
        return {
            "states": int(state_count),
            "state_attribute_bytes": int(attribute_bytes or 0),
            "statistics": int(statistics_count),
            "statistics_short_term": int(short_term_count),
        }

    def fetch_statistics_meta(self, statistic_id: str) -> Mapping[str, Any] | None:
        from sqlalchemy import select  # noqa: PLC0415

        _, _, _, _, StatisticsMeta = self._models()
        stmt = select(
            StatisticsMeta.statistic_id,
            StatisticsMeta.unit_of_measurement,
            StatisticsMeta.has_sum,
            StatisticsMeta.source,
        ).where(StatisticsMeta.statistic_id == statistic_id)
        with self._session() as session:
            row = session.execute(stmt).first()
            return None if row is None else dict(row._mapping)


def read_restore_state(hass: Any, entity_id: str) -> StateRecord | None:
    """Read the restored state (``.storage/core.restore_state``) in memory.

    ``RestoreStateData`` is an in-memory cache, so this needs no executor hop
    and performs no database access.
    """
    from homeassistant.helpers.restore_state import (  # noqa: PLC0415
        async_get as async_get_restore_state,
    )

    stored = async_get_restore_state(hass).async_get_stored_state(entity_id)
    if stored is None:
        return None
    state = stored.state
    return StateRecord(
        ts=to_iso_z(state.last_updated),
        state=state.state,
        attributes=dict(state.attributes),
    )


def read_entity_meta(hass: Any, entity_id: str) -> SnapshotMeta:
    """Build snapshot meta from the entity registry plus the live state."""
    from homeassistant.helpers import entity_registry as er  # noqa: PLC0415

    entry = er.async_get(hass).async_get(entity_id)
    state = hass.states.get(entity_id)
    attributes = dict(state.attributes) if state is not None else {}
    payload: dict[str, Any] = {
        "unique_id": getattr(entry, "unique_id", None),
        "original_name": getattr(entry, "original_name", None),
        "name": getattr(entry, "name", None),
        "area_id": getattr(entry, "area_id", None),
        "unit_of_measurement": attributes.get("unit_of_measurement"),
        "device_class": attributes.get("device_class"),
        "state_class": attributes.get("state_class"),
        "icon": getattr(entry, "icon", None),
        "device_id": getattr(entry, "device_id", None),
        "entity_category": getattr(entry, "entity_category", None),
        "disabled_by": getattr(entry, "disabled_by", None),
        "hidden_by": getattr(entry, "hidden_by", None),
        "platform": getattr(entry, "platform", None),
        "config_entry_id": getattr(entry, "config_entry_id", None),
        "labels": tuple(getattr(entry, "labels", ()) or ()),
        "capabilities": dict(getattr(entry, "capabilities", {}) or {}),
    }
    return meta_from_registry_entry(entity_id, payload)
