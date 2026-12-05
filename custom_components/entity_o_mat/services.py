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

from .analysis import analyze_snapshot
from .clone import (
    CloneConflictError,
    CloneIdentity,
    create_registry_entry,
    new_identity,
    remove_registry_entry,
)
from .const import (
    DOMAIN,
    SERVICE_ANALYZE,
    SERVICE_CLONE,
    SERVICE_DIFF,
    SERVICE_RESTORE,
    SERVICE_SANITIZE,
    SERVICE_SIMULATE,
    SERVICE_SNAPSHOT,
    SERVICE_SPLICE,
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
    timeline_to_snapshot,
)
from .maintenance import async_purge_entity
from .merge import splice_snapshots
from .recorder_adapter import (
    SqliteRecorderReader,
    async_load_entity,
    read_entity_meta,
    read_restore_state,
    recorder_executor,
)
from .recorder_writer import (
    RestoreConflictError,
    UndoResult,
    apply_replace,
    apply_snapshot,
    undo_restore,
)
from .runtime import RuntimeEntitySpec
from .runtime_manager import (
    async_add_runtime_entity,
    async_remove_runtime_entity,
)
from .sanitize import SanitizeOptions, sanitize_snapshot
from .scenario import parse_scenario
from .simulation import (
    async_compare,
    async_start,
    async_stop,
    builtin_scenario,
    list_runs,
    load_scenario_file,
)
from .snapshot import (
    Snapshot,
    SnapshotStore,
    Window,
    retarget,
    snapshot_hash,
    to_iso_z,
)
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
        "window": result.snapshot.window.as_dict(),
        "last_state": (result.snapshot.states[-1].ts if result.snapshot.states else None),
        "last_statistics": (
            result.snapshot.statistics[-1].ts if result.snapshot.statistics else None
        ),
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

    _progress(
        hass,
        {
            "phase": "done",
            "action": plan.action,
            "entity_id": plan.entity_id,
            "dry_run": plan.dry_run,
            "snapshot_hash": result.journal.snapshot_hash,
            "stored": stored,
        },
    )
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
        if same_entity:
            receipt = replace(
                receipt,
                restored_state=_mirror_state(hass, plan.expected, plan.entity_id),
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

    if receipt.registry_created:
        # Clones own a live entity. Remove it, then let the recorder purge its
        # own rows (raw DELETEs race the recorder's commit/identity map).
        await async_remove_runtime_entity(hass, receipt.entity_id)
        removed_registry = (
            remove_registry_entry(hass, receipt.registry_entity_id)
            if receipt.registry_entity_id
            else False
        )
        purged_states, purged_statistics = await async_purge_entity(hass, receipt.entity_id)
        outcome = UndoResult(
            receipt_id=receipt.receipt_id,
            deleted_states=max(purged_states, len(receipt.state_row_ids)),
            deleted_attributes=len(receipt.attribute_row_ids),
            deleted_statistics=max(purged_statistics, len(receipt.statistics_row_ids)),
            removed_states_meta=True,
            removed_statistics_meta=bool(receipt.statistics_row_ids),
            removed_registry_entry=removed_registry,
        )
    else:
        # Let the recorder commit a pending live state before rows disappear.
        try:
            from homeassistant.components.recorder import get_instance  # noqa: PLC0415

            await get_instance(hass).async_block_till_done()
        except Exception:  # pragma: no cover - recorder may be absent in tests
            pass
        outcome = await recorder_executor(hass)(undo_restore, hass, receipt)
        if receipt.restored_state:
            try:
                hass.states.async_remove(receipt.entity_id)
            except Exception:  # pragma: no cover - HA runtime only
                pass

    # Row counts only: the metadata flags describe cleanup, not the undo's
    # substance, and used to be reported as "removed" on a repeated call.
    if (
        outcome.deleted_states == 0
        and outcome.deleted_attributes == 0
        and outcome.deleted_statistics == 0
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


async def _load_live_snapshot(
    hass: Any,
    entity_id: str,
    window: Window,
    statistic_id: str | None = None,
) -> Snapshot:
    reader = SqliteRecorderReader(hass)
    timeline = await async_load_entity(
        hass,
        reader,
        entity_id=entity_id,
        window=window,
        statistic_id=statistic_id,
        restore_state=read_restore_state(hass, entity_id),
    )
    return timeline_to_snapshot(timeline, window, meta=read_entity_meta(hass, entity_id))


def _mirror_state(hass: Any, snapshot: Snapshot, target: str) -> bool:
    """Set the live state on the event loop (never from the DB executor)."""
    if snapshot.restore_state is None:
        return False
    try:
        hass.states.async_set(
            target,
            snapshot.restore_state.state,
            dict(snapshot.restore_state.attributes),
            force_update=True,
        )
        return True
    except Exception:  # pragma: no cover - HA runtime only
        return False


async def _finish_mutation(
    hass: Any,
    plan: Plan,
    *,
    receipt: Any = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Journal a plan, persist a receipt and shape the service response."""
    result = commit(plan)
    entry = result.journal
    if receipt is not None:
        entry = replace(entry, details={"receipt_id": receipt.receipt_id})
        await hass.async_add_executor_job(ReceiptStore(_storage_dir(hass)).add, receipt)
        await hass.async_add_executor_job(FileJournal(_storage_dir(hass)).append, entry)
    elif not plan.dry_run:
        await hass.async_add_executor_job(FileJournal(_storage_dir(hass)).append, result.journal)

    response = _plan_response(plan, CommitResult(result.snapshot, entry, plan), stored=False)
    response["recorder_written"] = receipt is not None
    if receipt is not None:
        response["receipt_id"] = receipt.receipt_id
        response["receipt"] = receipt.as_dict()
    else:
        response["note"] = WRITE_DISABLED_NOTE
    if extra:
        response.update(extra)
    response["journal"] = entry.as_dict()
    _progress(
        hass,
        {
            "phase": "done",
            "action": plan.action,
            "entity_id": plan.entity_id,
            "dry_run": plan.dry_run,
            "snapshot_hash": entry.snapshot_hash,
        },
    )
    return response


async def async_handle_splice(hass: Any, call: Any) -> dict[str, Any]:
    """Move a time range from a snapshot into a target entity."""
    data = dict(call.data)
    dry_run = bool(data.get("dry_run", True))
    confirm_write = bool(data.get("confirm_write", False))
    strategy = data.get("strategy", "gap_fill")
    if strategy not in ("gap_fill", "overwrite", "additive"):
        raise _validation_error(f"unknown splice strategy {strategy!r}")

    store = SnapshotStore(_blob_dir(hass))
    try:
        source = await hass.async_add_executor_job(store.load, data["snapshot_id"])
    except FileNotFoundError as err:
        raise _validation_error(f"unknown snapshot_id {data['snapshot_id']!r}") from err

    target = data.get("entity_id") or source.entity_id
    window = Window(
        to_iso_z(data["start"]) if data.get("start") else source.window.start,
        to_iso_z(data["end"]) if data.get("end") else source.window.end,
    )
    live = await _load_live_snapshot(hass, target, window, statistic_id=data.get("statistic_id"))
    spliced = splice_snapshots(
        source,
        live,
        start=window.start,
        end=window.end,
        strategy=strategy,
    )

    plan = Plan(
        action="splice",
        entity_id=target,
        expected=spliced.snapshot,
        change="update" if live.states or live.statistics else "create",
        dry_run=dry_run,
        change_reason=data.get("change_reason", ""),
    )
    preview = asdict(diff_snapshots(live, spliced.snapshot))
    extra = {
        "strategy": spliced.strategy,
        "source_states": spliced.source_states,
        "source_statistics": spliced.source_statistics,
        "added_states": spliced.added_states,
        "added_statistics": spliced.added_statistics,
        "changed_states": spliced.changed_states,
        "changed_statistics": spliced.changed_statistics,
        "dropped_target_states": spliced.dropped_target_states,
        "dropped_target_statistics": spliced.dropped_target_statistics,
        "diff": preview,
    }

    receipt = None
    if not dry_run and confirm_write:
        try:
            receipt = await recorder_executor(hass)(
                apply_replace, hass, plan.expected, plan.entity_id, True
            )
            if data.get("write_state", False):
                receipt = replace(
                    receipt,
                    restored_state=_mirror_state(hass, plan.expected, plan.entity_id),
                )
        except RestoreConflictError as err:
            raise _validation_error(str(err)) from err
    return await _finish_mutation(hass, plan, receipt=receipt, extra=extra)


async def async_handle_sanitize(hass: Any, call: Any) -> dict[str, Any]:
    """Remove spikes/dropouts, scale values or recalibrate sums in place."""
    data = dict(call.data)
    dry_run = bool(data.get("dry_run", True))
    confirm_write = bool(data.get("confirm_write", False))
    entity_id: str = data["entity_id"]
    window = _window_from_call(data)
    options = SanitizeOptions(
        remove_spikes=bool(data.get("remove_spikes", False)),
        spike_factor=float(data.get("spike_factor", 4.0)),
        spike_replacement=data.get("spike_replacement", "interpolate"),
        remove_dropouts=bool(data.get("remove_dropouts", False)),
        scale=None if data.get("scale") is None else float(data["scale"]),
        recalibrate_sum=bool(data.get("recalibrate_sum", False)),
    )
    if options.spike_replacement not in ("drop", "interpolate"):
        raise _validation_error("spike_replacement must be 'drop' or 'interpolate'")

    live = await _load_live_snapshot(hass, entity_id, window, statistic_id=data.get("statistic_id"))
    sanitized = sanitize_snapshot(live, options)

    plan = Plan(
        action="sanitize",
        entity_id=entity_id,
        expected=sanitized.snapshot,
        change="update",
        dry_run=dry_run,
        change_reason=data.get("change_reason", ""),
    )
    extra = {
        "options": asdict(options),
        "removed_spikes": sanitized.removed_spikes,
        "removed_dropouts": sanitized.removed_dropouts,
        "scaled_states": sanitized.scaled_states,
        "scaled_statistics": sanitized.scaled_statistics,
        "recalibrated": sanitized.recalibrated,
        "diff": asdict(diff_snapshots(live, sanitized.snapshot)),
    }

    receipt = None
    if not dry_run and confirm_write:
        receipt = await recorder_executor(hass)(
            apply_replace, hass, plan.expected, plan.entity_id, True
        )
        if data.get("write_state", False):
            receipt = replace(
                receipt,
                restored_state=_mirror_state(hass, plan.expected, plan.entity_id),
            )
    return await _finish_mutation(hass, plan, receipt=receipt, extra=extra)


async def async_handle_analyze(hass: Any, call: Any) -> dict[str, Any]:
    """Forensic report: footprint, gaps, anomalies and statistics holes."""
    data = dict(call.data)
    entity_id: str = data["entity_id"]
    window = _window_from_call(data)
    snapshot = await _load_live_snapshot(
        hass, entity_id, window, statistic_id=data.get("statistic_id")
    )
    report = analyze_snapshot(snapshot, gap_factor=float(data.get("gap_factor", 3.0)))
    report["snapshot_hash"] = snapshot_hash(snapshot)
    return report


async def async_handle_clone(hass: Any, call: Any) -> dict[str, Any]:
    """Clone a snapshot into a new entity with its own registry identity."""
    data = dict(call.data)
    dry_run = bool(data.get("dry_run", True))
    confirm_write = bool(data.get("confirm_write", False))
    target: str = data["entity_id"]

    if data.get("snapshot_id"):
        store = SnapshotStore(_blob_dir(hass))
        try:
            source = await hass.async_add_executor_job(store.load, data["snapshot_id"])
        except FileNotFoundError as err:
            raise _validation_error(f"unknown snapshot_id {data['snapshot_id']!r}") from err
    elif data.get("source_entity_id"):
        window = _window_from_call(data)
        source = await _load_live_snapshot(
            hass,
            data["source_entity_id"],
            window,
            statistic_id=data.get("statistic_id"),
        )
    else:
        raise _validation_error("clone needs snapshot_id or source_entity_id")

    identity = new_identity(source, target, data.get("name"))
    cloned = retarget(source, target)
    plan = Plan(
        action="clone",
        entity_id=target,
        expected=cloned,
        change="create",
        dry_run=dry_run,
        change_reason=data.get("change_reason", ""),
    )
    extra: dict[str, Any] = {
        "identity": identity.as_dict(),
        "source_snapshot_id": data.get("snapshot_id"),
    }

    if dry_run or not confirm_write:
        return await _finish_mutation(hass, plan, extra=extra)

    try:
        created_entity_id = create_registry_entry(hass, source, identity)
    except CloneConflictError as err:
        raise _validation_error(str(err)) from err

    try:
        receipt = await recorder_executor(hass)(
            apply_snapshot, hass, cloned, created_entity_id, True
        )
    except Exception:
        remove_registry_entry(hass, created_entity_id)
        raise

    platform = created_entity_id.partition(".")[0]
    mirrored = False
    if cloned.restore_state is not None and platform in ("sensor", "binary_sensor"):
        await async_add_runtime_entity(
            hass,
            RuntimeEntitySpec(
                entity_id=created_entity_id,
                unique_id=identity.unique_id,
                name=identity.name,
                state=cloned.restore_state.state,
                platform=platform,
                attributes=dict(cloned.restore_state.attributes),
                unit_of_measurement=cloned.meta.unit_of_measurement,
                device_class=cloned.meta.device_class,
                kind="clone",
            ),
        )
        mirrored = True
    elif cloned.restore_state is not None:
        mirrored = _mirror_state(hass, cloned, created_entity_id)

    receipt = replace(
        receipt,
        registry_entity_id=created_entity_id,
        registry_created=True,
        restored_state=mirrored,
    )
    extra["identity"] = CloneIdentity(
        entity_id=created_entity_id,
        unique_id=identity.unique_id,
        name=identity.name,
    ).as_dict()
    return await _finish_mutation(hass, plan, receipt=receipt, extra=extra)


async def async_handle_simulate(hass: Any, call: Any) -> dict[str, Any]:
    """Start, stop, query or score a synthetic simulation run."""
    data = dict(call.data)
    action = data.get("action", "query")

    if action == "query":
        return {"runs": [run.as_dict() for run in list_runs(hass)]}

    if action in ("stop", "compare"):
        run_id = data.get("run_id")
        runs = {run.run_id: run for run in list_runs(hass)}
        if run_id is None:
            if not runs:
                raise _validation_error("no simulation run is active")
            run_id = sorted(runs)[-1]
        run = runs.get(run_id)
        if run is None:
            raise _validation_error(f"unknown simulation run {run_id!r}")
        if action == "stop":
            return await async_stop(hass, run_id)
        return await async_compare(hass, run)

    if action != "start":
        raise _validation_error(f"unknown simulate action {action!r} (start, stop, query, compare)")

    scenario = _scenario_from_call(hass, data)
    dry_run = bool(data.get("dry_run", True))
    confirm_write = bool(data.get("confirm_write", False))
    write_state = bool(data.get("write_state", False))

    if dry_run or not confirm_write:
        planned = await async_start(hass, scenario, dry_run=True)
        response = planned.as_dict()
        response["recorder_written"] = False
        response["note"] = WRITE_DISABLED_NOTE
        return response

    run = await async_start(hass, scenario, dry_run=False, write_state=write_state)
    response = run.as_dict()
    response["recorder_written"] = True
    return response


def _scenario_from_call(hass: Any, data: dict[str, Any]) -> Any:
    from datetime import timedelta  # noqa: PLC0415

    scenario = data.get("scenario")
    if isinstance(scenario, dict):
        if not scenario.get("window"):
            now = datetime.now(tz=UTC)
            scenario = dict(scenario)
            scenario["window"] = [
                to_iso_z(now - timedelta(hours=2)),
                to_iso_z(now),
            ]
        return parse_scenario(scenario)
    if isinstance(scenario, str):
        return builtin_scenario(scenario, seed=int(data.get("seed", 42)))
    if data.get("preset"):
        return builtin_scenario(str(data["preset"]), seed=int(data.get("seed", 42)))
    if data.get("scenario_file"):
        return load_scenario_file(hass, str(data["scenario_file"]))
    raise _validation_error("simulate start needs a scenario mapping, preset or scenario_file")


def _progress(hass: Any, payload: dict[str, Any]) -> None:
    try:
        from .ws_api import emit_progress  # noqa: PLC0415

        emit_progress(hass, payload)
    except Exception:  # pragma: no cover - panel is optional
        pass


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
        SERVICE_SPLICE: vol.Schema(
            {
                vol.Required("snapshot_id"): str,
                vol.Optional("entity_id"): str,
                vol.Optional("start"): str,
                vol.Optional("end"): str,
                vol.Optional("statistic_id"): str,
                vol.Optional("strategy", default="gap_fill"): str,
                vol.Optional("dry_run", default=True): bool,
                vol.Optional("confirm_write", default=False): bool,
                vol.Optional("write_state", default=False): bool,
                vol.Optional("change_reason", default=""): str,
            }
        ),
        SERVICE_SANITIZE: vol.Schema(
            {
                vol.Required("entity_id"): str,
                vol.Optional("start"): str,
                vol.Optional("end"): str,
                vol.Optional("statistic_id"): str,
                vol.Optional("remove_spikes", default=False): bool,
                vol.Optional("spike_factor", default=4.0): float,
                vol.Optional("spike_replacement", default="interpolate"): str,
                vol.Optional("remove_dropouts", default=False): bool,
                vol.Optional("scale"): float,
                vol.Optional("recalibrate_sum", default=False): bool,
                vol.Optional("dry_run", default=True): bool,
                vol.Optional("confirm_write", default=False): bool,
                vol.Optional("write_state", default=False): bool,
                vol.Optional("change_reason", default=""): str,
            }
        ),
        SERVICE_ANALYZE: vol.Schema(
            {
                vol.Required("entity_id"): str,
                vol.Optional("start"): str,
                vol.Optional("end"): str,
                vol.Optional("statistic_id"): str,
                vol.Optional("gap_factor", default=3.0): float,
            }
        ),
        SERVICE_CLONE: vol.Schema(
            {
                vol.Required("entity_id"): str,
                vol.Optional("snapshot_id"): str,
                vol.Optional("source_entity_id"): str,
                vol.Optional("start"): str,
                vol.Optional("end"): str,
                vol.Optional("statistic_id"): str,
                vol.Optional("name"): str,
                vol.Optional("dry_run", default=True): bool,
                vol.Optional("confirm_write", default=False): bool,
                vol.Optional("change_reason", default=""): str,
            }
        ),
        SERVICE_SIMULATE: vol.Schema(
            {
                vol.Optional("action", default="query"): str,
                vol.Optional("scenario"): vol.Any(str, dict),
                vol.Optional("preset"): str,
                vol.Optional("scenario_file"): str,
                vol.Optional("seed", default=42): int,
                vol.Optional("run_id"): str,
                vol.Optional("dry_run", default=True): bool,
                vol.Optional("confirm_write", default=False): bool,
                vol.Optional("write_state", default=False): bool,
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
        SERVICE_SPLICE: async_handle_splice,
        SERVICE_SANITIZE: async_handle_sanitize,
        SERVICE_ANALYZE: async_handle_analyze,
        SERVICE_CLONE: async_handle_clone,
        SERVICE_SIMULATE: async_handle_simulate,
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
