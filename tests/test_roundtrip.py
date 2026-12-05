"""Invariant I4: hash(snapshot(restore(snapshot(x)))) == hash(snapshot(x))."""

from __future__ import annotations

from custom_components.entity_o_mat.engine import (
    Journal,
    commit,
    diff_snapshots,
    plan_restore,
    plan_snapshot,
    timeline_to_snapshot,
)
from custom_components.entity_o_mat.recorder_adapter import EntityTimeline
from custom_components.entity_o_mat.simulator import (
    SensorSpec,
    Spike,
    generate_sensor,
)
from custom_components.entity_o_mat.snapshot import (
    SnapshotStatisticsMeta,
    StatisticsRecord,
    Window,
    dump_snapshot,
    load_snapshot,
    snapshot_hash,
)

WINDOW = Window("2026-11-01T00:00:00Z", "2026-11-01T06:00:00Z")


def _timeline(entity_id: str = "sensor.sim_power") -> EntityTimeline:
    states = generate_sensor(
        entity_id,
        WINDOW,
        seed=42,
        spec=SensorSpec(
            base=120,
            daily_amplitude=60,
            noise_sigma=3,
            spikes=(Spike("2026-11-01T03:00:00Z", value=4200, width_s=30),),
        ),
    )
    return EntityTimeline(
        entity_id=entity_id,
        states=states,
        statistics=(StatisticsRecord("2026-11-01T00:00:00Z", mean=120.0, min=110.0, max=130.0),),
        statistics_meta=(SnapshotStatisticsMeta(entity_id, "W", has_sum=False),),
    )


def test_i4_roundtrip_via_plan_and_commit() -> None:
    source = timeline_to_snapshot(_timeline(), WINDOW)

    plan = plan_snapshot(_timeline(), WINDOW)
    commit(plan)

    restore_plan = plan_restore(source)
    result = commit(restore_plan)

    assert snapshot_hash(result.snapshot) == snapshot_hash(source)
    assert result.journal.dry_run is True


def test_i4_holds_through_packed_storage() -> None:
    source = timeline_to_snapshot(_timeline(), WINDOW)
    reloaded = load_snapshot(dump_snapshot(source))
    result = commit(plan_restore(reloaded))
    assert snapshot_hash(result.snapshot) == snapshot_hash(source)


def test_restore_plan_reports_create_update_and_noop() -> None:
    source = timeline_to_snapshot(_timeline(), WINDOW)
    assert plan_restore(source).change == "create"
    assert plan_restore(source, current=source).change == "noop"

    other = timeline_to_snapshot(_timeline(), WINDOW)
    other = commit(plan_snapshot(_timeline(), WINDOW)).snapshot
    assert plan_restore(source, current=other).change in {"update", "noop"}


def test_restore_onto_new_entity_keeps_payload() -> None:
    source = timeline_to_snapshot(_timeline(), WINDOW)
    plan = plan_restore(source, target_entity_id="sensor.clone")
    result = commit(plan).snapshot
    assert result.entity_id == "sensor.clone"
    assert len(result.states) == len(source.states)
    assert snapshot_hash(result) != snapshot_hash(source)


def test_dry_run_defaults_to_true() -> None:
    plan = plan_snapshot(_timeline(), WINDOW)
    assert plan.dry_run is True
    assert plan.describe().startswith("[DRY-RUN]")


def test_journal_records_each_commit() -> None:
    journal = Journal()
    source = timeline_to_snapshot(_timeline(), WINDOW)
    commit(plan_restore(source), journal=journal)
    commit(plan_restore(source, target_entity_id="sensor.copy"), journal=journal)
    assert len(journal) == 2
    assert journal.entries[0].action == "restore"
    assert all(entry.snapshot_hash for entry in journal)


def test_diff_detects_identical_and_changed_timelines() -> None:
    source = timeline_to_snapshot(_timeline(), WINDOW)
    assert diff_snapshots(source, source).identical

    changed_timeline = _timeline()
    changed = timeline_to_snapshot(
        EntityTimeline(
            entity_id=changed_timeline.entity_id,
            states=changed_timeline.states[:-1],
            statistics=changed_timeline.statistics,
            statistics_meta=changed_timeline.statistics_meta,
        ),
        WINDOW,
    )
    diff = diff_snapshots(source, changed)
    assert not diff.identical
    assert diff.states_removed == 1


def test_warnings_flag_empty_coverage() -> None:
    empty = EntityTimeline(entity_id="sensor.empty", states=(), statistics=())
    plan = plan_snapshot(empty, WINDOW)
    assert "snapshot contains no states" in plan.warnings


def test_diff_allows_cross_entity_comparison() -> None:
    source = timeline_to_snapshot(_timeline(), WINDOW)
    clone = commit(plan_restore(source, target_entity_id="sensor.clone")).snapshot
    difference = diff_snapshots(source, clone)
    assert difference.identical
    assert difference.entity_id == source.entity_id
    assert difference.entity_b == "sensor.clone"
