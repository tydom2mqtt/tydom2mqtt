import asyncio
import base64
import http.client
import json
import re
import logging
import os
import ssl
import sys

import websockets
import requests
from requests.auth import HTTPDigestAuth
from urllib3 import encode_multipart_formdata
from .const import (
    DELTADORE_API_SITES,
    DELTADORE_AUTH_CLIENTID,
    DELTADORE_AUTH_SCOPE,
    DELTADORE_AUTH_URL,
    DELTADORE_AUTH_GRANT_TYPE,
    MEDIATION_URL,
)
from health.HealthState import HealthState
from sensors import AlarmHistory

logger = logging.getLogger(__name__)


class TydomClient:
    def __init__(
        self,
        mac,
        password,
        polling_interval,
        thermostat_cool_mode_temp_default,
        thermostat_heat_mode_temp_default,
        host=MEDIATION_URL,
        alarm_pin=None,
        thermostat_custom_presets=None,
    ):
        logger.debug("Initializing TydomClient Class")

        self.password = password
        self.mac = mac
        self.host = host
        self.alarm_pin = alarm_pin
        self.connection = None
        self.remote_mode = True
        self.ssl_context = None
        self.cmd_prefix = "\x02"
        self.reply_timeout = 4
        self.ping_timeout = None
        self.refresh_timeout = 42
        self.sleep_time = 2
        self.incoming = None
        # Some devices (like Tywatt) need polling
        self.poll_device_urls = []
        # cdata commands declared by each endpoint in GET /devices/cmeta,
        # keyed by "<endpoint_id>_<device_id>"
        self.cdata_commands = {}
        # Tyxal alarm logs (see sensors/AlarmHistory.py)
        self.alarm_endpoint = None
        self.alarm_mqtt = None
        self.alarm_controls_published = False
        self.alarm_snapshot = {}
        self.history_pending_since = None
        self.history_expected = 0
        self.history_frames = 0
        self.logs_unavailable = None
        self._history_task = None
        self.current_poll_index = 0
        self.in_memory = {}
        self.polling_interval = int(polling_interval)

        if thermostat_custom_presets is None:
            self.thermostat_custom_presets = None
        else:
            self.thermostat_custom_presets = json.loads(thermostat_custom_presets)
            self.current_preset = {}

        self.thermostat_cool_mode_temp_default = int(thermostat_cool_mode_temp_default)
        self.thermostat_heat_mode_temp_default = int(thermostat_heat_mode_temp_default)

        self.health_state = HealthState()

        # Set Host, ssl context and prefix for remote or local connection
        if self.host == MEDIATION_URL:
            logger.info("Configure remote mode (%s)", self.host)
            self.remote_mode = True
            self.ssl_context = ssl._create_unverified_context()
            self.cmd_prefix = "\x02"
            self.ping_timeout = 40

        else:
            logger.info("Configure local mode (%s)", self.host)
            self.remote_mode = False
            self.ssl_context = ssl._create_unverified_context()
            self.ssl_context.options |= 0x4
            self.cmd_prefix = ""
            self.ping_timeout = None

    @staticmethod
    def getTydomCredentials(login: str, password: str, macaddress: str):
        """get tydom credentials from Delta Dore"""
        try:
            response = requests.get(DELTADORE_AUTH_URL)

            json_response = response.json()
            response.close()
            signin_url = json_response["token_endpoint"]

            body, ct_header = encode_multipart_formdata(
                {
                    "username": f"{login}",
                    "password": f"{password}",
                    "grant_type": DELTADORE_AUTH_GRANT_TYPE,
                    "client_id": DELTADORE_AUTH_CLIENTID,
                    "scope": DELTADORE_AUTH_SCOPE,
                }
            )

            response = requests.post(
                url=signin_url,
                headers={"Content-Type": ct_header},
                data=body,
            )

            json_response = response.json()
            response.close()
            access_token = json_response["access_token"]

            response = requests.get(
                DELTADORE_API_SITES + macaddress,
                headers={"Authorization": f"Bearer {access_token}"},
            )

            json_response = response.json()
            response.close()

            password = None
            if (
                "sites" in json_response
                and len(json_response["sites"]) > 0
                and "gateway" in json_response["sites"][0]
            ):
                password = json_response["sites"][0]["gateway"]["password"]
            logger.debug(
                "Your Tydom password : %s",
                json_response["sites"][0]["gateway"]["password"],
            )
            return password

        except Exception as e:
            logger.info(e)
            return None

    async def connect(self):
        logger.info("Connecting to tydom")
        http_headers = {
            "Connection": "Upgrade",
            "Upgrade": "websocket",
            "Host": self.host + ":443",
            "Accept": "*/*",
            "Sec-WebSocket-Key": self.generate_random_key(),
            "Sec-WebSocket-Version": "13",
        }
        conn = http.client.HTTPSConnection(self.host, 443, context=self.ssl_context)

        # Get first handshake
        conn.request(
            "GET",
            "/mediation/client?mac={}&appli=1".format(self.mac),
            None,
            http_headers,
        )
        res = conn.getresponse()
        conn.close()

        logger.debug("Response headers")
        logger.debug(res.headers)

        logger.debug("Response code")
        logger.debug(res.getcode())

        # Read response
        logger.debug("response")
        logger.debug(res.read())
        res.read()

        # Get authentication
        websocket_headers = {}
        try:
            # Local installations are unauthenticated but we don't *know* that for certain
            # so we'll EAFP, try to use the header and fallback if we're
            # unable.
            nonce = res.headers["WWW-Authenticate"].split(",", 3)
            # Build websocket headers
            websocket_headers = {"Authorization": self.build_digest_headers(nonce)}
        except AttributeError:
            pass

        logger.debug("Upgrading http connection to websocket....")

        if self.ssl_context is not None:
            websocket_ssl_context = self.ssl_context
        else:
            websocket_ssl_context = True  # Verify certificate

        # outer loop restarted every time the connection fails
        logger.debug("Attempting websocket connection with Tydom hub")
        """
            Connecting to webSocket server
            websockets.client.connect returns a WebSocketClientProtocol, which is used to send and receive messages
        """
        try:
            self.connection = await websockets.connect(
                f"wss://{self.host}:443/mediation/client?mac={self.mac}&appli=1",
                additional_headers=websocket_headers,
                ssl=websocket_ssl_context,
                ping_timeout=None,
            )
            logger.info("Connected to tydom")
            self.health_state.update_tydom_status(True)
            return self.connection
        except Exception as e:
            logger.error("Exception when trying to connect with websocket (%s)", e)
            sys.exit(1)

    async def disconnect(self):
        if self.connection is not None:
            logger.info("Disconnecting")
            await self.connection.close()
            self.health_state.update_tydom_status(False)
            logger.info("Disconnected")

    # Generate 16 bytes random key for Sec-WebSocket-Keyand convert it to
    # base64
    @staticmethod
    def generate_random_key():
        return base64.b64encode(os.urandom(16))

    # Build the headers of Digest Authentication
    def build_digest_headers(self, nonce):
        digest_auth = HTTPDigestAuth(self.mac, self.password)
        chal = dict()
        chal["nonce"] = nonce[2].split("=", 1)[1].split('"')[1]
        chal["realm"] = "ServiceMedia" if self.remote_mode is True else "protected area"
        chal["qop"] = "auth"
        digest_auth._thread_local.chal = chal
        digest_auth._thread_local.last_nonce = nonce
        digest_auth._thread_local.nonce_count = 1
        return digest_auth.build_digest_header(
            "GET",
            "https://{host}:443/mediation/client?mac={mac}&appli=1".format(
                host=self.host, mac=self.mac
            ),
        )

    async def notify_alive(self, msg="OK"):
        pass

    def set_cdata_commands(self, device_id, endpoint_id, names):
        self.cdata_commands[f"{endpoint_id}_{device_id}"] = set(names)

    def alarm_uses_data_commands(self, device_id, alarm_id):
        """True for alarm units driven through PUT .../data (Tyxal 1st gen).

        A Tyxal 1st generation unit (e.g. CSX 40) does not declare ``alarmCmd``
        in its cdata metadata: it only offers ``partCmd`` (and ``histo``), and
        rejects ``cdata?name=alarmCmd`` with HTTP 500. Its ``alarmCmd`` is a
        writable data point instead (OFF / ON / FORCED_ON). Unknown metadata
        keeps the historical cdata behaviour.
        """
        names = self.cdata_commands.get(f"{alarm_id}_{device_id}")
        return names is not None and "alarmCmd" not in names and "partCmd" in names

    def alarm_supports_history(self, device_id, alarm_id):
        names = self.cdata_commands.get(f"{alarm_id}_{device_id}")
        return names is not None and "histo" in names

    def register_alarm(self, device_id, endpoint_id, mqtt):
        """Remember the alarm unit; publish its log controls once."""
        self.alarm_endpoint = (device_id, endpoint_id)
        self.alarm_mqtt = mqtt
        if not self.alarm_controls_published and self.alarm_supports_history(
            device_id, endpoint_id
        ):
            alarm_id = f"{endpoint_id}_{device_id}"
            AlarmHistory.publish_controls(
                mqtt, alarm_id, f"alarm_control_panel/tydom/{alarm_id}/set_alarm_state"
            )
            self.alarm_controls_published = True

    async def get_alarm_history(self, log="EVENTS", nb_elem=3, force=False):
        """Ask the alarm unit for its last events (log: EVENTS or ON_OFF).

        One request at a time: the unit sends one event every 2-3 s over radio.
        """
        if self.alarm_endpoint is None or self.connection is None:
            return
        device_id, endpoint_id = self.alarm_endpoint
        if not self.alarm_supports_history(device_id, endpoint_id):
            return
        loop = asyncio.get_running_loop()
        if (
            not force
            and self.history_pending_since is not None
            and loop.time() - self.history_pending_since < 45
        ):
            logger.debug("Tyxal log already being read, request skipped")
            return
        self.history_pending_since = loop.time()
        self.history_expected = int(nb_elem)
        self.history_frames = 0
        logger.debug("Reading Tyxal %s log (%s events)", log, nb_elem)
        await self.send_message(
            method="GET",
            msg=f"/devices/{device_id}/endpoints/{endpoint_id}/cdata"
            f"?name=histo&type={log}&indexStart=0&nbElem={int(nb_elem)}",
        )

    def history_frame(self, index):
        """Called for every histo frame received."""
        self.history_frames += 1
        self._set_logs_unavailable(False)
        # No end marker (255) is guaranteed: stop at the last requested index
        if index == 255 or (index is not None and index >= self.history_expected - 1):
            self.history_pending_since = None

    def _set_logs_unavailable(self, unavailable):
        if unavailable != self.logs_unavailable and self.alarm_endpoint is not None:
            self.logs_unavailable = unavailable
            device_id, endpoint_id = self.alarm_endpoint
            AlarmHistory.publish_unavailable(
                self.alarm_mqtt, f"{endpoint_id}_{device_id}", unavailable
            )

    async def _wait_history_done(self, timeout=40):
        loop = asyncio.get_running_loop()
        end = loop.time() + timeout
        while self.history_pending_since is not None and loop.time() < end:
            await asyncio.sleep(1)
        if self.history_pending_since is not None:
            self.history_pending_since = None
            if self.history_frames == 0:
                self._set_logs_unavailable(True)

    async def read_alarm_logs(self):
        """Read the arming log, then the events log."""
        await self.get_alarm_history("ON_OFF", 3, force=True)
        await self._wait_history_done()
        await self.get_alarm_history("EVENTS", 3, force=True)
        await self._wait_history_done()

    def schedule_alarm_logs(self, delay=15):
        """Read the logs once, a few seconds after a state change."""

        async def _later():
            try:
                await asyncio.sleep(delay)
                await self.read_alarm_logs()
            except Exception:
                logger.exception("Tyxal log reading failed")

        if self._history_task is None or self._history_task.done():
            self._history_task = asyncio.ensure_future(_later())

    async def put_alarm_part(self, device_id, alarm_id, value, part):
        """Arm / disarm one part (1-4) of a Tyxal 1st generation alarm."""
        body = json.dumps({"value": str(value), "part": int(part)})
        str_request = (
            self.cmd_prefix
            + f"PUT /devices/{device_id}/endpoints/{alarm_id}/cdata?name=partCmd HTTP/1.1\r\n"
            + f"Content-Length: {len(body)}\r\n"
            + "Content-Type: application/json; charset=UTF-8\r\nTransac-Id: 0\r\n\r\n"
            + body
            + "\r\n\r\n"
        )
        logger.debug("Sending message to tydom (PUT cdata partCmd %s)", body)
        await self.connection.send(bytes(str_request, "ascii"))

    def add_poll_device_url(self, url):
        self.poll_device_urls.append(url)

    # Send Generic  message
    async def send_message(self, method, msg):
        str = (
            self.cmd_prefix
            + method
            + " "
            + msg
            + " HTTP/1.1\r\nContent-Length: 0\r\nContent-Type: application/json; charset=UTF-8\r\nTransac-Id: 0\r\n\r\n"
        )
        a_bytes = bytes(str, "ascii")
        logger.debug(
            "Sending message to tydom (%s %s)",
            method,
            msg if "pwd" not in msg else "***",
        )

        if self.connection is not None:
            await self.connection.send(a_bytes)
        else:
            logger.warning(
                "Cannot send message to Tydom because no connection has been established yet"
            )

    # Give order (name + value) to endpoint
    async def put_devices_data(self, device_id, endpoint_id, name, value):
        # For shutter, value is the percentage of closing
        body = '[{"name":"' + name + '","value":"' + value + '"}]'
        # endpoint_id is the endpoint = the device (shutter in this case) to
        # open.
        str_request = (
            self.cmd_prefix
            + f"PUT /devices/{device_id}/endpoints/{endpoint_id}/data HTTP/1.1\r\nContent-Length: "
            + str(len(body))
            + "\r\nContent-Type: application/json; charset=UTF-8\r\nTransac-Id: 0\r\n\r\n"
            + body
            + "\r\n\r\n"
        )
        a_bytes = bytes(str_request, "ascii")
        logger.debug("Sending message to tydom (%s %s)", "PUT devices data", body)
        await self.connection.send(a_bytes)
        return 0

    async def put_areas_data(self, area_id, data):
        formatted_data = []
        for key, value in data.items():
            formatted_data.append({"name": key, "value": value})
        body = json.dumps(formatted_data)
        str_request = (
            self.cmd_prefix
            + f"PUT /areas/{area_id}/data HTTP/1.1\r\nContent-Length: "
            + str(len(body))
            + "\r\nContent-Type: application/json; charset=UTF-8\r\nTransac-Id: 0\r\n\r\n"
            + body
            + "\r\n\r\n"
        )
        a_bytes = bytes(str_request, "ascii")
        logger.debug("Sending message to tydom (%s %s)", "PUT areas data", body)
        await self.connection.send(a_bytes)
        return 0

    async def put_home_hvac_mode(self, mode):
        """Set the zone-level HVAC mode (STOP / HEATING / COOLING).

        Tells the heat pump which way to run (or stop). Tydom acknowledges
        with a 200 OK then broadcasts the resulting state to all clients via
        PUT /devices/data (per-thermostat authorization update) and
        POST /events/home/hvac.
        """
        body = '{"mode":"' + mode + '"}'
        str_request = (
            self.cmd_prefix
            + "PUT /home/hvac/data HTTP/1.1\r\nContent-Length: "
            + str(len(body))
            + "\r\nContent-Type: application/json; charset=UTF-8\r\nTransac-Id: 0\r\n\r\n"
            + body
            + "\r\n\r\n"
        )
        a_bytes = bytes(str_request, "ascii")
        logger.debug("Sending message to tydom (%s %s)", "PUT home hvac data", body)
        await self.connection.send(a_bytes)
        return 0

    async def put_alarm_cdata(self, device_id, alarm_id=None, value=None, zone_id=None):
        # Credits to @mgcrea on github !
        # AWAY # "PUT /devices/{}/endpoints/{}/cdata?name=alarmCmd HTTP/1.1\r\ncontent-length: 29\r\ncontent-type: application/json; charset=utf-8\r\ntransac-id: request_124\r\n\r\n\r\n{"value":"ON","pwd":{}}\r\n\r\n"
        # HOME "PUT /devices/{}/endpoints/{}/cdata?name=zoneCmd HTTP/1.1\r\ncontent-length: 41\r\ncontent-type: application/json; charset=utf-8\r\ntransac-id: request_46\r\n\r\n\r\n{"value":"ON","pwd":"{}","zones":[1]}\r\n\r\n"
        # DISARM "PUT /devices/{}/endpoints/{}/cdata?name=alarmCmd HTTP/1.1\r\ncontent-length: 30\r\ncontent-type: application/json; charset=utf-8\r\ntransac-id: request_7\r\n\r\n\r\n{"value":"OFF","pwd":"{}"}\r\n\r\n"
        # PANIC (Active la sirène) "PUT
        # /devices/{}/endpoints/{}/cdata?name=alarmCmd
        # HTTP/1.1\r\ncontent-length: 30\r\ncontent-type: application/json;
        # charset=utf-8\r\ntransac-id:
        # request_7\r\n\r\n\r\n{"value":"PANIC","pwd":"{}"}\r\n\r\n"

        # variables:
        # id
        # Cmd
        # value
        # pwd
        # zones

        if self.alarm_pin is None:
            logger.warning("Tydom alarm pin is not set!")
            pass
        try:
            if value == "ACK":
                cmd = "ackEventCmd"
                body = '{"pwd":"' + str(self.alarm_pin) + '"}'
            elif zone_id is None:
                cmd = "alarmCmd"
                body = (
                    '{"value":"' + str(value) + '","pwd":"' + str(self.alarm_pin) + '"}'
                )
            else:
                cmd = "zoneCmd"
                body = (
                    '{"value":"'
                    + str(value)
                    + '","pwd":"'
                    + str(self.alarm_pin)
                    + '","zones":"['
                    + str(zone_id)
                    + ']"}'
                )

            str_request = (
                self.cmd_prefix
                + "PUT /devices/{device}/endpoints/{alarm}/cdata?name={cmd} HTTP/1.1\r\nContent-Length: ".format(
                    device=str(device_id), alarm=str(alarm_id), cmd=str(cmd)
                )
                + str(len(body))
                + "\r\nContent-Type: application/json; charset=UTF-8\r\nTransac-Id: 0\r\n\r\n"
                + body
                + "\r\n\r\n"
            )

            a_bytes = bytes(str_request, "ascii")
            logger.debug(
                "Sending message to tydom (PUT cdata %s), body %s",
                cmd,
                re.sub(r'"pwd":"[^"]*"', '"pwd":"****"', body),
            )

            try:
                await self.connection.send(a_bytes)
                return 0
            except BaseException:
                logger.error("put_alarm_cdata ERROR !", exc_info=True)
                logger.error(a_bytes)
        except BaseException:
            logger.error("put_alarm_cdata ERROR !", exc_info=True)

    # Get some information on Tydom
    async def get_info(self):
        msg_type = "/info"
        req = "GET"
        await self.send_message(method=req, msg=msg_type)

    # Refresh (all)
    async def post_refresh(self):
        logger.debug("running post_refresh")
        msg_type = "/refresh/all"
        req = "POST"
        await self.send_message(method=req, msg=msg_type)
        # Get poll device data
        nb_poll_devices = len(self.poll_device_urls)
        logger.debug("nb_poll_devices : %d", nb_poll_devices)
        for polling_device in self.poll_device_urls:
            await self.get_poll_device_data(polling_device)

    # Get the moments (programs)
    async def get_moments(self):
        msg_type = "/moments/file"
        req = "GET"
        await self.send_message(method=req, msg=msg_type)

    # Get the scenarios
    async def get_scenarii(self):
        msg_type = "/scenarios/file"
        req = "GET"
        await self.send_message(method=req, msg=msg_type)

    # Send a ping (pong should be returned)
    async def ping(self):
        msg_type = "/ping"
        req = "GET"
        await self.send_message(method=req, msg=msg_type)
        logger.debug("Ping")

    # Get all devices metadata
    async def get_devices_meta(self):
        msg_type = "/devices/meta"
        req = "GET"
        await self.send_message(method=req, msg=msg_type)

    # Get all devices data
    async def get_devices_data(self):
        msg_type = "/devices/data"
        req = "GET"
        await self.send_message(method=req, msg=msg_type)
        # Get poll devices data
        for url in self.poll_device_urls:
            await self.get_poll_device_data(url)

    # List the device to get the endpoint id
    async def get_configs_file(self):
        msg_type = "/configs/file"
        req = "GET"
        await self.send_message(method=req, msg=msg_type)

    # Get metadata configuration to list poll devices (like Tywatt)
    async def get_devices_cmeta(self):
        msg_type = "/devices/cmeta"
        req = "GET"
        await self.send_message(method=req, msg=msg_type)

    # Get all areas data
    async def get_areas_data(self):
        msg_type = "/areas/data"
        req = "GET"
        await self.send_message(method=req, msg=msg_type)

    async def get_data(self):
        await self.get_configs_file()
        await self.get_devices_cmeta()
        await self.get_devices_data()
        await self.get_areas_data()

    # Give order to endpoint
    async def get_device_data(self, id):
        # 10 here is the endpoint = the device (shutter in this case) to open.
        device_id = str(id)
        str_request = (
            self.cmd_prefix
            + f"GET /devices/{device_id}/endpoints/{device_id}/data HTTP/1.1\r\nContent-Length: 0\r\nContent-Type: application/json; charset=UTF-8\r\nTransac-Id: 0\r\n\r\n"
        )
        a_bytes = bytes(str_request, "ascii")
        await self.connection.send(a_bytes)

    async def get_area_data(self, id):
        device_id = str(id)
        str_request = (
            self.cmd_prefix
            + f"GET /areas/{device_id}/data HTTP/1.1\r\nContent-Length: 0\r\nContent-Type: application/json; charset=UTF-8\r\nTransac-Id: 0\r\n\r\n"
        )
        a_bytes = bytes(str_request, "ascii")
        await self.connection.send(a_bytes)

    async def get_poll_device_data(self, url):
        logger.debug("get_poll_device_data : %s", url)
        msg_type = url
        req = "GET"
        await self.send_message(method=req, msg=msg_type)

    async def setup(self):
        logger.info("Setup tydom client")
        await self.get_info()
        await self.post_refresh()
        await self.get_data()

    async def get_thermostat_custom_presets(self):
        logger.debug("get presets")
        return self.thermostat_custom_presets

    async def get_thermostat_custom_current_preset(self, boiler_id):
        logger.debug("get preset for %s", boiler_id)
        if str(boiler_id) not in self.current_preset:
            await self.set_thermostat_custom_current_preset(str(boiler_id), "none")
        return self.current_preset[str(boiler_id)]

    async def set_thermostat_custom_current_preset(self, boiler_id, preset):
        logger.debug("set preset %s for %s", preset, boiler_id)
        self.current_preset[str(boiler_id)] = str(preset)

    async def set_in_memory(self, id, name, value):
        logger.debug("set %s, %s : %s in memory", id, name, value)
        if id not in self.in_memory:
            self.in_memory |= {id: {name: value}}
        else:
            self.in_memory[id] |= {name: value}
        logger.debug("Memory state : %s", self.in_memory)

    async def get_in_memory(self, id, name=None):
        logger.debug("get %s, %s in memory", id, name)
        if name is None:
            return self.in_memory[id]
        else:
            if id in self.in_memory:
                if name in self.in_memory[id]:
                    return self.in_memory[id][name]
            return None
