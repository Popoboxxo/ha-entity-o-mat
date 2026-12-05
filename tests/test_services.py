"""Service handlers: snapshot/restore/diff wiring and persistence guards."""

from __future__ import annotations

import asyncio
from pathlib import Path

from custom_components.entity_o_mat import services as svc
from custom_components.entity_o_mat.recorder_adapter import EntityTimeline
from custom_components.entity_o_mat.simulator import SensorSpec, generate_sensor
from custom_components.entity_o_mat.snapshot import (
    Snapshot,
    SnapshotMeta,
    SnapshotStatisticsMeta,
    StateRecord,
    StatisticsRecord,
    Window,
)
from custom_components.entity_o_mat.storage import FileJournal, SnapshotIndex

WINDOW = ("2026-11-01T00:00:00Z", "2026-11-01T06:00:00Z")


class _Config:
    def __init__(self, root: Path) -> None:
        self._root = root

    def path(self, *parts: str) -> str:
        return str(self._root.joinpath(*parts))


class _Hass:
    def __init__(self, root: Path) -> None:
        self.config = _Config(root)

    async def async_add_executor_job(self, func, *args):
        return func(*args)


class _Call:
    def __init__(self, **data) -> None:
        self.data = data


def _timeline(entity_id: str, window: Window, *, drop_last: int = 0) -> EntityTimeline:
    states = generate_sensor(entity_id, window, seed=42, spec=SensorSpec(noise_sigma=1))
    return EntityTimeline(
        entity_id=entity_id,
        states=states[: len(states) - drop_last],
        statistics=(StatisticsRecord("2026-11-01T00:00:00Z", mean=120.0, min=110.0, max=130.0),),
        statistics_meta=(SnapshotStatisticsMeta(entity_id, "W", has_sum=False),),
    )


def _patch(monkeypatch, timeline_factory=None):
    monkeypatch.setattr(svc, "SqliteRecorderReader", lambda hass: object())
    monkeypatch.setattr(svc, "read_restore_state", lambda hass, entity_id: None)
    monkeypatch.setattr(
        svc,
        "read_entity_meta",
        lambda hass, entity_id: SnapshotMeta(entity_id=entity_id, unique_id="u1"),
    )

    async def _load(hass, reader, *, entity_id, window, statistic_id=None, restore_state=None):
        factory = timeline_factory or _timeline
        return factory(entity_id, window)

    monkeypatch.setattr(svc, "async_load_entity", _load)


def test_snapshot_dry_run_does_not_persist(tmp_path, monkeypatch) -> None:
    _patch(monkeypatch)
    hass = _Hass(tmp_path)

    response = asyncio.run(
        svc.async_handle_snapshot(
            hass,
            _Call(entity_id="sensor.a", start=WINDOW[0], end=WINDOW[1], dry_run=True),
        )
    )

    assert response["action"] == "snapshot"
    assert response["dry_run"] is True
    assert response["stored"] is False
    assert response["counts"]["states"] > 0
    assert not (tmp_path / "entity_o_mat").exists()
    assert not (tmp_path / ".storage" / "entity_o_mat").exists()


def test_snapshot_commit_persists_blob_index_and_journal(tmp_path, monkeypatch) -> None:
    _patch(monkeypatch)
    hass = _Hass(tmp_path)

    response = asyncio.run(
        svc.async_handle_snapshot(
            hass,
            _Call(entity_id="sensor.a", start=WINDOW[0], end=WINDOW[1], dry_run=False),
        )
    )

    snapshot_id = response["snapshot_id"]
    assert response["stored"] is True
    assert (tmp_path / "entity_o_mat" / "snapshots" / f"{snapshot_id}.tar.gz").is_file()

    index = SnapshotIndex(tmp_path / ".storage" / "entity_o_mat")
    entry = index.get(snapshot_id)
    assert entry is not None
    assert entry.entity_id == "sensor.a"

    journal = FileJournal(tmp_path / ".storage" / "entity_o_mat")
    rows = journal.read()
    assert len(rows) == 1
    assert rows[0]["action"] == "snapshot"
    assert rows[0]["dry_run"] is False


def test_restore_plans_and_journals_without_writing(tmp_path, monkeypatch) -> None:
    _patch(monkeypatch)
    hass = _Hass(tmp_path)

    created = asyncio.run(
        svc.async_handle_snapshot(
            hass,
            _Call(entity_id="sensor.a", start=WINDOW[0], end=WINDOW[1], dry_run=False),
        )
    )
    snapshot_id = created["snapshot_id"]

    response = asyncio.run(
        svc.async_handle_restore(
            hass,
            _Call(
                snapshot_id=snapshot_id,
                entity_id="sensor.copy",
                dry_run=False,
                change_reason="clone for sandbox",
            ),
        )
    )

    assert response["action"] == "restore"
    assert response["entity_id"] == "sensor.copy"
    assert response["change"] == "create"
    assert response["recorder_written"] is False
    assert response["note"] == svc.WRITE_DISABLED_NOTE

    journal = FileJournal(tmp_path / ".storage" / "entity_o_mat")
    rows = journal.read()
    assert [row["action"] for row in rows] == ["snapshot", "restore"]
    assert rows[1]["change_reason"] == "clone for sandbox"


def test_restore_unknown_snapshot_is_rejected(tmp_path, monkeypatch) -> None:
    _patch(monkeypatch)
    hass = _Hass(tmp_path)
    try:
        asyncio.run(svc.async_handle_restore(hass, _Call(snapshot_id="does-not-exist")))
    except Exception as err:  # ServiceValidationError from the fake HA package
        assert "unknown snapshot_id" in str(err)
    else:  # pragma: no cover - defensive
        raise AssertionError("expected a validation error")


def test_diff_reports_changed_timeline(tmp_path, monkeypatch) -> None:
    _patch(monkeypatch, timeline_factory=lambda eid, w: _timeline(eid, w, drop_last=1))
    hass = _Hass(tmp_path)

    left = asyncio.run(
        svc.async_handle_snapshot(
            hass,
            _Call(entity_id="sensor.a", start=WINDOW[0], end=WINDOW[1], dry_run=False),
        )
    )

    _patch(monkeypatch, timeline_factory=lambda eid, w: _timeline(eid, w, drop_last=0))
    right = asyncio.run(
        svc.async_handle_snapshot(
            hass,
            _Call(
                entity_id="sensor.a",
                start="2026-11-01T00:00:00Z",
                end="2026-11-01T06:00:00Z",
                dry_run=False,
            ),
        )
    )

    response = asyncio.run(
        svc.async_handle_diff(
            hass,
            _Call(snapshot_a=left["snapshot_id"], snapshot_b=right["snapshot_id"]),
        )
    )
    assert response["entity_id"] == "sensor.a"
    assert response["identical"] is False
    assert response["states_added"] >= 1


def test_undo_without_receipt_is_rejected(tmp_path, monkeypatch) -> None:
    _patch(monkeypatch)
    hass = _Hass(tmp_path)
    try:
        asyncio.run(svc.async_handle_undo(hass, _Call()))
    except Exception as err:  # ServiceValidationError from the fake HA package
        assert "no restore receipt" in str(err)
    else:  # pragma: no cover - defensive
        raise AssertionError("expected a validation error")


def test_second_undo_of_the_same_receipt_is_rejected(tmp_path, monkeypatch) -> None:
    """Receipts stay on disk, so a repeated undo must not silently "succeed"."""

    class _Outcome:
        receipt_id = "rst_x"
        deleted_states = 0
        deleted_attributes = 0
        deleted_statistics = 0
        removed_states_meta = False
        removed_statistics_meta = False
        applied_at = "2026-11-01T00:00:00Z"

    from custom_components.entity_o_mat.recorder_writer import RestoreReceipt

    receipt = RestoreReceipt(
        receipt_id="rst_x",
        entity_id="sensor.copy",
        snapshot_id="abc",
        applied_at="2026-11-01T00:00:00Z",
        state_row_ids=(1, 2),
    )

    class _Store:
        def __init__(self, _dir):
            pass

        def get(self, _receipt_id):
            return receipt

        def latest(self):
            return receipt

    monkeypatch.setattr(svc, "ReceiptStore", _Store)

    async def _run_undo(fn, *args, **kwargs):
        return _Outcome()

    monkeypatch.setattr(svc, "recorder_executor", lambda hass: _run_undo)

    class _Journal:
        def __init__(self, _dir):
            pass

        def append(self, _entry):
            return None

    monkeypatch.setattr(svc, "FileJournal", _Journal)

    hass = _Hass(tmp_path)
    try:
        asyncio.run(svc.async_handle_undo(hass, _Call(receipt_id="rst_x")))
    except Exception as err:  # ServiceValidationError from the fake HA package
        assert "nothing to undo" in str(err)
    else:  # pragma: no cover - defensive
        raise AssertionError("expected a validation error for a repeated undo")


def _live_snapshot(entity_id: str, window: Window, *, spike: bool) -> Snapshot:
    from custom_components.entity_o_mat.engine import timeline_to_snapshot
    from custom_components.entity_o_mat.recorder_adapter import EntityTimeline
    from custom_components.entity_o_mat.snapshot import SnapshotMeta

    values = [10.0, 10.0, 1000.0 if spike else 10.0, 10.0]
    states = tuple(
        StateRecord(
            f"2026-11-01T0{index}:00:00.000000Z",
            f"{value:.3f}",
        )
        for index, value in enumerate(values)
    )
    return timeline_to_snapshot(
        EntityTimeline(entity_id=entity_id, states=states),
        window,
        meta=SnapshotMeta(entity_id=entity_id),
    )


def _patch_live(monkeypatch, snapshot):
    async def _load(hass, entity_id, window, statistic_id=None):
        return snapshot

    monkeypatch.setattr(svc, "_load_live_snapshot", _load)


def test_sanitize_plan_reports_spike_removal(tmp_path, monkeypatch) -> None:
    _patch(monkeypatch)
    _patch_live(monkeypatch, _live_snapshot("sensor.a", Window(WINDOW[0], WINDOW[1]), spike=True))
    hass = _Hass(tmp_path)

    response = asyncio.run(
        svc.async_handle_sanitize(
            hass,
            _Call(
                entity_id="sensor.a",
                start=WINDOW[0],
                end=WINDOW[1],
                remove_spikes=True,
                spike_replacement="interpolate",
            ),
        )
    )
    assert response["recorder_written"] is False
    assert response["removed_spikes"] == 1
    assert response["note"] == svc.WRITE_DISABLED_NOTE
    assert response["diff"]["states_changed"] == 1


def test_analyze_reports_footprint(tmp_path, monkeypatch) -> None:
    _patch(monkeypatch)
    _patch_live(monkeypatch, _live_snapshot("sensor.a", Window(WINDOW[0], WINDOW[1]), spike=True))
    hass = _Hass(tmp_path)

    report = asyncio.run(
        svc.async_handle_analyze(hass, _Call(entity_id="sensor.a", start=WINDOW[0], end=WINDOW[1]))
    )
    assert report["entity_id"] == "sensor.a"
    assert report["state_count"] == 4
    assert [event["kind"] for event in report["detected_events"]] == ["spike"]
    assert report["snapshot_hash"]


def test_splice_plan_into_target(tmp_path, monkeypatch) -> None:
    from custom_components.entity_o_mat.engine import timeline_to_snapshot
    from custom_components.entity_o_mat.recorder_adapter import EntityTimeline
    from custom_components.entity_o_mat.snapshot import SnapshotMeta

    _patch(monkeypatch)
    source = timeline_to_snapshot(
        EntityTimeline(
            entity_id="sensor.source",
            states=(
                StateRecord("2026-11-01T01:00:00.000000Z", "20.000"),
                StateRecord("2026-11-01T02:00:00.000000Z", "30.000"),
            ),
        ),
        Window(WINDOW[0], WINDOW[1]),
        meta=SnapshotMeta(entity_id="sensor.source"),
    )
    store = svc.SnapshotStore(tmp_path / "entity_o_mat" / "snapshots")
    snapshot_id = store.save(source)

    target = timeline_to_snapshot(
        EntityTimeline(
            entity_id="sensor.target",
            states=(StateRecord("2026-11-01T01:00:00.000000Z", "1.000"),),
        ),
        Window(WINDOW[0], WINDOW[1]),
        meta=SnapshotMeta(entity_id="sensor.target"),
    )
    _patch_live(monkeypatch, target)
    hass = _Hass(tmp_path)

    response = asyncio.run(
        svc.async_handle_splice(
            hass,
            _Call(
                snapshot_id=snapshot_id,
                entity_id="sensor.target",
                strategy="gap_fill",
                dry_run=True,
            ),
        )
    )
    assert response["recorder_written"] is False
    assert response["added_states"] == 1
    assert response["changed_states"] == 0
    assert response["strategy"] == "gap_fill"


def test_operations_lists_receipts(tmp_path, monkeypatch) -> None:
    _patch(monkeypatch)
    hass = _Hass(tmp_path)
    store = svc.ReceiptStore(tmp_path / ".storage" / "entity_o_mat")
    from custom_components.entity_o_mat.recorder_writer import RestoreReceipt

    store.add(
        RestoreReceipt(
            receipt_id="rst_1",
            entity_id="sensor.a",
            snapshot_id="abc",
            applied_at="2026-11-01T00:00:00Z",
        )
    )
    response = asyncio.run(svc.async_handle_operations(hass, _Call(entity_id="sensor.a")))
    assert response["entity_id"] == "sensor.a"
    assert response["receipts"][0]["receipt_id"] == "rst_1"


def test_commit_sandbox_plan_reads_snapshot(tmp_path, monkeypatch) -> None:
    _patch(monkeypatch, timeline_factory=lambda eid, w: _timeline(eid, w))
    hass = _Hass(tmp_path)
    source = svc.timeline_to_snapshot(
        _timeline("sensor.sandbox", Window(WINDOW[0], WINDOW[1])),
        Window(WINDOW[0], WINDOW[1]),
    )
    store = svc.SnapshotStore(tmp_path / "entity_o_mat" / "snapshots")
    snapshot_id = store.save(source)

    target = svc.timeline_to_snapshot(
        _timeline("sensor.target", Window(WINDOW[0], WINDOW[1])),
        Window(WINDOW[0], WINDOW[1]),
    )

    async def _load(hass_, entity_id, window, statistic_id=None):
        return target

    monkeypatch.setattr(svc, "_load_live_snapshot", _load)
    response = asyncio.run(
        svc.async_handle_commit_sandbox(
            hass,
            _Call(entity_id="sensor.target", snapshot_id=snapshot_id),
        )
    )
    assert response["recorder_written"] is False
    assert response["strategy"] == "overwrite"
    assert "diff" in response


def test_sanitize_downsample_is_reported(tmp_path, monkeypatch) -> None:
    _patch(monkeypatch)
    _patch_live(monkeypatch, _live_snapshot("sensor.a", Window(WINDOW[0], WINDOW[1]), spike=False))
    response = asyncio.run(
        svc.async_handle_sanitize(
            _Hass(tmp_path),
            _Call(
                entity_id="sensor.a",
                start=WINDOW[0],
                end=WINDOW[1],
                downsample_seconds=600,
            ),
        )
    )
    assert response["downsampled"] >= 0


def test_replace_statistic_ids_walks_nested_preferences() -> None:
    from custom_components.entity_o_mat.services import _replace_statistic_ids

    payload = {
        "energy_sources": [
            {"type": "grid", "flow_from": [{"stat_energy_from": "sensor.old"}]},
            {"type": "solar", "stat_energy_from": "sensor.old"},
        ],
        "device_consumption": [{"stat_consumption": "sensor.old"}],
        "untouched": "sensor.other",
    }
    changed = _replace_statistic_ids(payload, "sensor.old", "sensor.new")
    assert len(changed) == 3
    assert payload["energy_sources"][0]["flow_from"][0]["stat_energy_from"] == "sensor.new"
    assert payload["device_consumption"][0]["stat_consumption"] == "sensor.new"
    assert payload["untouched"] == "sensor.other"
