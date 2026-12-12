import asyncio
import json
import unittest
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch

from airbridge.client import RemoteError
from airbridge.dashboard import Dashboard, apply_session_event
from airbridge.live import listen


class LiveTests(unittest.IsolatedAsyncioTestCase):
    async def test_mount_state_not_reported_is_a_valid_reply_without_coordinates(self):
        dashboard = Dashboard(None, None, 1, events="192.0.2.1")
        mount = AsyncMock()
        mount.mount_info.side_effect = RemoteError("scope_get_info", {"code": 315, "error": "mount is not connected"})
        mount.focuser_info.return_value = {"result": {"state": "close"}}
        mount.guide_gain.return_value = {"result": {}}
        mount.guide_binning.return_value = {"result": {}}

        @asynccontextmanager
        async def connect(*_):
            yield mount

        with patch("airbridge.dashboard.ASIAIRClient.connect", connect):
            await dashboard._read_mount()
        status = dashboard.enriched_status()
        self.assertEqual(status["mount_status"], "not_reported")
        self.assertEqual(status["eaf_status"], "closed")
        self.assertEqual(status["connection"]["state"], "online")
        self.assertNotIn("ra_hours", status["metrics"])

    async def test_listener_accepts_sequence_with_id_and_sends_only_keepalive(self):
        requests = []
        events = []
        contacts = []
        event = {"Event": "Sequence", "id": 5, "total_lapse_frame": 16, "total_frame": 20}

        async def peer(reader, writer):
            try:
                writer.write((json.dumps(event) + "\n").encode())
                await writer.drain()
                requests.append(json.loads(await reader.readline()))
                writer.write(b'{"id":999,"result":"unrelated"}\n{"id":1,"result":"connected"}\n')
                await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        server = await asyncio.start_server(peer, "127.0.0.1", 0)
        async with server:
            await listen(
                "127.0.0.1", server.sockets[0].getsockname()[1], 2, events.append,
                on_contact=lambda: contacts.append(True), heartbeat=0.15,
            )
        self.assertEqual(events, [event])
        self.assertEqual(requests, [{"id": 1, "method": "test_connection"}])
        self.assertEqual(contacts, [True, True])

    async def test_guide_monitor_receives_guide_steps_and_sends_no_requests(self):
        requests = []
        dashboard = Dashboard(None, None, 1, events="127.0.0.1")

        async def peer(reader, writer):
            try:
                writer.write(b'{"Event":"Exposure","state":"start"}\n')
                writer.write(b'{"Event":"GuideStep","RADistanceRaw":1,"DECDistanceRaw":-2}\n')
                writer.write(b'{"Event":"GuideStep","RADistanceRaw":3,"DECDistanceRaw":2}\n')
                await writer.drain()
                try:
                    async with asyncio.timeout(0.1):
                        requests.append(await reader.readline())
                except TimeoutError:
                    pass
            finally:
                writer.close()
                await writer.wait_closed()

        server = await asyncio.start_server(peer, "127.0.0.1", 0)
        local_port = server.sockets[0].getsockname()[1]

        async def local_listen(host, port, *args, **kwargs):
            try:
                self.assertEqual(port, 4400)
                self.assertIsNone(kwargs["heartbeat"])
                await listen(host, local_port, *args, **kwargs)
            finally:
                dashboard.stop_events.set()

        async with server:
            with patch("airbridge.dashboard.listen", local_listen):
                await asyncio.to_thread(dashboard.monitor_guide)
        status = dashboard.enriched_status()
        self.assertEqual([], requests)
        self.assertIsNone(status["exposure"])
        self.assertEqual(status["guide"]["rms_ra"], 1)
        self.assertEqual(status["guide"]["rms_dec"], 2)

    def test_exposure_completion_does_not_finish_the_plan(self):
        dashboard = Dashboard(None, None, 1, events="192.0.2.1")
        dashboard._on_connect()
        self.assertEqual(dashboard.status()["status"], "waiting_for_events")
        dashboard._on_event({
            "Event": "Sequence",
            "target": {"current_name": "M45"},
            "total_lapse_frame": 16,
            "total_frame": 20,
        })
        dashboard._on_event({"Event": "Exposure", "state": "start", "exp_us": 180_000_000, "gain": 200})
        dashboard._on_event({"Event": "Exposure", "state": "complete"})
        data = dashboard.status()
        self.assertEqual(data["mode"], "live")
        self.assertEqual(data["session"], {
            "target": "M45", "completed": 16, "total": 20,
            "state": "complete", "exposure_seconds": 180, "gain": 200,
        })

    def test_counter_fallback_and_new_target_do_not_reuse_prior_exposure(self):
        fields = apply_session_event({"target": "M45", "gain": 200}, {
            "Event": "Sequence",
            "target": {"current_name": "M42"},
            "frame_summary": {"complete_num": 1, "total": 5},
        })
        self.assertEqual(fields, {"target": "M42", "completed": 1, "total": 5})
