"""Persistent index and JSONL journal."""

from __future__ import annotations

from custom_components.entity_o_mat.engine import JournalEntry
from custom_components.entity_o_mat.storage import (
    FileJournal,
    SnapshotIndex,
    SnapshotIndexEntry,
)


def _entry(snapshot_id: str = "abc") -> SnapshotIndexEntry:
    return SnapshotIndexEntry(
        snapshot_id=snapshot_id,
        entity_id="sensor.a",
        created_at="2026-11-01T00:00:00.000000Z",
        window={"start": "2026-11-01T00:00:00Z", "end": "2026-11-02T00:00:00Z"},
        counts={"states": 3, "statistics": 1, "statistics_meta": 1},
    )


def test_index_roundtrip(tmp_path) -> None:
    index = SnapshotIndex(tmp_path)
    assert index.all() == []
    index.add(_entry())
    loaded = index.get("abc")
    assert loaded is not None
    assert loaded.entity_id == "sensor.a"
    assert loaded.counts["states"] == 3
    assert [item.snapshot_id for item in index.all()] == ["abc"]


def test_index_is_sorted_and_deduplicated(tmp_path) -> None:
    index = SnapshotIndex(tmp_path)
    index.add(_entry("b"))
    index.add(_entry("a"))
    index.add(_entry("b"))
    assert [item.snapshot_id for item in index.all()] == ["a", "b"]


def test_journal_appends_and_reads(tmp_path) -> None:
    journal = FileJournal(tmp_path)
    assert len(journal) == 0
    journal.append(
        JournalEntry(
            ts="2026-11-01T00:00:00Z",
            action="snapshot",
            entity_id="sensor.a",
            snapshot_hash="h1",
            dry_run=False,
        )
    )
    journal.append(
        JournalEntry(
            ts="2026-11-01T00:01:00Z",
            action="restore",
            entity_id="sensor.a",
            snapshot_hash="h1",
            dry_run=True,
        )
    )
    rows = journal.read()
    assert len(rows) == 2
    assert rows[0]["action"] == "snapshot"
    assert rows[1]["dry_run"] is True
