"""Which failures ask the user to act, and which only retry.

The MyDyson account is only used to discover devices; after that each device is
talked to locally. So only the account can need a new sign-in, and only once
the cloud has kept rejecting it for a while: its incidents reject valid
sign-ins too, and those pass. A device that refuses the connection is off,
rebooting or being moved, and setup retries it until it is back.
"""

from datetime import timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_EMAIL, CONF_HOST, CONF_NAME, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant.common import MockConfigEntry

from custom_components.dyson_local import CLOUD_AUTH_GRACE
from custom_components.dyson_local.cloud.const import CONF_AUTH, CONF_REGION
from custom_components.dyson_local.const import CONF_CREDENTIAL, CONF_DEVICE_TYPE, CONF_SERIAL, DOMAIN
from custom_components.dyson_local.libdyson.const import DEVICE_TYPE_PURE_HOT_COOL
from custom_components.dyson_local.libdyson.exceptions import (
    DysonConnectTimeout,
    DysonInvalidAuth,
    DysonInvalidCredential,
    DysonServerError,
)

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
            CONF_CREDENTIAL: "credential",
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


def _flow_sources(hass: HomeAssistant) -> list[str]:
    return [flow["context"]["source"] for flow in hass.config_entries.flow.async_progress()]


def _account(*outcomes) -> MagicMock:
    """A MyDyson account whose devices() raises or returns each outcome in turn."""
    account = MagicMock()
    account.devices.side_effect = list(outcomes)
    return account


async def _setup_again(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()


# ---------------------------------------------------------------------------
# devices: never the user's problem
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("failure", [DysonInvalidCredential, DysonConnectTimeout])
async def test_a_device_that_refuses_is_retried_without_reauth(hass: HomeAssistant, failure) -> None:
    """Unplugged or rebooting devices refuse, even with a credential error; they come back."""
    entry = _device_entry(hass)
    device = MagicMock()
    device.connect.side_effect = failure
    with patch(f"{PACKAGE}.get_device", return_value=device):
        await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert _flow_sources(hass) == []


# ---------------------------------------------------------------------------
# the MyDyson account
# ---------------------------------------------------------------------------


async def test_a_cloud_server_error_is_retried(hass: HomeAssistant) -> None:
    """A 5xx used to escape setup and leave the entry failed until a restart."""
    entry = _account_entry(hass)
    with patch(f"{PACKAGE}.DysonAccount", return_value=_account(DysonServerError)):
        await hass.config_entries.async_setup(entry.entry_id)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert _flow_sources(hass) == []


async def test_a_brief_sign_in_rejection_is_ridden_out(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    entry = _account_entry(hass)
    account = _account(DysonInvalidAuth, DysonInvalidAuth, [])
    with patch(f"{PACKAGE}.DysonAccount", return_value=account):
        await hass.config_entries.async_setup(entry.entry_id)
        assert entry.state is ConfigEntryState.SETUP_RETRY
        freezer.tick(CLOUD_AUTH_GRACE / 2)
        await _setup_again(hass, entry)
        assert entry.state is ConfigEntryState.SETUP_RETRY
        await _setup_again(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    assert _flow_sources(hass) == []


async def test_a_lasting_sign_in_rejection_asks_to_sign_in_again(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory
) -> None:
    entry = _account_entry(hass)
    with patch(f"{PACKAGE}.DysonAccount", return_value=_account(DysonInvalidAuth, DysonInvalidAuth)):
        await hass.config_entries.async_setup(entry.entry_id)
        assert entry.state is ConfigEntryState.SETUP_RETRY
        freezer.tick(CLOUD_AUTH_GRACE + timedelta(minutes=1))
        await _setup_again(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_ERROR
    assert _flow_sources(hass) == ["reauth"]


async def test_a_good_sign_in_resets_the_grace(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """A rejection after a recovery starts a new hour, not the old one."""
    entry = _account_entry(hass)
    account = _account(DysonInvalidAuth, [], DysonInvalidAuth)
    with patch(f"{PACKAGE}.DysonAccount", return_value=account):
        await hass.config_entries.async_setup(entry.entry_id)
        await _setup_again(hass, entry)
        assert entry.state is ConfigEntryState.LOADED
        freezer.tick(CLOUD_AUTH_GRACE * 2)
        await _setup_again(hass, entry)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert _flow_sources(hass) == []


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
