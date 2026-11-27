"""A rejected MyDyson sign-in or device credential asks for new ones, through reauth."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_EMAIL, CONF_HOST, CONF_NAME, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant.common import MockConfigEntry

from custom_components.dyson_local.cloud.const import CONF_AUTH, CONF_REGION
from custom_components.dyson_local.config_flow import DysonLocalConfigFlow
from custom_components.dyson_local.const import CONF_CREDENTIAL, CONF_DEVICE_TYPE, CONF_SERIAL, DOMAIN
from custom_components.dyson_local.libdyson.const import DEVICE_TYPE_PURE_HOT_COOL
from custom_components.dyson_local.libdyson.exceptions import DysonInvalidAuth, DysonInvalidCredential

SERIAL = "HP4-EU-ABC1234A"
PACKAGE = "custom_components.dyson_local"


@pytest.fixture(autouse=True)
def _no_network_zeroconf(mock_async_zeroconf):
    """The zeroconf dependency would otherwise open real multicast sockets."""


def _device_entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=SERIAL,
        data={
            CONF_SERIAL: SERIAL,
            CONF_CREDENTIAL: "old-credential",
            CONF_DEVICE_TYPE: DEVICE_TYPE_PURE_HOT_COOL,
            CONF_NAME: "Heater",
            CONF_HOST: "192.0.2.10",
        },
    )
    entry.add_to_hass(hass)
    return entry


def _account_entry(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="global_rex@example.invalid",
        data={CONF_REGION: "GB", CONF_AUTH: {"token": "old"}},
    )
    entry.add_to_hass(hass)
    return entry


def _reauth_sources(hass: HomeAssistant) -> list[str]:
    return [flow["context"]["source"] for flow in hass.config_entries.flow.async_progress()]


# ---------------------------------------------------------------------------
# setup
# ---------------------------------------------------------------------------


async def test_a_rejected_device_credential_starts_reauth(hass: HomeAssistant) -> None:
    """It used to retry forever as not-ready."""
    entry = _device_entry(hass)
    device = MagicMock()
    device.connect.side_effect = DysonInvalidCredential
    with patch(f"{PACKAGE}.get_device", return_value=device):
        await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert _reauth_sources(hass) == ["reauth"]


async def test_a_rejected_mydyson_sign_in_starts_reauth(hass: HomeAssistant) -> None:
    entry = _account_entry(hass)
    account = MagicMock()
    account.devices.side_effect = DysonInvalidAuth
    with patch(f"{PACKAGE}.DysonAccount", return_value=account):
        await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert _reauth_sources(hass) == ["reauth"]


# ---------------------------------------------------------------------------
# device reauth
# ---------------------------------------------------------------------------


async def _open_device_reauth(hass: HomeAssistant, entry: MockConfigEntry, step: str):
    flow = await entry.start_reauth_flow(hass)
    assert flow["type"] is FlowResultType.MENU
    assert flow["menu_options"] == ["reauth_wifi", "reauth_credential"]
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {"next_step_id": step})
    assert result["step_id"] == step
    return result


async def test_reauth_with_a_typed_credential(hass: HomeAssistant) -> None:
    entry = _device_entry(hass)
    result = await _open_device_reauth(hass, entry, "reauth_credential")
    with (
        patch.object(DysonLocalConfigFlow, "_async_try_connect", AsyncMock()) as try_connect,
        patch(f"{PACKAGE}.async_setup_entry", AsyncMock(return_value=True)),
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_CREDENTIAL: "new-credential"})
        await hass.async_block_till_done()
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_CREDENTIAL] == "new-credential"
    try_connect.assert_awaited_once_with(SERIAL, "new-credential", DEVICE_TYPE_PURE_HOT_COOL, "192.0.2.10")


async def test_reauth_with_a_credential_the_device_still_rejects(hass: HomeAssistant) -> None:
    from custom_components.dyson_local.config_flow import InvalidAuth

    entry = _device_entry(hass)
    result = await _open_device_reauth(hass, entry, "reauth_credential")
    with patch.object(DysonLocalConfigFlow, "_async_try_connect", AsyncMock(side_effect=InvalidAuth)):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_CREDENTIAL: "still-wrong"})
    assert result["errors"] == {"base": "invalid_auth"}
    assert entry.data[CONF_CREDENTIAL] == "old-credential"


async def test_reauth_with_the_wifi_sticker(hass: HomeAssistant) -> None:
    entry = _device_entry(hass)
    result = await _open_device_reauth(hass, entry, "reauth_wifi")
    sticker = {"ssid": "DYSON-HP4-EU-ABC1234A-527", CONF_PASSWORD: "sticker-password"}
    with (
        patch(f"{PACKAGE}.config_flow.get_mqtt_info_from_wifi_info", return_value=(SERIAL, "derived", "527")),
        patch.object(DysonLocalConfigFlow, "_async_try_connect", AsyncMock()),
        patch(f"{PACKAGE}.async_setup_entry", AsyncMock(return_value=True)),
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], sticker)
        await hass.async_block_till_done()
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_CREDENTIAL] == "derived"


async def test_reauth_refuses_another_devices_sticker(hass: HomeAssistant) -> None:
    entry = _device_entry(hass)
    result = await _open_device_reauth(hass, entry, "reauth_wifi")
    sticker = {"ssid": "DYSON-OTHER", CONF_PASSWORD: "x"}
    with patch(f"{PACKAGE}.config_flow.get_mqtt_info_from_wifi_info", return_value=("NK6-EU-ZZZ9999Z", "c", "438")):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], sticker)
    assert result["errors"] == {"base": "wrong_device"}
    assert entry.data[CONF_CREDENTIAL] == "old-credential"


# ---------------------------------------------------------------------------
# MyDyson account reauth
# ---------------------------------------------------------------------------


async def _sign_in_again(hass: HomeAssistant, entry: MockConfigEntry, email: str):
    flow = await entry.start_reauth_flow(hass)
    assert flow["step_id"] == "email"
    account = MagicMock()
    account.login_email_otp.return_value = lambda otp, password: {"token": "new"}
    with (
        patch(f"{PACKAGE}.config_flow.DysonAccount", return_value=account),
        patch(f"{PACKAGE}.async_setup_entry", AsyncMock(return_value=True)),
    ):
        result = await hass.config_entries.flow.async_configure(flow["flow_id"], {CONF_EMAIL: email})
        if result["type"] is FlowResultType.FORM:
            assert result["step_id"] == "email_otp"
            result = await hass.config_entries.flow.async_configure(
                result["flow_id"], {CONF_PASSWORD: "pw", "otp": "123456"}
            )
        await hass.async_block_till_done()
    return result


async def test_mydyson_reauth_stores_the_new_sign_in(hass: HomeAssistant) -> None:
    entry = _account_entry(hass)
    result = await _sign_in_again(hass, entry, "rex@example.invalid")
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_AUTH] == {"token": "new"}


async def test_mydyson_reauth_refuses_another_account(hass: HomeAssistant) -> None:
    entry = _account_entry(hass)
    result = await _sign_in_again(hass, entry, "someone-else@example.invalid")
    assert result["reason"] == "unique_id_mismatch"
    assert entry.data[CONF_AUTH] == {"token": "old"}
