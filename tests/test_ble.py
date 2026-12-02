"""Tests for the Bluetooth sender, with Home Assistant and pySwitchbot stubbed."""

from __future__ import annotations

import asyncio
import enum
import importlib.util
import pathlib
import sys
import types
from typing import Any, ClassVar

import pytest

_PKG = (
    pathlib.Path(__file__).parents[1]
    / "custom_components"
    / "switchbot_ceiling_effects"
)


class FakeLamp:
    """
    Stands in for pySwitchbot's lamp class.

    Like the real lamp, it takes one Bluetooth connection at a time: a command
    sent while another device object holds the connection fails.
    """

    instances: ClassVar[list[FakeLamp]] = []
    sent: ClassVar[list[str]] = []
    connected: ClassVar[FakeLamp | None] = None

    def __init__(self, device: Any, key_id: str, key: str, *, model: Any) -> None:
        self._device = device
        self.key_id, self.key, self.model = key_id, key, model
        self._lock = asyncio.Lock()
        FakeLamp.instances.append(self)

    async def _send_command(self, key: str) -> bytes:
        async with self._lock:
            if FakeLamp.connected not in (None, self):
                msg = "the lamp is connected to another client"
                raise RuntimeError(msg)
            FakeLamp.connected = self
            await asyncio.sleep(0.01)
            FakeLamp.sent.append(key)
            return b"\x01"


def _stub_modules() -> dict[str, types.ModuleType]:
    """Return just enough of Home Assistant and pySwitchbot for ble.py."""
    bluetooth = types.ModuleType("homeassistant.components.bluetooth")
    bluetooth.devices = {"AC:27:6E:59:16:56": "proxy-1"}
    bluetooth.async_ble_device_from_address = lambda _hass, address, **_: (
        bluetooth.devices.get(address)
    )
    core = types.ModuleType("homeassistant.core")
    core.callback = lambda func: func
    components = types.ModuleType("homeassistant.components")
    components.bluetooth = bluetooth

    switchbot = types.ModuleType("switchbot")
    switchbot.SwitchbotModel = enum.Enum("SwitchbotModel", ["RGBICWW_CEILING_LIGHT"])
    adv_parser = types.ModuleType("switchbot.adv_parser")
    adv_parser.parse_advertisement_data = lambda *_: None
    light_strip = types.ModuleType("switchbot.devices.light_strip")
    light_strip.SwitchbotRgbicwwCeilingLight = FakeLamp

    return {
        "homeassistant": types.ModuleType("homeassistant"),
        "homeassistant.components": components,
        "homeassistant.components.bluetooth": bluetooth,
        "homeassistant.core": core,
        "switchbot": switchbot,
        "switchbot.adv_parser": adv_parser,
        "switchbot.devices": types.ModuleType("switchbot.devices"),
        "switchbot.devices.light_strip": light_strip,
    }


@pytest.fixture
def ble(monkeypatch: pytest.MonkeyPatch) -> types.ModuleType:
    """Load ble.py against the stubs, as its own package."""
    for name, module in _stub_modules().items():
        monkeypatch.setitem(sys.modules, name, module)
    package = types.ModuleType("sb_ble_pkg")
    package.__path__ = [str(_PKG)]
    monkeypatch.setitem(sys.modules, "sb_ble_pkg", package)
    for name in ("api", "ble"):
        spec = importlib.util.spec_from_file_location(
            f"sb_ble_pkg.{name}", _PKG / f"{name}.py"
        )
        module = importlib.util.module_from_spec(spec)
        monkeypatch.setitem(sys.modules, f"sb_ble_pkg.{name}", module)
        spec.loader.exec_module(module)
    FakeLamp.instances, FakeLamp.sent, FakeLamp.connected = [], [], None
    return sys.modules["sb_ble_pkg.ble"]


def _backend(ble: types.ModuleType) -> Any:
    profile = types.SimpleNamespace(model="RGBICWW_CEILING_LIGHT")
    return ble.BleBackend(object(), profile, "AC276E591656", "kid", "key")


async def _at_once(*calls: Any) -> None:
    await asyncio.gather(*calls)


def test_commands_at_once_share_one_connection(ble: types.ModuleType) -> None:
    """Turning off both lights in one call must not open two connections."""
    backend = _backend(ble)

    asyncio.run(
        _at_once(backend.send(["white-off"]), backend.send(["color-off", "color-dim"]))
    )

    assert len(FakeLamp.instances) == 1
    assert sorted(FakeLamp.sent) == ["color-dim", "color-off", "white-off"]


def test_a_command_list_is_not_interleaved(ble: types.ModuleType) -> None:
    """Each call's commands reach the lamp together, in order."""
    backend = _backend(ble)

    asyncio.run(_at_once(backend.send(["a1", "a2", "a3"]), backend.send(["b1"])))

    assert FakeLamp.sent in (["a1", "a2", "a3", "b1"], ["b1", "a1", "a2", "a3"])


def test_the_lamp_follows_the_proxy_that_sees_it(ble: types.ModuleType) -> None:
    """A later command uses the adapter or proxy that reaches the lamp now."""
    backend = _backend(ble)
    asyncio.run(backend.send(["first"]))

    sys.modules["homeassistant.components.bluetooth"].devices["AC:27:6E:59:16:56"] = (
        "proxy-2"
    )
    asyncio.run(backend.send(["second"]))

    assert len(FakeLamp.instances) == 1
    assert FakeLamp.instances[0]._device == "proxy-2"  # noqa: SLF001
