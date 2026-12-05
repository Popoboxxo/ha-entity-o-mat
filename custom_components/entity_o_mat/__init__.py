"""HA Entity-O-Mat — integration setup.

The Entity-O-Mat is a toolbox for analysing, backing up, cloning, migrating and
simulating Home Assistant entities including their recorder history.  This
scaffold wires up the config entry and the service layer; the domain engine is
added in the phases described in ``docs/architekturkonzept.md``.
"""

from __future__ import annotations

import logging

import voluptuous as vol
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, ServiceCall

from .const import DOMAIN, SERVICE_PING
from .services import async_register_services

_LOGGER = logging.getLogger(__name__)

try:  # pragma: no cover - Hassfest needs a module-level CONFIG_SCHEMA
    from homeassistant.helpers import config_validation as cv

    CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
except Exception:  # pragma: no cover - HA-free unit tests
    CONFIG_SCHEMA = vol.Schema({}, extra=vol.ALLOW_EXTRA)

# Runtime entity platforms for clones and simulations.
PLATFORMS: list[str] = ["sensor", "binary_sensor"]


async def async_setup(hass: HomeAssistant, config: dict) -> bool:
    """Register domain-wide services, WebSocket commands and the panel."""
    _register_services(hass)
    await async_register_services(hass)
    _register_ws_api(hass)
    _register_panel(hass)
    return True


def _register_ws_api(hass: HomeAssistant) -> None:
    try:
        from .ws_api import async_register as register_ws_api

        register_ws_api(hass)
    except Exception as err:  # pragma: no cover - HA runtime only
        _LOGGER.warning("Entity-O-Mat WebSocket API unavailable: %s", err)


def _register_panel(hass: HomeAssistant) -> None:
    try:
        from .panel import async_register_panel

        hass.async_create_task(async_register_panel(hass), "entity_o_mat panel registration")
    except Exception as err:  # pragma: no cover - frontend may be absent
        _LOGGER.warning("Entity-O-Mat panel unavailable: %s", err)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up a single Entity-O-Mat config entry."""
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = {}
    try:
        from .simulation import async_load_runs  # noqa: PLC0415

        await async_load_runs(hass)
    except Exception as err:  # pragma: no cover - defensive
        _LOGGER.warning("could not restore simulation runs: %s", err)
    forward = getattr(hass, "config_entries", None)
    if forward is not None and hasattr(forward, "async_forward_entry_setups"):
        await forward.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    forward = getattr(hass, "config_entries", None)
    if forward is not None and hasattr(forward, "async_unload_platforms"):
        unloaded = await forward.async_unload_platforms(entry, PLATFORMS)
        if not unloaded:
            return False
    hass.data.get(DOMAIN, {}).pop(entry.entry_id, None)
    return True


def _register_services(hass: HomeAssistant) -> None:
    """Register public services (idempotent across reloads)."""
    if hass.services.has_service(DOMAIN, SERVICE_PING):
        return

    async def ping(call: ServiceCall) -> None:
        """Liveness check for the toolbox engine."""
        if call.data.get("dry_run", True):
            _LOGGER.debug("Entity-O-Mat ping (dry run)")
        else:
            _LOGGER.info("Entity-O-Mat ping")

    hass.services.async_register(
        DOMAIN,
        SERVICE_PING,
        schema=vol.Schema({vol.Optional("dry_run", default=True): bool}),
        service_func=ping,
    )
