import asyncio
import io
import json
import struct
import threading
import unittest
import zipfile
from unittest.mock import patch

from airbridge.frames import GuidePreview, current, decode, receive, MAX_BYTES
from airbridge.preview import Preview
from airbridge.telemetry import Telemetry


def packet(data, ident=0):
    head = bytearray(80)
    struct.pack_into(">HHHI", head, 0, 963, 2, 80, len(data))
    struct.pack_into(">BBHH", head, 14, 2, ident, 4, 3)
    return bytes(head) + data


class TestImages(unittest.IsolatedAsyncioTestCase):
    async def test_mini_empty_image_status_is_terminal(self):
        reader = asyncio.StreamReader()
        reply = bytearray(packet(b"there is no image now"))
        reply[14:20] = bytes([1, 0, 0, 0, 0, 0])
        reader.feed_data(reply)
        with self.assertRaisesRegex(ValueError, "Nessuna immagine corrente"):
            await asyncio.wait_for(receive(reader), 1)

    async def test_native_fragmented_zip_after_heartbeat(self):
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("camera.raw", bytes(range(12)))
        requests = []

        async def send(reader, writer):
            requests.append(json.loads(await reader.readline()))
            writer.write(packet(b"{}", 1) + packet(archive.getvalue())[:39])
            await writer.drain()
            writer.write(packet(archive.getvalue())[39:])
            writer.close()

        async with await asyncio.start_server(send, "127.0.0.1", 0) as server:
            data, mime = await current("127.0.0.1", 1, server.sockets[0].getsockname()[1])
        self.assertEqual(requests, [{"id": 0, "method": "get_current_img"}])
        self.assertEqual(mime, "image/png")
        self.assertEqual(struct.unpack_from(">II", data, 16), (4, 3))

    async def test_guide_subscription_only(self):
        guide = GuidePreview()
        requests = []

        async def send(reader, writer):
            requests.append(json.loads(await reader.readline()))
            writer.write(packet(bytes(range(12)), 2))
            writer.close()

        async with await asyncio.start_server(send, "127.0.0.1", 0) as server:
            await guide.stream("127.0.0.1", lambda: guide.image is None, server.sockets[0].getsockname()[1])
        self.assertEqual(requests, [{"id": 2, "method": "begin_streaming"}])
        self.assertEqual(guide.image[1]["mime"], "image/png")
        self.assertEqual(guide.status, "ok")

    async def test_reject_oversize_and_invalid(self):
        reader = asyncio.StreamReader()
        head = bytearray(packet(b""))
        struct.pack_into(">I", head, 6, MAX_BYTES + 1)
        reader.feed_data(head)
        with self.assertRaises(ValueError):
            await receive(reader)
        for payload in (b"PK\x03\x04invalid", b"unknown"):
            with self.assertRaises(ValueError):
                decode(payload, 5, 6, 2)

    def test_fallback_and_default(self):
        for native in (True, False):
            preview = Preview()
            preview.saved("Plan/foo.fit", 1)
            stop = threading.Event()

            async def jpeg(*args):
                stop.set()
                return b"jpeg"

            with patch("airbridge.preview.current", side_effect=ValueError) as direct, \
                    patch("airbridge.preview.read_preview", new=jpeg):
                preview.monitor("127.0.0.1", 1, stop, native)
            self.assertEqual(direct.await_count, int(native))
            self.assertEqual(preview.image[0], b"jpeg")

    def test_trace_bounded_and_reset(self):
        telemetry = Telemetry()
        for i in range(190):
            telemetry.guide_event({"Event": "GuideStep", "RADistanceRaw": i, "DECDistanceRaw": -i}, i)
        trace = telemetry.view()["guide_trace"]
        self.assertEqual(len(trace), 180)
        self.assertEqual(trace[0], (10, 10, -10, False))
        telemetry.guide_event({"Event": "GuidingStopped"}, 200)
        self.assertFalse(telemetry.view()["guide_trace"])
