"""Climate temperature API, cleaning-map polling and the config flow's trial connect."""

from unittest.mock import MagicMock

import pytest
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant

from custom_components.dyson_local.camera import DysonCleaningMapEntity
from custom_components.dyson_local.climate import DysonPureHotCoolEntity
from custom_components.dyson_local.config_flow import DysonLocalConfigFlow
from custom_components.dyson_local.libdyson.const import DEVICE_TYPE_PURE_HOT_COOL, ENVIRONMENTAL_INIT

SERIAL = "HP4-EU-ABC1234A"


@pytest.fixture
def heater() -> MagicMock:
    """Return a stand-in Pure Hot+Cool reporting in kelvin, as the device does."""
    device = MagicMock()
    device.serial = SERIAL
    device.heat_target = 295  # 22 C
    device.temperature = 294.15  # 21.0 C
    device.humidity = 45
    return device


def test_climate_reports_through_the_native_temperature_api(heater: MagicMock) -> None:
    """The non-native members are deprecated in 2026.12 and removed in 2027.11."""
    entity = DysonPureHotCoolEntity(heater, "Heater")
    assert entity.native_temperature_unit == UnitOfTemperature.CELSIUS
    assert entity.native_target_temperature == 22
    assert entity.native_current_temperature == 21.0
    assert entity.current_humidity == 45


def test_climate_humidity_is_unknown_while_the_sensor_warms_up(heater: MagicMock) -> None:
    """The device's sentinel strings must not become the humidity attribute."""
    heater.humidity = ENVIRONMENTAL_INIT
    assert DysonPureHotCoolEntity(heater, "Heater").current_humidity is None


def test_cleaning_map_polls_for_new_runs() -> None:
    """Camera disables polling by default, which left the map frozen after setup."""
    info = MagicMock(serial="JH1-EU-ABC1234A", product_type="N223", version="1.0")
    info.name = "Robot"
    assert DysonCleaningMapEntity(MagicMock(), info).should_poll is True


async def test_trial_connect_runs_in_the_executor_and_disconnects(hass: HomeAssistant, monkeypatch) -> None:
    """The blocking MQTT handshake stays off the event loop and is not left running."""
    device = MagicMock()
    monkeypatch.setattr("custom_components.dyson_local.config_flow.get_device", lambda *_: device)
    calls: list[str] = []

    async def executor(func, *args):
        calls.append(func._mock_name)
        return func(*args)

    monkeypatch.setattr(hass, "async_add_executor_job", executor)
    flow = DysonLocalConfigFlow()
    flow.hass = hass

    await flow._async_try_connect(SERIAL, "credential", DEVICE_TYPE_PURE_HOT_COOL, host="192.0.2.10")

    device.connect.assert_called_once_with("192.0.2.10")
    device.disconnect.assert_called_once_with()
    assert calls == ["connect", "disconnect"]
