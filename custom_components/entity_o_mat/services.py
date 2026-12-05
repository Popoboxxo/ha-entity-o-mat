"""Service layer: snapshot, restore and diff as Home Assistant actions.

Handlers are plain coroutines taking ``(hass, call)`` so they can be tested
without the Home Assistant service registry.  ``async_register_services`` is
the only Home Assistant-facing entry point and performs the lazy imports.

Safety posture:

* every mutating action defaults to ``dry_run=true`` (I3),
* ``restore`` stays plan-only unless ``confirm_write=true`` is passed; a real
  write stores a receipt so ``undo`` can remove exactly those rows (I2),
* nothing is persisted unless ``dry_run`` is false.
"""

from __future__ import annotations

import functools
from dataclasses import asdict, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .const import (
    DOMAIN,
    SERVICE_DIFF,
    SERVICE_RESTORE,
    SERVICE_SNAPSHOT,
    SERVICE_UNDO,
)
from .engine import (
    CommitResult,
    JournalEntry,
    Plan,
    commit,
    diff_snapshots,
    plan_restore,
    plan_snapshot,
)
from .recorder_adapter import (
    SqliteRecorderReader,
    async_load_entity,
    read_entity_meta,
    read_restore_state,
    recorder_executor,
)
from .recorder_writer import RestoreConflictError, apply_snapshot, undo_restore
from .snapshot import Snapshot, SnapshotStore, Window, to_iso_z
from .storage import (
    FileJournal,
    ReceiptStore,
    SnapshotIndex,
    SnapshotIndexEntry,
)

DEFAULT_WINDOW = timedelta(hours=24)
RESTORE_NOTE = (
    "restore stays plan-only unless confirm_write=true is passed explicitly; "
    "with confirm_write the snapshot is written into the recorder and a "
    "receipt is stored for entity_o_mat.undo"
)
WRITE_DISABLED_NOTE = (
    "restore was planned but not written: pass confirm_write=true (and "
    "dry_run=false) to allow the recorder write"
)


def _storage_dir(hass: Any) -> Path:
    return Path(hass.config.path(".storage", DOMAIN))


def _blob_dir(hass: Any) -> Path:
    return Path(hass.config.path(DOMAIN, "snapshots"))


def _parse_ts(value: str) -> datetime:
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _window_from_call(data: dict[str, Any]) -> Window:
    end = data.get("end")
    end_dt = _parse_ts(end) if end else datetime.now(tz=UTC)
    start = data.get("start")
    start_dt = _parse_ts(start) if start else end_dt - DEFAULT_WINDOW
    return Window(to_iso_z(start_dt), to_iso_z(end_dt))


def _counts(snapshot: Snapshot) -> dict[str, int]:
    return {
        "states": len(snapshot.states),
        "statistics": len(snapshot.statistics),
        "statistics_meta": len(snapshot.statistics_meta),
    }


def _plan_response(plan: Plan, result: CommitResult, *, stored: bool) -> dict[str, Any]:
    return {
        "description": plan.describe(),
        "action": plan.action,
        "entity_id": plan.entity_id,
        "change": plan.change,
        "dry_run": plan.dry_run,
        "snapshot_id": result.journal.snapshot_hash,
        "snapshot_hash": result.journal.snapshot_hash,
        "counts": _counts(result.snapshot),
        "warnings": list(plan.warnings),
        "stored": stored,
        "journal": result.journal.as_dict(),
    }


async def async_handle_snapshot(hass: Any, call: Any) -> dict[str, Any]:
    """Read the timeline, build the snapshot and (optionally) persist it."""
    data = dict(call.data)
    entity_id: str = data["entity_id"]
    window = _window_from_call(data)
    dry_run = bool(data.get("dry_run", True))

    reader = SqliteRecorderReader(hass)
    try:
        timeline = await async_load_entity(
            hass,
            reader,
            entity_id=entity_id,
            window=window,
            statistic_id=data.get("statistic_id"),
            restore_state=read_restore_state(hass, entity_id),
        )
    except KeyError as err:  # recorder instance missing in hass.data
        raise _validation_error(
            "Recorder is not set up or not available; entity_o_mat needs the "
            "recorder integration for short-term and long-term history"
        ) from err

    plan = plan_snapshot(
        timeline,
        window,
        meta=read_entity_meta(hass, entity_id),
        dry_run=dry_run,
    )
    result = commit(plan)

    stored = False
    if not dry_run:
        store = SnapshotStore(_blob_dir(hass))
        snapshot_id = await hass.async_add_executor_job(store.save, plan.expected)
        stored = True
        index = SnapshotIndex(_storage_dir(hass))
        entry = SnapshotIndexEntry.from_snapshot(snapshot_id, plan.expected, result.journal.ts)
        await hass.async_add_executor_job(index.add, entry)
        await hass.async_add_executor_job(FileJournal(_storage_dir(hass)).append, result.journal)

    return _plan_response(plan, result, stored=stored)


async def async_handle_restore(hass: Any, call: Any) -> dict[str, Any]:
    """Load a snapshot, plan the restore and optionally write it."""
    data = dict(call.data)
    snapshot_id: str = data["snapshot_id"]
    dry_run = bool(data.get("dry_run", True))
    confirm_write = bool(data.get("confirm_write", False))

    store = SnapshotStore(_blob_dir(hass))
    try:
        snapshot = await hass.async_add_executor_job(store.load, snapshot_id)
    except FileNotFoundError as err:
        raise _validation_error(f"unknown snapshot_id {snapshot_id!r}") from err

    plan = plan_restore(
        snapshot,
        target_entity_id=data.get("entity_id"),
        dry_run=dry_run,
        change_reason=data.get("change_reason", ""),
    )

    if dry_run or not confirm_write:
        result = commit(plan)
        if not dry_run:
            await hass.async_add_executor_job(
                FileJournal(_storage_dir(hass)).append, result.journal
            )
        response = _plan_response(plan, result, stored=False)
        response.update(
            {
                "recorder_written": False,
                "note": RESTORE_NOTE if dry_run else WRITE_DISABLED_NOTE,
                "source_snapshot_id": snapshot_id,
            }
        )
        return response

    try:
        # Only mirror the state machine for a true restore of the same entity.
        # A clone target is not registered yet; a live state would make the
        # recorder queue rows that a later cleanup can invalidate.
        same_entity = plan.entity_id == snapshot.entity_id
        receipt = await recorder_executor(hass)(
            apply_snapshot, hass, plan.expected, plan.entity_id, same_entity
        )
    except RestoreConflictError as err:
        raise _validation_error(str(err)) from err

    result = commit(plan)
    entry = replace(result.journal, details={"receipt_id": receipt.receipt_id})
    await hass.async_add_executor_job(ReceiptStore(_storage_dir(hass)).add, receipt)
    await hass.async_add_executor_job(FileJournal(_storage_dir(hass)).append, entry)

    response = _plan_response(plan, result, stored=False)
    response.update(
        {
            "recorder_written": True,
            "note": RESTORE_NOTE,
            "source_snapshot_id": snapshot_id,
            "receipt_id": receipt.receipt_id,
            "receipt": receipt.as_dict(),
            "journal": entry.as_dict(),
        }
    )
    return response


async def async_handle_undo(hass: Any, call: Any) -> dict[str, Any]:
    """Undo a restore by deleting exactly the rows in its receipt."""
    data = dict(call.data)
    receipt_id: str | None = data.get("receipt_id")
    store = ReceiptStore(_storage_dir(hass))

    if receipt_id:
        receipt = await hass.async_add_executor_job(store.get, receipt_id)
    else:
        receipt = await hass.async_add_executor_job(store.latest)
    if receipt is None:
        raise _validation_error(
            "no restore receipt found"
            + (f" for {receipt_id!r}" if receipt_id else " (run a restore first)")
        )

    outcome = await recorder_executor(hass)(undo_restore, hass, receipt)
    if (
        outcome.deleted_states == 0
        and outcome.deleted_attributes == 0
        and outcome.deleted_statistics == 0
        and not outcome.removed_states_meta
        and not outcome.removed_statistics_meta
    ):
        # Receipts are kept after a successful undo so `latest()` stays
        # deterministic; a second undo would otherwise report a silent success
        # although nothing was removed.
        raise _validation_error(
            f"nothing to undo for receipt {receipt.receipt_id!r} "
            "(already undone, or its rows are gone)"
        )
    entry = JournalEntry(
        ts=to_iso_z(datetime.now(tz=UTC)),
        action="undo",
        entity_id=receipt.entity_id,
        snapshot_hash=receipt.snapshot_id,
        dry_run=False,
        change_reason=data.get("change_reason", ""),
        details=asdict(outcome),
    )
    await hass.async_add_executor_job(FileJournal(_storage_dir(hass)).append, entry)

    payload = asdict(outcome)
    payload["journal"] = entry.as_dict()
    return payload


async def async_handle_diff(hass: Any, call: Any) -> dict[str, Any]:
    """Compare two stored snapshots."""
    data = dict(call.data)
    store = SnapshotStore(_blob_dir(hass))
    try:
        left = await hass.async_add_executor_job(store.load, data["snapshot_a"])
        right = await hass.async_add_executor_job(store.load, data["snapshot_b"])
    except FileNotFoundError as err:
        raise _validation_error(f"unknown snapshot_id in {err}") from err

    difference = diff_snapshots(left, right)
    payload = asdict(difference)
    payload["identical"] = difference.identical
    return payload


def _validation_error(message: str) -> Exception:
    from homeassistant.exceptions import ServiceValidationError  # noqa: PLC0415

    return ServiceValidationError(message)


def _schemas() -> dict[str, Any]:
    import voluptuous as vol  # noqa: PLC0415

    return {
        SERVICE_SNAPSHOT: vol.Schema(
            {
                vol.Required("entity_id"): str,
                vol.Optional("start"): str,
                vol.Optional("end"): str,
                vol.Optional("statistic_id"): str,
                vol.Optional("dry_run", default=True): bool,
            }
        ),
        SERVICE_RESTORE: vol.Schema(
            {
                vol.Required("snapshot_id"): str,
                vol.Optional("entity_id"): str,
                vol.Optional("dry_run", default=True): bool,
                vol.Optional("confirm_write", default=False): bool,
                vol.Optional("change_reason", default=""): str,
            }
        ),
        SERVICE_UNDO: vol.Schema(
            {
                vol.Optional("receipt_id"): str,
                vol.Optional("change_reason", default=""): str,
            }
        ),
        SERVICE_DIFF: vol.Schema(
            {
                vol.Required("snapshot_a"): str,
                vol.Required("snapshot_b"): str,
            }
        ),
    }


async def async_register_services(hass: Any) -> None:
    """Register the toolbox services once (idempotent across reloads)."""
    from homeassistant.core import SupportsResponse  # noqa: PLC0415

    handlers = {
        SERVICE_SNAPSHOT: async_handle_snapshot,
        SERVICE_RESTORE: async_handle_restore,
        SERVICE_DIFF: async_handle_diff,
        SERVICE_UNDO: async_handle_undo,
    }
    for service, schema in _schemas().items():
        if hass.services.has_service(DOMAIN, service):
            continue
        hass.services.async_register(
            DOMAIN,
            service,
            schema=schema,
            service_func=functools.partial(handlers[service], hass),
            supports_response=SupportsResponse.OPTIONAL,
        )
