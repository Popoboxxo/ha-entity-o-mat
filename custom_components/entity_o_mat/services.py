"""Service layer: snapshot, restore and diff as Home Assistant actions.

Handlers are plain coroutines taking ``(hass, call)`` so they can be tested
without the Home Assistant service registry.  ``async_register_services`` is
the only Home Assistant-facing entry point and performs the lazy imports.

Safety posture (phase 1):

* every mutating action defaults to ``dry_run=true`` (I3),
* ``restore`` plans and journals but does **not** write into the recorder yet —
  the write path needs the shared HA test instance for verification,
* nothing is persisted unless ``dry_run`` is false.
"""

from __future__ import annotations

import functools
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .const import (
    DOMAIN,
    SERVICE_DIFF,
    SERVICE_RESTORE,
    SERVICE_SNAPSHOT,
)
from .engine import (
    CommitResult,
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
)
from .snapshot import Snapshot, SnapshotStore, Window, to_iso_z
from .storage import FileJournal, SnapshotIndex, SnapshotIndexEntry

DEFAULT_WINDOW = timedelta(hours=24)
RESTORE_NOTE = (
    "restore is plan-only in phase 1: the snapshot payload is validated and "
    "journalized, but the recorder write is not enabled until it has been "
    "verified against the shared HA test instance"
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
    """Load a snapshot and plan the restore onto a target entity."""
    data = dict(call.data)
    snapshot_id: str = data["snapshot_id"]
    dry_run = bool(data.get("dry_run", True))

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
    result = commit(plan)

    if not dry_run:
        await hass.async_add_executor_job(FileJournal(_storage_dir(hass)).append, result.journal)

    response = _plan_response(plan, result, stored=False)
    response.update(
        {
            "recorder_written": False,
            "note": RESTORE_NOTE,
            "source_snapshot_id": snapshot_id,
        }
    )
    return response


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
