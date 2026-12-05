"""Recorder writer for restore operations, with a reversible receipt.

Phase 1 shipped ``restore`` as plan-only.  This module adds the actual write
path against the Home Assistant 2026.11 recorder schema.  Every write is
recorded in a :class:`RestoreReceipt`, so :func:`undo_restore` can remove
exactly the rows a restore created (invariant I2: every mutation is undoable).

Safety rules:

* the writer is synchronous and must run inside ``async_add_executor_job`` (I1),
* the service layer only calls it when the caller passed ``confirm_write=true``
  and ``dry_run=false``,
* a restore into an entity that already owns statistics inside the window is
  refused instead of silently merging (conflict strategies are a later phase),
* ``undo`` deletes only rows listed in the receipt, never a range by timestamp.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from .snapshot import Snapshot, StateRecord, to_iso_z

_RECEIPT_VERSION = 1
_DEFAULT_STATISTICS_INTERVAL = timedelta(hours=1)

# Serialises the read-check-write section: the conflict guard and the insert
# must not interleave between two executor threads, otherwise both can see an
# empty window and write twice (TOCTOU). Process-local is sufficient — the
# recorder DB is written through one HA process.
_WRITE_LOCK = threading.Lock()


class RestoreConflictError(RuntimeError):
    """Raised when the target already has data for the restored window."""


@dataclass(frozen=True, slots=True)
class RestoreReceipt:
    """Exact inventory of the rows a restore inserted."""

    receipt_id: str
    entity_id: str
    snapshot_id: str
    applied_at: str
    state_row_ids: tuple[int, ...] = ()
    attribute_row_ids: tuple[int, ...] = ()
    statistics_row_ids: tuple[int, ...] = ()
    states_meta_id: int | None = None
    states_meta_created: bool = False
    statistics_meta_id: int | None = None
    statistics_meta_created: bool = False
    restored_state: bool = False
    warnings: tuple[str, ...] = field(default_factory=tuple)

    def as_dict(self) -> dict[str, Any]:
        return {
            "version": _RECEIPT_VERSION,
            "receipt_id": self.receipt_id,
            "entity_id": self.entity_id,
            "snapshot_id": self.snapshot_id,
            "applied_at": self.applied_at,
            "state_row_ids": list(self.state_row_ids),
            "attribute_row_ids": list(self.attribute_row_ids),
            "statistics_row_ids": list(self.statistics_row_ids),
            "states_meta_id": self.states_meta_id,
            "states_meta_created": self.states_meta_created,
            "statistics_meta_id": self.statistics_meta_id,
            "statistics_meta_created": self.statistics_meta_created,
            "restored_state": self.restored_state,
            "warnings": list(self.warnings),
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> RestoreReceipt:
        return cls(
            receipt_id=payload["receipt_id"],
            entity_id=payload["entity_id"],
            snapshot_id=payload["snapshot_id"],
            applied_at=payload["applied_at"],
            state_row_ids=tuple(payload.get("state_row_ids", ())),
            attribute_row_ids=tuple(payload.get("attribute_row_ids", ())),
            statistics_row_ids=tuple(payload.get("statistics_row_ids", ())),
            states_meta_id=payload.get("states_meta_id"),
            states_meta_created=bool(payload.get("states_meta_created", False)),
            statistics_meta_id=payload.get("statistics_meta_id"),
            statistics_meta_created=bool(payload.get("statistics_meta_created", False)),
            restored_state=bool(payload.get("restored_state", False)),
            warnings=tuple(payload.get("warnings", ())),
        )


@dataclass(frozen=True, slots=True)
class UndoResult:
    receipt_id: str
    deleted_states: int
    deleted_attributes: int
    deleted_statistics: int
    removed_states_meta: bool
    removed_statistics_meta: bool


def _epoch(value: str) -> float:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.timestamp()


def _attributes_payload(record: StateRecord) -> str:
    return json.dumps(
        dict(record.attributes),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _models() -> tuple[Any, Any, Any, Any, Any]:
    from homeassistant.components.recorder.db_schema import (  # noqa: PLC0415
        StateAttributes,
        States,
        StatesMeta,
        Statistics,
        StatisticsMeta,
    )

    return States, StateAttributes, StatesMeta, Statistics, StatisticsMeta


def _session(hass: Any) -> Any:
    from homeassistant.helpers.recorder import session_scope  # noqa: PLC0415

    return session_scope(hass=hass)


def _make_receipt_id(entity_id: str, snapshot_id: str) -> str:
    stamp = datetime.now(tz=UTC).strftime("%Y%m%dT%H%M%S%f")
    return f"rst_{entity_id.replace('.', '_')}_{stamp}_{snapshot_id[:8]}"


def apply_snapshot(
    hass: Any,
    snapshot: Snapshot,
    entity_id: str | None = None,
    restore_state: bool = True,
) -> RestoreReceipt:
    """Write a snapshot's states and statistics for ``entity_id``.

    Must run in the executor.  Raises :class:`RestoreConflictError` when the
    target already owns **states or statistics** inside the snapshot window —
    a restore never merges into existing rows, it only writes into a free
    window (conflict strategies are a later phase).
    """
    from sqlalchemy import func, select  # noqa: PLC0415

    States, StateAttributes, StatesMeta, Statistics, StatisticsMeta = _models()
    target = entity_id or snapshot.entity_id
    statistic_id = target
    start_ts = _epoch(snapshot.window.start)
    end_ts = _epoch(snapshot.window.end)
    now_ts = datetime.now(tz=UTC).timestamp()

    state_ids: list[int] = []
    attribute_ids: list[int] = []
    statistics_ids: list[int] = []

    with _WRITE_LOCK, _session(hass) as session:
        states_meta = session.execute(
            select(StatesMeta).where(StatesMeta.entity_id == target)
        ).scalar_one_or_none()
        states_meta_created = states_meta is None
        if states_meta is None:
            states_meta = StatesMeta(entity_id=target)
            session.add(states_meta)
            session.flush()

        # A target that already owns state rows inside the window is refused:
        # appending would silently duplicate the timeline (the copy would then
        # no longer be diff-identical to the source, and undo could only remove
        # the rows it wrote). This guard used to cover statistics only, so a
        # states-only snapshot duplicated freely.
        if snapshot.states and not states_meta_created:
            existing_states = session.execute(
                select(func.count())
                .select_from(States)
                .where(
                    States.metadata_id == states_meta.metadata_id,
                    States.last_updated_ts >= start_ts,
                    States.last_updated_ts <= end_ts,
                )
            ).scalar_one()
            if existing_states:
                raise RestoreConflictError(
                    f"{target} already has {existing_states} state rows in "
                    f"{snapshot.window.start}..{snapshot.window.end}; "
                    "choose another target entity or a window without data"
                )

        statistics_meta = session.execute(
            select(StatisticsMeta).where(StatisticsMeta.statistic_id == statistic_id)
        ).scalar_one_or_none()

        if statistics_meta is not None and snapshot.statistics:
            existing = session.execute(
                select(func.count())
                .select_from(Statistics)
                .where(
                    Statistics.metadata_id == statistics_meta.id,
                    Statistics.start_ts >= start_ts,
                    Statistics.start_ts <= end_ts,
                )
            ).scalar_one()
            if existing:
                raise RestoreConflictError(
                    f"{statistic_id} already has {existing} statistics rows in "
                    f"{snapshot.window.start}..{snapshot.window.end}; "
                    "choose another target entity or a window without data"
                )

        statistics_meta_created = False
        if snapshot.statistics and statistics_meta is None:
            statistics_meta = _create_statistics_meta(session, snapshot, statistic_id)
            session.flush()
            statistics_meta_created = True

        states_meta_id = states_meta.metadata_id
        statistics_meta_id = None if statistics_meta is None else statistics_meta.id

        attribute_cache: dict[str, int] = {}
        for record in snapshot.states:
            payload = _attributes_payload(record)
            attributes_id = attribute_cache.get(payload)
            if attributes_id is None:
                attribute = StateAttributes(shared_attrs=payload, hash=None)
                session.add(attribute)
                session.flush()
                attributes_id = attribute.attributes_id
                attribute_cache[payload] = attributes_id
                attribute_ids.append(attributes_id)

            moment = _epoch(record.ts)
            row = States(
                state=record.state,
                metadata_id=states_meta.metadata_id,
                attributes_id=attributes_id,
                last_updated_ts=moment,
                last_changed_ts=moment,
                last_reported_ts=None,
                origin_idx=0,
            )
            session.add(row)
            session.flush()
            state_ids.append(row.state_id)

        if statistics_meta is not None:
            for statistic in snapshot.statistics:
                row = Statistics(
                    metadata_id=statistics_meta.id,
                    created_ts=now_ts,
                    start_ts=_epoch(statistic.ts),
                    mean=statistic.mean,
                    min=statistic.min,
                    max=statistic.max,
                    state=statistic.state,
                    sum=statistic.sum,
                )
                session.add(row)
                session.flush()
                statistics_ids.append(row.id)

    restored_state = False
    warnings: list[str] = []
    if restore_state and snapshot.restore_state is not None:
        try:
            hass.states.async_set(
                target,
                snapshot.restore_state.state,
                dict(snapshot.restore_state.attributes),
                force_update=True,
            )
            restored_state = True
        except Exception as err:  # pragma: no cover - defensive, HA runtime only
            warnings.append(f"could not set state machine value: {err}")

    if snapshot.restore_state is None:
        warnings.append("snapshot has no restore state; state machine untouched")

    return RestoreReceipt(
        receipt_id=_make_receipt_id(target, snapshot_hash_of(snapshot)),
        entity_id=target,
        snapshot_id=snapshot_hash_of(snapshot),
        applied_at=to_iso_z(datetime.now(tz=UTC)),
        state_row_ids=tuple(state_ids),
        attribute_row_ids=tuple(attribute_ids),
        statistics_row_ids=tuple(statistics_ids),
        states_meta_id=states_meta_id,
        states_meta_created=states_meta_created,
        statistics_meta_id=statistics_meta_id,
        statistics_meta_created=statistics_meta_created,
        restored_state=restored_state,
        warnings=tuple(warnings),
    )


def _create_statistics_meta(session: Any, snapshot: Snapshot, statistic_id: str) -> Any:
    from homeassistant.components.recorder.models import StatisticMeanType  # noqa: PLC0415

    _, _, _, _, StatisticsMeta = _models()
    meta = snapshot.statistics_meta[0] if snapshot.statistics_meta else None
    has_mean = any(row.mean is not None for row in snapshot.statistics)
    meta_row = StatisticsMeta(
        statistic_id=statistic_id,
        source=None,
        unit_of_measurement=None if meta is None else meta.unit_of_measurement,
        has_mean=has_mean,
        has_sum=False if meta is None else meta.has_sum,
        name=None,
        mean_type=(StatisticMeanType.ARITHMETIC if has_mean else StatisticMeanType.NONE),
    )
    session.add(meta_row)
    return meta_row


def undo_restore(hass: Any, receipt: RestoreReceipt) -> UndoResult:
    """Delete exactly the rows a restore created.

    Must run in the executor.  Metadata rows are only removed when they were
    created by the restore *and* are no longer referenced by other rows.
    """
    from sqlalchemy import delete, func, select  # noqa: PLC0415

    States, StateAttributes, StatesMeta, Statistics, StatisticsMeta = _models()

    with _session(hass) as session:
        deleted_states = 0
        if receipt.state_row_ids:
            result = session.execute(
                delete(States).where(States.state_id.in_(receipt.state_row_ids))
            )
            deleted_states = result.rowcount or 0

        deleted_attributes = 0
        if receipt.attribute_row_ids:
            result = session.execute(
                delete(StateAttributes).where(
                    StateAttributes.attributes_id.in_(receipt.attribute_row_ids)
                )
            )
            deleted_attributes = result.rowcount or 0

        deleted_statistics = 0
        if receipt.statistics_row_ids:
            result = session.execute(
                delete(Statistics).where(Statistics.id.in_(receipt.statistics_row_ids))
            )
            deleted_statistics = result.rowcount or 0

        removed_states_meta = False
        if receipt.states_meta_created and receipt.states_meta_id is not None:
            references = session.execute(
                select(func.count())
                .select_from(States)
                .where(States.metadata_id == receipt.states_meta_id)
            ).scalar_one()
            if not references:
                result = session.execute(
                    delete(StatesMeta).where(StatesMeta.metadata_id == receipt.states_meta_id)
                )
                # Report only a row this call actually removed: a repeated undo
                # finds the metadata already gone and must not claim it deleted
                # something.
                removed_states_meta = (result.rowcount or 0) > 0

        removed_statistics_meta = False
        if receipt.statistics_meta_created and receipt.statistics_meta_id is not None:
            references = session.execute(
                select(func.count())
                .select_from(Statistics)
                .where(Statistics.metadata_id == receipt.statistics_meta_id)
            ).scalar_one()
            if not references:
                result = session.execute(
                    delete(StatisticsMeta).where(StatisticsMeta.id == receipt.statistics_meta_id)
                )
                removed_statistics_meta = (result.rowcount or 0) > 0

    if receipt.restored_state:
        try:
            hass.states.async_remove(receipt.entity_id)
        except Exception:  # pragma: no cover - defensive, HA runtime only
            pass

    return UndoResult(
        receipt_id=receipt.receipt_id,
        deleted_states=deleted_states,
        deleted_attributes=deleted_attributes,
        deleted_statistics=deleted_statistics,
        removed_states_meta=removed_states_meta,
        removed_statistics_meta=removed_statistics_meta,
    )


def snapshot_hash_of(snapshot: Snapshot) -> str:
    """Content hash without importing the hash function into the call sites."""
    from .snapshot import snapshot_hash  # noqa: PLC0415

    return snapshot_hash(snapshot)
