"""Sanitization: spikes, dropouts, scaling and sum recalibration."""

from __future__ import annotations

from custom_components.entity_o_mat.sanitize import SanitizeOptions, sanitize_snapshot
from custom_components.entity_o_mat.snapshot import (
    Snapshot,
    SnapshotMeta,
    StateRecord,
    StatisticsRecord,
    Window,
)

WINDOW = Window("2026-11-01T00:00:00Z", "2026-11-01T06:00:00Z")


def _snapshot(
    states: list[tuple[str, str]],
    statistics: list[tuple[str, float, float]] | None = None,
) -> Snapshot:
    rows = statistics or []
    return Snapshot(
        meta=SnapshotMeta(entity_id="sensor.a"),
        window=WINDOW,
        states=tuple(StateRecord(ts, value, {"unit_of_measurement": "W"}) for ts, value in states),
        statistics=tuple(
            StatisticsRecord(ts, mean=mean, min=mean, max=mean, state=mean, sum=total)
            for ts, mean, total in rows
        ),
    )


def _series(values: list[float]) -> list[tuple[str, str]]:
    return [(f"2026-11-01T0{index}:00:00Z", f"{value:.3f}") for index, value in enumerate(values)]


def test_spike_interpolation_replaces_the_outlier() -> None:
    snapshot = _snapshot(_series([10, 10, 1000, 10, 10]))
    result = sanitize_snapshot(
        snapshot,
        SanitizeOptions(remove_spikes=True, spike_replacement="interpolate"),
    )
    values = [float(record.state) for record in result.snapshot.states]
    assert result.removed_spikes == 1
    assert values[2] == 10.0
    assert len(values) == 5


def test_spike_drop_removes_the_outlier() -> None:
    snapshot = _snapshot(_series([10, 10, 1000, 10, 10]))
    result = sanitize_snapshot(
        snapshot, SanitizeOptions(remove_spikes=True, spike_replacement="drop")
    )
    assert result.removed_spikes == 1
    assert len(result.snapshot.states) == 4


def test_dropouts_are_removed_on_request() -> None:
    snapshot = _snapshot(
        [
            ("2026-11-01T00:00:00Z", "1.0"),
            ("2026-11-01T01:00:00Z", "unavailable"),
            ("2026-11-01T02:00:00Z", "1.0"),
        ]
    )
    result = sanitize_snapshot(snapshot, SanitizeOptions(remove_dropouts=True))
    assert result.removed_dropouts == 1
    assert [record.state for record in result.snapshot.states] == ["1.0", "1.0"]


def test_scale_multiplies_states_and_statistics() -> None:
    snapshot = _snapshot(_series([1.0, 2.0]), [("2026-11-01T00:00:00Z", 10.0, 100.0)])
    result = sanitize_snapshot(snapshot, SanitizeOptions(scale=2.0))
    assert [float(record.state) for record in result.snapshot.states] == [2.0, 4.0]
    assert result.snapshot.statistics[0].mean == 20.0
    assert result.snapshot.statistics[0].sum == 200.0
    assert result.scaled_states == 2


def test_recalibrate_sum_stays_monotonic_across_a_reset() -> None:
    snapshot = _snapshot(
        _series([1, 1, 1, 1]),
        [
            ("2026-11-01T00:00:00Z", 10.0, 10.0),
            ("2026-11-01T01:00:00Z", 20.0, 20.0),
            ("2026-11-01T02:00:00Z", 5.0, 0.0),  # meter reset
            ("2026-11-01T03:00:00Z", 15.0, 10.0),
        ],
    )
    result = sanitize_snapshot(snapshot, SanitizeOptions(recalibrate_sum=True))
    sums = [row.sum for row in result.snapshot.statistics]
    assert sums == [10.0, 20.0, 20.0, 30.0]
    assert sums == sorted(sums)


def test_recalibrate_without_statistics_is_a_noop() -> None:
    snapshot = _snapshot(_series([1.0]))
    result = sanitize_snapshot(snapshot, SanitizeOptions(recalibrate_sum=True))
    assert result.recalibrated == 0
    assert result.snapshot.statistics == ()


def test_downsample_averages_numeric_states() -> None:
    snapshot = _snapshot(
        [
            ("2026-11-01T00:00:00Z", "1.000"),
            ("2026-11-01T00:01:00Z", "3.000"),
            ("2026-11-01T00:10:00Z", "5.000"),
        ]
    )
    result = sanitize_snapshot(snapshot, SanitizeOptions(downsample_seconds=600))
    assert result.downsampled == 1
    assert len(result.snapshot.states) == 2
    assert float(result.snapshot.states[0].state) == 2.0
