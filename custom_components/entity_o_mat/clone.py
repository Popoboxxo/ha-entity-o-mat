"""Sandbox cloning: give a snapshot a fresh registry identity.

A clone is not just a second copy of the rows: Home Assistant needs its own
registry entry with a new ``unique_id`` (otherwise it would be treated as the
original entity).  The helpers here are synchronous callbacks on the event loop;
the recorder rows are written by ``apply_snapshot`` on the DB executor.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from .snapshot import Snapshot

_CLONE_PREFIX = "eom_clone_"


class CloneConflictError(RuntimeError):
    """Raised when the requested target entity already exists."""


@dataclass(frozen=True, slots=True)
class CloneIdentity:
    entity_id: str
    unique_id: str
    name: str

    def as_dict(self) -> dict[str, str]:
        return {
            "entity_id": self.entity_id,
            "unique_id": self.unique_id,
            "name": self.name,
        }


def new_identity(snapshot: Snapshot, entity_id: str, name: str | None = None) -> CloneIdentity:
    """Build the planned identity of a clone (no writes)."""
    if "." not in entity_id:
        raise ValueError(f"entity_id must be '<domain>.<object_id>': {entity_id!r}")
    label = name or f"{snapshot.meta.name or snapshot.entity_id} (clone)"
    return CloneIdentity(
        entity_id=entity_id,
        unique_id=f"{_CLONE_PREFIX}{uuid.uuid4().hex}",
        name=label,
    )


def create_registry_entry(hass: Any, snapshot: Snapshot, identity: CloneIdentity) -> str:
    """Create the entity registry entry for a clone; returns the final entity_id."""
    from homeassistant.helpers import entity_registry as er  # noqa: PLC0415

    registry = er.async_get(hass)
    if registry.async_get(identity.entity_id) is not None:
        raise CloneConflictError(f"entity {identity.entity_id!r} already exists in the registry")

    domain, _, object_id = identity.entity_id.partition(".")
    config_entry = _config_entry(hass)
    entry = registry.async_get_or_create(
        domain,
        platform="entity_o_mat",
        unique_id=identity.unique_id,
        suggested_object_id=object_id,
        original_name=identity.name,
        original_device_class=snapshot.meta.device_class,
        config_entry=config_entry,
    )

    updates: dict[str, Any] = {
        "name": identity.name,
        "new_entity_id": identity.entity_id,
    }
    if snapshot.meta.unit_of_measurement is not None:
        updates["unit_of_measurement"] = snapshot.meta.unit_of_measurement
    if snapshot.meta.device_class is not None:
        updates["original_device_class"] = snapshot.meta.device_class

    try:
        entry = registry.async_update_entity(entry.entity_id, **updates)
    except (ValueError, KeyError) as err:
        registry.async_remove(entry.entity_id)
        raise CloneConflictError(
            f"could not give the clone its requested entity_id {identity.entity_id!r}: {err}"
        ) from err
    return entry.entity_id


def remove_registry_entry(hass: Any, entity_id: str) -> bool:
    from homeassistant.helpers import entity_registry as er  # noqa: PLC0415

    registry = er.async_get(hass)
    if registry.async_get(entity_id) is None:
        return False
    registry.async_remove(entity_id)
    return True


def _config_entry(hass: Any) -> Any:
    try:
        entries = hass.config_entries.async_entries("entity_o_mat")
    except Exception:  # pragma: no cover - defensive
        return None
    return entries[0] if entries else None
