"""Binary sensor platform hosting clone/simulation runtime entities."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .runtime_manager import async_register_platform

PLATFORM = "binary_sensor"


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities: Any
) -> bool:
    await async_register_platform(hass, PLATFORM, async_add_entities)
    return True
