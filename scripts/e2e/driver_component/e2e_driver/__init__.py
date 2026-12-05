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

    def _delete_stats_sync(entity_id: str) -> None:
        from homeassistant.components.recorder.db_schema import (  # noqa: PLC0415
            Statistics,
            StatisticsMeta,
            StatisticsShortTerm,
        )
        from homeassistant.helpers.recorder import session_scope  # noqa: PLC0415
        from sqlalchemy import delete, select  # noqa: PLC0415

        with session_scope(hass=hass) as session:
            meta_id = session.execute(
                select(StatisticsMeta.id).where(StatisticsMeta.statistic_id == entity_id)
            ).scalar_one_or_none()
            if meta_id is not None:
                session.execute(delete(Statistics).where(Statistics.metadata_id == meta_id))
                session.execute(
                    delete(StatisticsShortTerm).where(StatisticsShortTerm.metadata_id == meta_id)
                )
                session.execute(delete(StatisticsMeta).where(StatisticsMeta.id == meta_id))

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
        await hass.services.async_call(
            "recorder",
            "purge_entities",
            {"entity_id": [entity_id], "keep_days": 0},
            blocking=True,
        )
        await get_instance(hass).async_add_executor_job(_delete_stats_sync, entity_id)

    def _seed_sync(entity_id: str, points: list[dict[str, Any]]) -> Any:
        from custom_components.entity_o_mat.recorder_writer import (  # noqa: PLC0415
            apply_snapshot,
        )
        from custom_components.entity_o_mat.snapshot import (  # noqa: PLC0415
            Snapshot,
            SnapshotMeta,
            SnapshotStatisticsMeta,
            StatisticsRecord,
            Window,
        )

        records = tuple(
            StatisticsRecord(
                ts=str(point["ts"]),
                mean=float(point["sum"]) / 10.0,
                min=0.0,
                max=float(point["sum"]),
                state=float(point["sum"]),
                sum=float(point["sum"]),
            )
            for point in points
        )
        snapshot = Snapshot(
            meta=SnapshotMeta(entity_id=entity_id),
            window=Window(records[0].ts, records[-1].ts),
            statistics=records,
            short_term=records,
            statistics_meta=(SnapshotStatisticsMeta(entity_id, "kWh", has_sum=True, source=None),),
        )
        return apply_snapshot(hass, snapshot, entity_id)

    async def seed_sum_series(call: Any) -> None:
        entity_id = str(call.data["entity_id"])
        points = list(call.data["points"])
        receipt = await hass.async_add_executor_job(_seed_sync, entity_id, points)
        hass.data.setdefault(DOMAIN, {})[entity_id] = receipt

    def _read_sync(entity_id: str) -> dict[str, Any]:
        from homeassistant.components.recorder.db_schema import (  # noqa: PLC0415
            Statistics,
            StatisticsMeta,
            StatisticsShortTerm,
        )
        from homeassistant.helpers.recorder import session_scope  # noqa: PLC0415
        from sqlalchemy import select  # noqa: PLC0415

        def _iso(ts: float) -> str:
            return (
                datetime.fromtimestamp(ts, tz=UTC)
                .isoformat(timespec="seconds")
                .replace("+00:00", "Z")
            )

        with session_scope(hass=hass) as session:
            meta_id = session.execute(
                select(StatisticsMeta.id).where(StatisticsMeta.statistic_id == entity_id)
            ).scalar_one_or_none()
            if meta_id is None:
                return {"statistics": [], "short_term": []}
            hourly = [
                {"ts": _iso(row.start_ts), "sum": row.sum}
                for row in session.execute(
                    select(Statistics.start_ts, Statistics.sum)
                    .where(Statistics.metadata_id == meta_id)
                    .order_by(Statistics.start_ts)
                )
            ]
            short = [
                {"ts": _iso(row.start_ts), "sum": row.sum}
                for row in session.execute(
                    select(StatisticsShortTerm.start_ts, StatisticsShortTerm.sum)
                    .where(StatisticsShortTerm.metadata_id == meta_id)
                    .order_by(StatisticsShortTerm.start_ts)
                )
            ]
        return {"statistics": hourly, "short_term": short}

    async def read_sum_series(call: Any) -> dict[str, Any]:
        return await hass.async_add_executor_job(_read_sync, str(call.data["entity_id"]))

    def _clear_sync(entity_id: str) -> None:
        from custom_components.entity_o_mat.recorder_writer import (  # noqa: PLC0415
            undo_restore,
        )

        receipt = hass.data.get(DOMAIN, {}).pop(entity_id, None)
        if receipt is not None:
            undo_restore(hass, receipt)
            return
        _delete_stats_sync(entity_id)

    async def clear_sum_series(call: Any) -> None:
        await hass.async_add_executor_job(_clear_sync, str(call.data["entity_id"]))

    hass.services.async_register(DOMAIN, "import_statistics", import_statistics)
    hass.services.async_register(DOMAIN, "clear_entity", clear_entity)
    from homeassistant.core import SupportsResponse  # noqa: PLC0415

    hass.services.async_register(DOMAIN, "seed_sum_series", seed_sum_series)
    hass.services.async_register(
        DOMAIN,
        "read_sum_series",
        read_sum_series,
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(DOMAIN, "clear_sum_series", clear_sum_series)
    return True
