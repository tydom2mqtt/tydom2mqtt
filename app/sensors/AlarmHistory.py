"""Tyxal alarm logs (history) exposed to Home Assistant.

Alarm units that declare the ``histo`` cdata command (Tyxal 1st generation,
e.g. CSX 40) keep two logs, read with::

    GET /devices/{id}/endpoints/{id}/cdata?name=histo&type=<log>&indexStart=0&nbElem=N

- ``EVENTS``: intrusions, fire alarms, low batteries, supervision faults,
  acknowledgements...
- ``ON_OFF``: arming / disarming, with the remote, keypad or Tydom used.

The unit answers with one ``PUT /devices/cdata`` message per event (index 0 is
the most recent), sent over radio about every 2-3 seconds, and does not always
send an end marker (index 255).

Each log is published as a sensor: state ``"<event> - <product>"``, attributes
with the latest event and the last ``HISTORY_SIZE`` events. Products missing
from the Tydom app (motion detectors, outdoor siren...) do appear in the logs,
which is the only way to know which detector triggered the alarm.
"""

import json
import logging

logger = logging.getLogger(__name__)

HISTORY_SIZE = 5

EVENT_LABELS = {
    # EVENTS log
    "alarmIntrusion": "Intrusion",
    "alarmIncendie": "Fire alarm",
    "alarmeIncendie": "Fire alarm",
    "alarmTechnique": "Technical alarm",
    "defautPile": "Low battery",
    "defautSupervision": "Supervision fault",
    "acquittement": "Acknowledgement",
    "passageEnMaintenance": "Maintenance mode",
    "autoprotection": "Tamper",
    # ON_OFF log
    "marcheTotale": "Armed (total)",
    "marchePartielle": "Armed (partial)",
    "marcheForcee": "Armed (forced)",
    "arret": "Disarmed",
}

TYPE_LABELS = {
    "CO": "opening contact",
    "IR": "motion detector",
    "SE": "outdoor siren",
    "SI": "indoor siren",
    "CS": "alarm unit",
    "CL": "keypad",
    "TL": "remote control",
    "DI": "smoke detector",
}

LOGS = {
    "EVENTS": {
        "slug": "last_event",
        "name": "Last alarm event",
        "icon": "mdi:shield-alert-outline",
    },
    "ON_OFF": {"slug": "last_arming", "name": "Last arming", "icon": "mdi:remote"},
}

# Shared between MessageHandler instances (one instance per received message)
_events = {log: {} for log in LOGS}
_published = {log: None for log in LOGS}


def product_label(product):
    """Readable product name, e.g. "Living room 2 (opening contact)"."""
    if not product:
        return "?"
    if "nameCustom" in product:
        name = product["nameCustom"]
    else:
        name = str(product.get("nameStd", "?")).replace("_", " ").capitalize()
        if product.get("number") is not None:
            name = f"{name} {product['number']}"
    kind = TYPE_LABELS.get(product.get("typeShort", ""), product.get("typeShort"))
    return f"{name} ({kind})" if kind else name


def format_event(event):
    product = event.get("product", {})
    return {
        "event": EVENT_LABELS.get(event.get("name"), event.get("name")),
        "event_raw": event.get("name"),
        "product": product_label(product),
        "product_raw": product,
        "date": event.get("date"),
    }


def _device(alarm_id):
    return {
        "manufacturer": "Delta Dore",
        "model": "Tyxal",
        "name": "Tyxal Alarm",
        "identifiers": alarm_id,
    }


async def handle(values, device_id, endpoint_id, mqtt, log="EVENTS"):
    """Process one histo message and publish the matching sensor."""
    if log not in LOGS:
        logger.debug("Tyxal %s log ignored", log)
        return
    events = _events[log]
    index = values.get("index")
    logger.debug("Tyxal %s log: frame %s received", log, index)
    if "event" in values and index is not None and index < HISTORY_SIZE:
        events[index] = format_event(values["event"])
    if index is None or (index >= HISTORY_SIZE and index != 255):
        return
    if 0 not in events or mqtt is None:
        return

    meta = LOGS[log]
    alarm_id = f"{endpoint_id}_{device_id}"
    unique_id = f"tyxal_{meta['slug']}_{alarm_id}"
    state_topic = f"sensor/tydom/{unique_id}/state"
    attributes_topic = f"sensor/tydom/{unique_id}/attributes"
    config = {
        "name": meta["name"],
        "unique_id": unique_id,
        "icon": meta["icon"],
        "state_topic": state_topic,
        "json_attributes_topic": attributes_topic,
        "device": _device(alarm_id),
    }
    mqtt.mqtt_client.publish(
        f"homeassistant/sensor/tydom/{unique_id}/config",
        json.dumps(config),
        qos=0,
        retain=True,
    )
    latest = events[0]
    attributes = dict(latest)
    attributes["history"] = [events[i] for i in sorted(events)]
    mqtt.mqtt_client.publish(
        attributes_topic, json.dumps(attributes), qos=0, retain=True
    )
    state = f"{latest['event']} - {latest['product']}"[:250]
    mqtt.mqtt_client.publish(state_topic, state, qos=0, retain=True)

    key = (latest["event_raw"], json.dumps(latest["product_raw"]), latest["date"])
    if key != _published[log]:
        logger.info("Tyxal %s log: %s (%s)", log, state, latest["date"])
        _published[log] = key


def publish_controls(mqtt, alarm_id, command_topic):
    """'Acknowledge' and 'Read alarm logs' buttons for the alarm device."""
    if mqtt is None:
        return
    buttons = [
        ("ack", "Acknowledge alarm", "mdi:check-circle-outline", "ACK"),
        ("read_logs", "Read alarm logs", "mdi:history", "READ_HISTORY"),
    ]
    for slug, name, icon, payload in buttons:
        unique_id = f"{alarm_id}_{slug}"
        config = {
            "name": name,
            "unique_id": unique_id,
            "icon": icon,
            "command_topic": command_topic,
            "payload_press": payload,
            "device": _device(alarm_id),
        }
        mqtt.mqtt_client.publish(
            f"homeassistant/button/tydom/{unique_id}/config",
            json.dumps(config),
            qos=0,
            retain=True,
        )


def publish_unavailable(mqtt, alarm_id, unavailable):
    """Problem sensor: ON when the Tydom stops answering log requests.

    Seen on a Tydom 1.0: after a while the gateway answers ``200 OK`` to
    ``histo`` requests but never sends the events; only a gateway reboot
    brings the logs back. The alarm itself keeps working.
    """
    if mqtt is None:
        return
    unique_id = f"tyxal_logs_unavailable_{alarm_id}"
    config = {
        "name": "Alarm logs unavailable",
        "unique_id": unique_id,
        "device_class": "problem",
        "state_topic": f"binary_sensor/tydom/{unique_id}/state",
        "device": _device(alarm_id),
    }
    mqtt.mqtt_client.publish(
        f"homeassistant/binary_sensor/tydom/{unique_id}/config",
        json.dumps(config),
        qos=0,
        retain=True,
    )
    mqtt.mqtt_client.publish(
        config["state_topic"], "ON" if unavailable else "OFF", qos=0, retain=True
    )
    if unavailable:
        logger.warning("Tyxal logs: no answer from the Tydom")
