import asyncio
import json
import re

import pytest

from sensors.Alarm import Alarm
from tydom import MessageHandler as message_handler_module
from tydom.MessageHandler import MessageHandler
from tydom.TydomClient import TydomClient

ALARM = 1612345678  # device id == endpoint id for a Tyxal unit (anonymised)

# GET /devices/cmeta answer of a Tyxal CSX 40 (1st generation) alarm unit
CMETA_FIRST_GEN = [
    {
        "id": ALARM,
        "endpoints": [
            {
                "id": ALARM,
                "error": 0,
                "cmetadata": [
                    {
                        "name": "partCmd",
                        "permission": "w",
                        "parameters": [
                            {
                                "name": "value",
                                "type": "string",
                                "enum_values": ["OFF", "ON", "FORCED_ON"],
                            },
                            {"name": "part", "type": "numeric", "min": 1, "max": 4},
                        ],
                    },
                    {
                        "name": "histo",
                        "permission": "r",
                        "parameters": [
                            {
                                "name": "type",
                                "type": "string",
                                "enum_values": [
                                    "OPEN_ISSUES",
                                    "UNACKED_EVENTS",
                                    "ON_OFF",
                                    "EVENTS",
                                ],
                            },
                        ],
                    },
                ],
            }
        ],
    }
]


def _cmeta_with(names):
    return [
        {
            "id": ALARM,
            "endpoints": [
                {
                    "id": ALARM,
                    "error": 0,
                    "cmetadata": [
                        {"name": n, "permission": "w", "parameters": []} for n in names
                    ],
                }
            ],
        }
    ]


class _FakeConnection:
    def __init__(self):
        self.sent = []

    async def send(self, data):
        self.sent.append(data.decode())


def _client():
    client = TydomClient(
        mac="001A25000000",
        password="secret",
        polling_interval=300,
        thermostat_cool_mode_temp_default=26,
        thermostat_heat_mode_temp_default=16,
        host="192.168.1.2",
        alarm_pin="9876",
    )
    client.connection = _FakeConnection()
    return client


def _load_cmeta(client, cmeta):
    asyncio.run(MessageHandler(b"", client, None).parse_cmeta_data(cmeta))


def _send(client, asked_state):
    asyncio.run(
        Alarm.put_alarm_state(
            tydom_client=client,
            device_id=str(ALARM),
            alarm_id=str(ALARM),
            home_zone=1,
            night_zone=2,
            asked_state=asked_state,
        )
    )
    request = client.connection.sent[-1]
    first_line = request.split("\r\n", 1)[0]
    body = request.split("\r\n\r\n", 1)[1].strip()
    return first_line, json.loads(body)


def test_first_gen_unit_is_detected_from_cmeta():
    client = _client()
    _load_cmeta(client, CMETA_FIRST_GEN)
    assert client.alarm_uses_data_commands(str(ALARM), str(ALARM))


@pytest.mark.parametrize("names", [["alarmCmd", "zoneCmd"], ["alarmCmd", "partCmd"]])
def test_unit_declaring_alarm_cmd_keeps_cdata_commands(names):
    client = _client()
    _load_cmeta(client, _cmeta_with(names))
    assert not client.alarm_uses_data_commands(str(ALARM), str(ALARM))


def test_unknown_metadata_keeps_cdata_commands():
    assert not _client().alarm_uses_data_commands(str(ALARM), str(ALARM))


@pytest.mark.parametrize(
    "asked_state,expected_line,expected_body",
    [
        (
            "ARM_AWAY",
            f"PUT /devices/{ALARM}/endpoints/{ALARM}/data HTTP/1.1",
            [{"name": "alarmCmd", "value": "ON"}],
        ),
        (
            "DISARM",
            f"PUT /devices/{ALARM}/endpoints/{ALARM}/data HTTP/1.1",
            [{"name": "alarmCmd", "value": "OFF"}],
        ),
        (
            "ARM_CUSTOM_BYPASS",
            f"PUT /devices/{ALARM}/endpoints/{ALARM}/data HTTP/1.1",
            [{"name": "alarmCmd", "value": "FORCED_ON"}],
        ),
        (
            "ARM_HOME",
            f"PUT /devices/{ALARM}/endpoints/{ALARM}/cdata?name=partCmd HTTP/1.1",
            {"value": "ON", "part": 1},
        ),
        (
            "ARM_NIGHT",
            f"PUT /devices/{ALARM}/endpoints/{ALARM}/cdata?name=partCmd HTTP/1.1",
            {"value": "ON", "part": 2},
        ),
        (
            "ACK",
            f"PUT /devices/{ALARM}/endpoints/{ALARM}/data HTTP/1.1",
            [{"name": "ackEventCmd", "value": "ACK"}],
        ),
    ],
)
def test_first_gen_commands(asked_state, expected_line, expected_body):
    client = _client()
    _load_cmeta(client, CMETA_FIRST_GEN)
    first_line, body = _send(client, asked_state)
    assert first_line == expected_line
    assert body == expected_body


def test_first_gen_requests_declare_their_real_length():
    client = _client()
    _load_cmeta(client, CMETA_FIRST_GEN)
    _send(client, "ARM_HOME")
    request = client.connection.sent[-1]
    length = int(re.search(r"Content-Length: (\d+)", request).group(1))
    assert length == len(request.split("\r\n\r\n", 1)[1].strip())


def test_cdata_alarm_keeps_historical_command():
    client = _client()
    _load_cmeta(client, _cmeta_with(["alarmCmd", "zoneCmd"]))
    first_line, body = _send(client, "ARM_AWAY")
    assert first_line == (
        f"PUT /devices/{ALARM}/endpoints/{ALARM}/cdata?name=alarmCmd HTTP/1.1"
    )
    assert body == {"value": "ON", "pwd": "9876"}


class _FakeGmqtt:
    def __init__(self):
        self.published = {}

    def publish(self, topic, payload, qos=0, retain=False):
        self.published[topic] = payload


class _FakeMqtt:
    def __init__(self):
        self.mqtt_client = _FakeGmqtt()


def test_part_mode_is_reported_as_armed_home(monkeypatch):
    unique_id = f"{ALARM}_{ALARM}"
    monkeypatch.setitem(message_handler_module.device_type, unique_id, "alarm")
    monkeypatch.setitem(message_handler_module.device_name, unique_id, "Tyxal Alarm")
    mqtt = _FakeMqtt()
    data = [
        {
            "id": ALARM,
            "endpoints": [
                {
                    "id": ALARM,
                    "error": 0,
                    "data": [
                        {"name": "alarmMode", "validity": "upToDate", "value": "PART"},
                        {"name": "alarmState", "validity": "upToDate", "value": "OFF"},
                    ],
                }
            ],
        }
    ]
    asyncio.run(MessageHandler(b"", _client(), mqtt).parse_devices_data(data))
    state_topic = f"alarm_control_panel/tydom/{unique_id}/state"
    assert mqtt.mqtt_client.published[state_topic] == "armed_home"
