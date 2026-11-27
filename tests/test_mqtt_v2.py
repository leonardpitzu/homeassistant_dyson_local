"""libdyson on paho's callback API v2: MQTT 3.1 CONNACK codes arrive as MQTT 5 reason codes."""

from unittest.mock import patch

import pytest
from paho.mqtt.client import CallbackAPIVersion, ConnectFlags, DisconnectFlags
from paho.mqtt.packettypes import PacketTypes
from paho.mqtt.properties import Properties
from paho.mqtt.reasoncodes import ReasonCode

from custom_components.dyson_local.libdyson import get_device
from custom_components.dyson_local.libdyson.const import DEVICE_TYPE_PURE_HOT_COOL
from custom_components.dyson_local.libdyson.exceptions import DysonConnectionRefused, DysonInvalidCredential

CLIENT = "custom_components.dyson_local.libdyson.dyson_device.mqtt.Client"


class FakeClient:
    """Answers the connect with a chosen CONNACK, through the v2 callback signature."""

    answer = "Success"

    def __init__(self, callback_api_version, protocol):
        self.callback_api_version = callback_api_version
        self.on_connect = self.on_disconnect = self.on_message = None

    def username_pw_set(self, username, password):
        pass

    def connect_async(self, host):
        self.host = host

    def loop_start(self):
        self.connack(self.answer)

    def connack(self, name):
        reason = ReasonCode(PacketTypes.CONNACK, name)
        self.on_connect(self, None, ConnectFlags(session_present=False), reason, Properties(PacketTypes.CONNACK))

    def disconnect(self):
        reason = ReasonCode(PacketTypes.DISCONNECT, "Normal disconnection")
        self.on_disconnect(self, None, DisconnectFlags(is_disconnect_packet_from_server=False), reason, None)

    def loop_stop(self):
        pass

    def subscribe(self, *args, **kwargs):
        pass

    def publish(self, *args, **kwargs):
        pass


@pytest.fixture
def device():
    return get_device("HP4-EU-ABC1234A", "credential", DEVICE_TYPE_PURE_HOT_COOL)


def _connect(device, answer: str) -> FakeClient:
    FakeClient.answer = answer
    with patch(CLIENT, FakeClient), patch.object(type(device), "_request_first_data", return_value=True):
        device.connect("192.0.2.10")
    return device._mqtt_client


def test_a_good_connack_connects_with_the_v2_callback_api(device) -> None:
    client = _connect(device, "Success")
    assert client.callback_api_version is CallbackAPIVersion.VERSION2
    assert device.is_connected


def test_bad_credentials_are_recognised_despite_the_new_numbering(device) -> None:
    """MQTT 3.1 sends 4; paho v2 reports 134. Matching by name keeps the error specific."""
    with pytest.raises(DysonInvalidCredential):
        _connect(device, "Bad user name or password")


@pytest.mark.parametrize("answer", ["Server unavailable", "Not authorized", "Unspecified error"])
def test_other_refusals_are_connection_errors(device, answer) -> None:
    with pytest.raises(DysonConnectionRefused):
        _connect(device, answer)


def test_a_refused_reconnect_does_not_mark_the_device_connected(device) -> None:
    client = _connect(device, "Success")
    client.disconnect()
    assert not device.is_connected
    client.connack("Server unavailable")
    assert not device.is_connected
    client.connack("Success")
    assert device.is_connected
