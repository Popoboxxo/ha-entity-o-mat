"""Smoke tests for the HACS scaffold (no Home Assistant installation needed)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from custom_components.entity_o_mat import async_setup, async_setup_entry, async_unload_entry
from custom_components.entity_o_mat.config_flow import EntityOMatConfigFlow
from custom_components.entity_o_mat.const import DOMAIN

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "custom_components" / "entity_o_mat" / "manifest.json"


class _Services:
    def __init__(self) -> None:
        self.registered: dict[tuple[str, str], tuple] = {}

    def has_service(self, domain: str, service: str) -> bool:
        return (domain, service) in self.registered

    def async_register(self, domain, service, schema, service_func, **kwargs) -> None:
        self.registered[(domain, service)] = (schema, service_func)


class _Hass:
    def __init__(self) -> None:
        self.services = _Services()
        self.data: dict = {}


def test_domain_constant() -> None:
    assert DOMAIN == "entity_o_mat"


def test_manifest_matches_scaffold() -> None:
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    assert manifest["domain"] == DOMAIN
    assert manifest["config_flow"] is True
    assert manifest["version"] == "0.2.0"


def test_config_flow_creates_single_entry() -> None:
    flow = EntityOMatConfigFlow()
    form = asyncio.run(flow.async_step_user())
    assert form["type"] == "form"

    result = asyncio.run(flow.async_step_user({}))
    assert result["type"] == "create_entry"
    assert result["title"] == "Entity-O-Mat"
    assert flow.unique_id == DOMAIN


def test_service_registration_is_idempotent() -> None:
    hass = _Hass()
    assert asyncio.run(async_setup(hass, {})) is True
    assert (DOMAIN, "ping") in hass.services.registered

    asyncio.run(async_setup(hass, {}))
    assert len([key for key in hass.services.registered if key[1] == "ping"]) == 1


def test_setup_and_unload_entry() -> None:
    hass = _Hass()
    entry = type("Entry", (), {"entry_id": "test-entry"})()

    assert asyncio.run(async_setup_entry(hass, entry)) is True
    assert "test-entry" in hass.data[DOMAIN]

    assert asyncio.run(async_unload_entry(hass, entry)) is True
    assert "test-entry" not in hass.data[DOMAIN]
