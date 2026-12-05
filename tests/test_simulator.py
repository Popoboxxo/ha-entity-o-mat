"""Simulator: reproducibility and explicit event injection (phase-1 seed)."""

from __future__ import annotations

from custom_components.entity_o_mat.simulator import (
    BinarySensorSpec,
    Dropout,
    SensorSpec,
    Spike,
    generate_binary_sensor,
    generate_energy_counter,
    generate_sensor,
)
from custom_components.entity_o_mat.snapshot import Window

WINDOW = Window("2026-11-01T00:00:00Z", "2026-11-01T06:00:00Z")


def test_same_seed_yields_identical_timeline() -> None:
    spec = SensorSpec(base=100, daily_amplitude=20, noise_sigma=1)
    first = generate_sensor("sensor.a", WINDOW, seed=42, spec=spec)
    second = generate_sensor("sensor.a", WINDOW, seed=42, spec=spec)
    assert first == second
    assert len(first) == 37  # inclusive 6h / 10min window


def test_different_seed_yields_different_noise() -> None:
    spec = SensorSpec(noise_sigma=5)
    first = generate_sensor("sensor.a", WINDOW, seed=1, spec=spec)
    second = generate_sensor("sensor.a", WINDOW, seed=2, spec=spec)
    assert [record.state for record in first] != [record.state for record in second]


def test_spike_wins_over_continuous_signal() -> None:
    spec = SensorSpec(
        base=100,
        daily_amplitude=0,
        noise_sigma=0,
        spikes=(Spike("2026-11-01T03:00:00Z", value=4200, width_s=30),),
    )
    records = generate_sensor("sensor.power", WINDOW, seed=0, spec=spec)
    states = [record.state for record in records]
    assert "4200.000" in states
    assert states.count("4200.000") == 1


def test_dropout_renders_unavailable() -> None:
    spec = SensorSpec(dropouts=(Dropout("2026-11-01T01:00:00Z", "2026-11-01T02:00:00Z"),))
    records = generate_sensor("sensor.a", WINDOW, seed=0, spec=spec)
    unavailable = [record.ts for record in records if record.state == "unavailable"]
    assert unavailable
    assert all("T01:" in ts or ts.endswith("T01:00:00Z") for ts in unavailable)


def test_synthetic_entities_are_marked() -> None:
    for records in (
        generate_sensor("sensor.a", WINDOW, seed=0),
        generate_binary_sensor("binary_sensor.a", WINDOW, seed=0, spec=BinarySensorSpec()),
        generate_energy_counter("sensor.energy", WINDOW, seed=0),
    ):
        assert records
        for record in records:
            assert record.attributes["entity_o_mat_simulated"] is True


def test_energy_counter_resets_on_demand() -> None:
    records = generate_energy_counter(
        "sensor.energy",
        WINDOW,
        seed=7,
        reset_at=("2026-11-01T03:00:00Z",),
    )
    values = [float(record.state) for record in records]
    assert values[-1] > values[0]
    assert any(later < earlier for earlier, later in zip(values, values[1:], strict=False))
