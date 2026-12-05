"""Live entity object for a clone or a simulated entity."""

from __future__ import annotations

from typing import Any

from homeassistant.helpers.entity import Entity

from .runtime import RuntimeEntitySpec

_UNAVAILABLE = frozenset({"unavailable", "unknown"})


class EntityOMatRuntimeEntity(Entity):
    """A state carrier whose value and attributes come from a stored spec."""

    _attr_should_poll = False
    _attr_has_entity_name = False

    def __init__(self, spec: RuntimeEntitySpec) -> None:
        self.spec = spec
        self._attr_unique_id = spec.unique_id
        self._attr_name = spec.name
        self._attr_icon = "mdi:content-copy" if spec.kind == "clone" else "mdi:flask"
        if spec.device_class is not None:
            self._attr_device_class = spec.device_class
            self._attr_original_device_class = spec.device_class
        if spec.unit_of_measurement is not None:
            self._attr_native_unit_of_measurement = spec.unit_of_measurement
            self._attr_unit_of_measurement = spec.unit_of_measurement

    @property
    def state(self) -> str:
        return self.spec.state

    @property
    def available(self) -> bool:
        return self.spec.state not in _UNAVAILABLE

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        attributes = dict(self.spec.attributes)
        attributes["entity_o_mat_kind"] = self.spec.kind
        if self.spec.simulated:
            attributes["entity_o_mat_simulated"] = True
        if self.spec.run_id:
            attributes["entity_o_mat_run"] = self.spec.run_id
        return attributes

    def update_from_spec(self, spec: RuntimeEntitySpec) -> None:
        self.spec = spec
        self.async_write_ha_state()
