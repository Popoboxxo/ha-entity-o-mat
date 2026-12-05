"""Optional sidebar panel (Phase 5).

The panel is plain JavaScript served from the integration folder, so no build
step is required.  All mutations still go through the services with their
dry-run/confirm gates.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

PANEL_KEY = "panel_registered"
PANEL_URL = "/entity_o_mat_static/eom-panel.js"
PANEL_PATH = "entity-o-mat"


async def async_register_panel(hass: Any) -> bool:
    """Register the static asset and the sidebar panel once."""
    if hass.data.setdefault(DOMAIN, {}).get(PANEL_KEY):
        return True
    try:
        from homeassistant.components import panel_custom  # noqa: PLC0415
        from homeassistant.components.http import StaticPathConfig  # noqa: PLC0415

        asset = Path(__file__).parent / "frontend" / "eom-panel.js"
        await hass.http.async_register_static_paths(
            [StaticPathConfig(PANEL_URL, str(asset), False)]
        )
        await panel_custom.async_register_panel(
            hass,
            frontend_url_path=PANEL_PATH,
            webcomponent_name="entity-o-mat-panel",
            sidebar_title="Entity-O-Mat",
            sidebar_icon="mdi:toolbox-variant",
            module_url=PANEL_URL,
            embed_iframe=False,
            require_admin=False,
        )
    except Exception as err:  # pragma: no cover - frontend may be absent
        _LOGGER.warning("Entity-O-Mat panel could not be registered: %s", err)
        return False
    hass.data[DOMAIN][PANEL_KEY] = True
    return True
