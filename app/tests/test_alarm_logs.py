import asyncio
import json

import pytest

from sensors import AlarmHistory
from tydom import MessageHandler as message_handler_module
from tydom.MessageHandler import MessageHandler
from tydom.TydomClient import TydomClient

ALARM = 1612345678
UNIQUE_ID = f"{ALARM}_{ALARM}"


class _FakeGmqtt:
    def __init__(self):
        self.published = {}

    def publish(self, topic, payload, qos=0, retain=False):
        self.published[topic] = payload


class _FakeMqtt:
    def __init__(self):
        self.mqtt_client = _FakeGmqtt()


class _FakeConnection:
    def __init__(self):
        self.sent = []

    async def send(self, data):
        self.sent.append(data.decode())


@pytest.fixture(autouse=True)
def _reset_log_state(monkeypatch):
    monkeypatch.setattr(AlarmHistory, "_events", {log: {} for log in AlarmHistory.LOGS})
    monkeypatch.setattr(
        AlarmHistory, "_published", {log: None for log in AlarmHistory.LOGS}
    )
    monkeypatch.setitem(message_handler_module.device_type, UNIQUE_ID, "alarm")
    monkeypatch.setitem(message_handler_module.device_name, UNIQUE_ID, "Tyxal Alarm")


def _client(histo=True):
    client = TydomClient(
        mac="001A25000000",
        password="secret",
        polling_interval=300,
        thermostat_cool_mode_temp_default=26,
        thermostat_heat_mode_temp_default=16,
        host="192.168.1.2",
    )
    client.connection = _FakeConnection()
    client.set_cdata_commands(
        ALARM, ALARM, ["partCmd", "histo"] if histo else ["alarmCmd"]
    )
    return client


def _raw(path, payload):
    body = json.dumps(payload, ensure_ascii=False).encode()
    return (
        (
            f"PUT /devices/{path} HTTP/1.1\r\nServer: Tydom-001A25000000\r\n"
            "content-type: application/json\r\nTransac-Id: 0\r\n"
            "Transfer-Encoding: chunked\r\n\r\n"
        ).encode()
        + f"{len(body):X}\r\n".encode()
        + body
        + b"\r\n\r\n0\r\n\r\n"
    )


def _histo_frame(log, index, event):
    return _raw(
        "cdata",
        [
            {
                "id": ALARM,
                "endpoints": [
                    {
                        "id": ALARM,
                        "error": 0,
                        "cdata": [
                            {
                                "name": "histo",
                                "parameters": {
                                    "type": log,
                                    "nbElem": 3,
                                    "indexStart": 0,
                                },
                                "values": {
                                    "step": index,
                                    "index": index,
                                    "event": event,
                                },
                            }
                        ],
                    }
                ],
            }
        ],
    )


def _alarm_data(**values):
    return _raw(
        "data",
        [
            {
                "id": ALARM,
                "endpoints": [
                    {
                        "id": ALARM,
                        "error": 0,
                        "data": [
                            {"name": k, "validity": "upToDate", "value": v}
                            for k, v in values.items()
                        ],
                    }
                ],
            }
        ],
    )


def _feed(client, mqtt, raw):
    asyncio.run(MessageHandler(raw, client, mqtt).incoming_triage())


ON_OFF_EVENTS = [
    {
        "name": "arret",
        "product": {"nameCustom": "TL0A1B2", "typeShort": "TL"},
        "date": "2026-12-19T10:03:00",
    },
    {
        "name": "marcheTotale",
        "product": {"nameCustom": "TL0A1B2", "typeShort": "TL"},
        "date": "2026-12-19T10:01:00",
    },
    {
        "name": "arret",
        "product": {"nameCustom": "CL0C3D4", "typeShort": "CL"},
        "date": "2026-12-19T09:18:00",
    },
]


def test_arming_log_is_published_with_full_history():
    client, mqtt = _client(), _FakeMqtt()
    for index, event in enumerate(ON_OFF_EVENTS):
        _feed(client, mqtt, _histo_frame("ON_OFF", index, event))
    unique = f"tyxal_last_arming_{UNIQUE_ID}"
    assert mqtt.mqtt_client.published[f"sensor/tydom/{unique}/state"] == (
        "Disarmed - TL0A1B2 (remote control)"
    )
    attributes = json.loads(
        mqtt.mqtt_client.published[f"sensor/tydom/{unique}/attributes"]
    )
    assert [e["event"] for e in attributes["history"]] == [
        "Disarmed",
        "Armed (total)",
        "Disarmed",
    ]


def test_intrusion_names_the_detector():
    client, mqtt = _client(), _FakeMqtt()
    event = {
        "name": "alarmIntrusion",
        "product": {"nameStd": "LIVING_ROOM", "typeShort": "IR"},
        "date": "2026-12-19T10:03:00",
    }
    _feed(client, mqtt, _histo_frame("EVENTS", 0, event))
    state = mqtt.mqtt_client.published[
        f"sensor/tydom/tyxal_last_event_{UNIQUE_ID}/state"
    ]
    assert state == "Intrusion - Living room (motion detector)"


def test_numbered_product_label():
    product = {"nameStd": "LIVING_ROOM", "number": 2, "typeShort": "CO"}
    assert AlarmHistory.product_label(product) == "Living room 2 (opening contact)"


def _run_with_loop(coro_factory):
    async def runner():
        return await coro_factory()

    return asyncio.run(runner())


def test_logs_are_read_only_when_a_watched_value_changes():
    client, mqtt = _client(), _FakeMqtt()
    scheduled = []
    client.schedule_alarm_logs = lambda delay=15: scheduled.append(delay)
    _feed(client, mqtt, _alarm_data(alarmMode="OFF", alarmState="OFF"))  # first state
    _feed(
        client, mqtt, _alarm_data(alarmMode="OFF", alarmState="OFF")
    )  # periodic refresh
    assert scheduled == []
    _feed(client, mqtt, _alarm_data(alarmMode="ON"))  # armed
    assert len(scheduled) == 1


def test_units_without_histo_are_never_asked_for_logs():
    client, mqtt = _client(histo=False), _FakeMqtt()
    scheduled = []
    client.schedule_alarm_logs = lambda delay=15: scheduled.append(delay)
    _feed(client, mqtt, _alarm_data(alarmMode="OFF"))
    _feed(client, mqtt, _alarm_data(alarmMode="ON"))
    assert scheduled == []

    async def read():
        await client.read_alarm_logs()

    _run_with_loop(read)
    assert client.connection.sent == []


def test_controls_published_for_units_with_logs():
    client, mqtt = _client(), _FakeMqtt()
    _feed(client, mqtt, _alarm_data(alarmMode="OFF"))
    ack = json.loads(
        mqtt.mqtt_client.published[f"homeassistant/button/tydom/{UNIQUE_ID}_ack/config"]
    )
    assert ack["payload_press"] == "ACK"
    assert (
        ack["command_topic"] == f"alarm_control_panel/tydom/{UNIQUE_ID}/set_alarm_state"
    )
    assert (
        f"homeassistant/button/tydom/{UNIQUE_ID}_read_logs/config"
        in mqtt.mqtt_client.published
    )


def test_silent_tydom_is_reported_then_cleared():
    client, mqtt = _client(), _FakeMqtt()
    _feed(client, mqtt, _alarm_data(alarmMode="OFF"))  # registers the alarm unit
    topic = f"binary_sensor/tydom/tyxal_logs_unavailable_{UNIQUE_ID}/state"

    async def silent_read():
        await client.get_alarm_history("EVENTS", 3, force=True)
        await client._wait_history_done(timeout=0.01)

    _run_with_loop(silent_read)
    assert mqtt.mqtt_client.published[topic] == "ON"
    _feed(client, mqtt, _histo_frame("ON_OFF", 0, ON_OFF_EVENTS[0]))
    assert mqtt.mqtt_client.published[topic] == "OFF"


def test_read_stops_at_last_requested_index_without_end_marker():
    client, mqtt = _client(), _FakeMqtt()
    _feed(client, mqtt, _alarm_data(alarmMode="OFF"))

    async def read_three():
        await client.get_alarm_history("ON_OFF", 3, force=True)
        for index, event in enumerate(ON_OFF_EVENTS):
            await MessageHandler(
                _histo_frame("ON_OFF", index, event), client, mqtt
            ).incoming_triage()
        return client.history_pending_since

    assert _run_with_loop(read_three) is None
