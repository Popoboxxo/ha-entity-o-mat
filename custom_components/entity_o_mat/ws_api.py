"""WebSocket API for the panel: list snapshots, preview and progress.

The commands are read-only previews; mutations stay behind the services with
their ``dry_run``/``confirm_write`` gates.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import voluptuous as vol
from homeassistant.components import websocket_api

from .const import DOMAIN
from .storage import SnapshotIndex

PROGRESS_KEY = "progress_subscribers"


def _index(hass: Any) -> SnapshotIndex:
    from pathlib import Path  # noqa: PLC0415

    return SnapshotIndex(Path(hass.config.path(".storage", DOMAIN)))


def progress_subscribers(hass: Any) -> set[Any]:
    return hass.data.setdefault(DOMAIN, {}).setdefault(PROGRESS_KEY, set())


def emit_progress(hass: Any, payload: dict[str, Any]) -> None:
    """Broadcast a progress event to subscribed panels."""
    for callback in list(progress_subscribers(hass)):
        try:
            callback(payload)
        except Exception:  # pragma: no cover - a dead connection must not break the service
            progress_subscribers(hass).discard(callback)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "entity_o_mat/list_snapshots",
    }
)
@websocket_api.async_response
async def ws_list_snapshots(hass: Any, connection: Any, msg: dict[str, Any]) -> None:
    entries = await hass.async_add_executor_job(_index(hass).all)
    connection.send_result(msg["id"], [entry.as_dict() for entry in entries])


@websocket_api.websocket_command(
    {
        vol.Required("type"): "entity_o_mat/preview",
        vol.Required("action"): str,
        vol.Optional("data"): dict,
    }
)
@websocket_api.async_response
async def ws_preview(hass: Any, connection: Any, msg: dict[str, Any]) -> None:
    from . import services as svc  # noqa: PLC0415

    action = msg.get("action")
    payload = dict(msg.get("data") or {})
    # Previews never write.
    payload["dry_run"] = True
    payload["confirm_write"] = False
    call = SimpleNamespace(data=payload)
    handlers = {
        "snapshot": svc.async_handle_snapshot,
        "restore": svc.async_handle_restore,
        "sanitize": svc.async_handle_sanitize,
        "splice": svc.async_handle_splice,
        "analyze": svc.async_handle_analyze,
        "clone": svc.async_handle_clone,
    }
    handler = handlers.get(action)
    if handler is None:
        connection.send_error(msg["id"], "invalid_action", f"unknown action {action!r}")
        return
    try:
        result = await handler(hass, call)
    except Exception as err:  # noqa: BLE001 - reported to the panel
        connection.send_error(msg["id"], "preview_failed", str(err))
        return
    connection.send_result(msg["id"], result)


@websocket_api.websocket_command(
    {
        vol.Required("type"): "entity_o_mat/subscribe_progress",
    }
)
def ws_subscribe_progress(hass: Any, connection: Any, msg: dict[str, Any]) -> None:
    def _send(payload: dict[str, Any]) -> None:
        connection.send_message(websocket_api.event_message(msg["id"], payload))

    progress_subscribers(hass).add(_send)
    connection.subscriptions[msg["id"]] = lambda: progress_subscribers(hass).discard(_send)
    connection.send_result(msg["id"])
    _send({"phase": "idle"})


def async_register(hass: Any) -> None:
    for handler in (ws_list_snapshots, ws_preview, ws_subscribe_progress):
        websocket_api.async_register_command(hass, handler)
