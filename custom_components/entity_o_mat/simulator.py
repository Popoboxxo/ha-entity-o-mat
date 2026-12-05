"""Deterministic synthetic entities — phase-1 seed of the fifth pillar.

The full simulator (scenario YAML, virtual clock, recorder writer) is roadmap
phase 2.  Phase 1 only needs *reproducible* input data so the snapshot round
trip (invariant I4) can be verified without touching production history.

Design rules taken from ``docs/architekturkonzept.md`` (chapter 6):

* every value is a pure function of ``seed`` + timestamps,
* the state string uses the same shape Home Assistant would store
  (``"42.000"``, ``"on"``, ``"unavailable"``),
* injected events (spikes, dropouts, counter resets) are explicit, so the
  anomaly scanner of phase 2 can compare against a ground truth.

The module has no Home Assistant import: it emits :class:`StateRecord` objects
and is therefore testable with plain ``pytest``.
"""

from __future__ import annotations

import math
import random
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from .snapshot import StateRecord, Window, to_iso_z

DEFAULT_INTERVAL_S = 600


@dataclass(frozen=True, slots=True)
class Spike:
    """Injected high-value burst (``firmware_spike`` scenario)."""

    at: str
    value: float
    width_s: int = 30

    def __post_init__(self) -> None:
        object.__setattr__(self, "at", to_iso_z(self.at))


@dataclass(frozen=True, slots=True)
class Dropout:
    """Injected ``unavailable`` gap (``flapping_sensor`` / outage scenario)."""

    start: str
    end: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "start", to_iso_z(self.start))
        object.__setattr__(self, "end", to_iso_z(self.end))


@dataclass(frozen=True, slots=True)
class SensorSpec:
    """Signal definition for a continuous numeric sensor."""

    base: float = 100.0
    daily_amplitude: float = 20.0
    noise_sigma: float = 1.0
    precision: int = 3
    unit_of_measurement: str | None = None
    device_class: str | None = None
    spikes: tuple[Spike, ...] = ()
    dropouts: tuple[Dropout, ...] = ()
    attributes: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class BinarySensorSpec:
    """Two-state signal with a bounded dwell time."""

    on_probability: float = 0.5
    min_dwell_s: int = 300
    max_dwell_s: int = 1800


def _parse_ts(value: str | datetime | float) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    parsed = datetime.fromisoformat(to_iso_z(value).replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _timestamps(window: Window, interval_s: int) -> Iterator[datetime]:
    if interval_s <= 0:
        raise ValueError("interval_s must be positive")
    start = _parse_ts(window.start)
    end = _parse_ts(window.end)
    step = timedelta(seconds=interval_s)
    current = start
    while current <= end:
        yield current
        current += step


def _in_dropout(moment: datetime, dropouts: Sequence[Dropout]) -> bool:
    return any(_parse_ts(gap.start) <= moment < _parse_ts(gap.end) for gap in dropouts)


def _spike_value(moment: datetime, spec: SensorSpec) -> float | None:
    for spike in spec.spikes:
        begin = _parse_ts(spike.at)
        if begin <= moment < begin + timedelta(seconds=spike.width_s):
            return spike.value
    return None


def _format_state(value: float, precision: int) -> str:
    """Render like Home Assistant: fixed decimals, no exponent, no ``-0``."""
    text = f"{value:.{precision}f}"
    if text.startswith("-") and float(text) == 0.0:
        text = text[1:]
    return text


def _base_attributes(spec: SensorSpec) -> dict[str, object]:
    attributes: dict[str, object] = {"entity_o_mat_simulated": True}
    if spec.unit_of_measurement is not None:
        attributes["unit_of_measurement"] = spec.unit_of_measurement
    if spec.device_class is not None:
        attributes["device_class"] = spec.device_class
    if spec.precision is not None:
        attributes["suggested_display_precision"] = spec.precision
    attributes.update(spec.attributes)
    return attributes


def generate_sensor(
    entity_id: str,
    window: Window,
    *,
    seed: int = 0,
    interval_s: int = DEFAULT_INTERVAL_S,
    spec: SensorSpec | None = None,
) -> tuple[StateRecord, ...]:
    """Generate a reproducible numeric sensor timeline.

    ``value(t) = base + daily_amplitude * sin(phase) + noise`` with injected
    spikes winning over the continuous signal and dropouts winning over
    everything (they render as ``unavailable``).
    """
    spec = spec or SensorSpec()
    rng = random.Random(seed)
    attributes = _base_attributes(spec)
    records: list[StateRecord] = []

    start = _parse_ts(window.start)
    for moment in _timestamps(window, interval_s):
        if _in_dropout(moment, spec.dropouts):
            records.append(
                StateRecord(ts=to_iso_z(moment), state="unavailable", attributes=attributes)
            )
            continue

        spike = _spike_value(moment, spec)
        if spike is not None:
            value = spike
        else:
            phase = 2.0 * math.pi * (moment - start).total_seconds() / 86_400.0
            value = (
                spec.base
                + spec.daily_amplitude * math.sin(phase)
                + rng.gauss(0.0, spec.noise_sigma)
            )
        records.append(
            StateRecord(
                ts=to_iso_z(moment),
                state=_format_state(value, spec.precision),
                attributes=attributes,
            )
        )
    return tuple(records)


def generate_binary_sensor(
    entity_id: str,
    window: Window,
    *,
    seed: int = 0,
    interval_s: int = DEFAULT_INTERVAL_S,
    spec: BinarySensorSpec | None = None,
) -> tuple[StateRecord, ...]:
    """Generate a reproducible ``on``/``off`` timeline with bounded dwell."""
    spec = spec or BinarySensorSpec()
    rng = random.Random(seed)
    attributes: dict[str, object] = {"entity_o_mat_simulated": True}
    records: list[StateRecord] = []

    state = "off"
    remaining_s = 0
    for moment in _timestamps(window, interval_s):
        if remaining_s <= 0:
            state = "on" if rng.random() < spec.on_probability else "off"
            remaining_s = rng.randint(spec.min_dwell_s, spec.max_dwell_s)
        records.append(StateRecord(ts=to_iso_z(moment), state=state, attributes=attributes))
        remaining_s -= interval_s
    return tuple(records)


def generate_energy_counter(
    entity_id: str,
    window: Window,
    *,
    seed: int = 0,
    interval_s: int = DEFAULT_INTERVAL_S,
    base: float = 120.0,
    daily_amplitude: float = 60.0,
    reset_at: Sequence[str] = (),
    precision: int = 3,
    unit_of_measurement: str = "kWh",
) -> tuple[StateRecord, ...]:
    """Generate a monotone energy counter that may reset at given instants.

    The counter integrates a power-like signal; each instant in ``reset_at``
    drops the accumulated value back to zero (``meter_reset`` scenario).
    """
    rng = random.Random(seed)
    attributes: dict[str, object] = {
        "entity_o_mat_simulated": True,
        "unit_of_measurement": unit_of_measurement,
        "device_class": "energy",
        "state_class": "total_increasing",
        "suggested_display_precision": precision,
    }
    resets = [_parse_ts(item) for item in reset_at]
    start = _parse_ts(window.start)

    total = 0.0
    records: list[StateRecord] = []
    previous: datetime | None = None
    for moment in _timestamps(window, interval_s):
        if previous is not None:
            hours = (moment - previous).total_seconds() / 3600.0
            phase = 2.0 * math.pi * (moment - start).total_seconds() / 86_400.0
            power_kw = max(
                0.0,
                (base + daily_amplitude * math.sin(phase) + rng.gauss(0.0, 3.0)) / 1000.0,
            )
            total += power_kw * hours
        for reset in resets:
            if previous is not None and previous < reset <= moment:
                total = 0.0
        records.append(
            StateRecord(
                ts=to_iso_z(moment),
                state=_format_state(total, precision),
                attributes=attributes,
            )
        )
        previous = moment
    return tuple(records)


def _common_attributes(spec_attributes: dict[str, object] | None = None) -> dict[str, object]:
    attributes: dict[str, object] = {"entity_o_mat_simulated": True}
    if spec_attributes:
        attributes.update(spec_attributes)
    return attributes


def generate_switch(
    entity_id: str,
    window: Window,
    *,
    seed: int = 0,
    interval_s: int = DEFAULT_INTERVAL_S,
    domain: str = "light",
    on_probability: float = 0.5,
    min_dwell_s: int = 300,
    max_dwell_s: int = 1800,
) -> tuple[StateRecord, ...]:
    """on/off timeline for switch/light/fan with dwell bounds."""
    rng = random.Random(seed)
    records: list[StateRecord] = []
    state = "off"
    remaining = 0
    for moment in _timestamps(window, interval_s):
        if remaining <= 0:
            state = "on" if rng.random() < on_probability else "off"
            remaining = rng.randint(min_dwell_s, max_dwell_s)
        attributes = _common_attributes(
            {
                "domain": domain,
                "brightness": rng.randint(1, 255) if state == "on" and domain == "light" else None,
            }
        )
        records.append(StateRecord(ts=to_iso_z(moment), state=state, attributes=attributes))
        remaining -= interval_s
    return tuple(records)


def generate_climate(
    entity_id: str,
    window: Window,
    *,
    seed: int = 0,
    interval_s: int = DEFAULT_INTERVAL_S,
    base: float = 21.0,
    target: float = 22.0,
    noise_sigma: float = 0.2,
    precision: int = 1,
) -> tuple[StateRecord, ...]:
    """hvac_mode state with current_temperature/temperature attributes."""
    rng = random.Random(seed)
    records: list[StateRecord] = []
    for moment in _timestamps(window, interval_s):
        current = base + rng.gauss(0.0, noise_sigma)
        mode = "heat" if current < target - 0.2 else "off" if current > target + 0.2 else "heat"
        records.append(
            StateRecord(
                ts=to_iso_z(moment),
                state=mode,
                attributes=_common_attributes(
                    {
                        "current_temperature": round(current, precision),
                        "temperature": target,
                        "hvac_modes": ["off", "heat"],
                    }
                ),
            )
        )
    return tuple(records)


def generate_cover(
    entity_id: str,
    window: Window,
    *,
    seed: int = 0,
    interval_s: int = DEFAULT_INTERVAL_S,
    travel_s: int = 1800,
) -> tuple[StateRecord, ...]:
    """open/closed cover timeline with a moving current_position."""
    rng = random.Random(seed)
    records: list[StateRecord] = []
    position = 0
    direction = 1
    for moment in _timestamps(window, interval_s):
        step = max(1, int(100 * interval_s / max(travel_s, 1)))
        position += direction * step
        if position >= 100:
            position = 100
            direction = -1
        elif position <= 0:
            position = 0
            direction = 1
        state = "open" if position > 0 else "closed"
        records.append(
            StateRecord(
                ts=to_iso_z(moment),
                state=state,
                attributes=_common_attributes(
                    {"current_position": position, "friendly_name": entity_id}
                ),
            )
        )
        # consume the RNG so different seeds still diverge in timing attributes
        rng.random()
    return tuple(records)


def generate_counter(
    entity_id: str,
    window: Window,
    *,
    seed: int = 0,
    interval_s: int = DEFAULT_INTERVAL_S,
    step_min: int = 1,
    step_max: int = 3,
    reset_at: Sequence[str] = (),
) -> tuple[StateRecord, ...]:
    """Incrementing integer counter that resets on demand."""
    rng = random.Random(seed)
    resets = [_parse_ts(item) for item in reset_at]
    value = 0
    previous: datetime | None = None
    records: list[StateRecord] = []
    for moment in _timestamps(window, interval_s):
        if previous is not None:
            value += rng.randint(step_min, step_max)
            if any(previous < reset <= moment for reset in resets):
                value = 0
        records.append(
            StateRecord(
                ts=to_iso_z(moment),
                state=str(value),
                attributes=_common_attributes({"counter": True}),
            )
        )
        previous = moment
    return tuple(records)


def generate_tracker(
    entity_id: str,
    window: Window,
    *,
    seed: int = 0,
    interval_s: int = DEFAULT_INTERVAL_S,
    home_probability: float = 0.6,
    min_dwell_s: int = 1800,
    max_dwell_s: int = 7200,
) -> tuple[StateRecord, ...]:
    """home/not_home tracker timeline with dwell bounds."""
    rng = random.Random(seed)
    records: list[StateRecord] = []
    state = "home"
    remaining = 0
    for moment in _timestamps(window, interval_s):
        if remaining <= 0:
            state = "home" if rng.random() < home_probability else "not_home"
            remaining = rng.randint(min_dwell_s, max_dwell_s)
        records.append(
            StateRecord(
                ts=to_iso_z(moment),
                state=state,
                attributes=_common_attributes({"source_type": "gps"}),
            )
        )
        remaining -= interval_s
    return tuple(records)
