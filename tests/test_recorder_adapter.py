"""Recorder adapter: row mapping and executor-only orchestration."""

from __future__ import annotations

import asyncio

import pytest

from custom_components.entity_o_mat.recorder_adapter import (
    EntityTimeline,
    async_load_entity,
    meta_from_registry_entry,
    recorder_epoch_to_iso,
    state_record_from_row,
    statistics_meta_from_row,
    statistics_record_from_row,
)
from custom_components.entity_o_mat.snapshot import Window

WINDOW = Window("2026-11-01T00:00:00Z", "2026-11-01T06:00:00Z")
EPOCH = 1793491200.0  # 2026-11-01T00:00:00Z


def test_state_row_maps_epoch_and_shared_attributes() -> None:
    row = {
        "state": "21.5",
        "last_changed_ts": EPOCH,
        "shared_attrs": '{"unit_of_measurement": "\u00b0C"}',
    }
    record = state_record_from_row(row)
    assert record.ts == "2026-11-01T00:00:00.000000Z"
    assert record.state == "21.5"
    assert record.attributes == {"unit_of_measurement": "°C"}


def test_state_row_accepts_datetime_and_plain_attributes() -> None:
    from datetime import UTC, datetime

    row = {
        "state": "on",
        "last_changed": datetime(2026, 11, 1, 1, tzinfo=UTC),
        "attributes": {"friendly_name": "Lamp"},
    }
    record = state_record_from_row(row)
    assert record.ts == "2026-11-01T01:00:00.000000Z"
    assert record.attributes == {"friendly_name": "Lamp"}


def test_statistics_row_maps_optional_columns() -> None:
    row = {
        "start_ts": EPOCH,
        "mean": 1.5,
        "min": 1.0,
        "max": 2.0,
        "state": None,
        "sum": 3.25,
    }
    record = statistics_record_from_row(row)
    assert record.mean == 1.5
    assert record.state is None
    assert record.sum == 3.25


def test_missing_timestamp_is_a_clear_error() -> None:
    with pytest.raises(ValueError):
        state_record_from_row({"state": "on"})


def test_statistics_meta_defaults() -> None:
    meta = statistics_meta_from_row("sensor.energy", {"has_sum": True})
    assert meta.statistic_id == "sensor.energy"
    assert meta.has_sum is True


def test_registry_meta_mapping() -> None:
    meta = meta_from_registry_entry(
        "sensor.a",
        {"unique_id": "u1", "original_name": "Sensor A", "area_id": "kitchen"},
    )
    assert meta.name == "Sensor A"
    assert meta.unique_id == "u1"


def test_epoch_helper_is_utc() -> None:
    assert recorder_epoch_to_iso(EPOCH) == "2026-11-01T00:00:00.000000Z"


class _FakeHass:
    def __init__(self) -> None:
        self.executor_calls = 0

    async def async_add_executor_job(self, func, *args):
        self.executor_calls += 1
        return func(*args)


class _FakeReader:
    def __init__(self) -> None:
        self.calls: list[str] = []

    def fetch_states(self, entity_id, window):
        self.calls.append("states")
        return [
            {"state": "1", "last_changed_ts": EPOCH, "attributes": {}},
            # outside the window -> must be filtered out
            {"state": "2", "last_changed_ts": EPOCH + 7 * 3600, "attributes": {}},
        ]

    def fetch_statistics(self, statistic_id, window):
        self.calls.append("statistics")
        return [{"start_ts": EPOCH, "mean": 1.0, "sum": 1.0}]

    def fetch_short_term(self, statistic_id, window):
        self.calls.append("short_term")
        return [{"start_ts": EPOCH, "mean": 1.0, "sum": 1.0}]

    def fetch_statistics_meta(self, statistic_id):
        self.calls.append("meta")
        return {"statistic_id": statistic_id, "has_sum": True}


def test_async_load_entity_uses_one_executor_hop_and_filters_window() -> None:
    hass = _FakeHass()
    reader = _FakeReader()
    timeline = asyncio.run(async_load_entity(hass, reader, entity_id="sensor.a", window=WINDOW))
    assert isinstance(timeline, EntityTimeline)
    assert hass.executor_calls == 1
    assert len(timeline.states) == 1
    assert len(timeline.statistics) == 1
    assert timeline.statistics_meta[0].has_sum is True


def test_async_load_entity_without_statistics_meta() -> None:
    class _NoMetaReader(_FakeReader):
        def fetch_statistics_meta(self, statistic_id):
            self.calls.append("meta")
            return None

    timeline = asyncio.run(
        async_load_entity(_FakeHass(), _NoMetaReader(), entity_id="sensor.a", window=WINDOW)
    )
    assert timeline.statistics_meta == ()
