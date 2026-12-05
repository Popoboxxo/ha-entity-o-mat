"""Recorder-coordinated cleanup used by clone undo and simulation stop."""

from __future__ import annotations

import asyncio
from typing import Any

from .recorder_adapter import recorder_executor
from .recorder_writer import count_entity_rows, delete_statistics_data


async def async_purge_entity(
    hass: Any, entity_id: str, *, timeout_s: float = 10.0
) -> tuple[int, int]:
    """Purge an entity through the recorder and wait until its states are gone.

    Returns the number of states/statistics rows observed *before* the purge.
    Statistics rows are deleted explicitly because the recorder purge does not
    remove statistics that were written through the toolbox writer.
    """
    states, statistics_rows = await recorder_executor(hass)(count_entity_rows, hass, entity_id)
    try:
        await hass.services.async_call(
            "recorder",
            "purge_entities",
            {"entity_id": [entity_id], "keep_days": 0},
            blocking=True,
        )
    except Exception:  # pragma: no cover - recorder may be absent
        return states, statistics_rows

    deadline = asyncio.get_running_loop().time() + timeout_s
    while asyncio.get_running_loop().time() < deadline:
        remaining, _ = await recorder_executor(hass)(count_entity_rows, hass, entity_id)
        if remaining == 0:
            break
        await asyncio.sleep(0.25)

    await recorder_executor(hass)(delete_statistics_data, hass, entity_id)
    return states, statistics_rows
