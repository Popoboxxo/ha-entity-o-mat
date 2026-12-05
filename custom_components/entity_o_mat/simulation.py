"""Simulator runtime: write scenarios into the recorder and clean them up.

The pure generators live in :mod:`simulator` and :mod:`scenario`; this module
owns the lifecycle.  Every simulated entity gets

* an entity_id in the ``sim_<scenario>_<run>_<name>`` namespace,
* a registry entry with ``unique_id: sim_<scenario>_<run>_<n>``,
* the state attribute ``entity_o_mat_simulated: true`` (from the generators).

``stop`` removes the registry entries, the recorder rows and the live states
again.  Ground truth is kept per run so the anomaly scanner can be scored.
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from .analysis import events_as_dicts, scan_states
from .const import DOMAIN
from .engine import JournalEntry
from .maintenance import async_purge_entity
from .recorder_adapter import recorder_executor
from .recorder_writer import apply_snapshot
from .runtime import RuntimeEntitySpec, delete_run, load_runs, save_run
from .runtime_manager import (
    async_add_runtime_entity,
    async_remove_runtime_entity,
)
from .scenario import GroundTruth, Scenario, ScenarioEntity, parse_scenario
from .snapshot import Snapshot, SnapshotMeta, to_iso_z
from .storage import FileJournal

SIMULATIONS_KEY = "simulations"


@dataclass(frozen=True, slots=True)
class SimulationRun:
    run_id: str
    scenario: str
    seed: int
    started_at: str
    dry_run: bool
    entity_ids: tuple[str, ...]
    state_counts: tuple[int, ...]
    ground_truth: tuple[dict[str, Any], ...]
    window_start: str = ""
    window_end: str = ""
    entity_configs: tuple[dict[str, Any], ...] = ()

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> SimulationRun:
        return cls(
            run_id=payload["run_id"],
            scenario=payload["scenario"],
            seed=int(payload.get("seed", 0)),
            started_at=payload.get("started_at", ""),
            dry_run=bool(payload.get("dry_run", False)),
            entity_ids=tuple(payload.get("entity_ids", ())),
            state_counts=tuple(payload.get("state_counts", ())),
            ground_truth=tuple(payload.get("ground_truth", ())),
            window_start=payload.get("window_start", ""),
            window_end=payload.get("window_end", ""),
            entity_configs=tuple(dict(item) for item in payload.get("entity_configs", ())),
        )

    def as_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "scenario": self.scenario,
            "seed": self.seed,
            "started_at": self.started_at,
            "dry_run": self.dry_run,
            "entity_ids": list(self.entity_ids),
            "state_counts": list(self.state_counts),
            "ground_truth": list(self.ground_truth),
            "window_start": self.window_start,
            "window_end": self.window_end,
            "entity_configs": [dict(item) for item in self.entity_configs],
        }


def builtin_scenario(name: str, *, now: datetime | None = None, seed: int = 42) -> Scenario:
    """Return one of the concept's base scenarios for the last two hours."""
    now = now or datetime.now(tz=UTC)
    start = now - timedelta(hours=2)
    window = [to_iso_z(start), to_iso_z(now)]
    preset = _PRESETS.get(name)
    if preset is None:
        raise ValueError(f"unknown scenario preset {name!r}; known: {sorted(_PRESETS)}")
    document = {
        "scenario": name,
        "seed": seed,
        "window": window,
        "entities": preset(window),
    }
    return parse_scenario(document)


def _spike(window: list[str]) -> list[dict[str, Any]]:
    start = datetime.fromisoformat(window[0].replace("Z", "+00:00"))
    at = to_iso_z(start + timedelta(minutes=45))
    return [
        {
            "id": "sensor.power_a",
            "type": "sensor",
            "device_class": "power",
            "unit": "W",
            "signal": {
                "resolution": "30s",
                "base": 120,
                "daily_amplitude": 20,
                "noise_sigma": 2,
                "spikes": [{"at": at, "value": 4200, "width": "30s"}],
            },
        }
    ]


def _meter_reset(window: list[str]) -> list[dict[str, Any]]:
    start = datetime.fromisoformat(window[0].replace("Z", "+00:00"))
    reset = to_iso_z(start + timedelta(minutes=70))
    return [
        {
            "id": "sensor.energy_a",
            "type": "sensor",
            "device_class": "energy",
            "unit": "kWh",
            "signal": {
                "resolution": "1min",
                "base": 120,
                "daily_amplitude": 40,
                "reset_at": [reset],
            },
        }
    ]


def _hardware_swap(window: list[str]) -> list[dict[str, Any]]:
    start = datetime.fromisoformat(window[0].replace("Z", "+00:00"))
    at = to_iso_z(start + timedelta(minutes=50))
    return [
        {
            "id": "sensor.power_a",
            "type": "sensor",
            "device_class": "power",
            "unit": "W",
            "signal": {
                "resolution": "30s",
                "base": 100,
                "daily_amplitude": 10,
                "noise_sigma": 2,
                "dropouts": [
                    {
                        "from": at,
                        "to": to_iso_z(start + timedelta(minutes=50, seconds=90)),
                    }
                ],
            },
        },
        {
            "id": "sensor.energy_b",
            "type": "sensor",
            "device_class": "energy",
            "unit": "kWh",
            "signal": {"resolution": "1min", "base": 80, "daily_amplitude": 20},
        },
    ]


def _flapping(window: list[str]) -> list[dict[str, Any]]:
    return [
        {
            "id": "binary_sensor.door_a",
            "type": "binary_sensor",
            "signal": {
                "resolution": "15s",
                "on_probability": 0.5,
                "min_dwell": "15s",
                "max_dwell": "2min",
            },
        }
    ]


def _load_test(window: list[str]) -> list[dict[str, Any]]:
    return [
        {
            "id": f"sensor.load_{index}",
            "type": "sensor",
            "device_class": "power",
            "unit": "W",
            "signal": {
                "resolution": "5s",
                "base": 100 + index * 10,
                "daily_amplitude": 5,
                "noise_sigma": 1,
            },
        }
        for index in range(3)
    ]


_PRESETS = {
    "firmware_spike": _spike,
    "meter_reset": _meter_reset,
    "hardware_swap": _hardware_swap,
    "dst_transition": _flapping,
    "flapping_sensor": _flapping,
    "load_test": _load_test,
}


def preset_names() -> list[str]:
    """Return the available built-in preset names."""
    return sorted(_PRESETS)


def scenario_configs(scenario: Scenario) -> list[dict[str, Any]]:
    """Serialize a scenario's entities for the panel configuration editor."""
    return [
        {
            "id": entity.entity_id,
            "type": entity.entity_type,
            "device_class": entity.device_class,
            "unit": entity.unit,
            "enabled": entity.enabled,
            "signal": dict(entity.signal),
        }
        for entity in scenario.entities
    ]


def _entity_configs(scenario: Scenario, run_id: str) -> list[dict[str, Any]]:
    configs: list[dict[str, Any]] = []
    for index, entity in enumerate(scenario.entities):
        domain, _, object_id = entity.entity_id.partition(".")
        target = f"{domain}.sim_{scenario.name}_{run_id}_{object_id}"
        configs.append(
            {
                "entity_id": target,
                "source_entity_id": entity.entity_id,
                "index": index,
                "unique_id": f"sim_{scenario.name}_{run_id}_{index}",
                "name": f"Sim {scenario.name} {object_id}",
                "type": entity.entity_type,
                "device_class": entity.device_class,
                "unit": entity.unit,
                "signal": dict(entity.signal),
                "enabled": entity.enabled,
            }
        )
    return configs


def _snapshot_for_config(
    scenario: Scenario,
    config: dict[str, Any],
    records: tuple[Any, ...],
) -> Snapshot:
    return Snapshot(
        meta=SnapshotMeta(
            entity_id=config["entity_id"],
            unique_id=config["unique_id"],
            name=config.get("name"),
            unit_of_measurement=config.get("unit"),
            device_class=config.get("device_class"),
        ),
        window=scenario.window,
        states=records,
        restore_state=records[-1] if records else None,
    )


def _scenario_entity(config: dict[str, Any]) -> ScenarioEntity:
    return ScenarioEntity(
        entity_id=config["source_entity_id"],
        entity_type=config.get("type", "sensor"),
        device_class=config.get("device_class"),
        unit=config.get("unit"),
        signal=dict(config.get("signal") or {}),
        enabled=True,
    )


def _records_for_config(run: SimulationRun, config: dict[str, Any]) -> tuple[Any, ...]:
    from .snapshot import Window  # noqa: PLC0415

    window = Window(run.window_start, run.window_end)
    scenario = Scenario(
        name=run.scenario,
        seed=run.seed,
        window=window,
        interval_s=10,
        entities=(_scenario_entity(config),),
    )
    return scenario.build()[config["source_entity_id"]]


def _snapshots_for_run(scenario: Scenario, run_id: str) -> list[tuple[dict[str, Any], Snapshot]]:
    """Map scenario entities into the sim namespace and build snapshots."""
    timelines = scenario.build()
    configs = _entity_configs(scenario, run_id)
    return [
        (
            config,
            _snapshot_for_config(scenario, config, timelines[config["source_entity_id"]]),
        )
        for config in configs
    ]


def _create_sim_registry(
    hass: Any,
    snapshot: Snapshot,
    platform_unique_id: str,
) -> str:
    from homeassistant.helpers import entity_registry as er  # noqa: PLC0415

    registry = er.async_get(hass)
    domain, _, object_id = snapshot.entity_id.partition(".")
    config_entry = None
    try:
        entries = hass.config_entries.async_entries(DOMAIN)
        config_entry = entries[0] if entries else None
    except Exception:  # pragma: no cover - defensive
        config_entry = None
    entry = registry.async_get_or_create(
        domain,
        platform=DOMAIN,
        unique_id=platform_unique_id,
        suggested_object_id=object_id,
        original_name=snapshot.meta.name,
        original_device_class=snapshot.meta.device_class,
        config_entry=config_entry,
    )
    updates: dict[str, Any] = {
        "name": snapshot.meta.name,
        "new_entity_id": snapshot.entity_id,
    }
    if snapshot.meta.unit_of_measurement is not None:
        updates["unit_of_measurement"] = snapshot.meta.unit_of_measurement
    if snapshot.meta.device_class is not None:
        updates["original_device_class"] = snapshot.meta.device_class
    entry = registry.async_update_entity(entry.entity_id, **updates)
    return entry.entity_id


def _runs(hass: Any) -> dict[str, SimulationRun]:
    return hass.data.setdefault(DOMAIN, {}).setdefault(SIMULATIONS_KEY, {})


async def async_load_runs(hass: Any) -> None:
    """Restore persisted runs once, off the event loop."""
    persisted = await hass.async_add_executor_job(load_runs, hass)
    runs = _runs(hass)
    for payload in persisted:
        run_id = payload.get("run_id")
        if run_id and run_id not in runs:
            runs[run_id] = SimulationRun.from_dict(payload)


def list_runs(hass: Any) -> list[SimulationRun]:
    return sorted(_runs(hass).values(), key=lambda run: run.started_at)


def _ground_truth(scenario: Scenario, configs: list[dict[str, Any]]) -> tuple[dict[str, Any], ...]:
    mapping = {config["source_entity_id"]: config["entity_id"] for config in configs}
    truth = GroundTruth.from_scenario(scenario)
    return tuple(
        {
            "kind": event.kind,
            "entity_id": mapping.get(event.entity_id, event.entity_id),
            "at": event.at,
            "until": event.until,
            "value": event.value,
        }
        for event in truth.events
    )


async def _materialize_entity(
    hass: Any,
    snapshot: Snapshot,
    config: dict[str, Any],
    run_id: str,
    *,
    write_state: bool,
) -> str:
    """Create registry + recorder rows + live entity for one config."""
    created_entity = _create_sim_registry(hass, snapshot, config["unique_id"])
    await recorder_executor(hass)(apply_snapshot, hass, snapshot, created_entity, write_state)
    if write_state and snapshot.restore_state is not None:
        domain = created_entity.partition(".")[0]
        if domain in ("sensor", "binary_sensor"):
            await async_add_runtime_entity(
                hass,
                RuntimeEntitySpec(
                    entity_id=created_entity,
                    unique_id=config["unique_id"],
                    name=snapshot.meta.name or created_entity,
                    state=snapshot.restore_state.state,
                    platform=domain,
                    attributes=dict(snapshot.restore_state.attributes),
                    unit_of_measurement=snapshot.meta.unit_of_measurement,
                    device_class=snapshot.meta.device_class,
                    kind="simulation",
                    run_id=run_id,
                ),
            )
    return created_entity


async def async_start(
    hass: Any,
    scenario: Scenario,
    *,
    dry_run: bool = True,
    write_state: bool = True,
) -> SimulationRun:
    """Create (or plan) a simulation run."""
    run_id = uuid.uuid4().hex[:8]
    planned = _snapshots_for_run(scenario, run_id)
    configs = [dict(config) for config, _snapshot in planned]

    run = SimulationRun(
        run_id=run_id,
        scenario=scenario.name,
        seed=scenario.seed,
        started_at=to_iso_z(datetime.now(tz=UTC)),
        dry_run=dry_run,
        entity_ids=(),
        state_counts=(),
        ground_truth=(),
        window_start=scenario.window.start,
        window_end=scenario.window.end,
        entity_configs=tuple(configs),
    )

    enabled = [(config, snapshot) for config, snapshot in planned if config.get("enabled", True)]
    if not enabled:
        raise ValueError("scenario has no enabled entities")

    if dry_run:
        return replace(
            run,
            entity_ids=tuple(config["entity_id"] for config, _ in enabled),
            state_counts=tuple(len(snapshot.states) for _, snapshot in enabled),
            ground_truth=_ground_truth(scenario, configs),
        )

    created: list[str] = []
    active_ids: list[str] = []
    state_counts: list[int] = []
    try:
        for config, snapshot in enabled:
            created_entity = await _materialize_entity(
                hass, snapshot, config, run_id, write_state=write_state
            )
            config["entity_id"] = created_entity
            config["state_count"] = len(snapshot.states)
            created.append(created_entity)
            active_ids.append(created_entity)
            state_counts.append(len(snapshot.states))
    except Exception:
        for entity_id in created:
            from .clone import remove_registry_entry  # noqa: PLC0415

            remove_registry_entry(hass, entity_id)
            await async_purge_entity(hass, entity_id)
        raise

    run = replace(
        run,
        entity_ids=tuple(active_ids),
        state_counts=tuple(state_counts),
        ground_truth=_ground_truth(scenario, configs),
        entity_configs=tuple(configs),
    )
    _runs(hass)[run_id] = run
    await hass.async_add_executor_job(save_run, hass, run.as_dict())
    await _journal(hass, run, action="simulate", reason="start")
    return run


async def async_set_entity_enabled(
    hass: Any,
    run: SimulationRun,
    entity_id: str,
    enabled: bool,
) -> dict[str, Any]:
    """Enable/disable one simulated entity inside an active run."""
    from .clone import remove_registry_entry  # noqa: PLC0415

    configs = [dict(config) for config in run.entity_configs]
    index = next(
        (
            position
            for position, config in enumerate(configs)
            if entity_id in (config.get("entity_id"), config.get("source_entity_id"))
        ),
        None,
    )
    if index is None:
        raise KeyError(f"unknown simulation entity {entity_id!r}")
    config = configs[index]
    if bool(config.get("enabled", True)) == enabled:
        return {
            "run_id": run.run_id,
            "entity_id": config["entity_id"],
            "enabled": enabled,
            "changed": False,
        }

    active_ids = list(run.entity_ids)
    state_counts = list(run.state_counts)
    resolved_id = config["entity_id"]

    if not enabled:
        await async_remove_runtime_entity(hass, resolved_id)
        removed_registry = remove_registry_entry(hass, resolved_id)
        states, statistics_rows = await async_purge_entity(hass, resolved_id)
        try:
            hass.states.async_remove(resolved_id)
        except Exception:  # pragma: no cover - HA runtime only
            pass
        if resolved_id in active_ids:
            position = active_ids.index(resolved_id)
            active_ids.pop(position)
            if position < len(state_counts):
                state_counts.pop(position)
        config["enabled"] = False
        response = {
            "run_id": run.run_id,
            "entity_id": resolved_id,
            "enabled": False,
            "changed": True,
            "removed_registry": removed_registry,
            "removed_states": states,
            "removed_statistics": statistics_rows,
        }
    else:
        records = _records_for_config(run, config)
        snapshot = Snapshot(
            meta=SnapshotMeta(
                entity_id=resolved_id,
                unique_id=config["unique_id"],
                name=config.get("name"),
                unit_of_measurement=config.get("unit"),
                device_class=config.get("device_class"),
            ),
            window=_run_window(run),
            states=records,
            restore_state=records[-1] if records else None,
        )
        resolved_id = await _materialize_entity(
            hass, snapshot, config, run.run_id, write_state=True
        )
        config["entity_id"] = resolved_id
        config["enabled"] = True
        config["state_count"] = len(records)
        active_ids.append(resolved_id)
        state_counts.append(len(records))
        response = {
            "run_id": run.run_id,
            "entity_id": resolved_id,
            "enabled": True,
            "changed": True,
            "recorder_written": True,
            "state_count": len(records),
        }

    updated = replace(
        run,
        entity_ids=tuple(active_ids),
        state_counts=tuple(state_counts),
        entity_configs=tuple(configs),
    )
    _runs(hass)[run.run_id] = updated
    await hass.async_add_executor_job(save_run, hass, updated.as_dict())
    await _journal(hass, updated, action="simulate", reason="toggle")
    return response


async def async_stop(hass: Any, run_id: str) -> dict[str, Any]:
    """Remove registry entries, recorder rows and live states of a run."""
    runs = _runs(hass)
    run = runs.get(run_id)
    if run is None:
        raise KeyError(f"unknown simulation run {run_id!r}")

    from .clone import remove_registry_entry  # noqa: PLC0415

    removed_states = removed_statistics = 0
    removed_registry = 0
    for entity_id in run.entity_ids:
        await async_remove_runtime_entity(hass, entity_id)
    for entity_id in run.entity_ids:
        if remove_registry_entry(hass, entity_id):
            removed_registry += 1

    # Let the entity-removal tasks and their state_changed events run before
    # the recorder is drained and the rows are deleted.
    try:
        await hass.async_block_till_done()
    except Exception:  # pragma: no cover - HA runtime only
        pass
    await asyncio.sleep(1.5)

    # Let the recorder commit the entity-removal state changes before the rows
    # and metadata are deleted.
    try:
        from homeassistant.components.recorder import get_instance  # noqa: PLC0415

        await get_instance(hass).async_block_till_done()
    except Exception:  # pragma: no cover - recorder may be absent in tests
        pass

    for entity_id in run.entity_ids:
        states, statistics_rows = await async_purge_entity(hass, entity_id)
        removed_states += states
        removed_statistics += statistics_rows
        try:
            hass.states.async_remove(entity_id)
        except Exception:  # pragma: no cover - HA runtime only
            pass

    del runs[run_id]
    await hass.async_add_executor_job(delete_run, hass, run_id)
    await _journal(hass, run, action="simulate", reason="stop")
    return {
        "run_id": run_id,
        "removed_entities": len(run.entity_ids),
        "removed_registry_entries": removed_registry,
        "removed_states": removed_states,
        "removed_statistics": removed_statistics,
    }


async def async_compare(
    hass: Any, run: SimulationRun, *, gap_factor: float = 4.0
) -> dict[str, Any]:
    """Score the anomaly scanner against the run's injected ground truth."""
    from .recorder_adapter import (  # noqa: PLC0415
        SqliteRecorderReader,
        async_load_entity,
    )

    active = set(run.entity_ids)
    truth = GroundTruth(
        events=tuple(
            _truth_event(event) for event in run.ground_truth if event.get("entity_id") in active
        )
    )
    detected = []
    reader = SqliteRecorderReader(hass)
    for entity_id in run.entity_ids:
        timelines = await async_load_entity(
            hass, reader, entity_id=entity_id, window=_run_window(run)
        )
        detected.extend(scan_states(entity_id, timelines.states, spike_factor=gap_factor))
    report = truth.compare(detected)
    return {
        "run_id": run.run_id,
        "total": report.total,
        "hits": report.hits,
        "hit_rate": report.hit_rate,
        "misses": [
            {"kind": event.kind, "entity_id": event.entity_id, "at": event.at}
            for event in report.misses
        ],
        "false_positives": events_as_dicts(report.false_positives),
    }


def _truth_event(payload: dict[str, Any]) -> Any:
    from .scenario import GroundTruthEvent  # noqa: PLC0415

    return GroundTruthEvent(
        kind=payload["kind"],
        entity_id=payload["entity_id"],
        at=payload["at"],
        until=payload.get("until"),
        value=payload.get("value"),
    )


def _run_window(run: SimulationRun) -> Any:
    from .snapshot import Window  # noqa: PLC0415

    return Window(run.window_start, run.window_end)


def _sim_entity_id(scenario: str, run_id: str, original: str) -> str:
    domain, _, object_id = original.partition(".")
    return f"{domain}.sim_{scenario}_{run_id}_{object_id}"


async def _journal(hass: Any, run: SimulationRun, *, action: str, reason: str) -> None:
    entry = JournalEntry(
        ts=to_iso_z(datetime.now(tz=UTC)),
        action="simulate",
        entity_id=",".join(run.entity_ids),
        snapshot_hash=f"sim:{run.run_id}",
        dry_run=False,
        change_reason=reason,
        details=run.as_dict(),
    )
    await hass.async_add_executor_job(
        FileJournal(Path(hass.config.path(".storage", DOMAIN))).append, entry
    )


def load_scenario_file(hass: Any, relative_path: str) -> Scenario:
    """Read a scenario YAML from the Home Assistant config directory."""
    from .scenario import load_scenario  # noqa: PLC0415

    path = Path(hass.config.path("entity_o_mat", "scenarios", relative_path))
    if not path.is_file():
        raise FileNotFoundError(f"scenario file not found: {path}")
    return load_scenario(path)
