from tydom.TydomClient import TydomClient


def _client():
    return TydomClient(
        mac="001A25123456",
        password="secret",
        polling_interval=300,
        thermostat_cool_mode_temp_default=26,
        thermostat_heat_mode_temp_default=16,
        host="192.168.1.10",
    )


# /devices/cmeta is re-parsed on every reconnect and periodic config refresh:
# the poll list must not accumulate duplicates.
def test_add_poll_device_url_skips_duplicates():
    client = _client()
    index_url = "/devices/1/endpoints/1/cdata?name=energyIndex&dest=ELEC&reset=false"
    instant_url = "/devices/1/endpoints/1/cdata?name=energyInstant&unit=AMPERE"
    client.add_poll_device_url(index_url)
    client.add_poll_device_url(index_url)
    client.add_poll_device_url(instant_url)
    assert client.poll_device_urls == [index_url, instant_url]


def _expected_response(realm, password, header):
    import hashlib
    from requests.utils import parse_dict_header

    d = parse_dict_header(header.split(" ", 1)[1])
    md5 = lambda s: hashlib.md5(s.encode()).hexdigest()  # noqa: E731
    ha1 = md5(f"{d['username']}:{realm}:{password}")
    ha2 = md5(f"GET:{d['uri']}")
    return d, md5(f"{ha1}:{d['nonce']}:{d['nc']}:{d['cnonce']}:{d['qop']}:{ha2}")


def test_build_digest_headers_uses_realm_and_opaque_from_challenge():
    client = TydomClient(
        mac="001A25000000",
        password="secret",
        polling_interval=300,
        thermostat_cool_mode_temp_default=26,
        thermostat_heat_mode_temp_default=16,
        host="192.168.1.10",
    )
    header = client.build_digest_headers(
        'Digest realm="Protected Area", qop="auth", nonce="abc", opaque="xyz"'
    )
    d, expected = _expected_response("Protected Area", "secret", header)
    assert d["realm"] == "Protected Area"
    assert d["opaque"] == "xyz"
    assert d["nonce"] == "abc"
    assert d["response"] == expected
