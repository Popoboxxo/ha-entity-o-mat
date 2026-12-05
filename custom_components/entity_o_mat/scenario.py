"""Phase 2: scenario YAML -> deterministic synthetic timelines + ground truth.

Scenario documents follow ``docs/architekturkonzept.md`` (chapter 6.4).  The
phase-2 subset supports ``sensor`` (continuous, integrating energy counter) and
``binary_sensor``; other types are rejected with a clear error instead of being
silently ignored.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml

from .simulator import (
    BinarySensorSpec,
    Dropout,
    SensorSpec,
    Spike,
    generate_binary_sensor,
    generate_climate,
    generate_counter,
    generate_cover,
    generate_energy_counter,
    generate_sensor,
    generate_switch,
    generate_tracker,
)
from .snapshot import StateRecord, Window, to_iso_z

EventKind = Literal["spike", "dropout", "reset"]

_DURATION_RE = re.compile(r"^\s*(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>s|m|min|h)\s*$")
_UNIT_SECONDS = {"s": 1, "m": 60, "min": 60, "h": 3600}


def parse_duration(value: str | int) -> int:
    """Parse ``"10s"``, ``"5min"`` or ``"1h"`` into seconds."""
    if isinstance(value, int):
        return value
    match = _DURATION_RE.match(value)
    if match is None:
        raise ValueError(f"unsupported duration {value!r} (use e.g. '10s' or '5min')")
    return int(float(match.group("value")) * _UNIT_SECONDS[match.group("unit")])


@dataclass(frozen=True, slots=True)
class ScenarioEntity:
    entity_id: str
    entity_type: str
    device_class: str | None
    unit: str | None
    signal: dict[str, Any] = field(default_factory=dict)
    enabled: bool = True


@dataclass(frozen=True, slots=True)
class Scenario:
    name: str
    seed: int
    window: Window
    interval_s: int
    entities: tuple[ScenarioEntity, ...]

    def build(self) -> dict[str, tuple[StateRecord, ...]]:
        """Generate the deterministic timelines of every scenario entity."""
        return {
            entity.entity_id: _build_entity(entity, self.window, self.seed)
            for entity in self.entities
        }


def _build_entity(entity: ScenarioEntity, window: Window, seed: int) -> tuple[StateRecord, ...]:
    signal = entity.signal
    if entity.entity_type == "binary_sensor":
        return generate_binary_sensor(
            entity.entity_id,
            window,
            seed=seed,
            interval_s=parse_duration(signal.get("resolution", "10s")),
            spec=BinarySensorSpec(
                on_probability=float(signal.get("on_probability", 0.5)),
                min_dwell_s=parse_duration(signal.get("min_dwell", "5min")),
                max_dwell_s=parse_duration(signal.get("max_dwell", "30min")),
            ),
        )

    if entity.entity_type in ("switch", "light", "fan"):
        return generate_switch(
            entity.entity_id,
            window,
            seed=seed,
            interval_s=parse_duration(signal.get("resolution", "60s")),
            domain=entity.entity_type,
            on_probability=float(signal.get("on_probability", 0.5)),
            min_dwell_s=parse_duration(signal.get("min_dwell", "5min")),
            max_dwell_s=parse_duration(signal.get("max_dwell", "30min")),
        )
    if entity.entity_type == "climate":
        return generate_climate(
            entity.entity_id,
            window,
            seed=seed,
            interval_s=parse_duration(signal.get("resolution", "5min")),
            base=float(signal.get("base", 21)),
            target=float(signal.get("target", 22)),
            noise_sigma=float(signal.get("noise_sigma", 0.2)),
        )
    if entity.entity_type == "cover":
        return generate_cover(
            entity.entity_id,
            window,
            seed=seed,
            interval_s=parse_duration(signal.get("resolution", "5min")),
            travel_s=parse_duration(signal.get("travel", "30min")),
        )
    if entity.entity_type in ("number", "input_number"):
        return generate_sensor(
            entity.entity_id,
            window,
            seed=seed,
            interval_s=parse_duration(signal.get("resolution", "5min")),
            spec=SensorSpec(
                base=float(signal.get("base", 50)),
                daily_amplitude=float(signal.get("daily_amplitude", 10)),
                noise_sigma=float(signal.get("noise_sigma", 1)),
                precision=int(signal.get("precision", 1)),
                unit_of_measurement=entity.unit,
                device_class=entity.device_class,
            ),
        )
    if entity.entity_type == "counter":
        return generate_counter(
            entity.entity_id,
            window,
            seed=seed,
            interval_s=parse_duration(signal.get("resolution", "5min")),
            reset_at=tuple(to_iso_z(item) for item in signal.get("reset_at", [])),
        )
    if entity.entity_type in ("device_tracker", "person"):
        return generate_tracker(
            entity.entity_id,
            window,
            seed=seed,
            interval_s=parse_duration(signal.get("resolution", "5min")),
            home_probability=float(signal.get("home_probability", 0.6)),
        )

    if entity.entity_type != "sensor":
        raise ValueError(
            f"scenario entity {entity.entity_id!r}: unsupported type {entity.entity_type!r}"
        )

    interval_s = parse_duration(signal.get("resolution", "10s"))
    spikes = tuple(
        Spike(
            at=item["at"],
            value=float(item["value"]),
            width_s=parse_duration(item.get("width", "30s")),
        )
        for item in signal.get("spikes", [])
    )
    dropouts = tuple(
        Dropout(start=item["from"], end=item["to"]) for item in signal.get("dropouts", [])
    )
    integrates = bool(signal.get("integrate")) or entity.device_class == "energy"
    if integrates:
        return generate_energy_counter(
            entity.entity_id,
            window,
            seed=seed,
            interval_s=interval_s,
            base=float(signal.get("base", 120)),
            daily_amplitude=float(signal.get("daily_amplitude", 60)),
            reset_at=tuple(to_iso_z(item) for item in signal.get("reset_at", [])),
            precision=int(signal.get("precision", 3)),
            unit_of_measurement=entity.unit or "kWh",
        )

    return generate_sensor(
        entity.entity_id,
        window,
        seed=seed,
        interval_s=interval_s,
        spec=SensorSpec(
            base=float(signal.get("base", 100)),
            daily_amplitude=float(signal.get("daily_amplitude", 20)),
            noise_sigma=float(signal.get("noise_sigma", 1)),
            precision=int(signal.get("precision", 3)),
            unit_of_measurement=entity.unit,
            device_class=entity.device_class,
            spikes=spikes,
            dropouts=dropouts,
        ),
    )


def parse_scenario(document: str | dict[str, Any]) -> Scenario:
    """Validate and normalize a scenario document (YAML text or mapping)."""
    if isinstance(document, str):
        payload = yaml.safe_load(document)
    else:
        payload = document
    if not isinstance(payload, dict):
        raise ValueError("scenario document must be a mapping")

    window_payload = payload.get("window")
    if not isinstance(window_payload, (list, tuple)) or len(window_payload) != 2:
        raise ValueError("scenario.window must be a [start, end] pair")
    window = Window(window_payload[0], window_payload[1])

    resolution = payload.get("resolution") or {}
    entities_payload = payload.get("entities")
    if not isinstance(entities_payload, list) or not entities_payload:
        raise ValueError("scenario.entities must be a non-empty list")

    entities: list[ScenarioEntity] = []
    for item in entities_payload:
        if not isinstance(item, dict) or "id" not in item:
            raise ValueError("every scenario entity needs an 'id'")
        entities.append(
            ScenarioEntity(
                entity_id=str(item["id"]),
                entity_type=str(item.get("type", "sensor")),
                device_class=item.get("device_class"),
                unit=item.get("unit"),
                signal=dict(item.get("signal") or {}),
                enabled=bool(item.get("enabled", True)),
            )
        )

    return Scenario(
        name=str(payload.get("scenario", "unnamed")),
        seed=int(payload.get("seed", 0)),
        window=window,
        interval_s=parse_duration(resolution.get("states", "10s")),
        entities=tuple(entities),
    )


def load_scenario(path: str | Path) -> Scenario:
    """Read and validate a scenario YAML file."""
    return parse_scenario(Path(path).read_text(encoding="utf-8"))


@dataclass(frozen=True, slots=True)
class GroundTruthEvent:
    kind: EventKind
    entity_id: str
    at: str
    until: str | None = None
    value: float | None = None


@dataclass(frozen=True, slots=True)
class GroundTruthReport:
    total: int
    hits: int
    misses: tuple[GroundTruthEvent, ...]
    false_positives: tuple[Any, ...]

    @property
    def hit_rate(self) -> float:
        return 1.0 if self.total == 0 else self.hits / self.total


@dataclass(frozen=True, slots=True)
class GroundTruth:
    """Injected events, so the anomaly scanner can be scored (chapter 6.6)."""

    events: tuple[GroundTruthEvent, ...]

    @classmethod
    def from_scenario(cls, scenario: Scenario) -> GroundTruth:
        events: list[GroundTruthEvent] = []
        for entity in scenario.entities:
            signal = entity.signal
            for spike in signal.get("spikes", []):
                events.append(
                    GroundTruthEvent(
                        kind="spike",
                        entity_id=entity.entity_id,
                        at=to_iso_z(spike["at"]),
                        value=float(spike["value"]),
                    )
                )
            for gap in signal.get("dropouts", []):
                events.append(
                    GroundTruthEvent(
                        kind="dropout",
                        entity_id=entity.entity_id,
                        at=to_iso_z(gap["from"]),
                        until=to_iso_z(gap["to"]),
                    )
                )
            for reset in signal.get("reset_at", []):
                events.append(
                    GroundTruthEvent(
                        kind="reset",
                        entity_id=entity.entity_id,
                        at=to_iso_z(reset),
                    )
                )
        return cls(events=tuple(sorted(events, key=lambda e: (e.entity_id, e.at))))

    def compare(self, detected: Any, *, tolerance_s: int = 600) -> GroundTruthReport:
        """Match detections against the injected events (kind + entity + time).

        ``detected`` is any iterable of objects with ``kind``, ``entity_id`` and
        ``at`` (see :class:`~.analysis.DetectedEvent`).
        """
        from .analysis import event_distance_s  # noqa: PLC0415

        unmatched = list(detected)
        misses: list[GroundTruthEvent] = []
        hits = 0
        for truth in self.events:
            match = next(
                (
                    found
                    for found in unmatched
                    if found.kind == truth.kind
                    and found.entity_id == truth.entity_id
                    and event_distance_s(found.at, truth.at) <= tolerance_s
                ),
                None,
            )
            if match is None:
                misses.append(truth)
            else:
                unmatched.remove(match)
                hits += 1
        return GroundTruthReport(
            total=len(self.events),
            hits=hits,
            misses=tuple(misses),
            false_positives=tuple(unmatched),
        )
