"""Simulator runtime: presets, dry-run planning and cleanup errors."""

from __future__ import annotations

import asyncio

import pytest

from custom_components.entity_o_mat import services as svc
from custom_components.entity_o_mat.simulation import (
    async_start,
    async_stop,
    builtin_scenario,
    list_runs,
)

PRESETS = (
    "firmware_spike",
    "meter_reset",
    "hardware_swap",
    "dst_transition",
    "flapping_sensor",
    "load_test",
)


class _Hass:
    def __init__(self) -> None:
        self.data: dict = {}

    async def async_add_executor_job(self, func, *args):
        return func(*args)

    class config:  # noqa: N801 - tiny stand-in
        @staticmethod
        def path(*parts: str) -> str:
            return "/tmp/" + "/".join(parts)


class _Call:
    def __init__(self, **data) -> None:
        self.data = data


@pytest.mark.parametrize("preset", PRESETS)
def test_every_preset_builds_a_timeline(preset: str) -> None:
    scenario = builtin_scenario(preset)
    timelines = scenario.build()
    assert scenario.name == preset
    assert timelines
    assert all(records for records in timelines.values())


def test_unknown_preset_is_rejected() -> None:
    with pytest.raises(ValueError):
        builtin_scenario("does_not_exist")


def test_dry_run_plans_marked_sim_entities() -> None:
    scenario = builtin_scenario("firmware_spike")
    run = asyncio.run(async_start(_Hass(), scenario, dry_run=True))
    assert run.dry_run is True
    assert run.entity_ids
    assert all(entity.startswith("sensor.sim_firmware_spike_") for entity in run.entity_ids)
    assert run.ground_truth
    assert all(
        event["entity_id"].startswith("sensor.sim_firmware_spike_") for event in run.ground_truth
    )


def test_list_runs_is_empty_before_a_start() -> None:
    assert list_runs(_Hass()) == []


def test_stop_unknown_run_is_rejected() -> None:
    with pytest.raises(KeyError):
        asyncio.run(async_stop(_Hass(), "missing"))


def test_simulate_service_query_returns_runs() -> None:
    response = asyncio.run(svc.async_handle_simulate(_Hass(), _Call(action="query")))
    assert response == {"runs": []}


def test_simulate_service_start_plans_only() -> None:
    response = asyncio.run(
        svc.async_handle_simulate(
            _Hass(), _Call(action="start", preset="meter_reset", dry_run=True)
        )
    )
    assert response["recorder_written"] is False
    assert response["scenario"] == "meter_reset"
    assert response["note"] == svc.WRITE_DISABLED_NOTE
