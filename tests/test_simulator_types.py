"""Scenario entity types beyond sensor/binary_sensor."""

from __future__ import annotations

import pytest

from custom_components.entity_o_mat.scenario import parse_scenario

WINDOW = [("2026-11-01T00:00:00Z"), ("2026-11-01T06:00:00Z")]

DOCUMENT = f"""
scenario: types
seed: 5
window: [{WINDOW[0]}, {WINDOW[1]}]
entities:
  - id: light.lamp
    type: light
    signal: {{resolution: 10min, on_probability: 0.5, min_dwell: 20min, max_dwell: 1h}}
  - id: switch.pump
    type: switch
    signal: {{resolution: 10min, on_probability: 0.4}}
  - id: fan.vent
    type: fan
    signal: {{resolution: 10min}}
  - id: climate.living
    type: climate
    signal: {{resolution: 10min, base: 20, target: 22}}
  - id: cover.blind
    type: cover
    signal: {{resolution: 10min, travel: 1h}}
  - id: number.setpoint
    type: number
    signal: {{resolution: 10min, base: 50, precision: 1}}
  - id: counter.visits
    type: counter
    signal: {{resolution: 10min, reset_at: [2026-11-01T03:00:00Z]}}
  - id: device_tracker.phone
    type: device_tracker
    signal: {{resolution: 10min}}
"""


def test_every_type_builds_marked_timelines() -> None:
    scenario = parse_scenario(DOCUMENT)
    timelines = scenario.build()
    assert len(timelines) == 8
    for entity_id, records in timelines.items():
        assert records, entity_id
        for record in records:
            assert record.attributes["entity_o_mat_simulated"] is True


def test_generators_are_deterministic() -> None:
    first = parse_scenario(DOCUMENT).build()
    second = parse_scenario(DOCUMENT).build()
    assert first == second


def test_switch_and_light_states() -> None:
    timelines = parse_scenario(DOCUMENT).build()
    assert {record.state for record in timelines["light.lamp"]} <= {"on", "off"}
    assert {record.state for record in timelines["switch.pump"]} <= {"on", "off"}


def test_climate_has_temperature_attributes() -> None:
    record = parse_scenario(DOCUMENT).build()["climate.living"][0]
    assert record.state in {"heat", "off"}
    assert isinstance(record.attributes["current_temperature"], float)
    assert record.attributes["temperature"] == 22


def test_cover_position_stays_in_range() -> None:
    records = parse_scenario(DOCUMENT).build()["cover.blind"]
    positions = [record.attributes["current_position"] for record in records]
    assert positions
    assert min(positions) >= 0
    assert max(positions) <= 100
    assert {record.state for record in records} <= {"open", "closed"}


def test_counter_is_integer_and_resets() -> None:
    records = parse_scenario(DOCUMENT).build()["counter.visits"]
    values = [int(float(record.state)) for record in records]
    assert values[-1] >= 0
    assert any(later < earlier for earlier, later in zip(values, values[1:], strict=False))
    assert all(float(record.state).is_integer() for record in records)


def test_tracker_states() -> None:
    records = parse_scenario(DOCUMENT).build()["device_tracker.phone"]
    assert {record.state for record in records} <= {"home", "not_home"}


def test_number_uses_precision() -> None:
    record = parse_scenario(DOCUMENT).build()["number.setpoint"][0]
    assert len(record.state.split(".", 1)[1]) == 1


def test_unsupported_type_is_still_rejected() -> None:
    with pytest.raises(ValueError):
        parse_scenario(
            """
scenario: bad
window: [2026-11-01T00:00:00Z, 2026-11-01T01:00:00Z]
entities:
  - id: widget.thing
    type: widget
"""
        ).build()
