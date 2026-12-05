"""Minimal fake Home Assistant package for HA-free unit tests.

Registers just enough ``homeassistant.*`` modules to import the integration's
config flow and setup module without a full Home Assistant installation.
"""

from __future__ import annotations

import sys
import types
from unittest.mock import MagicMock


def _module(name: str, **attrs) -> types.ModuleType:
    mod = types.ModuleType(name)
    for attr_name, value in attrs.items():
        setattr(mod, attr_name, value)
    return mod


class HomeAssistant:
    """Minimal stand-in for homeassistant.core.HomeAssistant."""


class ServiceCall:
    """Minimal stand-in for homeassistant.core.ServiceCall."""

    def __init__(self, data: dict | None = None) -> None:
        self.data = data or {}


class ConfigFlow:
    """Minimal stand-in for homeassistant.config_entries.ConfigFlow."""

    def __init_subclass__(cls, *, domain: str | None = None, **kwargs) -> None:
        super().__init_subclass__(**kwargs)
        cls._domain = domain

    async def async_set_unique_id(self, unique_id: str) -> None:
        self.unique_id = unique_id

    def _abort_if_unique_id_configured(self) -> None:
        return None

    def async_create_entry(self, **kwargs):
        return {"type": "create_entry", **kwargs}

    def async_show_form(self, **kwargs):
        return {"type": "form", **kwargs}


class ConfigEntry:
    """Minimal stand-in for homeassistant.config_entries.ConfigEntry."""

    def __class_getitem__(cls, item):
        return cls


def callback(func):
    """Identity decorator — real HA's @callback only tags the function."""
    return func


_FAKE_MODULES: dict[str, types.ModuleType] = {
    "homeassistant": _module("homeassistant"),
    "homeassistant.core": _module(
        "homeassistant.core",
        HomeAssistant=HomeAssistant,
        ServiceCall=ServiceCall,
        callback=callback,
        SupportsResponse=type(
            "SupportsResponse", (), {"NONE": "none", "OPTIONAL": "optional", "ONLY": "only"}
        ),
    ),
    "homeassistant.config_entries": _module(
        "homeassistant.config_entries",
        ConfigFlow=ConfigFlow,
        ConfigEntry=ConfigEntry,
    ),
    "homeassistant.exceptions": _module(
        "homeassistant.exceptions",
        HomeAssistantError=type("HomeAssistantError", (Exception,), {}),
        ServiceValidationError=type("ServiceValidationError", (Exception,), {}),
    ),
    "homeassistant.const": _module("homeassistant.const", Platform=MagicMock()),
}

for _mod_name, _mod_obj in _FAKE_MODULES.items():
    sys.modules.setdefault(_mod_name, _mod_obj)

# Pre-loading a module skips the import machinery's parent wiring, so
# `from homeassistant import config_entries` needs the child on the parent.
_package_names = {name.rpartition(".")[0] for name in _FAKE_MODULES if "." in name}
for _mod_name, _mod_obj in _FAKE_MODULES.items():
    if _mod_name in _package_names and not hasattr(_mod_obj, "__path__"):
        _mod_obj.__path__ = []
    _parent_name, _, _child = _mod_name.rpartition(".")
    if _child and _parent_name in _FAKE_MODULES:
        setattr(_FAKE_MODULES[_parent_name], _child, _mod_obj)
