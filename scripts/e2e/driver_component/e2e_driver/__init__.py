"""E2E-only driver: import deterministic hourly statistics.

This component lives outside ``custom_components/entity_o_mat`` and is copied
into the test instance by ``scripts/e2e/setup_instance.sh``.  It exists because
the recorder compiles hourly statistics only at minute :55 of the hour, which
would make an E2E run wait up to an hour.

It is **not** part of the integration and never ships through HACS.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

DOMAIN = "e2e_driver"


async def async_setup(hass: Any, config: dict) -> bool:
    """Register the statistics import action."""
    from homeassistant.components.recorder.models import (  # noqa: PLC0415
        StatisticMeanType,
    )
    from homeassistant.components.recorder.statistics import (  # noqa: PLC0415
        async_import_statistics,
    )

    async def import_statistics(call: Any) -> None:
        data = dict(call.data)
        entity_id: str = data["entity_id"]
        unit = data.get("unit_of_measurement")
        points = data["points"]
        metadata = {
            "statistic_id": entity_id,
            "source": "recorder",
            "name": entity_id,
            "unit_of_measurement": unit,
            "unit_class": None,
            "has_mean": True,
            "mean_type": StatisticMeanType.ARITHMETIC,
            "has_sum": False,
        }
        rows = [
            {
                "start": datetime.fromisoformat(
                    str(point["start"]).replace("Z", "+00:00")
                ).astimezone(UTC),
                "mean": float(point["mean"]),
                "min": float(point["min"]),
                "max": float(point["max"]),
                "state": float(point["state"]),
            }
            for point in points
        ]
        async_import_statistics(hass, metadata, rows)

    def _clear_entity_sync(entity_id: str) -> None:
        """Remove every recorder row of an entity (test cleanup only)."""
        from homeassistant.components.recorder.db_schema import (  # noqa: PLC0415
            States,
            StatesMeta,
            Statistics,
            StatisticsMeta,
        )
        from homeassistant.helpers.recorder import session_scope  # noqa: PLC0415
        from sqlalchemy import delete, select  # noqa: PLC0415

        with session_scope(hass=hass) as session:
            states_meta = session.execute(
                select(StatesMeta).where(StatesMeta.entity_id == entity_id)
            ).scalar_one_or_none()
            if states_meta is not None:
                session.execute(delete(States).where(States.metadata_id == states_meta.metadata_id))
                session.execute(
                    delete(StatesMeta).where(StatesMeta.metadata_id == states_meta.metadata_id)
                )
            statistics_meta = session.execute(
                select(StatisticsMeta).where(StatisticsMeta.statistic_id == entity_id)
            ).scalar_one_or_none()
            if statistics_meta is not None:
                session.execute(
                    delete(Statistics).where(Statistics.metadata_id == statistics_meta.id)
                )
                session.execute(
                    delete(StatisticsMeta).where(StatisticsMeta.id == statistics_meta.id)
                )

    async def clear_entity(call: Any) -> None:
        from homeassistant.components.recorder import get_instance  # noqa: PLC0415
        from homeassistant.helpers import entity_registry as er  # noqa: PLC0415

        entity_id = str(call.data["entity_id"])
        registry = er.async_get(hass)
        if registry.async_get(entity_id) is not None:
            registry.async_remove(entity_id)
        try:
            hass.states.async_remove(entity_id)
        except Exception:  # pragma: no cover - defensive
            pass
        await get_instance(hass).async_block_till_done()
        await get_instance(hass).async_add_executor_job(_clear_entity_sync, entity_id)

    hass.services.async_register(DOMAIN, "import_statistics", import_statistics)
    hass.services.async_register(DOMAIN, "clear_entity", clear_entity)
    return True
