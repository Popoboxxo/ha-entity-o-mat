"""Deterministic snapshot format v1.

The snapshot format is defined in ``docs/architekturkonzept.md`` (chapter 7).
It deliberately contains no Home Assistant imports: the format is a plain data
contract so it can be exercised without a running Home Assistant instance.

Determinism is a hard requirement (invariant I4): packing the same normalized
timeline twice must produce byte-identical archives.  Therefore every write
path uses sorted keys, stable separators and a fixed tar/gzip header (mtime 0,
mode 0644, no owner names).
"""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import tarfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SCHEMA_VERSION = "1"

MANIFEST = "manifest.json"
META = "meta.json"
RESTORE_STATE = "restore_state.json"
STATES = "states.jsonl"
ATTRIBUTES = "attributes.json"
STATISTICS = "statistics.jsonl"
SHORT_TERM = "statistics_short_term.jsonl"
STATISTICS_META = "statistics_meta.json"
CHECKSUMS = "checksums.sha256"

_DATA_FILES = (
    META,
    RESTORE_STATE,
    STATES,
    ATTRIBUTES,
    STATISTICS,
    SHORT_TERM,
    STATISTICS_META,
)


def to_iso_z(value: datetime | str | float | int) -> str:
    """Return a canonical UTC ISO-8601 timestamp with ``Z`` suffix.

    Accepts datetimes, ISO strings and recorder epoch seconds.  Naive
    datetimes are interpreted as UTC.
    """
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError("timestamp must not be empty")
        try:
            value = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError as err:
            raise ValueError(f"not an ISO-8601 timestamp: {text!r}") from err
    if isinstance(value, (int, float)):
        value = datetime.fromtimestamp(float(value), tz=UTC)
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _canonical_json(payload: Any) -> str:
    """Serialize ``payload`` deterministically (same value -> same bytes)."""
    return json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )


@dataclass(frozen=True, slots=True)
class Window:
    """Closed observation window of a snapshot."""

    start: str
    end: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "start", to_iso_z(self.start))
        object.__setattr__(self, "end", to_iso_z(self.end))
        if self.start > self.end:
            raise ValueError(f"window start {self.start!r} is after end {self.end!r}")

    def as_dict(self) -> dict[str, str]:
        return {"start": self.start, "end": self.end}


@dataclass(frozen=True, slots=True)
class StateRecord:
    """One entry of the short-term ``states`` history."""

    ts: str
    state: str
    attributes: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "ts", to_iso_z(self.ts))
        object.__setattr__(self, "attributes", dict(self.attributes))


@dataclass(frozen=True, slots=True)
class StatisticsRecord:
    """One row of the long-term ``statistics`` aggregate."""

    ts: str
    mean: float | None = None
    min: float | None = None
    max: float | None = None
    state: float | None = None
    sum: float | None = None
    mean_weight: float | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "ts", to_iso_z(self.ts))
        for name in ("mean", "min", "max", "state", "sum", "mean_weight"):
            value = getattr(self, name)
            if value is not None:
                object.__setattr__(self, name, float(value))

    def as_dict(self) -> dict[str, float | None]:
        return {
            "mean": self.mean,
            "min": self.min,
            "max": self.max,
            "state": self.state,
            "sum": self.sum,
            "mean_weight": self.mean_weight,
        }


@dataclass(frozen=True, slots=True)
class SnapshotMeta:
    """Registry identity of the snapshotted entity (chapter 7, ``meta.json``)."""

    entity_id: str
    unique_id: str | None = None
    name: str | None = None
    area_id: str | None = None
    unit_of_measurement: str | None = None
    device_class: str | None = None
    state_class: str | None = None
    original_name: str | None = None
    icon: str | None = None
    device_id: str | None = None
    entity_category: str | None = None
    disabled_by: str | None = None
    hidden_by: str | None = None
    platform: str | None = None
    config_entry_id: str | None = None
    labels: tuple[str, ...] = ()
    capabilities: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "labels", tuple(self.labels or ()))
        object.__setattr__(self, "capabilities", dict(self.capabilities or {}))

    def as_dict(self) -> dict[str, Any]:
        return {
            "entity_id": self.entity_id,
            "unique_id": self.unique_id,
            "name": self.name,
            "area_id": self.area_id,
            "unit_of_measurement": self.unit_of_measurement,
            "device_class": self.device_class,
            "state_class": self.state_class,
            "original_name": self.original_name,
            "icon": self.icon,
            "device_id": self.device_id,
            "entity_category": self.entity_category,
            "disabled_by": self.disabled_by,
            "hidden_by": self.hidden_by,
            "platform": self.platform,
            "config_entry_id": self.config_entry_id,
            "labels": list(self.labels),
            "capabilities": dict(self.capabilities),
        }


@dataclass(frozen=True, slots=True)
class SnapshotStatisticsMeta:
    """``statistics_meta`` identity of a statistics series."""

    statistic_id: str
    unit_of_measurement: str | None = None
    has_sum: bool = False
    source: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "statistic_id": self.statistic_id,
            "unit_of_measurement": self.unit_of_measurement,
            "has_sum": self.has_sum,
            "source": self.source,
        }


@dataclass(frozen=True, slots=True)
class Snapshot:
    """Normalized, self-contained timeline of a single entity."""

    meta: SnapshotMeta
    window: Window
    states: tuple[StateRecord, ...] = ()
    statistics: tuple[StatisticsRecord, ...] = ()
    short_term: tuple[StatisticsRecord, ...] = ()
    statistics_meta: tuple[SnapshotStatisticsMeta, ...] = ()
    restore_state: StateRecord | None = None

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "states",
            tuple(sorted(self.states, key=lambda item: (item.ts, item.state))),
        )
        object.__setattr__(
            self,
            "statistics",
            tuple(sorted(self.statistics, key=lambda item: item.ts)),
        )
        object.__setattr__(
            self,
            "short_term",
            tuple(sorted(self.short_term, key=lambda item: item.ts)),
        )
        object.__setattr__(
            self,
            "statistics_meta",
            tuple(sorted(self.statistics_meta, key=lambda item: item.statistic_id)),
        )

    @property
    def entity_id(self) -> str:
        return self.meta.entity_id


def _states_jsonl(states: Sequence[StateRecord], attributes: dict[str, Any]) -> tuple[str, bytes]:
    """Encode states and build the deduplicated attributes map."""
    lines: list[str] = []
    for record in states:
        attr_id = _attributes_id(record.attributes)
        attributes[attr_id] = dict(record.attributes)
        lines.append(
            _canonical_json({"ts": record.ts, "state": record.state, "attributes_id": attr_id})
        )
    body = "".join(f"{line}\n" for line in lines).encode("utf-8")
    return STATES, body


def _attributes_id(attributes: Mapping[str, Any]) -> str:
    digest = hashlib.sha256(_canonical_json(dict(attributes)).encode("utf-8"))
    return f"attr_{digest.hexdigest()[:16]}"


def _statistics_jsonl(statistics: Sequence[StatisticsRecord]) -> bytes:
    lines = []
    for record in statistics:
        payload = {"ts": record.ts, **record.as_dict()}
        lines.append(_canonical_json(payload))
    return "".join(f"{line}\n" for line in lines).encode("utf-8")


def dump_snapshot(snapshot: Snapshot) -> bytes:
    """Pack a snapshot into a deterministic ``tar.gz`` (hash-stable, I4)."""
    attributes: dict[str, Any] = {}
    _, states_body = _states_jsonl(snapshot.states, attributes)
    statistics_body = _statistics_jsonl(snapshot.statistics)
    short_term_body = _statistics_jsonl(snapshot.short_term)

    files: dict[str, bytes] = {
        META: _pretty_json(snapshot.meta.as_dict()),
        RESTORE_STATE: _pretty_json(
            None
            if snapshot.restore_state is None
            else {
                "ts": snapshot.restore_state.ts,
                "state": snapshot.restore_state.state,
                "attributes": dict(snapshot.restore_state.attributes),
            }
        ),
        STATES: states_body,
        ATTRIBUTES: _pretty_json(attributes),
        STATISTICS: statistics_body,
        SHORT_TERM: short_term_body,
        STATISTICS_META: _pretty_json([entry.as_dict() for entry in snapshot.statistics_meta]),
    }

    checksums = {name: hashlib.sha256(files[name]).hexdigest() for name in _DATA_FILES}
    files[CHECKSUMS] = "".join(f"{checksums[name]}  {name}\n" for name in sorted(checksums)).encode(
        "utf-8"
    )

    manifest = {
        "schema_version": SCHEMA_VERSION,
        "entity_id": snapshot.entity_id,
        "window": snapshot.window.as_dict(),
        "counts": {
            "states": len(snapshot.states),
            "statistics": len(snapshot.statistics),
            "short_term": len(snapshot.short_term),
            "attributes": len(attributes),
            "statistics_meta": len(snapshot.statistics_meta),
        },
        "hashes": checksums,
    }
    files[MANIFEST] = _pretty_json(manifest)

    return _pack(files)


def _pretty_json(payload: Any) -> bytes:
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2)
    return f"{text}\n".encode()


def _pack(files: Mapping[str, bytes]) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.GNU_FORMAT) as archive:
        for name in sorted(files):
            data = files[name]
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mtime = 0
            info.mode = 0o644
            info.uid = 0
            info.gid = 0
            info.uname = ""
            info.gname = ""
            archive.addfile(info, io.BytesIO(data))

    compressed = io.BytesIO()
    with gzip.GzipFile(
        filename="",
        mode="wb",
        fileobj=compressed,
        compresslevel=9,
        mtime=0,
    ) as gz:
        gz.write(raw.getvalue())
    return compressed.getvalue()


def snapshot_hash(snapshot: Snapshot) -> str:
    """SHA-256 of the packed archive — the identity of a snapshot (I4)."""
    return hashlib.sha256(dump_snapshot(snapshot)).hexdigest()


def load_snapshot(payload: bytes, *, verify: bool = True) -> Snapshot:
    """Read a packed snapshot back into the normalized model."""
    files = _unpack(payload)
    if MANIFEST not in files:
        raise ValueError("snapshot archive has no manifest.json")

    manifest = json.loads(files[MANIFEST].decode("utf-8"))
    if manifest.get("schema_version") != SCHEMA_VERSION:
        raise ValueError(f"unsupported snapshot schema_version {manifest.get('schema_version')!r}")

    if verify:
        _verify_checksums(files, manifest)

    meta = SnapshotMeta(**json.loads(files[META].decode("utf-8")))
    window = Window(**manifest["window"])

    attributes = json.loads(files[ATTRIBUTES].decode("utf-8"))
    states = tuple(
        StateRecord(
            ts=row["ts"],
            state=row["state"],
            attributes=attributes[row["attributes_id"]],
        )
        for row in _jsonl(files[STATES])
    )
    statistics = tuple(
        StatisticsRecord(
            ts=row["ts"],
            mean=row.get("mean"),
            min=row.get("min"),
            max=row.get("max"),
            state=row.get("state"),
            sum=row.get("sum"),
            mean_weight=row.get("mean_weight"),
        )
        for row in _jsonl(files[STATISTICS])
    )
    short_term = tuple(
        StatisticsRecord(
            ts=row["ts"],
            mean=row.get("mean"),
            min=row.get("min"),
            max=row.get("max"),
            state=row.get("state"),
            sum=row.get("sum"),
            mean_weight=row.get("mean_weight"),
        )
        for row in _jsonl(files[SHORT_TERM])
    )
    statistics_meta = tuple(
        SnapshotStatisticsMeta(**entry)
        for entry in json.loads(files[STATISTICS_META].decode("utf-8"))
    )

    restore_payload = json.loads(files[RESTORE_STATE].decode("utf-8"))
    restore_state = (
        None
        if restore_payload is None
        else StateRecord(
            ts=restore_payload["ts"],
            state=restore_payload["state"],
            attributes=restore_payload["attributes"],
        )
    )

    if meta.entity_id != manifest["entity_id"]:
        raise ValueError("manifest entity_id does not match meta.json")

    return Snapshot(
        meta=meta,
        window=window,
        states=states,
        statistics=statistics,
        short_term=short_term,
        statistics_meta=statistics_meta,
        restore_state=restore_state,
    )


def _jsonl(payload: bytes) -> list[dict[str, Any]]:
    text = payload.decode("utf-8")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def _unpack(payload: bytes) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
        for member in archive.getmembers():
            if not member.isfile():
                continue
            handle = archive.extractfile(member)
            if handle is None:
                raise ValueError(f"cannot read archive member {member.name!r}")
            files[member.name] = handle.read()
    return files


def _verify_checksums(files: Mapping[str, bytes], manifest: Mapping[str, Any]) -> None:
    checksum_body = files.get(CHECKSUMS, b"").decode("utf-8")
    listed = {}
    for line in checksum_body.splitlines():
        if not line.strip():
            continue
        digest, _, name = line.partition("  ")
        listed[name] = digest

    for name in _DATA_FILES:
        if name not in files:
            raise ValueError(f"snapshot archive is missing {name!r}")
        actual = hashlib.sha256(files[name]).hexdigest()
        if listed.get(name) != actual:
            raise ValueError(f"checksum mismatch for {name!r}")
        if manifest.get("hashes", {}).get(name) != actual:
            raise ValueError(f"manifest hash mismatch for {name!r}")


class SnapshotStore:
    """Content-addressed snapshot blobs on disk.

    The store keeps one ``<sha256>.tar.gz`` per snapshot.  Identical content
    therefore maps to the same file, which makes the I4 round trip observable
    at the storage layer as well.  All file I/O is synchronous on purpose —
    callers must run it inside ``async_add_executor_job()`` (invariant I1).
    """

    SUFFIX = ".tar.gz"

    def __init__(self, base_dir: str | Path) -> None:
        self.base_dir = Path(base_dir)

    def path_for(self, snapshot_hash_value: str) -> Path:
        return self.base_dir / f"{snapshot_hash_value}{self.SUFFIX}"

    def save(self, snapshot: Snapshot) -> str:
        """Write the snapshot and return its content hash (deduplicated)."""
        payload = dump_snapshot(snapshot)
        digest = hashlib.sha256(payload).hexdigest()
        target = self.path_for(digest)
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            temp = target.with_suffix(f"{self.SUFFIX}.tmp")
            temp.write_bytes(payload)
            temp.replace(target)
        return digest

    def load(self, snapshot_hash_value: str) -> Snapshot:
        return load_snapshot(self.path_for(snapshot_hash_value).read_bytes())

    def exists(self, snapshot_hash_value: str) -> bool:
        return self.path_for(snapshot_hash_value).is_file()


def retarget(snapshot: Snapshot, entity_id: str) -> Snapshot:
    """Return the same timeline addressed to another entity (restore/clone).

    The ``unique_id`` is cleared: a cloned entity must get a fresh registry
    identity, otherwise Home Assistant would treat it as the original.
    """
    return replace(snapshot, meta=replace(snapshot.meta, entity_id=entity_id, unique_id=None))
