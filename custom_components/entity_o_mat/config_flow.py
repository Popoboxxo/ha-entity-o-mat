"""Config flow for HA Entity-O-Mat."""

from __future__ import annotations

from typing import Any

import voluptuous as vol
from homeassistant import config_entries

from .const import DOMAIN


class EntityOMatConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle the single toolbox config entry (one entry per HA instance)."""

    VERSION = 1

    async def async_step_user(self, user_input: dict[str, Any] | None = None):
        """Create the one and only Entity-O-Mat entry."""
        if user_input is not None:
            await self.async_set_unique_id(DOMAIN)
            self._abort_if_unique_id_configured()
            return self.async_create_entry(title="Entity-O-Mat", data={})

        return self.async_show_form(step_id="user", data_schema=vol.Schema({}))
