"""Phase 2: scenario parsing, deterministic build and ground-truth scoring."""

from __future__ import annotations

from pathlib import Path

import pytest

from custom_components.entity_o_mat.analysis import scan_states, scan_timelines
from custom_components.entity_o_mat.scenario import (
    GroundTruth,
    load_scenario,
    parse_duration,
    parse_scenario,
)

FIRMWARE_SPIKE = """
scenario: firmware_spike
seed: 42
window: [2026-11-01T00:00:00Z, 2026-11-01T06:00:00Z]
resolution:
  states: 10s
  statistics: 5min
entities:
  - id: sensor.power_a
    type: sensor
    device_class: power
    unit: W
    signal:
      resolution: 10s
      base: 120
      daily_amplitude: 60
      noise_sigma: 3
      spikes:
        - at: 2026-11-01T03:00:00Z
          value: 4200
          width: 30s
"""

METER_RESET = """
scenario: meter_reset
seed: 7
window: [2026-11-01T00:00:00Z, 2026-11-01T06:00:00Z]
entities:
  - id: sensor.energy_a
    type: sensor
    device_class: energy
    unit: kWh
    signal:
      resolution: 10min
      base: 120
      daily_amplitude: 60
      reset_at:
        - 2026-11-01T03:00:00Z
"""


def test_duration_parser() -> None:
    assert parse_duration("10s") == 10
    assert parse_duration("5min") == 300
    assert parse_duration("1h") == 3600
    assert parse_duration(42) == 42
    with pytest.raises(ValueError):
        parse_duration("soon")


def test_scenario_parses_and_builds_deterministically() -> None:
    scenario = parse_scenario(FIRMWARE_SPIKE)
    assert scenario.name == "firmware_spike"
    assert scenario.seed == 42
    assert scenario.interval_s == 10

    first = scenario.build()
    second = scenario.build()
    assert first == second
    assert list(first) == ["sensor.power_a"]
    assert len(first["sensor.power_a"]) == 2161


def test_scenario_rejects_unsupported_entity_type() -> None:
    document = """
scenario: unsupported
window: [2026-11-01T00:00:00Z, 2026-11-01T01:00:00Z]
entities:
  - id: climate.living_room
    type: unsupported_widget
"""
    with pytest.raises(ValueError, match="unsupported type"):
        parse_scenario(document).build()


def test_firmware_spike_is_found_without_false_positives() -> None:
    scenario = parse_scenario(FIRMWARE_SPIKE)
    timelines = scenario.build()
    detected = scan_timelines(timelines)

    report = GroundTruth.from_scenario(scenario).compare(detected)
    assert report.total == 1
    assert report.hit_rate == 1.0
    assert report.false_positives == ()


def test_clean_sensor_produces_no_detections() -> None:
    scenario = parse_scenario(
        """
scenario: clean
seed: 3
window: [2026-11-01T00:00:00Z, 2026-11-01T06:00:00Z]
entities:
  - id: sensor.temperature
    type: sensor
    signal:
      resolution: 1min
      base: 21
      daily_amplitude: 2
      noise_sigma: 0.1
"""
    )
    timelines = scenario.build()
    assert scan_states("sensor.temperature", timelines["sensor.temperature"]) == ()


def test_meter_reset_is_detected_and_matched() -> None:
    scenario = parse_scenario(METER_RESET)
    timelines = scenario.build()

    detected = scan_states("sensor.energy_a", timelines["sensor.energy_a"])
    assert [event.kind for event in detected] == ["reset"]

    report = GroundTruth.from_scenario(scenario).compare(detected)
    assert report.hit_rate == 1.0
    assert report.false_positives == ()


SCENARIO_DIR = Path(__file__).resolve().parents[1] / "docs" / "scenarios"


@pytest.mark.parametrize("path", sorted(SCENARIO_DIR.glob("*.yaml")), ids=lambda item: item.stem)
def test_shipped_scenarios_build_and_match_ground_truth(path: Path) -> None:
    scenario = load_scenario(path)
    timelines = scenario.build()
    report = GroundTruth.from_scenario(scenario).compare(scan_timelines(timelines))
    assert report.hit_rate == 1.0
    assert report.false_positives == ()
