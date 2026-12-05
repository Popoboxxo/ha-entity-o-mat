"""Persistent index and journal on top of the snapshot blobs.

Layout (see ``docs/architekturkonzept.md``, chapter 7):

```
.storage/entity_o_mat/index.json      # snapshot metadata, keyed by content hash
.storage/entity_o_mat/journal.jsonl   # append-only audit trail (I2)
entity_o_mat/snapshots/<sha256>.tar.gz
```

All functions are synchronous on purpose: the service layer calls them through
``async_add_executor_job()`` so no file I/O runs on the event loop (I1).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .engine import JournalEntry
from .snapshot import Snapshot

INDEX_FILE = "index.json"
JOURNAL_FILE = "journal.jsonl"


@dataclass(frozen=True, slots=True)
class SnapshotIndexEntry:
    """One row of the snapshot index."""

    snapshot_id: str
    entity_id: str
    created_at: str
    window: dict[str, str]
    counts: dict[str, int]

    def as_dict(self) -> dict[str, Any]:
        return {
            "snapshot_id": self.snapshot_id,
            "entity_id": self.entity_id,
            "created_at": self.created_at,
            "window": self.window,
            "counts": self.counts,
        }

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> SnapshotIndexEntry:
        return cls(
            snapshot_id=payload["snapshot_id"],
            entity_id=payload["entity_id"],
            created_at=payload["created_at"],
            window=dict(payload["window"]),
            counts=dict(payload["counts"]),
        )

    @classmethod
    def from_snapshot(
        cls, snapshot_id: str, snapshot: Snapshot, created_at: str
    ) -> SnapshotIndexEntry:
        return cls(
            snapshot_id=snapshot_id,
            entity_id=snapshot.entity_id,
            created_at=created_at,
            window=snapshot.window.as_dict(),
            counts={
                "states": len(snapshot.states),
                "statistics": len(snapshot.statistics),
                "short_term": len(snapshot.short_term),
                "statistics_meta": len(snapshot.statistics_meta),
            },
        )


class SnapshotIndex:
    """JSON index of stored snapshot blobs."""

    def __init__(self, storage_dir: str | Path) -> None:
        self.storage_dir = Path(storage_dir)
        self.path = self.storage_dir / INDEX_FILE

    def _load(self) -> dict[str, dict[str, Any]]:
        if not self.path.is_file():
            return {}
        payload = json.loads(self.path.read_text(encoding="utf-8"))
        return payload if isinstance(payload, dict) else {}

    def all(self) -> list[SnapshotIndexEntry]:
        entries = [SnapshotIndexEntry.from_dict(item) for item in self._load().values()]
        return sorted(entries, key=lambda item: (item.created_at, item.snapshot_id))

    def get(self, snapshot_id: str) -> SnapshotIndexEntry | None:
        payload = self._load().get(snapshot_id)
        return None if payload is None else SnapshotIndexEntry.from_dict(payload)

    def add(self, entry: SnapshotIndexEntry) -> SnapshotIndexEntry:
        payload = self._load()
        payload[entry.snapshot_id] = entry.as_dict()
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".json.tmp")
        temp.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        temp.replace(self.path)
        return entry


class FileJournal:
    """Append-only JSONL journal (invariant I2)."""

    def __init__(self, storage_dir: str | Path) -> None:
        self.storage_dir = Path(storage_dir)
        self.path = self.storage_dir / JOURNAL_FILE

    def append(self, entry: JournalEntry) -> JournalEntry:
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry.as_dict(), ensure_ascii=False) + "\n")
        return entry

    def read(self) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        return [
            json.loads(line)
            for line in self.path.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]

    def __len__(self) -> int:
        return len(self.read())


class ReceiptStore:
    """Persistent inventory of restore receipts (needed for undo)."""

    def __init__(self, storage_dir: str | Path) -> None:
        self.storage_dir = Path(storage_dir)
        self.path = self.storage_dir / "receipts.json"

    def _load(self) -> dict[str, dict[str, Any]]:
        if not self.path.is_file():
            return {}
        payload = json.loads(self.path.read_text(encoding="utf-8"))
        return payload if isinstance(payload, dict) else {}

    def _save(self, payload: dict[str, dict[str, Any]]) -> None:
        self.storage_dir.mkdir(parents=True, exist_ok=True)
        temp = self.path.with_suffix(".json.tmp")
        temp.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        temp.replace(self.path)

    def add(self, receipt: Any) -> Any:
        payload = self._load()
        payload[receipt.receipt_id] = receipt.as_dict()
        self._save(payload)
        return receipt

    def get(self, receipt_id: str) -> Any:
        from .recorder_writer import RestoreReceipt  # noqa: PLC0415

        payload = self._load().get(receipt_id)
        return None if payload is None else RestoreReceipt.from_dict(payload)

    def latest(self) -> Any:
        from .recorder_writer import RestoreReceipt  # noqa: PLC0415

        payload = self._load()
        if not payload:
            return None
        newest = max(payload.values(), key=lambda item: item.get("applied_at", ""))
        return RestoreReceipt.from_dict(newest)

    def all(self) -> list[Any]:
        from .recorder_writer import RestoreReceipt  # noqa: PLC0415

        entries = [RestoreReceipt.from_dict(item) for item in self._load().values()]
        return sorted(entries, key=lambda item: item.applied_at)
