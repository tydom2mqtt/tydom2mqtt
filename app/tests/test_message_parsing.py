import json

import pytest

from tydom.MessageHandler import MessageHandler


class _FakeTydomClient:
    cmd_prefix = ""


def _handler():
    return MessageHandler(b"", _FakeTydomClient(), None)


def _chunked(first_line, headers, chunks):
    """Build a raw Tydom HTTP message with a chunked body."""
    head = "\r\n".join([first_line, *headers, "Transfer-Encoding: chunked"])
    body = "".join(f"{len(c.encode()):X}\r\n{c}\r\n" for c in chunks)
    return (head + "\r\n\r\n" + body + "0\r\n\r\n").encode()


# Frame layout captured from a Tyxal CSX 40 alarm unit behind a Tydom 1.0
# (device ids anonymised).
HISTO_EVENT = (
    '[{"name":"histo","parameters":{"type":"EVENTS","nbElem":3,"indexStart":0},'
    '"values":{"step":1,"index":1,"event":{"name":"alarmIntrusion",'
    '"product":{"nameStd":"KITCHEN","typeShort":"IR"},'
    '"date":"2026-12-19T10:03:00"}}}]}]}]'
)
CDATA_PREFIX = '[{"id":1612345678,"endpoints":[{"id":1612345678,"error":0,"cdata":'


def test_cdata_frame_with_hex_chunk_size_is_decoded():
    """A chunk size like 'E6' used to be glued to '42' and read as 42E6."""
    payload = HISTO_EVENT.ljust(0xE6)  # force the 'E6' chunk size of the bug
    raw = _chunked(
        "PUT /devices/cdata HTTP/1.1",
        [
            "Server: Tydom-001A25000000",
            "content-type: application/json",
            "Transac-Id: 0",
        ],
        [CDATA_PREFIX, payload],
    )
    parsed = json.loads(_handler().parse_http_body(raw))
    event = parsed[0]["endpoints"][0]["cdata"][0]["values"]["event"]
    assert event["name"] == "alarmIntrusion"


def test_legacy_parser_misreads_the_same_frame():
    """Documents the bug fixed by parse_http_body."""
    payload = HISTO_EVENT.ljust(0xE6)
    raw = _chunked(
        "PUT /devices/cdata HTTP/1.1",
        [
            "Server: Tydom-001A25000000",
            "content-type: application/json",
            "Transac-Id: 0",
        ],
        [CDATA_PREFIX, payload],
    )
    assert json.loads(_handler().parse_put_response(raw)) == 42e6


def test_devices_data_frame_is_decoded():
    data = (
        '[{"id":1612345678,"endpoints":[{"id":1612345678,"error":0,"data":'
        '[{"name":"alarmMode","validity":"upToDate","value":"OFF"}]}]}]'
    )
    raw = _chunked(
        "PUT /devices/data HTTP/1.1",
        ["Server: Tydom-001A25000000", "content-type: application/json"],
        [data],
    )
    assert json.loads(_handler().parse_http_body(raw)) == json.loads(data)


def test_content_length_body_is_decoded():
    body = '{"id":1,"error":0,"data":[]}'
    raw = (
        "HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n"
        f"Content-Length: {len(body)}\r\n\r\n{body}"
    ).encode()
    assert json.loads(_handler().parse_http_body(raw)) == json.loads(body)


def test_non_ascii_chunk_sizes_are_counted_in_bytes():
    data = '[{"id":1,"endpoints":[{"id":1,"error":0,"data":[{"name":"n","value":"Séjour"}]}]}]'
    raw = _chunked("PUT /devices/data HTTP/1.1", ["Server: Tydom"], [data])
    parsed = json.loads(_handler().parse_http_body(raw))
    assert parsed[0]["endpoints"][0]["data"][0]["value"] == "Séjour"


def test_undecodable_message_raises_value_error():
    with pytest.raises(ValueError):
        _handler().parse_http_body(b"PUT /devices/data HTTP/1.1\r\nServer: Tydom")
