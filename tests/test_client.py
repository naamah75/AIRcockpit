import asyncio
import json
import sys
import unittest
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from unittest.mock import patch

from airbridge.client import ASIAIRClient, AuthenticationRequired, Message, ProtocolError, RemoteError
from airbridge.simulator import simulator


@asynccontextmanager
async def peer(respond: Callable[[Message, asyncio.StreamWriter], Awaitable[None]]) -> AsyncIterator[int]:
    """Serve the client with an independently scripted TCP peer."""
    finished = asyncio.Event()

    async def handle(reader, writer):
        try:
            while line := await reader.readline():
                await respond(json.loads(line), writer)
        finally:
            writer.close()
            await writer.wait_closed()
            finished.set()

    server = await asyncio.start_server(handle, "127.0.0.1", 0)
    async with server:
        try:
            yield server.sockets[0].getsockname()[1]
        finally:
            await asyncio.wait_for(finished.wait(), 2)


def frame(request: Message, **payload: object) -> bytes:
    message = {"id": request["id"], "method": request["method"], **payload}
    return json.dumps(message).encode() + b"\r\n"


async def run_telemetry(port: int):
    command = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "airbridge", "--host", "127.0.0.1",
        "--port", str(port), "--timeout", "2", "telemetry",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
    )
    try:
        stdout, stderr = await asyncio.wait_for(command.communicate(), timeout=10)
    finally:
        if command.returncode is None:
            command.kill()
            await command.wait()
    return command.returncode, stdout, stderr


class TelemetryCommandTests(unittest.IsolatedAsyncioTestCase):
    async def test_preserves_other_responses_when_a_telemetry_method_is_unavailable(self):
        requests = []

        async def respond(request, writer):
            method = request["method"]
            requests.append((method, request.get("params")))
            if method in ("get_verify_str", "get_focuser_info"):
                writer.write(frame(request, code=103))
            elif method == "pi_is_verified":
                writer.write(frame(request, code=0, result=True))
            else:
                writer.write(frame(request, code=0, result=None))
            await writer.drain()

        async with peer(respond) as port:
            returncode, stdout, stderr = await run_telemetry(port)
        self.assertEqual(returncode, 0, stderr)
        data = json.loads(stdout)
        self.assertEqual(data["capabilities"]["focuser"], "method_unavailable")
        self.assertEqual(data["responses"]["focuser"]["code"], 103)
        self.assertEqual(data["capabilities"]["disk_volume"], "responded")
        self.assertIsNone(data["responses"]["disk_volume"]["result"])
        self.assertEqual(requests, [
            ("get_verify_str", []),
            ("pi_is_verified", None),
            ("get_control_value", ["Temperature"]),
            ("get_control_value", ["CoolPowerPerc"]),
            ("get_focuser_info", None),
            ("get_power_supply", None),
            ("get_disk_volume", None),
        ])

    async def test_stops_before_telemetry_when_the_peer_requires_authentication(self):
        requests = []

        async def respond(request, writer):
            requests.append(request["method"])
            writer.write(frame(request, code=0, result={"str": "fake-challenge"}))
            await writer.drain()

        async with peer(respond) as port:
            returncode, stdout, stderr = await run_telemetry(port)
        self.assertEqual(returncode, 3)
        self.assertEqual(stdout, b"")
        self.assertEqual(json.loads(stderr)["event"], "AuthenticationRequired")
        self.assertNotIn(b"fake-challenge", stderr)
        self.assertEqual(requests, ["get_verify_str"])


class ClientTests(unittest.IsolatedAsyncioTestCase):
    async def test_simulator_reads_and_preserves_null(self):
        async with simulator() as (host, port):
            async with ASIAIRClient.connect(host, port) as client:
                plans = await client.plans()
                plan = await client.plan(plans["result"][0]["id"])
                self.assertFalse(plan["result"]["enable"])
                self.assertIsNone((await client.enabled_plan())["result"])
                self.assertEqual((await client.status())["result"]["capture"]["state"], "idle")
                self.assertEqual((await client.system_info())["result"]["model"], "AIRbridge Simulator")
                self.assertEqual(client.version_event["firmware_ver_string"], "simulated")
                with self.assertRaises(RemoteError):
                    await client.plan(2)

    async def test_matches_id_and_handles_split_frames_and_events(self):
        events = []

        async def respond(request, writer):
            if request["method"] in ("get_verify_str", "pi_is_verified"):
                writer.write(frame(request, code=103, error="unavailable"))
            else:
                response = frame(request, code=0, result={"targets": []})
                writer.write(b'{"Event":"Sequence"}\n{"id":99,"result":0}\n' + response[:8])
                await writer.drain()
                await asyncio.sleep(0.01)
                writer.write(response[8:])
            await writer.drain()

        async with peer(respond) as port:
            async with ASIAIRClient.connect("127.0.0.1", port, on_event=events.append) as client:
                self.assertEqual((await client.plan(5))["result"], {"targets": []})
        self.assertEqual(events, [{"Event": "Sequence"}])

    async def test_stops_at_authentication_challenge(self):
        requests = []

        async def respond(request, writer):
            requests.append(request["method"])
            writer.write(frame(request, code=0, result={"str": "fake-challenge"}))
            await writer.drain()

        async with peer(respond) as port:
            with self.assertRaises(AuthenticationRequired) as error:
                async with ASIAIRClient.connect("127.0.0.1", port):
                    self.fail("Protected connection was accepted")
        self.assertNotIn("fake-challenge", str(error.exception))
        self.assertEqual(requests, ["get_verify_str"])

    async def test_stops_when_legacy_device_is_locked(self):
        requests = []

        async def respond(request, writer):
            requests.append(request["method"])
            if request["method"] == "get_verify_str":
                writer.write(frame(request, code=103))
            else:
                writer.write(frame(request, code=0, result=False))
            await writer.drain()

        async with peer(respond) as port:
            with self.assertRaises(AuthenticationRequired):
                async with ASIAIRClient.connect("127.0.0.1", port):
                    self.fail("Locked legacy connection was accepted")
        self.assertEqual(requests, ["get_verify_str", "pi_is_verified"])

    async def test_does_not_treat_ambiguous_verification_response_as_legacy(self):
        async def respond(request, writer):
            writer.write(frame(request, code=0, result=None))
            await writer.drain()

        async with peer(respond) as port:
            with self.assertRaisesRegex(ProtocolError, "non riconosciuta"):
                async with ASIAIRClient.connect("127.0.0.1", port):
                    self.fail("Unrecognized verification response was accepted")

    async def test_times_out_when_peer_sends_no_response(self):
        async def respond(request, writer):
            if request["method"] in ("get_verify_str", "pi_is_verified"):
                writer.write(frame(request, error={"code": -32601}))
                await writer.drain()

        async with peer(respond) as port:
            async with ASIAIRClient.connect("127.0.0.1", port, timeout=0.2) as client:
                with self.assertRaisesRegex(ProtocolError, "Timeout.*list_plan"):
                    await client.plans()

    async def test_reports_malformed_frame_and_nonzero_code_without_error_field(self):
        async def respond(request, writer):
            if request["method"] in ("get_verify_str", "pi_is_verified"):
                writer.write(frame(request, code=103))
            elif request["method"] == "list_plan":
                writer.write(frame(request, code=42, result=[]))
            else:
                writer.write(b'{"broken"\r\n')
            await writer.drain()

        async with peer(respond) as port:
            async with ASIAIRClient.connect("127.0.0.1", port) as client:
                with self.assertRaises(RemoteError) as error:
                    await client.plans()
                self.assertEqual(error.exception.code, 42)
                with self.assertRaisesRegex(ProtocolError, "JSON non valido"):
                    await client.status()

    async def test_watch_delivers_native_events(self):
        events = []
        async with simulator() as (host, port):
            async with ASIAIRClient.connect(host, port, on_event=events.append) as client:
                await client.test_connection()
                await client.watch(0.05)
        self.assertEqual([event["Event"] for event in events], ["Version", "SimulatedStatus"])

    async def test_watch_sends_only_read_only_heartbeat_while_idle(self):
        requests = []

        async def respond(request, writer):
            method = request["method"]
            requests.append(method)
            if method == "get_verify_str":
                writer.write(frame(request, code=103))
            else:
                writer.write(frame(request, code=0, result=True))
            await writer.drain()

        with patch("airbridge.client.HEARTBEAT_SECONDS", 0.02):
            async with peer(respond) as port:
                async with ASIAIRClient.connect("127.0.0.1", port) as client:
                    await client.watch(0.12)
        self.assertEqual(requests[:2], ["get_verify_str", "pi_is_verified"])
        self.assertTrue(requests[2:])
        self.assertEqual(set(requests[2:]), {"test_connection"})

    async def test_reports_eof_after_partial_frame(self):
        async def respond(request, writer):
            if request["method"] == "get_verify_str":
                writer.write(frame(request, code=103))
            elif request["method"] == "pi_is_verified":
                writer.write(frame(request, code=0, result=True))
            else:
                writer.write(b'{"id":3')
                await writer.drain()
                writer.close()

        async with peer(respond) as port:
            async with ASIAIRClient.connect("127.0.0.1", port) as client:
                with self.assertRaisesRegex(ProtocolError, "chiusa.*incompleto"):
                    await client.status()
