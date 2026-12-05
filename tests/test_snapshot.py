"""Snapshot format v1: determinism, dedup, integrity and content addressing."""

from __future__ import annotations

import hashlib
import tarfile

import pytest

from custom_components.entity_o_mat.snapshot import (
    Snapshot,
    SnapshotMeta,
    SnapshotStatisticsMeta,
    SnapshotStore,
    StateRecord,
    StatisticsRecord,
    Window,
    dump_snapshot,
    load_snapshot,
    retarget,
    snapshot_hash,
)

WINDOW = Window("2026-11-01T00:00:00Z", "2026-11-01T06:00:00Z")


def _snapshot() -> Snapshot:
    attributes = {"unit_of_measurement": "°C", "device_class": "temperature"}
    return Snapshot(
        meta=SnapshotMeta(
            entity_id="sensor.living_room",
            unique_id="abc123",
            name="Living Room",
            area_id="living_room",
            unit_of_measurement="°C",
            device_class="temperature",
        ),
        window=WINDOW,
        states=(
            StateRecord("2026-11-01T00:00:00Z", "21.5", attributes),
            StateRecord("2026-11-01T00:10:00Z", "21.7", attributes),
            StateRecord("2026-11-01T00:20:00Z", "unavailable", {}),
        ),
        statistics=(StatisticsRecord("2026-11-01T00:00:00Z", mean=21.6, min=21.5, max=21.7),),
        statistics_meta=(SnapshotStatisticsMeta("sensor.living_room", "°C", has_sum=False),),
        restore_state=StateRecord("2026-11-01T00:20:00Z", "unavailable", {}),
    )


def test_dump_is_byte_identical_across_calls() -> None:
    first = dump_snapshot(_snapshot())
    second = dump_snapshot(_snapshot())
    assert first == second
    assert snapshot_hash(_snapshot()) == snapshot_hash(_snapshot())


def test_load_roundtrips_the_normalized_model() -> None:
    original = _snapshot()
    loaded = load_snapshot(dump_snapshot(original))
    assert loaded == original
    assert snapshot_hash(loaded) == snapshot_hash(original)


def test_identical_attributes_are_stored_once() -> None:
    payload = dump_snapshot(_snapshot())
    loaded = load_snapshot(payload)
    attrs = {
        record.attributes["unit_of_measurement"] for record in loaded.states if record.attributes
    }
    assert attrs == {"°C"}
    # 3 states, 2 distinct attribute maps ({"..."}, {}) -> dedup visible in manifest
    import io
    import json
    import tarfile

    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
        manifest = json.loads(archive.extractfile("manifest.json").read())
    assert manifest["counts"]["attributes"] == 2


def test_tampered_archive_is_rejected() -> None:
    payload = bytearray(dump_snapshot(_snapshot()))
    # Flip a byte inside the compressed body; gzip/tar rarely survives, but
    # the checksum layer must reject it when it does.
    payload[len(payload) // 2] ^= 0xFF
    with pytest.raises((ValueError, OSError, EOFError, tarfile.TarError)):
        load_snapshot(bytes(payload))


def test_store_is_content_addressed_and_deduplicates(tmp_path) -> None:
    store = SnapshotStore(tmp_path / "snapshots")
    first = store.save(_snapshot())
    second = store.save(_snapshot())
    assert first == second
    assert store.exists(first)
    assert len(list((tmp_path / "snapshots").glob("*.tar.gz"))) == 1
    assert store.load(first) == _snapshot()


def test_retarget_keeps_payload_but_clears_identity() -> None:
    clone = retarget(_snapshot(), "sensor.copy")
    assert clone.entity_id == "sensor.copy"
    assert clone.meta.unique_id is None
    assert len(clone.states) == len(_snapshot().states)
    assert snapshot_hash(clone) != snapshot_hash(_snapshot())


def test_window_rejects_inverted_range() -> None:
    with pytest.raises(ValueError):
        Window("2026-11-02T00:00:00Z", "2026-11-01T00:00:00Z")


def test_snapshot_hash_is_sha256_of_archive() -> None:
    payload = dump_snapshot(_snapshot())
    assert snapshot_hash(_snapshot()) == hashlib.sha256(payload).hexdigest()
