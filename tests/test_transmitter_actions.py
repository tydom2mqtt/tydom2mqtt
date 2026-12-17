import asyncio
import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'app'))
from types import SimpleNamespace
from unittest.mock import Mock
from tydom.MessageHandler import MessageHandler

async def run():
    publisher = Mock()
    gateway = SimpleNamespace(cmd_prefix="")
    mqtt = SimpleNamespace(mqtt_client=publisher)
    topic = "tydom/123/endpoints/456/data/action"

    async def send(value, incoming=b"PUT /devices/data HTTP/1.1", validity="upToDate"):
        handler = MessageHandler(incoming, gateway, mqtt)
        await handler.parse_endpoint_data({"id": 456, "error": 0, "data": [
            {"name": "action", "value": value, "validity": validity}
        ]}, 123)

    for value, event in [("TOGGLE", "press_end"), ("TOGGLE_LONG", "long_press_end")]:
        publisher.reset_mock()
        await send(value)
        publisher.publish.assert_called_once()
        args, kwargs = publisher.publish.call_args
        assert args[0] == topic
        assert json.loads(args[1]) == {"name": "action", "value": value, "event_type": event}
        assert kwargs == {"qos": 0, "retain": False}
    for value, incoming, validity in [
        ("IDLE", b"PUT /devices/data HTTP/1.1", "upToDate"),
        ("TOGGLE", b"HTTP/1.1 200 OK", "upToDate"),
        ("TOGGLE", b"PUT /devices/data HTTP/1.1", "invalid"),
    ]:
        publisher.reset_mock()
        await send(value, incoming, validity)
        publisher.publish.assert_not_called()
    print("TYXIA action tests passed")

if __name__ == "__main__":
    asyncio.run(run())
