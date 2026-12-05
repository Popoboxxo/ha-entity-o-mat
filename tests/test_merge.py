"""Splice strategies on normalized snapshots."""

from __future__ import annotations

from custom_components.entity_o_mat.merge import splice_snapshots
from custom_components.entity_o_mat.snapshot import (
    Snapshot,
    SnapshotMeta,
    StateRecord,
    StatisticsRecord,
    Window,
)

WINDOW = Window("2026-11-01T00:00:00.000000Z", "2026-11-01T04:00:00Z")


def _snapshot(name: str, states: list[tuple[str, str]], sums: list[float]) -> Snapshot:
    return Snapshot(
        meta=SnapshotMeta(entity_id=name),
        window=WINDOW,
        states=tuple(StateRecord(ts, value) for ts, value in states),
        statistics=tuple(
            StatisticsRecord(f"2026-11-01T0{index}:00:00Z", mean=value, sum=value)
            for index, value in enumerate(sums)
        ),
    )


def test_gap_fill_only_adds_missing_timestamps() -> None:
    source = _snapshot(
        "sensor.source",
        [("2026-11-01T01:00:00.000000Z", "10"), ("2026-11-01T02:00:00.000000Z", "20")],
        [10.0],
    )
    target = _snapshot(
        "sensor.target",
        [("2026-11-01T01:00:00.000000Z", "1"), ("2026-11-01T03:00:00.000000Z", "3")],
        [1.0],
    )

    result = splice_snapshots(source, target, strategy="gap_fill")
    values = {record.ts: record.state for record in result.snapshot.states}
    assert values["2026-11-01T01:00:00.000000Z"] == "1"  # target kept
    assert values["2026-11-01T02:00:00.000000Z"] == "20"  # gap filled
    assert result.added_states == 1
    assert result.changed_states == 0


def test_overwrite_replaces_the_whole_window() -> None:
    source = _snapshot(
        "sensor.source",
        [("2026-11-01T01:00:00.000000Z", "10")],
        [10.0],
    )
    target = _snapshot(
        "sensor.target",
        [
            ("2026-11-01T01:00:00.000000Z", "1"),
            ("2026-11-01T02:00:00.000000Z", "2"),
        ],
        [1.0, 2.0],
    )

    result = splice_snapshots(
        source,
        target,
        start="2026-11-01T00:00:00.000000Z",
        end="2026-11-01T04:00:00Z",
        strategy="overwrite",
    )
    values = {record.ts: record.state for record in result.snapshot.states}
    assert values == {"2026-11-01T01:00:00.000000Z": "10"}
    assert result.dropped_target_states == 2
    assert len(result.snapshot.statistics) == 1


def test_additive_merges_numeric_values_and_sums() -> None:
    source = _snapshot(
        "sensor.source",
        [("2026-11-01T01:00:00.000000Z", "2.5")],
        [5.0],
    )
    target = _snapshot(
        "sensor.target",
        [("2026-11-01T01:00:00.000000Z", "1.5")],
        [10.0],
    )

    result = splice_snapshots(source, target, strategy="additive")
    assert result.snapshot.states[0].state == "4.0"
    assert result.snapshot.statistics[0].sum == 15.0
    assert result.changed_states == 1
    assert result.changed_statistics == 1


def test_splice_keeps_target_identity() -> None:
    source = _snapshot("sensor.source", [], [])
    target = _snapshot("sensor.target", [], [])
    result = splice_snapshots(source, target)
    assert result.snapshot.entity_id == "sensor.target"
