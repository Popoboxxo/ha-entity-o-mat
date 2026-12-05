"""Recorder writer for restore, splice and sanitize operations.

Every write produces a :class:`RestoreReceipt`.  The receipt is the undo
ledger: it tracks the rows that were inserted *and* — for replace operations —
the exact rows that were removed, so :func:`undo_restore` can rebuild the
previous state (invariant I2).

Safety rules:

* all functions are synchronous and must run on the recorder's DB executor (I1),
* the read-check-write section is serialised with a process lock,
* ``apply_snapshot`` refuses to write into a populated window,
* ``apply_replace`` is explicit about replacing a window and captures every
  deleted row first,
* ``undo`` deletes only rows listed in the receipt and re-inserts the captured
  rows; it never works on a timestamp range.
"""

from __future__ import annotations

import json
import threading
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from .snapshot import Snapshot, StateRecord, to_iso_z

_RECEIPT_VERSION = 2

# Serialises the read-check-write section: the conflict guard and the insert
# must not interleave between two executor threads, otherwise both can see an
# empty window and write twice (TOCTOU). Process-local is sufficient — the
# recorder DB is written through one HA process.
_WRITE_LOCK = threading.Lock()


class RestoreConflictError(RuntimeError):
    """Raised when the target already has data for the restored window."""


@dataclass(frozen=True, slots=True)
class RestoreReceipt:
    """Exact inventory of the rows a write inserted and removed."""

    receipt_id: str
    entity_id: str
    snapshot_id: str
    applied_at: str
    mode: str = "insert"
    state_row_ids: tuple[int, ...] = ()
    attribute_row_ids: tuple[int, ...] = ()
    statistics_row_ids: tuple[int, ...] = ()
    short_term_row_ids: tuple[int, ...] = ()
    states_meta_id: int | None = None
    states_meta_created: bool = False
    statistics_meta_id: int | None = None
    statistics_meta_created: bool = False
    restored_state: bool = False
    registry_entity_id: str | None = None
    registry_created: bool = False
    removed_states: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    removed_statistics: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    removed_short_term: tuple[dict[str, Any], ...] = field(default_factory=tuple)
    sum_shift: float = 0.0
    sum_shift_from_ts: str | None = None
    warnings: tuple[str, ...] = field(default_factory=tuple)

    def as_dict(self) -> dict[str, Any]:
        return {
            "version": _RECEIPT_VERSION,
            "receipt_id": self.receipt_id,
            "entity_id": self.entity_id,
            "snapshot_id": self.snapshot_id,
            "applied_at": self.applied_at,
            "mode": self.mode,
            "state_row_ids": list(self.state_row_ids),
            "attribute_row_ids": list(self.attribute_row_ids),
            "statistics_row_ids": list(self.statistics_row_ids),
            "short_term_row_ids": list(self.short_term_row_ids),
            "states_meta_id": self.states_meta_id,
            "states_meta_created": self.states_meta_created,
            "statistics_meta_id": self.statistics_meta_id,
            "statistics_meta_created": self.statistics_meta_created,
            "restored_state": self.restored_state,
            "registry_entity_id": self.registry_entity_id,
            "registry_created": self.registry_created,
            "removed_states": list(self.removed_states),
            "removed_statistics": list(self.removed_statistics),
            "removed_short_term": list(self.removed_short_term),
            "sum_shift": self.sum_shift,
            "sum_shift_from_ts": self.sum_shift_from_ts,
            "warnings": list(self.warnings),
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> RestoreReceipt:
        return cls(
            receipt_id=payload["receipt_id"],
            entity_id=payload["entity_id"],
            snapshot_id=payload["snapshot_id"],
            applied_at=payload["applied_at"],
            mode=payload.get("mode", "insert"),
            state_row_ids=tuple(payload.get("state_row_ids", ())),
            attribute_row_ids=tuple(payload.get("attribute_row_ids", ())),
            statistics_row_ids=tuple(payload.get("statistics_row_ids", ())),
            short_term_row_ids=tuple(payload.get("short_term_row_ids", ())),
            states_meta_id=payload.get("states_meta_id"),
            states_meta_created=bool(payload.get("states_meta_created", False)),
            statistics_meta_id=payload.get("statistics_meta_id"),
            statistics_meta_created=bool(payload.get("statistics_meta_created", False)),
            restored_state=bool(payload.get("restored_state", False)),
            registry_entity_id=payload.get("registry_entity_id"),
            registry_created=bool(payload.get("registry_created", False)),
            removed_states=tuple(payload.get("removed_states", ())),
            removed_statistics=tuple(payload.get("removed_statistics", ())),
            removed_short_term=tuple(payload.get("removed_short_term", ())),
            sum_shift=float(payload.get("sum_shift", 0.0) or 0.0),
            sum_shift_from_ts=payload.get("sum_shift_from_ts"),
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
    restored_states: int = 0
    restored_statistics: int = 0
    removed_registry_entry: bool = False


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


def _attributes_from_db(shared_attrs: str | None) -> dict[str, Any]:
    if not shared_attrs:
        return {}
    try:
        parsed = json.loads(shared_attrs)
    except json.JSONDecodeError:
        return {}
    return dict(parsed) if isinstance(parsed, dict) else {}


def _models() -> tuple[Any, Any, Any, Any, Any]:
    from homeassistant.components.recorder.db_schema import (  # noqa: PLC0415
        StateAttributes,
        States,
        StatesMeta,
        Statistics,
        StatisticsMeta,
    )

    return States, StateAttributes, StatesMeta, Statistics, StatisticsMeta


def _short_term_model() -> Any:
    from homeassistant.components.recorder.db_schema import (  # noqa: PLC0415
        StatisticsShortTerm,
    )

    return StatisticsShortTerm


def _session(hass: Any) -> Any:
    from homeassistant.helpers.recorder import session_scope  # noqa: PLC0415

    return session_scope(hass=hass)


def _make_receipt_id(entity_id: str, snapshot_id: str) -> str:
    stamp = datetime.now(tz=UTC).strftime("%Y%m%dT%H%M%S%f")
    return f"rst_{entity_id.replace('.', '_')}_{stamp}_{snapshot_id[:8]}"


def _get_or_create_states_meta(session: Any, entity_id: str) -> tuple[Any, bool]:
    from sqlalchemy import select  # noqa: PLC0415

    _, _, StatesMeta, _, _ = _models()
    row = session.execute(
        select(StatesMeta).where(StatesMeta.entity_id == entity_id)
    ).scalar_one_or_none()
    if row is not None:
        return row, False
    row = StatesMeta(entity_id=entity_id)
    session.add(row)
    session.flush()
    return row, True


def _get_or_create_statistics_meta(
    session: Any, snapshot: Snapshot, statistic_id: str
) -> tuple[Any, bool]:
    from sqlalchemy import select  # noqa: PLC0415

    _, _, _, _, StatisticsMeta = _models()
    row = session.execute(
        select(StatisticsMeta).where(StatisticsMeta.statistic_id == statistic_id)
    ).scalar_one_or_none()
    if row is not None:
        return row, False
    row = _create_statistics_meta(session, snapshot, statistic_id)
    session.flush()
    return row, True


def _create_statistics_meta(session: Any, snapshot: Snapshot, statistic_id: str) -> Any:
    from homeassistant.components.recorder.models import StatisticMeanType  # noqa: PLC0415

    _, _, _, _, StatisticsMeta = _models()
    meta = snapshot.statistics_meta[0] if snapshot.statistics_meta else None
    has_mean = any(row.mean is not None for row in snapshot.statistics) or any(
        row.mean is not None for row in snapshot.short_term
    )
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


def _insert_snapshot_rows(
    session: Any,
    snapshot: Snapshot,
    states_meta_id: int,
    statistics_meta_id: int | None,
) -> tuple[list[int], list[int], list[int]]:
    """Insert the normalized rows; returns (state_ids, attr_ids, stat_ids)."""
    States, StateAttributes, _, Statistics, _ = _models()
    StatisticsShortTerm = _short_term_model()
    now_ts = datetime.now(tz=UTC).timestamp()
    state_ids: list[int] = []
    attribute_ids: list[int] = []
    statistics_ids: list[int] = []
    short_term_ids: list[int] = []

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
            metadata_id=states_meta_id,
            attributes_id=attributes_id,
            last_updated_ts=moment,
            last_changed_ts=moment,
            last_reported_ts=None,
            origin_idx=0,
        )
        session.add(row)
        session.flush()
        state_ids.append(row.state_id)

    if statistics_meta_id is not None:
        for statistic in snapshot.statistics:
            row = Statistics(
                metadata_id=statistics_meta_id,
                created_ts=now_ts,
                start_ts=_epoch(statistic.ts),
                mean=statistic.mean,
                min=statistic.min,
                max=statistic.max,
                state=statistic.state,
                sum=statistic.sum,
                mean_weight=statistic.mean_weight,
            )
            session.add(row)
            session.flush()
            statistics_ids.append(row.id)
        for statistic in snapshot.short_term:
            row = StatisticsShortTerm(
                metadata_id=statistics_meta_id,
                created_ts=now_ts,
                start_ts=_epoch(statistic.ts),
                mean=statistic.mean,
                min=statistic.min,
                max=statistic.max,
                state=statistic.state,
                sum=statistic.sum,
                mean_weight=statistic.mean_weight,
            )
            session.add(row)
            session.flush()
            short_term_ids.append(row.id)

    return state_ids, attribute_ids, statistics_ids, short_term_ids


def apply_snapshot(
    hass: Any,
    snapshot: Snapshot,
    entity_id: str | None = None,
    restore_state: bool = True,
) -> RestoreReceipt:
    """Insert a snapshot into an empty window (never merge into existing rows)."""
    from sqlalchemy import func, select  # noqa: PLC0415

    States, _, _, Statistics, _ = _models()
    target = entity_id or snapshot.entity_id
    start_ts = _epoch(snapshot.window.start)
    end_ts = _epoch(snapshot.window.end)

    with _WRITE_LOCK, _session(hass) as session:
        states_meta, states_meta_created = _get_or_create_states_meta(session, target)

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

        statistics_meta: Any = None
        statistics_meta_created = False
        if snapshot.statistics or snapshot.short_term:
            statistics_meta, statistics_meta_created = _get_or_create_statistics_meta(
                session, snapshot, target
            )
            StatisticsShortTerm = _short_term_model()
            existing = session.execute(
                select(func.count())
                .select_from(Statistics)
                .where(
                    Statistics.metadata_id == statistics_meta.id,
                    Statistics.start_ts >= start_ts,
                    Statistics.start_ts <= end_ts,
                )
            ).scalar_one()
            existing += session.execute(
                select(func.count())
                .select_from(StatisticsShortTerm)
                .where(
                    StatisticsShortTerm.metadata_id == statistics_meta.id,
                    StatisticsShortTerm.start_ts >= start_ts,
                    StatisticsShortTerm.start_ts <= end_ts,
                )
            ).scalar_one()
            if existing:
                raise RestoreConflictError(
                    f"{target} already has {existing} statistics rows in "
                    f"{snapshot.window.start}..{snapshot.window.end}; "
                    "choose another target entity or a window without data"
                )

        (
            state_ids,
            attribute_ids,
            statistics_ids,
            short_term_ids,
        ) = _insert_snapshot_rows(
            session,
            snapshot,
            states_meta.metadata_id,
            None if statistics_meta is None else statistics_meta.id,
        )
        states_meta_id = states_meta.metadata_id
        statistics_meta_id = None if statistics_meta is None else statistics_meta.id

    # The state machine is only touched on the event loop by the service layer.
    return RestoreReceipt(
        receipt_id=_make_receipt_id(target, snapshot_hash_of(snapshot)),
        entity_id=target,
        snapshot_id=snapshot_hash_of(snapshot),
        applied_at=to_iso_z(datetime.now(tz=UTC)),
        mode="insert",
        state_row_ids=tuple(state_ids),
        attribute_row_ids=tuple(attribute_ids),
        statistics_row_ids=tuple(statistics_ids),
        short_term_row_ids=tuple(short_term_ids),
        states_meta_id=states_meta_id,
        states_meta_created=states_meta_created,
        statistics_meta_id=statistics_meta_id,
        statistics_meta_created=statistics_meta_created,
        restored_state=False,
    )


def apply_replace(
    hass: Any,
    desired: Snapshot,
    entity_id: str | None = None,
    restore_state: bool = False,
) -> RestoreReceipt:
    """Replace the target's rows inside ``desired.window`` with ``desired``.

    Every removed row is captured in the receipt, so ``undo_restore`` can
    rebuild the exact previous timeline (used by splice and sanitize).
    """
    from sqlalchemy import delete, select  # noqa: PLC0415

    States, StateAttributes, _, Statistics, _ = _models()
    StatisticsShortTerm = _short_term_model()
    target = entity_id or desired.entity_id
    start_ts = _epoch(desired.window.start)
    end_ts = _epoch(desired.window.end)

    removed_states: list[dict[str, Any]] = []
    removed_statistics: list[dict[str, Any]] = []
    removed_short_term: list[dict[str, Any]] = []
    deleted_attribute_ids: set[int] = set()

    with _WRITE_LOCK, _session(hass) as session:
        states_meta, states_meta_created = _get_or_create_states_meta(session, target)
        statistics_meta: Any = None
        statistics_meta_created = False
        if desired.statistics or desired.short_term:
            statistics_meta, statistics_meta_created = _get_or_create_statistics_meta(
                session, desired, target
            )

        if not states_meta_created:
            rows = session.execute(
                select(
                    States.state_id,
                    States.state,
                    States.last_updated_ts,
                    States.attributes_id,
                    StateAttributes.shared_attrs,
                )
                .outerjoin(
                    StateAttributes,
                    States.attributes_id == StateAttributes.attributes_id,
                )
                .where(
                    States.metadata_id == states_meta.metadata_id,
                    States.last_updated_ts >= start_ts,
                    States.last_updated_ts <= end_ts,
                )
                .order_by(States.last_updated_ts)
            ).all()
            for row in rows:
                if row.attributes_id is not None:
                    deleted_attribute_ids.add(row.attributes_id)
                removed_states.append(
                    {
                        "ts": to_iso_z(row.last_updated_ts),
                        "state": row.state,
                        "attributes": _attributes_from_db(row.shared_attrs),
                    }
                )
            if rows:
                session.execute(
                    delete(States).where(
                        States.metadata_id == states_meta.metadata_id,
                        States.last_updated_ts >= start_ts,
                        States.last_updated_ts <= end_ts,
                    )
                )
                session.flush()

        if statistics_meta is not None and not statistics_meta_created:
            rows = session.execute(
                select(
                    Statistics.id,
                    Statistics.start_ts,
                    Statistics.mean,
                    Statistics.min,
                    Statistics.max,
                    Statistics.state,
                    Statistics.sum,
                )
                .where(
                    Statistics.metadata_id == statistics_meta.id,
                    Statistics.start_ts >= start_ts,
                    Statistics.start_ts <= end_ts,
                )
                .order_by(Statistics.start_ts)
            ).all()
            for row in rows:
                removed_statistics.append(
                    {
                        "ts": to_iso_z(row.start_ts),
                        "mean": row.mean,
                        "min": row.min,
                        "max": row.max,
                        "state": row.state,
                        "sum": row.sum,
                    }
                )
            if rows:
                session.execute(
                    delete(Statistics).where(
                        Statistics.metadata_id == statistics_meta.id,
                        Statistics.start_ts >= start_ts,
                        Statistics.start_ts <= end_ts,
                    )
                )
                session.flush()

        if statistics_meta is not None and not statistics_meta_created:
            rows = session.execute(
                select(
                    StatisticsShortTerm.id,
                    StatisticsShortTerm.start_ts,
                    StatisticsShortTerm.mean,
                    StatisticsShortTerm.min,
                    StatisticsShortTerm.max,
                    StatisticsShortTerm.state,
                    StatisticsShortTerm.sum,
                )
                .where(
                    StatisticsShortTerm.metadata_id == statistics_meta.id,
                    StatisticsShortTerm.start_ts >= start_ts,
                    StatisticsShortTerm.start_ts <= end_ts,
                )
                .order_by(StatisticsShortTerm.start_ts)
            ).all()
            for row in rows:
                removed_short_term.append(
                    {
                        "ts": to_iso_z(row.start_ts),
                        "mean": row.mean,
                        "min": row.min,
                        "max": row.max,
                        "state": row.state,
                        "sum": row.sum,
                    }
                )
            if rows:
                session.execute(
                    delete(StatisticsShortTerm).where(
                        StatisticsShortTerm.metadata_id == statistics_meta.id,
                        StatisticsShortTerm.start_ts >= start_ts,
                        StatisticsShortTerm.start_ts <= end_ts,
                    )
                )
                session.flush()

        # Drop attributes that no longer belong to any state row.
        if deleted_attribute_ids:
            session.execute(
                delete(StateAttributes).where(
                    StateAttributes.attributes_id.in_(deleted_attribute_ids),
                    StateAttributes.attributes_id.not_in(
                        select(States.attributes_id).where(States.attributes_id.is_not(None))
                    ),
                )
            )
            session.flush()

        (
            state_ids,
            attribute_ids,
            statistics_ids,
            short_term_ids,
        ) = _insert_snapshot_rows(
            session,
            desired,
            states_meta.metadata_id,
            None if statistics_meta is None else statistics_meta.id,
        )
        states_meta_id = states_meta.metadata_id
        statistics_meta_id = None if statistics_meta is None else statistics_meta.id

        # Propagate the sum delta to every later statistics row (the killer
        # feature): if the window's last sum changed, all following sums shift.
        sum_shift = 0.0
        sum_shift_from_ts = None
        has_sum = bool(getattr(statistics_meta, "has_sum", False))
        old_last_sum = removed_statistics[-1].get("sum") if removed_statistics else 0.0
        new_last_sum = desired.statistics[-1].sum if desired.statistics else None
        if (
            has_sum
            and new_last_sum is not None
            and old_last_sum is not None
            and statistics_meta_id is not None
        ):
            sum_shift = float(new_last_sum) - float(old_last_sum)
            if sum_shift:
                sum_shift_from_ts = desired.window.end
                _shift_following_sums(session, Statistics, statistics_meta_id, end_ts, sum_shift)
                _shift_following_sums(
                    session,
                    StatisticsShortTerm,
                    statistics_meta_id,
                    end_ts,
                    sum_shift,
                )

    return RestoreReceipt(
        receipt_id=_make_receipt_id(target, snapshot_hash_of(desired)),
        entity_id=target,
        snapshot_id=snapshot_hash_of(desired),
        applied_at=to_iso_z(datetime.now(tz=UTC)),
        mode="replace",
        state_row_ids=tuple(state_ids),
        attribute_row_ids=tuple(attribute_ids),
        statistics_row_ids=tuple(statistics_ids),
        short_term_row_ids=tuple(short_term_ids),
        states_meta_id=states_meta_id,
        states_meta_created=states_meta_created,
        statistics_meta_id=statistics_meta_id,
        statistics_meta_created=statistics_meta_created,
        restored_state=False,
        removed_states=tuple(removed_states),
        removed_statistics=tuple(removed_statistics),
        removed_short_term=tuple(removed_short_term),
        sum_shift=sum_shift,
        sum_shift_from_ts=sum_shift_from_ts,
    )


def undo_restore(hass: Any, receipt: RestoreReceipt) -> UndoResult:
    """Delete the inserted rows and re-insert everything the write removed."""
    from sqlalchemy import delete, func, select  # noqa: PLC0415

    States, StateAttributes, StatesMeta, Statistics, StatisticsMeta = _models()
    StatisticsShortTerm = _short_term_model()

    with _WRITE_LOCK, _session(hass) as session:
        deleted_states = _delete_ids(session, States, States.state_id, receipt.state_row_ids)
        deleted_statistics = _delete_ids(
            session, Statistics, Statistics.id, receipt.statistics_row_ids
        )
        deleted_statistics += _delete_ids(
            session,
            StatisticsShortTerm,
            StatisticsShortTerm.id,
            receipt.short_term_row_ids,
        )
        deleted_attributes = _delete_ids(
            session,
            StateAttributes,
            StateAttributes.attributes_id,
            receipt.attribute_row_ids,
        )

        states_meta_id = receipt.states_meta_id

        if receipt.registry_created and states_meta_id is not None:
            # A clone is a brand-new entity: undo means purge, including a live
            # state row the recorder may have written after the receipt.
            result = session.execute(delete(States).where(States.metadata_id == states_meta_id))
            deleted_states += result.rowcount or 0
            result = session.execute(
                delete(StatesMeta).where(StatesMeta.metadata_id == states_meta_id)
            )
            deleted_states += 0
            states_meta_removed_by_purge = (result.rowcount or 0) > 0
        else:
            states_meta_removed_by_purge = False
        statistics_meta_id = receipt.statistics_meta_id

        if receipt.removed_statistics and statistics_meta_id is None:
            statistics_meta_id = _resolve_statistics_meta_id(session, receipt.entity_id)

        restored_states = 0
        if receipt.removed_states and states_meta_id is not None:
            restored_states = _reinsert_states(session, states_meta_id, receipt.removed_states)

        restored_statistics = 0
        if receipt.removed_statistics and statistics_meta_id is not None:
            restored_statistics = _reinsert_statistics(
                session, statistics_meta_id, receipt.removed_statistics
            )
        if receipt.removed_short_term and statistics_meta_id is not None:
            restored_statistics += _reinsert_statistics(
                session,
                statistics_meta_id,
                receipt.removed_short_term,
                model=StatisticsShortTerm,
            )

        if receipt.sum_shift and receipt.sum_shift_from_ts and statistics_meta_id is not None:
            shift_from_ts = _epoch(receipt.sum_shift_from_ts)
            _shift_following_sums(
                session, Statistics, statistics_meta_id, shift_from_ts, -receipt.sum_shift
            )
            _shift_following_sums(
                session,
                StatisticsShortTerm,
                statistics_meta_id,
                shift_from_ts,
                -receipt.sum_shift,
            )

        removed_states_meta = states_meta_removed_by_purge
        if not removed_states_meta and receipt.states_meta_created and states_meta_id is not None:
            references = session.execute(
                select(func.count()).select_from(States).where(States.metadata_id == states_meta_id)
            ).scalar_one()
            if not references:
                result = session.execute(
                    delete(StatesMeta).where(StatesMeta.metadata_id == states_meta_id)
                )
                removed_states_meta = (result.rowcount or 0) > 0

        removed_statistics_meta = False
        if (
            not receipt.registry_created
            and receipt.statistics_meta_created
            and statistics_meta_id is not None
        ):
            references = session.execute(
                select(func.count())
                .select_from(Statistics)
                .where(Statistics.metadata_id == statistics_meta_id)
            ).scalar_one()
            if not references:
                references = session.execute(
                    select(func.count())
                    .select_from(StatisticsShortTerm)
                    .where(StatisticsShortTerm.metadata_id == statistics_meta_id)
                ).scalar_one()
            if not references:
                result = session.execute(
                    delete(StatisticsMeta).where(StatisticsMeta.id == statistics_meta_id)
                )
                removed_statistics_meta = (result.rowcount or 0) > 0

    removed_registry_entry = False

    return UndoResult(
        receipt_id=receipt.receipt_id,
        deleted_states=deleted_states,
        deleted_attributes=deleted_attributes,
        deleted_statistics=deleted_statistics,
        removed_states_meta=removed_states_meta,
        removed_statistics_meta=removed_statistics_meta,
        restored_states=restored_states,
        restored_statistics=restored_statistics,
        removed_registry_entry=removed_registry_entry,
    )


def _shift_following_sums(
    session: Any, model: Any, metadata_id: int, from_ts: float, delta: float
) -> None:
    from sqlalchemy import func, update  # noqa: PLC0415

    session.execute(
        update(model)
        .where(model.metadata_id == metadata_id, model.start_ts > from_ts)
        .values(sum=func.coalesce(model.sum, 0.0) + delta)
    )


def _delete_ids(session: Any, model: Any, column: Any, ids: tuple[int, ...]) -> int:
    from sqlalchemy import delete  # noqa: PLC0415

    if not ids:
        return 0
    result = session.execute(delete(model).where(column.in_(ids)))
    return result.rowcount or 0


def _resolve_statistics_meta_id(session: Any, statistic_id: str) -> int | None:
    from sqlalchemy import select  # noqa: PLC0415

    _, _, _, _, StatisticsMeta = _models()
    row = session.execute(
        select(StatisticsMeta.id).where(StatisticsMeta.statistic_id == statistic_id)
    ).scalar_one_or_none()
    return None if row is None else int(row)


def _reinsert_states(session: Any, states_meta_id: int, rows: tuple[dict[str, Any], ...]) -> int:
    States, StateAttributes, _, _, _ = _models()
    cache: dict[str, int] = {}
    count = 0
    for row in rows:
        attributes = row.get("attributes") or {}
        payload = json.dumps(
            attributes,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        attributes_id = cache.get(payload)
        if attributes_id is None:
            attribute = StateAttributes(shared_attrs=payload, hash=None)
            session.add(attribute)
            session.flush()
            attributes_id = attribute.attributes_id
            cache[payload] = attributes_id
        moment = _epoch(row["ts"])
        session.add(
            States(
                state=row["state"],
                metadata_id=states_meta_id,
                attributes_id=attributes_id,
                last_updated_ts=moment,
                last_changed_ts=moment,
                last_reported_ts=None,
                origin_idx=0,
            )
        )
        session.flush()
        count += 1
    return count


def _reinsert_statistics(
    session: Any,
    statistics_meta_id: int,
    rows: tuple[dict[str, Any], ...],
    *,
    model: Any = None,
) -> int:
    if model is None:
        _, _, _, model, _ = _models()
    now_ts = datetime.now(tz=UTC).timestamp()
    count = 0
    for row in rows:
        session.add(
            model(
                metadata_id=statistics_meta_id,
                created_ts=now_ts,
                start_ts=_epoch(row["ts"]),
                mean=row.get("mean"),
                min=row.get("min"),
                max=row.get("max"),
                state=row.get("state"),
                sum=row.get("sum"),
                mean_weight=row.get("mean_weight"),
            )
        )
        session.flush()
        count += 1
    return count


def snapshot_hash_of(snapshot: Snapshot) -> str:
    """Content hash without importing the hash function into the call sites."""
    from .snapshot import snapshot_hash  # noqa: PLC0415

    return snapshot_hash(snapshot)


def delete_entity_data(hass: Any, entity_id: str) -> tuple[int, int]:
    """Remove every recorder row of an entity (simulation cleanup).

    Unlike ``undo_restore`` this is a deliberate purge and does not keep a
    receipt; the simulator journals the start/stop operation instead.
    """
    from sqlalchemy import delete, select  # noqa: PLC0415

    States, StateAttributes, StatesMeta, Statistics, StatisticsMeta = _models()
    states_meta_id = None
    statistics_meta_id = None
    deleted_states = deleted_statistics = 0

    with _WRITE_LOCK, _session(hass) as session:
        row = session.execute(
            select(StatesMeta.metadata_id).where(StatesMeta.entity_id == entity_id)
        ).scalar_one_or_none()
        if row is not None:
            states_meta_id = int(row)
            attributes = (
                session.execute(
                    select(States.attributes_id).where(
                        States.metadata_id == states_meta_id,
                        States.attributes_id.is_not(None),
                    )
                )
                .scalars()
                .all()
            )
            result = session.execute(delete(States).where(States.metadata_id == states_meta_id))
            deleted_states = result.rowcount or 0
            session.execute(delete(StatesMeta).where(StatesMeta.metadata_id == states_meta_id))
            if attributes:
                session.execute(
                    delete(StateAttributes).where(
                        StateAttributes.attributes_id.in_(attributes),
                        StateAttributes.attributes_id.not_in(
                            select(States.attributes_id).where(States.attributes_id.is_not(None))
                        ),
                    )
                )
            session.flush()

        row = session.execute(
            select(StatisticsMeta.id).where(StatisticsMeta.statistic_id == entity_id)
        ).scalar_one_or_none()
        if row is not None:
            statistics_meta_id = int(row)
            result = session.execute(
                delete(Statistics).where(Statistics.metadata_id == statistics_meta_id)
            )
            deleted_statistics = result.rowcount or 0
            session.execute(delete(StatisticsMeta).where(StatisticsMeta.id == statistics_meta_id))

    return deleted_states, deleted_statistics


def count_entity_rows(hass: Any, entity_id: str) -> tuple[int, int]:
    """Count state/statistics rows of an entity (before a recorder purge)."""
    from sqlalchemy import func, select  # noqa: PLC0415

    States, _, StatesMeta, Statistics, StatisticsMeta = _models()
    with _session(hass) as session:
        states_meta_id = session.execute(
            select(StatesMeta.metadata_id).where(StatesMeta.entity_id == entity_id)
        ).scalar_one_or_none()
        states = 0
        if states_meta_id is not None:
            states = session.execute(
                select(func.count()).select_from(States).where(States.metadata_id == states_meta_id)
            ).scalar_one()
        statistics_meta_id = session.execute(
            select(StatisticsMeta.id).where(StatisticsMeta.statistic_id == entity_id)
        ).scalar_one_or_none()
        statistics_rows = 0
        if statistics_meta_id is not None:
            statistics_rows = session.execute(
                select(func.count())
                .select_from(Statistics)
                .where(Statistics.metadata_id == statistics_meta_id)
            ).scalar_one()
            statistics_rows += session.execute(
                select(func.count())
                .select_from(_short_term_model())
                .where(_short_term_model().metadata_id == statistics_meta_id)
            ).scalar_one()
    return int(states), int(statistics_rows)


def delete_statistics_data(hass: Any, statistic_id: str) -> int:
    """Delete statistics rows/meta for one statistic (state rows are purged)."""
    from sqlalchemy import delete, select  # noqa: PLC0415

    _, _, _, Statistics, StatisticsMeta = _models()
    with _WRITE_LOCK, _session(hass) as session:
        meta_id = session.execute(
            select(StatisticsMeta.id).where(StatisticsMeta.statistic_id == statistic_id)
        ).scalar_one_or_none()
        if meta_id is None:
            return 0
        result = session.execute(delete(Statistics).where(Statistics.metadata_id == meta_id))
        deleted = result.rowcount or 0
        session.execute(delete(StatisticsMeta).where(StatisticsMeta.id == meta_id))
        return deleted
