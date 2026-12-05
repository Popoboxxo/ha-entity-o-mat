"""Runtime entities for clones and simulations.

A clone or simulated entity is not only history: it needs a live Home Assistant
entity object.  The registry entry carries the identity; this module keeps the
specification (name, state, attributes) in ``.storage/entity_o_mat/runtime.json``
and re-creates the entity objects on startup.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from .const import DOMAIN

RUNTIME_FILE = "runtime_entities.json"
RUNS_FILE = "simulation_runs.json"


@dataclass(frozen=True, slots=True)
class RuntimeEntitySpec:
    entity_id: str
    unique_id: str
    name: str
    state: str
    platform: str = "sensor"
    attributes: dict[str, Any] = field(default_factory=dict)
    unit_of_measurement: str | None = None
    device_class: str | None = None
    kind: str = "clone"
    run_id: str | None = None

    @property
    def simulated(self) -> bool:
        return self.kind == "simulation"

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, payload: dict[str, Any]) -> RuntimeEntitySpec:
        return cls(
            entity_id=payload["entity_id"],
            unique_id=payload["unique_id"],
            name=payload.get("name") or payload["entity_id"],
            state=str(payload.get("state", "")),
            platform=payload.get("platform", "sensor"),
            attributes=dict(payload.get("attributes") or {}),
            unit_of_measurement=payload.get("unit_of_measurement"),
            device_class=payload.get("device_class"),
            kind=payload.get("kind", "clone"),
            run_id=payload.get("run_id"),
        )


def _storage_dir(hass: Any) -> Path:
    return Path(hass.config.path(".storage", DOMAIN))


def _load(path: Path) -> dict[str, dict[str, Any]]:
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _save(path: Path, payload: dict[str, dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".json.tmp")
    temp.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temp.replace(path)


def load_specs(hass: Any) -> list[RuntimeEntitySpec]:
    payload = _load(_storage_dir(hass) / RUNTIME_FILE)
    return [RuntimeEntitySpec.from_dict(item) for item in payload.values()]


def save_spec(hass: Any, spec: RuntimeEntitySpec) -> None:
    path = _storage_dir(hass) / RUNTIME_FILE
    payload = _load(path)
    payload[spec.entity_id] = spec.as_dict()
    _save(path, payload)


def delete_spec(hass: Any, entity_id: str) -> None:
    path = _storage_dir(hass) / RUNTIME_FILE
    payload = _load(path)
    if payload.pop(entity_id, None) is not None:
        _save(path, payload)


def load_runs(hass: Any) -> list[dict[str, Any]]:
    payload = _load(_storage_dir(hass) / RUNS_FILE)
    return sorted(payload.values(), key=lambda item: item.get("started_at", ""))


def save_run(hass: Any, run: dict[str, Any]) -> None:
    path = _storage_dir(hass) / RUNS_FILE
    payload = _load(path)
    payload[run["run_id"]] = run
    _save(path, payload)


def delete_run(hass: Any, run_id: str) -> None:
    path = _storage_dir(hass) / RUNS_FILE
    payload = _load(path)
    if payload.pop(run_id, None) is not None:
        _save(path, payload)
