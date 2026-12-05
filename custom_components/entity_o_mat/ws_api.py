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
        vol.Required("type"): "entity_o_mat/timeline",
        vol.Optional("snapshot_id"): str,
        vol.Optional("entity_id"): str,
        vol.Optional("start"): str,
        vol.Optional("end"): str,
        vol.Optional("max_points", default=300): int,
    }
)
@websocket_api.async_response
async def ws_timeline(hass: Any, connection: Any, msg: dict[str, Any]) -> None:
    from pathlib import Path  # noqa: PLC0415

    from . import services as svc  # noqa: PLC0415
    from .snapshot import SnapshotStore  # noqa: PLC0415

    if msg.get("snapshot_id"):
        store = SnapshotStore(Path(hass.config.path(DOMAIN, "snapshots")))
        try:
            snapshot = await hass.async_add_executor_job(store.load, msg["snapshot_id"])
        except FileNotFoundError:
            connection.send_error(msg["id"], "not_found", "unknown snapshot_id")
            return
    elif msg.get("entity_id"):
        window = svc._window_from_call(dict(msg))
        try:
            snapshot = await svc._load_live_snapshot(hass, msg["entity_id"], window)
        except Exception as err:  # noqa: BLE001 - reported to the panel
            connection.send_error(msg["id"], "live_failed", str(err))
            return
    else:
        connection.send_error(msg["id"], "invalid_request", "snapshot_id or entity_id required")
        return

    max_points = max(10, min(int(msg.get("max_points", 300)), 2000))
    numeric = []
    for record in snapshot.states:
        if record.state in ("unavailable", "unknown"):
            continue
        try:
            numeric.append((record.ts, float(record.state)))
        except ValueError:
            continue
    stride = max(1, len(numeric) // max_points)
    points = [{"ts": ts, "value": value} for ts, value in numeric[::stride]]
    if numeric and points[-1]["ts"] != numeric[-1][0]:
        points.append({"ts": numeric[-1][0], "value": numeric[-1][1]})

    statistics = [
        {"ts": row.ts, "mean": row.mean, "sum": row.sum, "state": row.state}
        for row in snapshot.statistics
    ]
    connection.send_result(
        msg["id"],
        {
            "snapshot_id": msg.get("snapshot_id"),
            "entity_id": snapshot.entity_id,
            "window": snapshot.window.as_dict(),
            "total_states": len(snapshot.states),
            "numeric_states": len(numeric),
            "points": points,
            "statistics": statistics,
            "last_state": snapshot.states[-1].ts if snapshot.states else None,
        },
    )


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
    for handler in (
        ws_list_snapshots,
        ws_preview,
        ws_timeline,
        ws_subscribe_progress,
    ):
        websocket_api.async_register_command(hass, handler)
