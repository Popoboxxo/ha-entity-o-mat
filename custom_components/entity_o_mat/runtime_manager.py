"""Add/remove live entity objects for clones and simulations."""

from __future__ import annotations

from typing import Any

from .const import DOMAIN
from .runtime import (
    RuntimeEntitySpec,
    delete_spec,
    load_specs,
    save_spec,
)

ENTITIES_KEY = "runtime_entities"
ADDERS_KEY = "runtime_adders"


def _state(hass: Any) -> dict[str, Any]:
    return hass.data.setdefault(DOMAIN, {})


def _entities(hass: Any) -> dict[str, Any]:
    return _state(hass).setdefault(ENTITIES_KEY, {})


def _adders(hass: Any) -> dict[str, Any]:
    return _state(hass).setdefault(ADDERS_KEY, {})


async def async_register_platform(hass: Any, platform: str, async_add_entities: Any) -> None:
    """Register a platform adder and restore its persisted entities."""
    from .entity import EntityOMatRuntimeEntity  # noqa: PLC0415

    _adders(hass)[platform] = async_add_entities
    specs = await hass.async_add_executor_job(load_specs, hass)
    try:
        from homeassistant.helpers import entity_registry as er  # noqa: PLC0415

        registry = er.async_get(hass)
        specs = [spec for spec in specs if registry.async_get(spec.entity_id)]
    except Exception:  # pragma: no cover - HA runtime only
        pass
    entities = [
        EntityOMatRuntimeEntity(spec)
        for spec in specs
        if spec.platform == platform and spec.entity_id not in _entities(hass)
    ]
    for entity in entities:
        _entities(hass)[entity.spec.entity_id] = entity
    if entities:
        async_add_entities(entities, update_before_add=False)


async def async_add_runtime_entity(
    hass: Any, spec: RuntimeEntitySpec, *, persist: bool = True
) -> None:
    from .entity import EntityOMatRuntimeEntity  # noqa: PLC0415

    if persist:
        await hass.async_add_executor_job(save_spec, hass, spec)

    existing = _entities(hass).get(spec.entity_id)
    if existing is not None:
        existing.update_from_spec(spec)
        return

    adder = _adders(hass).get(spec.platform)
    if adder is None:
        # Platform not forwarded (yet): keep the state visible until it is.
        hass.states.async_set(
            spec.entity_id,
            spec.state,
            dict(spec.attributes),
            force_update=True,
        )
        return

    entity = EntityOMatRuntimeEntity(spec)
    _entities(hass)[spec.entity_id] = entity
    adder([entity], update_before_add=False)


async def async_remove_runtime_entity(hass: Any, entity_id: str) -> bool:
    entity = _entities(hass).pop(entity_id, None)
    await hass.async_add_executor_job(delete_spec, hass, entity_id)
    if entity is None:
        return False
    await entity.async_remove()
    return True
