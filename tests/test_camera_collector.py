import asyncio
import os
import threading
import unittest
from unittest.mock import patch

from airbridge.camera_collector import CameraCollector
from airbridge.client import ASIAIRClient
from airbridge.dashboard import Dashboard
from airbridge.simulator import RESULTS, simulator
from airbridge.telemetry import Telemetry


class DirectCollectorTests(unittest.IsolatedAsyncioTestCase):
    async def test_real_client_on_loopback(self):
        data = Telemetry()
        async with simulator() as (host, port):
            collector = CameraCollector(host, 2, data, threading.Event(), port=port)
            async with ASIAIRClient.connect(host, port, 2) as client:
                self.assertEqual(await collector.cycle(client), 5)
        expected = {"camera_c": -10, "cooler_pct": 20, "eaf_position": 1000, "eaf_c": 15.5,
                    "input_voltage_v": 12, "input_current_a": .5, "power_w": 6,
                    "storage_free_mb": 256, "storage_total_mb": 1024}
        self.assertEqual({key: v["value"] for key, v in data.metrics.items()}, expected)
        self.assertTrue(all(v["source"] == "direct_4700" for v in data.metrics.values()))
        data.relay({"schema": "aircockpit-relay/1", "power": {"at": 1, "volts": 10, "amps": 1}})
        self.assertEqual(data.metrics["power_w"]["value"], 6)

    async def test_authentication_stops_before_any_measurement(self):
        with patch.dict(RESULTS, get_verify_str="synthetic"):
            async with simulator() as (host, port):
                collector = CameraCollector(host, 2, Telemetry(), threading.Event(), port=port)
                await asyncio.wait_for(asyncio.to_thread(collector.run), 4)
                self.assertEqual(collector.state, "authentication_required")
                self.assertEqual(collector.telemetry.metrics, {})

    async def test_partial_readings(self):
        with patch.dict(RESULTS, get_focuser_info={"state": "close"}, get_disk_volume={"freeMB": 12, "totalMB": 2}):
            async with simulator() as (host, port):
                collector = CameraCollector(host, 2, Telemetry(), threading.Event(), port=port)
                async with ASIAIRClient.connect(host, port, 2) as client:
                    self.assertEqual(await collector.cycle(client), 3)
                self.assertNotIn("storage_free_mb", collector.telemetry.metrics)
                self.assertNotIn("eaf_c", collector.telemetry.metrics)

    def test_explicit_opt_in_only_in_live_mode(self):
        with patch.dict(os.environ, AIRCOCKPIT_DIRECT_4700="0"):
            self.assertIsNone(Dashboard(None, None, 2, events="127.0.0.1").camera_collector)
        with patch.dict(os.environ, AIRCOCKPIT_DIRECT_4700="1"):
            self.assertIsNone(Dashboard(None, None, 2).camera_collector)
            d = Dashboard(None, None, 2, events="127.0.0.1")
            self.assertEqual(d.enriched_status()["direct_4700"], "idle")
