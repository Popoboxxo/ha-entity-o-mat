"""Clone identity and plan-only clone service."""

from __future__ import annotations

import asyncio

import pytest

from custom_components.entity_o_mat import services as svc
from custom_components.entity_o_mat.clone import new_identity
from custom_components.entity_o_mat.snapshot import (
    Snapshot,
    SnapshotMeta,
    StateRecord,
    Window,
)

WINDOW = Window("2026-11-01T00:00:00Z", "2026-11-01T01:00:00Z")


class _Config:
    def __init__(self, root) -> None:
        self._root = root

    def path(self, *parts: str) -> str:
        return str(self._root.joinpath(*parts))


class _Hass:
    def __init__(self, root) -> None:
        self.config = _Config(root)

    async def async_add_executor_job(self, func, *args):
        return func(*args)


class _Call:
    def __init__(self, **data) -> None:
        self.data = data


def _snapshot() -> Snapshot:
    return Snapshot(
        meta=SnapshotMeta(entity_id="sensor.source", name="Source", unit_of_measurement="W"),
        window=WINDOW,
        states=(StateRecord("2026-11-01T00:00:00Z", "1.0"),),
        restore_state=StateRecord("2026-11-01T00:00:00Z", "1.0"),
    )


def test_new_identity_has_fresh_unique_id_and_name() -> None:
    identity = new_identity(_snapshot(), "sensor.copy")
    assert identity.entity_id == "sensor.copy"
    assert identity.unique_id.startswith("eom_clone_")
    assert identity.name == "Source (clone)"
    other = new_identity(_snapshot(), "sensor.copy")
    assert other.unique_id != identity.unique_id


def test_new_identity_rejects_bad_entity_id() -> None:
    with pytest.raises(ValueError):
        new_identity(_snapshot(), "sensor")


def test_clone_plan_only_does_not_touch_registry(tmp_path, monkeypatch) -> None:
    async def _load(hass, entity_id, window, statistic_id=None):
        return _snapshot()

    called = {"registry": False}

    def _registry(*args, **kwargs):  # pragma: no cover - must not run
        called["registry"] = True
        raise AssertionError("registry must not be touched in a dry run")

    monkeypatch.setattr(svc, "_load_live_snapshot", _load)
    monkeypatch.setattr(svc, "create_registry_entry", _registry)

    response = asyncio.run(
        svc.async_handle_clone(
            _Hass(tmp_path),
            _Call(
                entity_id="sensor.copy",
                source_entity_id="sensor.source",
                start=WINDOW.start,
                end=WINDOW.end,
            ),
        )
    )
    assert called["registry"] is False
    assert response["recorder_written"] is False
    assert response["identity"]["entity_id"] == "sensor.copy"
    assert response["counts"]["states"] == 1
