import asyncio
import http.client
import ipaddress
import json
import tempfile
import threading
import unittest
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import AsyncMock, patch

from airbridge.dashboard import Dashboard, handler_for, session_fields
from airbridge.client import RemoteError


@contextmanager
def local_dashboard(dashboard, lan=None):
    with ThreadingHTTPServer(("127.0.0.1", 0), handler_for(dashboard, lan)) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02})
        thread.start()
        connection = http.client.HTTPConnection("127.0.0.1", server.server_port, timeout=3)
        try:
            yield connection, f"http://127.0.0.1:{server.server_port}"
        finally:
            connection.close()
            server.shutdown()
            thread.join()


class GuideCameraTests(unittest.IsolatedAsyncioTestCase):
    async def test_direct_guide_camera_readings_have_direct_source(self):
        dashboard = Dashboard(None, None, 1, events="127.0.0.1")
        client = AsyncMock()
        client.guide_gain.return_value = {"result": {"val": 0}}
        client.guide_binning.return_value = {"result": {"bin": 1}}
        await dashboard._read_guide_camera(client)

        metrics = dashboard.telemetry.view()["metrics"]
        self.assertEqual(metrics["guide_gain"]["value"], 0)
        self.assertEqual(metrics["guide_gain"]["source"], "direct")
        self.assertEqual(metrics["guide_bin"]["value"], 1)

        client.guide_gain.side_effect = RemoteError("get_gain", {"code": -32601})
        client.guide_binning.return_value = {"result": {"bin": True}}
        await dashboard._read_guide_camera(client)
        self.assertEqual(dashboard.telemetry.view()["metrics"], metrics)

    async def test_observed_extra_guide_replies_are_available_without_other_4700_reads(self):
        dashboard = Dashboard(None, None, 1, events="127.0.0.1")
        client = AsyncMock()
        client.guide_gain.return_value = {"result": {"val": 80, "min": 0, "max": 100}}
        client.guide_binning.return_value = {"result": {"bin": 1, "max_bin": 2}}
        client.guide_exposure.return_value = {"result": 2000}
        client.guide_equipment.return_value = {"result": {
            "camera": {"name": "ZWO ASI120MM Mini", "path": "internal-device-path"},
        }}
        client.guide_sensor.return_value = {"result": {"full_size": [1280, 960], "pixel_size_um": 3.75}}
        client.guide_status.return_value = {"result": "Stopped"}
        client.guide_settings.return_value = {"result": {
            "focallength": 140, "multi_star_mode": True, "use_dark": False, "subframe": False,
            "cali_dur": 1500, "max_ra_dur": 500, "max_dec_dur": 500, "max_cali_dist": 25,
            "min_star_hfd": 1.0, "lock_pos_sticky": True, "auto_load_calibration": False,
            "auto_rotate_calibration": False, "rotator_is_reversed": False,
            "requires_ra_flip": True, "requires_dec_flip": False, "snap_mode": False,
        }}
        await dashboard._read_guide_camera(client)
        metrics = dashboard.enriched_status()["metrics"]
        self.assertEqual({key: reading["value"] for key, reading in metrics.items()}, {
            "guide_gain": 80, "guide_gain_min": 0, "guide_gain_max": 100, "guide_bin": 1, "guide_bin_max": 2,
            "guide_exposure_ms": 2000, "guide_name": "ZWO ASI120MM Mini",
            "guide_pixel_um": 3.75, "guide_sensor_width": 1280, "guide_sensor_height": 960,
            "guide_state": "Stopped", "guide_focal_length_mm": 140, "guide_multi_star": True,
            "guide_dark": False, "guide_subframe": False,
            "guide_calibration_duration": 1500, "guide_max_ra_duration": 500, "guide_max_dec_duration": 500,
            "guide_max_calibration_distance": 25, "guide_min_star_hfd": 1.0, "guide_sticky_lock": True,
            "guide_auto_load_calibration": False, "guide_auto_rotate_calibration": False,
            "guide_rotator_reversed": False, "guide_requires_ra_flip": True, "guide_requires_dec_flip": False,
            "guide_snap_mode": False,
        })
        self.assertTrue(all(reading["source"] == "direct" for reading in metrics.values()))

    async def test_guide_poll_returns_existing_readings_when_its_budget_expires(self):
        client = AsyncMock()
        client.guide_gain.return_value = {"result": {"val": 80}}

        async def unresponsive():
            await asyncio.Event().wait()

        client.guide_binning.side_effect = unresponsive
        dashboard = Dashboard(None, None, 0.01, events="127.0.0.1")
        async with asyncio.timeout(1):
            await dashboard._read_guide_camera(client)
        self.assertEqual(dashboard.enriched_status()["metrics"]["guide_gain"]["value"], 80)
        client.guide_exposure.assert_not_awaited()


class DashboardTests(unittest.TestCase):
    def test_last_measurement_survives_without_new_samples(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "relay-telemetry.json"
            path.write_text(json.dumps({
                "schema": "aircockpit-relay/1",
                "power": {"at": 1000, "volts": 12, "amps": 0.8},
                "eaf": {"at": 950, "celsius": 17.36},
                "camera": {"at": 900, "celsius": 0},
                "cooler": {"at": 901, "percent": 22},
            }), encoding="utf-8")
            dashboard = Dashboard(None, None, 1, relay_telemetry=path)
            with local_dashboard(dashboard) as (connection, _), patch("airbridge.telemetry.time.time", return_value=1010):
                connection.request("GET", "/api/status")
                data = json.loads(connection.getresponse().read())
                metrics = data["metrics"]
                self.assertEqual(metrics["camera_c"], {"value": 0, "at": 900, "source": "app_capture"})
                self.assertEqual(metrics["cooler_pct"], {"value": 22, "at": 901, "source": "app_capture"})
                self.assertAlmostEqual(metrics["power_w"]["value"], 9.6)
                self.assertEqual([entry["at"] for entry in data["log"]], [1000, 950, 901, 900])
                self.assertEqual(data["log"][-1]["readings"], {"camera_c": 0})
                dashboard.telemetry.relay({
                    "schema": "aircockpit-relay/1",
                    "power": {"at": 1001, "volts": 12, "amps": 0.8},
                    "eaf": {"at": 1001, "celsius": 18, "position": 9762},
                    "camera": {"at": 1001, "celsius": 0},
                    "cooler": {"at": 1001, "percent": 24},
                })
                connection.request("GET", "/api/status")
                data = json.loads(connection.getresponse().read())
                metrics = data["metrics"]
                self.assertEqual(metrics["eaf_c"], {"value": 18, "at": 1001, "source": "relay_live"})
                self.assertEqual(metrics["eaf_position"], {"value": 9762, "at": 1001, "source": "relay_live"})
                self.assertEqual(metrics["cooler_pct"], {"value": 24, "at": 1001, "source": "relay_live"})
                self.assertEqual(metrics["camera_c"]["value"], 0)
                self.assertAlmostEqual(metrics["power_w"]["value"], 9.6)
                self.assertEqual(len([entry for entry in data["log"] if entry.get("source") == "app_capture"]), 2)
                with patch("airbridge.telemetry.time.time", return_value=1061):
                    self.assertEqual(dashboard.enriched_status()["metrics"], metrics)
                dashboard.telemetry.relay({"schema": "aircockpit-relay/1", "cooler": {"at": 975, "percent": 1}})
                self.assertEqual(dashboard.enriched_status()["metrics"]["cooler_pct"], metrics["cooler_pct"])

    def test_device_presence_is_independent_of_sequence_events(self):
        dashboard = Dashboard(None, None, 20, events="192.0.2.1", asiair_ip="192.0.2.10")
        with patch("airbridge.dashboard.time.time", return_value=1000):
            dashboard._on_connect()
            self.assertEqual(dashboard.enriched_status()["connection"]["state"], "checking")
            dashboard._on_contact()
            status = dashboard.enriched_status()
            self.assertEqual(status["status"], "waiting_for_events")
            self.assertEqual(status["session"], {})
            self.assertEqual(status["connection"], {
                "state": "online", "asiair_ip": "192.0.2.10", "relay_ip": "192.0.2.1", "last_reply_at": 1000,
            })
        with patch("airbridge.dashboard.time.time", return_value=1030):
            self.assertEqual(dashboard.enriched_status()["connection"]["state"], "checking")
            dashboard.mount_seen = 1010
            self.assertEqual(dashboard.enriched_status()["connection"]["state"], "online")
        with patch("airbridge.dashboard.time.time", return_value=1101):
            self.assertEqual(dashboard.enriched_status()["connection"]["state"], "checking")

    def test_asiair_share_import_returns_draft_without_a_device(self):
        dashboard = Dashboard(None, None, 1)
        with local_dashboard(dashboard) as (connection, origin):
            source = "Plan, RA, DEC, Angle\nIC 405|IC 405, 05h 16m 29s, +34° 21′ 21″".encode()
            connection.request("POST", "/api/planner/asiair-share", source, {"Origin": origin})
            reply = connection.getresponse()
            self.assertEqual(reply.status, 200)
            self.assertEqual(json.loads(reply.read())["name"], "IC 405")

    def test_planner_import_is_same_origin_in_lan(self):
        dashboard = Dashboard(None, None, 1, events="192.0.2.1")
        lan = ipaddress.IPv4Interface("127.0.0.1/24")
        with local_dashboard(dashboard, lan) as (connection, origin):
            connection.request("GET", "/planner?name=M%2042&ra_hours=5.5&dec_deg=-5.25")
            page = connection.getresponse()
            self.assertEqual(page.status, 200)
            self.assertIn(b"Bozza locale", page.read())
            csv = b"Pane,RA,DEC\nPane 1,05:30:00,-05:15:00\n"
            connection.request("POST", "/api/planner/import", csv, {"Origin": "https://example.com"})
            denied = connection.getresponse()
            self.assertEqual(denied.status, 403)
            denied.read()
            connection.request(
                "POST", "/api/planner/import", csv,
                {"Origin": origin, "X-Coordinate-Epoch": "J2000"},
            )
            accepted = connection.getresponse()
            self.assertEqual(accepted.status, 200)
            self.assertEqual(json.loads(accepted.read())["targets"][0]["ra_hours"], 5.5)

    def test_dashboard_serves_shared_airbridge_artwork(self):
        dashboard = Dashboard(None, None, 1)
        with local_dashboard(dashboard) as (connection, _):
            for name, content_type, signature in (
                ("asiair-background.jpg", "image/jpeg", b"\xff\xd8"),
                ("asiair-favicon.png", "image/png", b"\x89PNG"),
            ):
                with self.subTest(asset=name):
                    connection.request("GET", f"/status-assets/{name}")
                    reply = connection.getresponse()
                    self.assertEqual(reply.status, 200)
                    self.assertEqual(reply.getheader("Content-Type"), content_type)
                    self.assertTrue(reply.read().startswith(signature))

    def test_lan_accepts_only_its_subnet_and_disables_post(self):
        dashboard = Dashboard(None, None, 1, events="192.0.2.1")
        with local_dashboard(dashboard, ipaddress.IPv4Interface("127.0.0.1/24")) as (connection, origin):
            connection.request("GET", "/api/status")
            allowed = connection.getresponse()
            self.assertEqual(allowed.status, 200)
            self.assertEqual(json.loads(allowed.read())["mode"], "live")
            connection.request("POST", "/api/read", headers={"Origin": origin})
            unsupported = connection.getresponse()
            self.assertEqual(unsupported.status, 404)
            unsupported.read()
            connection.request("POST", "/api/settings", headers={"Origin": origin})
            unsupported = connection.getresponse()
            self.assertEqual(unsupported.status, 404)
            unsupported.read()
        with local_dashboard(dashboard, ipaddress.IPv4Interface("192.0.2.1/24")) as (connection, _):
            connection.request("GET", "/api/status")
            denied = connection.getresponse()
            self.assertEqual(denied.status, 403)
            denied.read()

    def test_device_page_never_starts_a_read_and_rejects_other_origins(self):
        dashboard = Dashboard("192.0.2.1", None, 1)
        with patch.object(dashboard, "read_device", return_value={"status": "authentication_required"}) as read:
            with local_dashboard(dashboard) as (connection, origin):
                connection.request("GET", "/")
                self.assertIn(b"Sessione ASIAIR", connection.getresponse().read())
                connection.request("GET", "/api/status")
                self.assertEqual(json.loads(connection.getresponse().read())["status"], "ready")
                connection.request("POST", "/api/read", headers={"Origin": "http://example.test"})
                denied = connection.getresponse()
                self.assertEqual(denied.status, 403)
                denied.read()
                connection.request("GET", "/api/status", headers={"Host": "example.test"})
                denied = connection.getresponse()
                self.assertEqual(denied.status, 403)
                denied.read()
                read.assert_not_called()
                connection.request("POST", "/api/read", headers={"Origin": origin})
                self.assertEqual(json.loads(connection.getresponse().read())["status"], "authentication_required")
                read.assert_called_once()

    def test_capture_is_marked_and_filters_extra_fields(self):
        with tempfile.TemporaryDirectory() as directory:
            capture = Path(directory) / "session.json"
            capture.write_text(json.dumps({
                "schema": "airbridge-session/1",
                "observed_at": "2026-12-02T18:00:00+00:00",
                "session": {"completed": 16, "total": 20, "gain": 200, "filename": "private.fits"},
            }), encoding="utf-8")
            data = Dashboard(None, capture, 1).status()
        self.assertEqual(data["mode"], "capture")
        self.assertEqual(data["session"]["completed"], 16)
        self.assertEqual(data["session"]["total"], 20)
        self.assertNotIn("filename", data["session"])

    def test_simulation_and_device_state_normalization(self):
        self.assertEqual(Dashboard(None, None, 1).status()["mode"], "simulation")
        session = session_fields({
            "capture": {
                "is_working": True,
                "target": {"current_name": "M42"},
                "progress": {"cur_plan": {"total": 20, "lapse": 16}},
            },
            "plan": {"plan_name": "Orione"},
        })
        self.assertEqual((session["target"], session["plan"], session["completed"]), ("M42", "Orione", 16))
        self.assertIsNone(session_fields({})["completed"])

    def test_simulation_power_routes_restart_and_shut_down(self):
        now = 100.0
        with patch("airbridge.dashboard.time.monotonic", side_effect=lambda: now):
            dashboard = Dashboard(None, None, 1)
            with local_dashboard(dashboard) as (connection, origin):
                def status():
                    connection.request("GET", "/api/status")
                    return json.loads(connection.getresponse().read())

                def power(action, origin_header):
                    connection.request(
                        "POST", f"/api/simulation/power/{action}", headers={"Origin": origin_header},
                    )
                    response = connection.getresponse()
                    body = response.read()
                    return response.status, json.loads(body) if response.status != 403 else None

                self.assertEqual(status()["power_control"], {"available": True, "state": "online"})
                self.assertEqual(power("shutdown", "http://example.test")[0], 403)
                self.assertEqual(status()["power_control"]["state"], "online")
                self.assertEqual(power("restart", origin), (200, {
                    "power_control": {"available": True, "state": "restarting"},
                }))
                during_restart = status()
                self.assertEqual(during_restart["status"], "restarting")
                self.assertEqual(during_restart["connection"]["state"], "restarting")
                self.assertEqual(during_restart["session"], {})
                self.assertEqual(power("shutdown", origin)[0], 409)

                now += 4
                online = status()
                self.assertEqual(online["power_control"]["state"], "online")
                self.assertEqual(online["status"], "ok")
                self.assertTrue(online["session"]["working"])
                self.assertEqual(power("shutdown", origin), (200, {
                    "power_control": {"available": True, "state": "off"},
                }))
                now += 40
                powered_off = status()
                self.assertEqual(powered_off["connection"]["state"], "off")
                self.assertEqual(powered_off["power_control"]["state"], "off")
                self.assertEqual(powered_off["session"], {})
                self.assertEqual(power("restart", origin)[0], 409)

    def test_non_simulation_modes_disable_simulated_power_routes(self):
        with tempfile.TemporaryDirectory() as directory:
            absent_capture = Path(directory) / "missing-capture.json"
            for dashboard in (
                Dashboard("192.0.2.1", None, 1),
                Dashboard(None, absent_capture, 1),
                Dashboard(None, None, 1, events="192.0.2.1"),
            ):
                with self.subTest(mode=dashboard.mode), local_dashboard(dashboard) as (connection, origin):
                    connection.request("GET", "/api/status")
                    self.assertEqual(json.loads(connection.getresponse().read())["power_control"], {"available": False})
                    for action in ("shutdown", "restart"):
                        connection.request("POST", f"/api/simulation/power/{action}", headers={"Origin": origin})
                        denied = connection.getresponse()
                        self.assertEqual(denied.status, 404)
                        denied.read()
