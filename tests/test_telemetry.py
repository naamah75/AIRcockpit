import asyncio
import json
import struct
import threading
import time
import unittest
from unittest.mock import patch

from airbridge.preview import MAGIC, Preview, image_path, read_preview
from airbridge.telemetry import Telemetry


class TelemetryTests(unittest.TestCase):
    def test_guide_samples_exclude_dithering_and_settling_from_rms(self):
        telemetry = Telemetry()
        self.assertIsNone(telemetry.view()["guide"])

        def step(ra, dec, stamp, **extra):
            telemetry.guide_event({
                "Event": "GuideStep", "RADistanceRaw": ra, "DECDistanceRaw": dec, **extra,
            }, stamp)

        step(-1, -2, 1)
        step(800, 900, 2, IsDither=1)
        step(900, 800, 3, IsSettle=1)
        step(1, 2, 4, RADirection="West", DECDirection="South", RADuration=30, DECDuration=130)
        self.assertEqual(telemetry.view()["guide"], {
            "at": 4,
            "ra_error": 1, "dec_error": 2, "distance_unit": None,
            "ra_direction": "West", "dec_direction": "South",
            "ra_duration_ms": 30, "dec_duration_ms": 130,
            "dither": False, "settle": False,
            "rms_ra": 1.0, "rms_dec": 2.0, "rms_total": 5 ** 0.5,
            "rms_samples": 2, "rms_window": 50,
        })

        telemetry.guide_event({"Event": "StartGuiding"}, 5)
        step(True, 12, 6)
        self.assertEqual(telemetry.view()["guide"]["at"], 4)
        step(2, 0, 7)
        self.assertIsNone(telemetry.view()["guide"]["rms_total"])
        self.assertEqual(telemetry.view()["guide"]["rms_samples"], 1)

    def test_controller_temperature_is_not_camera_temperature_and_transit_is_not_flip(self):
        state = Telemetry()
        stamp = time.time()
        state.event({"Event": "PiStatus", "temp": 42.5}, stamp)
        state.mount({
            "RA": 5, "Dec": -5, "Alt": 48, "sidereal_time": 4, "is_enable_track": True,
            "is_home_succeed": False, "move_status": "none", "input_voltage": 12108,
            "track_mode_index": 0, "track_mode_list": ["Sidereal"],
            "guide_rate": 0.5, "fw_ver": "1.7.7", "run_mode": "eq",
            "slew_rate_list": ["1x", "MAX"], "slew_rate_index": 1,
            "is_half_speed": False, "beep_volume_list": ["close", "low", "high"], "beep_volume_index": 1,
        }, stamp)
        metrics = state.view()["metrics"]
        self.assertEqual(metrics["controller_c"]["value"], 42.5)
        self.assertNotIn("camera_c", metrics)
        self.assertNotIn("flip_seconds", metrics)
        self.assertAlmostEqual(metrics["transit_seconds"]["value"], 3590.17, places=1)
        self.assertEqual(metrics["mount_tracking_mode"]["value"], "Sidereal")
        self.assertEqual(metrics["mount_voltage_v"]["value"], 12.108)
        self.assertIs(metrics["mount_home"]["value"], False)
        self.assertEqual(metrics["mount_guide_rate"]["value"], 0.5)
        self.assertEqual(metrics["mount_firmware"]["value"], "1.7.7")
        self.assertEqual(metrics["mount_run_mode"]["value"], "eq")
        self.assertEqual(metrics["mount_slew_rate"]["value"], "MAX")
        self.assertEqual(metrics["sidereal_time_hours"]["value"], 4)
        self.assertIs(metrics["mount_half_speed"]["value"], False)
        self.assertEqual(metrics["mount_beep_volume"]["value"], "low")

    def test_guide_sample_exposes_real_quality_fields_and_lifecycle(self):
        telemetry = Telemetry()
        telemetry.guide_event({"Event": "StartGuiding"}, 1)
        telemetry.guide_event({
            "Event": "GuideStep", "RADistanceRaw": 0, "DECDistanceRaw": 0,
            "Frame": 7, "SNR": 3.25, "StarMass": 0, "ErrorCode": False,
        }, 2)
        snapshot = telemetry.view()
        self.assertEqual(snapshot["metrics"]["guide_state"]["value"], "Guiding")
        self.assertEqual(snapshot["guide"]["frame"], 7)
        self.assertEqual(snapshot["guide"]["snr"], 3.25)
        self.assertEqual(snapshot["guide"]["star_mass"], 0)
        self.assertNotIn("error_code", snapshot["guide"])
        telemetry.guide_event({"Event": "GuidingStopped"}, 3)
        self.assertEqual(telemetry.view()["metrics"]["guide_state"]["value"], "Stopped")

    def test_logs_completed_image_without_exposing_its_path(self):
        state = Telemetry()
        state.event({"Event": "SaveImage", "state": "complete", "filename": "/storage/frame.fit"}, time.time())
        data = state.view()
        self.assertEqual(data["log"][0]["event"], "SaveImage")
        self.assertEqual(data["last_image"]["filename"], "frame.fit")

    def test_records_changed_readings_and_limits_identical_repeats(self):
        state = Telemetry()
        state.event({"Event": "PiStatus", "temp": 28}, 100)
        state.event({"Event": "Exposure", "state": "start"}, 101)
        state.event({"Event": "PiStatus", "temp": 28}, 102)
        state.event({"Event": "PiStatus", "temp": 29}, 103)
        state.event({"Event": "PiStatus", "temp": 29}, 118)
        entries = state.view()["log"]
        self.assertEqual([entry["at"] for entry in entries], [118, 103, 101, 100])
        self.assertEqual(entries[1]["readings"], {"controller_c": 29})

    def test_preview_temperature_events_use_celsius_and_ignore_exposure_value(self):
        state = Telemetry()
        stamp = time.time()
        state.event({"Event": "Temperature", "value": 0.0}, stamp - 1)
        state.event({"Event": "Temperature", "value": -0.1}, stamp)
        state.event({"Event": "Exposure", "value": 12}, stamp)
        data = state.view()
        self.assertEqual(data["metrics"]["camera_c"], {"value": -0.1, "at": stamp})
        self.assertEqual(data["log"][1]["readings"], {"camera_c": -0.1})

    def test_exposure_deadline_survives_unrelated_events_and_ends_on_download(self):
        state = Telemetry()
        state.event({"Event": "Exposure", "state": "start", "exp_us": 180_000_000}, 1000)
        state.event({"Event": "Sequence", "state": "frame_start"}, 1001)
        state.event({"Event": "SaveImage", "state": "complete", "filename": "previous.fit"}, 1002)
        self.assertEqual(state.view()["exposure"], {"state": "start", "at": 1000, "ends_at": 1180})
        state.event({"Event": "Exposure", "state": "downloading"}, 1181)
        self.assertEqual(state.view()["exposure"], {"state": "downloading", "at": 1181})
        state.event({"Event": "Exposure", "state": "start"}, 1182)
        self.assertNotIn("ends_at", state.view()["exposure"])

    def test_power_needs_numeric_measurements_and_focuser_keeps_valid_temperature(self):
        state = Telemetry()
        stamp = time.time()
        state.event({"Event": "PiStatus", "temp": 31, "is_undervolt": False}, stamp)
        self.assertNotIn("input_voltage_v", state.view()["metrics"])
        self.assertNotIn("power_w", state.view()["metrics"])
        state.event({"Event": "PiStatus", "input_voltage_v": 12.1, "input_current_a": 1.4, "total_power_w": 17}, stamp)
        state.event({"Event": "EAFStatusChange", "temperature_c": 8, "humidity_pct": 45, "humidity": 45}, stamp)
        state.focuser({"temperature": 8.5}, stamp)
        state.focuser({"state": "close"}, stamp + 1)
        metrics = state.view()["metrics"]
        self.assertEqual(metrics["input_voltage_v"]["value"], 12.1)
        self.assertEqual(metrics["power_w"]["value"], 17)
        self.assertEqual(metrics["eaf_c"], {"value": 8.5, "at": stamp})
        self.assertNotIn("humidity_pct", metrics)


class PreviewTests(unittest.IsolatedAsyncioTestCase):
    def test_preview_keeps_separate_save_and_receipt_times(self):
        preview = Preview()
        stop = threading.Event()
        preview.saved("Autorun/Light/frame.fit", 1000)

        async def receive(*_):
            stop.set()
            return b"jpeg"

        with patch("airbridge.preview.read_preview", new=receive), patch("airbridge.preview.time.time", return_value=1060):
            preview.monitor("127.0.0.1", 1, stop)
        self.assertEqual(preview.image[1], {"filename": "frame.fit", "at": 1000, "received_at": 1060})

    def test_accepts_native_saved_paths_but_rejects_traversal(self):
        self.assertEqual(image_path("/mnt/udisk/Autorun/Light/frame.fit"), "/mnt/udisk/Autorun/Light/frame.fit")
        self.assertIsNone(image_path("/mnt/udisk/Autorun/../../private.fit"))
        self.assertIsNone(image_path("/etc/Autorun/private.fit"))

    async def test_native_preview_reads_only_a_jpeg(self):
        requests = []
        jpeg = b"\xff\xd8\xffmock\xff\xd9"

        def packet(payload):
            return MAGIC + struct.pack(">I", len(payload)) + bytes(70) + payload

        async def peer(reader, writer):
            try:
                requests.append(json.loads(await reader.readline()))
                writer.write(packet(b'{"code":0}'))
                await writer.drain()
                requests.append(json.loads(await reader.readline()))
                writer.write(packet(b"metadata" + jpeg))
                await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        server = await asyncio.start_server(peer, "127.0.0.1", 0)
        async with server:
            path = "Autorun/Light/frame.fit"
            self.assertEqual(await read_preview("127.0.0.1", server.sockets[0].getsockname()[1], path, 2), jpeg)
        self.assertEqual([request["method"] for request in requests], ["test_connection", "get_img_file_in_jpg"])
        self.assertEqual(requests[1]["params"], [path])

    async def test_slow_jpeg_uses_a_separate_budget_from_handshake(self):
        jpeg = b"\xff\xd8\xffmock\xff\xd9"

        def packet(payload):
            return MAGIC + struct.pack(">I", len(payload)) + bytes(70) + payload

        async def peer(reader, writer):
            try:
                await reader.readline()
                writer.write(packet(b'{"code":0}'))
                await writer.drain()
                await reader.readline()
                response = packet(jpeg)
                writer.write(response[:81])
                await writer.drain()
                await asyncio.sleep(.35)
                writer.write(response[81:])
                await writer.drain()
            finally:
                writer.close()
                await writer.wait_closed()

        async with await asyncio.start_server(peer, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            self.assertEqual(await read_preview("127.0.0.1", port, "Autorun/Light/frame.fit", .2), jpeg)
