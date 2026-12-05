"""Forensic analysis of a normalized snapshot."""

from __future__ import annotations

from custom_components.entity_o_mat.analysis import analyze_snapshot, detect_spikes
from custom_components.entity_o_mat.snapshot import (
    Snapshot,
    SnapshotMeta,
    StateRecord,
    StatisticsRecord,
    Window,
)

WINDOW = Window("2026-11-01T00:00:00.000000Z", "2026-11-01T08:00:00Z")


def _snapshot(
    states: list[tuple[str, str]], statistics: list[tuple[str, float]] | None = None
) -> Snapshot:
    return Snapshot(
        meta=SnapshotMeta(entity_id="sensor.a"),
        window=WINDOW,
        states=tuple(StateRecord(ts, value) for ts, value in states),
        statistics=tuple(
            StatisticsRecord(ts, mean=mean, state=mean, sum=mean) for ts, mean in (statistics or [])
        ),
    )


def test_footprint_counts_and_missing_statistics_hours() -> None:
    snapshot = _snapshot(
        [
            ("2026-11-01T00:00:00.000000Z", "1.0"),
            ("2026-11-01T01:00:00.000000Z", "1.0"),
            ("2026-11-01T02:00:00.000000Z", "unavailable"),
        ],
        [
            ("2026-11-01T00:00:00.000000Z", 1.0),
            ("2026-11-01T03:00:00.000000Z", 1.0),
        ],
    )
    report = analyze_snapshot(snapshot, gap_factor=3.0)
    assert report["state_count"] == 3
    assert report["statistics_count"] == 2
    assert report["unavailable_states"] == 1
    assert report["statistics_gaps"] == [
        "2026-11-01T01:00:00.000000Z",
        "2026-11-01T02:00:00.000000Z",
    ]
    assert report["estimated_bytes"] > 0
    assert report["snapshot_hash"] if "snapshot_hash" in report else True


def test_state_gaps_are_reported_above_the_threshold() -> None:
    snapshot = _snapshot(
        [
            ("2026-11-01T00:00:00.000000Z", "1.0"),
            ("2026-11-01T00:10:00.000000Z", "1.0"),
            ("2026-11-01T03:00:00.000000Z", "1.0"),
            ("2026-11-01T03:10:00.000000Z", "1.0"),
        ]
    )
    report = analyze_snapshot(snapshot, gap_factor=3.0)
    assert len(report["state_gaps"]) == 1
    assert report["state_gaps"][0]["from"] == "2026-11-01T00:10:00.000000Z"
    assert report["state_gaps"][0]["to"] == "2026-11-01T03:00:00.000000Z"


def test_detected_events_include_the_injected_spike() -> None:
    snapshot = _snapshot(
        [
            ("2026-11-01T00:00:00.000000Z", "10.0"),
            ("2026-11-01T00:10:00.000000Z", "10.0"),
            ("2026-11-01T00:20:00Z", "999.0"),
            ("2026-11-01T00:30:00Z", "10.0"),
            ("2026-11-01T00:40:00Z", "10.0"),
        ]
    )
    report = analyze_snapshot(snapshot)
    assert [event["kind"] for event in report["detected_events"]] == ["spike"]
    assert detect_spikes("sensor.a", snapshot.states)[0].value == 999.0
