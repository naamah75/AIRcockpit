"""Standalone AIRcockpit session dashboard with optional gateway telemetry."""

import argparse
import asyncio
import ipaddress
import json
import math
import os
import threading
import time
from datetime import UTC, datetime
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .client import ASIAIRClient, AuthenticationRequired, ProtocolError, RemoteError
from .live import listen
from .camera_collector import CameraCollector
from .planner import MAX_IMPORT_BYTES, import_csv, parse_asiair_share
from .preview import Preview, image_path
from .frames import GuidePreview
from .telemetry import GUIDE_EVENTS, Telemetry, read_relay_snapshot
from . import telescopius

ASSETS = Path(__file__).with_name("dashboard_ui")
STATUS_ASSETS = ASSETS.with_name("status_assets")
MOUNT_STATE_NOT_REPORTED = 315
SIMULATION_RESTART_SECONDS = 3
SIMULATION_POWER_ENDPOINTS = {
    "/api/simulation/power/shutdown": "off",
    "/api/simulation/power/restart": "restarting",
}
FILES = {
    "/i18n.js": (ASSETS / "i18n.js", "text/javascript; charset=utf-8"),
    "/": (ASSETS / "index.html", "text/html; charset=utf-8"),
    "/style.css": (ASSETS / "style.css", "text/css; charset=utf-8"),
    "/app.js": (ASSETS / "app.js", "text/javascript; charset=utf-8"),
    "/stars.js": (ASSETS / "stars.js", "text/javascript; charset=utf-8"),
    "/planner": (ASSETS / "planner.html", "text/html; charset=utf-8"),
    "/planner.js": (ASSETS / "planner.js", "text/javascript; charset=utf-8"),
    "/settings": (ASSETS / "settings-link.html", "text/html; charset=utf-8"),
    "/status-assets/asiair-background.jpg": (STATUS_ASSETS / "asiair-background.jpg", "image/jpeg"),
    "/status-assets/asiair-favicon.png": (STATUS_ASSETS / "asiair-favicon.png", "image/png"),
}


def _object(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _number(value: Any) -> int | float | None:
    return value if type(value) in (int, float) and 0 <= value < 1e15 else None


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def session_fields(state: dict[str, Any]) -> dict[str, Any]:
    capture = _object(state.get("capture"))
    plan = _object(state.get("plan"))
    target = _object(capture.get("target"))
    progress = _object(_object(capture.get("progress")).get("cur_plan"))
    return {
        "target": _text(target.get("current_name")),
        "plan": _text(plan.get("plan_name")),
        "state": _text(capture.get("state")),
        "working": capture.get("is_working") if type(capture.get("is_working")) is bool else None,
        "completed": _number(progress.get("lapse")),
        "total": _number(progress.get("total")),
    }


def apply_session_event(session: dict[str, Any], event: dict[str, Any]) -> dict[str, Any]:
    updated = session.copy()
    if event.get("Event") == "Sequence":
        target = _text(_object(event.get("target")).get("current_name"))
        if target and updated.get("target") != target:
            if updated.get("target"):
                updated.clear()
            updated["target"] = target
        completed = _number(event.get("total_lapse_frame"))
        total = _number(event.get("total_frame"))
        if completed is None or total is None:
            frame = _object(event.get("frame_summary"))
            completed = _number(frame.get("complete_num"))
            total = _number(frame.get("total"))
        if completed is not None and total and completed <= total:
            updated.update(completed=completed, total=total)
    elif event.get("Event") == "Exposure":
        state = _text(event.get("state"))
        if state:
            updated["state"] = state
        microseconds = _number(event.get("exp_us"))
        gain = _number(event.get("gain"))
        if microseconds is not None:
            updated["exposure_seconds"] = microseconds / 1_000_000
        if gain is not None:
            updated["gain"] = gain
    return updated


class Dashboard:
    def __init__(
        self, device: str | None, capture: Path | None, timeout: float,
        events: str | None = None,
        asiair_ip: str | None = None,
        relay_telemetry: Path | None = None,
        relay_telemetry_port: int | None = None,
    ):
        self.device = device
        self.capture = capture
        self.timeout = timeout
        self.mode = "live" if events else "device" if device else "capture" if capture else "simulation"
        self.started = time.monotonic()
        self.lock = threading.Lock()
        self.simulation_power_state = "online"
        self.simulation_ready_at: float | None = None
        self.latest = {"status": "ready", "observed_at": None, "session": {}}
        self.events = events
        self.via_gateway = bool(events and (relay_telemetry_port or (asiair_ip and asiair_ip != events)))
        self.asiair_ip = asiair_ip or device or (None if self.via_gateway else events)
        self.relay_telemetry = relay_telemetry
        self.relay_telemetry_port = relay_telemetry_port
        self.client_sample = ("unknown", 0.0)
        self.stream_seen: float | None = None
        self.stream_confirmed = False
        self.mount_seen: float | None = None
        self.mount_status: str | None = None
        self.eaf_status: str | None = None
        self.stop_events = threading.Event()
        self.telemetry = Telemetry()
        self.camera_collector = (
            CameraCollector(events, timeout, self.telemetry, self.stop_events)
            if events and os.getenv("AIRCOCKPIT_DIRECT_4700") == "1" else None
        )
        self.preview = Preview()
        self.guide_preview = GuidePreview()
        if events:
            self.latest["status"] = "connecting"

    def _on_event(self, event: dict[str, Any]) -> None:
        stamp = time.time()
        self.telemetry.event(event, stamp)
        if event.get("Event") == "SaveImage" and event.get("state") == "complete":
            path = image_path(event.get("fullname"))
            if path:
                self.preview.saved(path, stamp)
        if event.get("Event") not in ("Sequence", "Exposure"):
            return
        previous = self.latest["session"]
        session = apply_session_event(previous, event)
        if session or previous:
            self.latest = {"status": "ok", "observed_at": _now(), "session": session}

    def _on_connect(self) -> None:
        self.stream_confirmed = False
        self.latest = {"status": "waiting_for_events", "observed_at": None, "session": {}}

    def _on_contact(self) -> None:
        self.stream_seen = time.time()
        self.stream_confirmed = True

    def monitor(self) -> None:
        if not self.events:
            return
        while not self.stop_events.is_set():
            try:
                asyncio.run(listen(
                    self.events, 4700, self.timeout, self._on_event, self._on_connect,
                    on_contact=self._on_contact,
                ))
            except (OSError, ValueError):
                pass
            self.latest = {**self.latest, "status": "reconnecting"}
            self.stop_events.wait(15)

    def monitor_guide(self) -> None:
        if not self.events:
            return
        while not self.stop_events.is_set():
            try:
                asyncio.run(listen(
                    self.events, 4400, self.timeout,
                    lambda event: self.telemetry.guide_event(event, time.time()),
                    self.telemetry.reset_guide_window, heartbeat=None, event_names=GUIDE_EVENTS,
                ))
            except (OSError, ValueError):
                pass
            self.stop_events.wait(15)

    async def _read_mount(self) -> None:
        async with ASIAIRClient.connect(self.events, 4400, min(self.timeout, 12)) as client:
            try:
                reply = await client.mount_info()
            except RemoteError as exc:
                if exc.code != MOUNT_STATE_NOT_REPORTED:
                    raise
                self.mount_seen = time.time()
                self.mount_status = "not_reported"
            else:
                stamp = time.time()
                self.mount_seen = stamp
                self.mount_status = "ok"
                self.telemetry.mount(_object(reply.get("result")), stamp)
            await self._read_focuser(client)
            await self._read_guide_camera(client)

    async def _read_guide_camera(self, client: ASIAIRClient) -> None:
        try:
            async with asyncio.timeout(min(self.timeout, 12)):
                for read, kind in (
                    (client.guide_gain, "GuideGain"),
                    (client.guide_binning, "GuideBinning"),
                    (client.guide_exposure, "GuideExposure"),
                    (client.guide_equipment, "GuideEquipment"),
                    (client.guide_sensor, "GuideSensor"),
                    (client.guide_status, "GuideState"),
                    (client.guide_settings, "GuideSettings"),
                ):
                    try:
                        reply = await read()
                    except RemoteError:
                        continue
                    self.telemetry.guide_reading(kind, _object(reply).get("result"), time.time())
        except (OSError, ProtocolError):
            return

    async def _read_focuser(self, client: ASIAIRClient) -> None:
        if self.eaf_status == "unsupported":
            return
        try:
            reply = await client.focuser_info()
        except RemoteError as exc:
            self.eaf_status = "unsupported" if exc.method_unavailable else None
        except (OSError, ProtocolError):
            self.eaf_status = None
        else:
            state = _object(reply.get("result"))
            self.eaf_status = "closed" if state.get("state") == "close" else None
            self.telemetry.focuser(state, time.time())

    def monitor_mount(self) -> None:
        while not self.stop_events.is_set():
            try:
                asyncio.run(self._read_mount())
            except AuthenticationRequired:
                self.mount_status = "authentication_required"
                self.eaf_status = None
                return
            except (OSError, ProtocolError):
                self.mount_status = "unavailable"
                if self.eaf_status != "unsupported":
                    self.eaf_status = None
                if self.stop_events.wait(120):
                    return
            else:
                if self.stop_events.wait(45):
                    return

    def client_presence(self) -> str:
        if not self.relay_telemetry_port:
            return "disabled"
        state, observed = self.client_sample
        return state if time.monotonic() - observed < 8 else "unknown"

    def accept_relay(self, data: Any) -> None:
        state = _object(data).get("android_client")
        if (_object(data).get("schema") != "aircockpit-relay/1"
                or state not in ("connected", "disconnected", "unidentified", "none")):
            state = "unknown"
        self.client_sample = (state, time.monotonic())
        self.telemetry.relay(data)

    def monitor_relay(self) -> None:
        while not self.stop_events.is_set():
            connection = HTTPConnection(self.events, self.relay_telemetry_port, timeout=2)
            try:
                connection.request("GET", "/telemetry")
                response = connection.getresponse()
                if response.status == 200 and len(payload := response.read(4097)) <= 4096:
                    self.accept_relay(json.loads(payload))
            except (OSError, HTTPException, ValueError):
                pass
            finally:
                connection.close()
            self.stop_events.wait(2)

    def enriched_status(self) -> dict[str, Any]:
        data = self.status()
        extra = self.telemetry.view()
        if self.relay_telemetry:
            captures = read_relay_snapshot(self.relay_telemetry)
            for entry in captures:
                for key, value in entry["readings"].items():
                    if entry["at"] > extra["metrics"].get(key, {}).get("at", 0):
                        extra["metrics"][key] = {
                            "at": entry["at"], "source": entry["source"], "value": value,
                        }
            extra["log"] = sorted(extra["log"] + captures, key=lambda event: event["at"], reverse=True)
        with self.preview.lock:
            extra["preview"] = self.preview.image[1] if self.preview.image else None
            extra["preview_status"] = self.preview.status
        with self.guide_preview.lock:
            extra["guide_preview"] = self.guide_preview.image[1] if self.guide_preview.image else None
            extra["guide_preview_status"] = self.guide_preview.status
        return {
            **data, **extra, "connection": self.connection_status(data),
            "passive_enabled": bool(self.relay_telemetry_port),
            "android_client": self.client_presence(),
            "direct_4700": self.camera_collector.state if self.camera_collector else "disabled",
            "mount_status": self.mount_status, "eaf_status": self.eaf_status,
        }

    def connection_status(self, data: dict[str, Any]) -> dict[str, Any]:
        state = data["status"]
        last_reply = None
        if self.events:
            now = time.time()
            stream_seen, mount_seen = self.stream_seen, self.mount_seen
            last_reply = max((value for value in (stream_seen, mount_seen) if value is not None), default=None)
            stream_fresh = (
                self.stream_confirmed and state != "reconnecting"
                and stream_seen is not None and now - stream_seen <= max(self.timeout, 10)
            )
            mount_fresh = mount_seen is not None and now - mount_seen <= 90
            if stream_fresh or mount_fresh:
                state = "online"
            elif state in ("ok", "waiting_for_events"):
                state = "checking"
        elif self.device and state in ("ok", "authentication_required") and data["observed_at"]:
            last_reply = datetime.fromisoformat(data["observed_at"]).timestamp()
        return {"state": state, "asiair_ip": self.asiair_ip,
                "relay_ip": self.events if self.via_gateway else None, "last_reply_at": last_reply}

    def status(self) -> dict[str, Any]:
        if self.mode == "simulation":
            with self.lock:
                now = time.monotonic()
                state = self._simulation_power_at(now)
                elapsed = int(now - self.started) + 71
            power = {"available": True, "state": state}
            if state != "online":
                return {
                    "mode": self.mode, "status": state,
                    "observed_at": None, "session": {}, "power_control": power,
                }
            completed = min(40, 16 + elapsed // 180)
            return {
                "mode": self.mode,
                "status": "ok",
                "observed_at": _now(),
                "power_control": power,
                "session": {
                    "target": "M42",
                    "plan": "Orione",
                    "state": "complete" if completed == 40 else "exposing",
                    "working": completed < 40,
                    "completed": completed,
                    "total": 40,
                    "exposure_seconds": 180,
                    "gain": 100,
                },
            }
        data = {"mode": self.mode, "power_control": {"available": False}}
        if self.capture:
            return {**data, **self._read_capture()}
        return {**data, **self.latest}

    def _simulation_power_at(self, now: float) -> str:
        if self.simulation_ready_at is not None and now >= self.simulation_ready_at:
            self.started = self.simulation_ready_at
            self.simulation_ready_at = None
            self.simulation_power_state = "online"
        return self.simulation_power_state

    def simulate_power(self, next_state: str) -> tuple[dict[str, Any], int]:
        with self.lock:
            now = time.monotonic()
            state = self._simulation_power_at(now)
            if state != "online":
                return {
                    "power_control": {"available": True, "state": state},
                    "error": "ASIAIR simulato non disponibile.",
                }, 409
            self.simulation_power_state = next_state
            if next_state == "restarting":
                self.simulation_ready_at = now + SIMULATION_RESTART_SECONDS
            return {"power_control": {"available": True, "state": next_state}}, 200

    def _read_capture(self) -> dict[str, Any]:
        try:
            with self.capture.open(encoding="utf-8-sig") as file:
                data = _object(json.loads(file.read(4 * 1024 * 1024)))
            if data.get("schema") == "airbridge-session/1":
                session = _object(data.get("session"))
                fields = {
                    key: _number(session.get(key))
                    for key in ("completed", "total", "exposure_seconds", "gain")
                }
                fields.update({key: _text(session.get(key)) for key in ("target", "plan", "state")})
                working = session.get("working")
                fields["working"] = working if type(working) is bool else None
            else:
                fields = session_fields(_object(_object(data.get("response")).get("result")))
            stamp = _text(data.get("observed_at")) or _text(data.get("timestamp"))
            if not stamp or not any(value is not None for value in fields.values()):
                return {"status": "capture_unavailable", "observed_at": None, "session": {}}
            return {"status": "ok", "observed_at": stamp, "session": fields}
        except (OSError, ValueError, RecursionError):
            return {"status": "capture_unavailable", "observed_at": None, "session": {}}

    def read_device(self) -> dict[str, Any]:
        if not self.device or not self.lock.acquire(blocking=False):
            return self.status()
        try:
            self.latest = asyncio.run(self._device_snapshot())
            return self.status()
        finally:
            self.lock.release()

    async def _device_snapshot(self) -> dict[str, Any]:
        try:
            async with ASIAIRClient.connect(self.device, timeout=self.timeout) as device:
                result = await device.status()
            return {"status": "ok", "observed_at": _now(), "session": session_fields(_object(result["result"]))}
        except AuthenticationRequired:
            return {"status": "authentication_required", "observed_at": _now(), "session": {}}
        except (ProtocolError, OSError):
            return {"status": "unavailable", "observed_at": _now(), "session": {}}


def handler_for(
    dashboard: Dashboard,
    lan: ipaddress.IPv4Interface | None = None,
) -> type[BaseHTTPRequestHandler]:
    class DashboardHandler(BaseHTTPRequestHandler):
        def _origin_host(self) -> str:
            return f"{self.server.server_address[0]}:{self.server.server_port}"

        def do_GET(self) -> None:
            if self.headers.get("Host") != self._origin_host():
                self.send_error(403)
                return
            if lan is not None and ipaddress.IPv4Address(self.client_address[0]) not in lan.network:
                self.send_error(403)
                return
            if self.path == "/api/status":
                self._json(dashboard.enriched_status())
            elif self.path.split("?", 1)[0] in ("/api/last-image", "/api/guide-image"):
                source = dashboard.guide_preview if self.path.startswith("/api/guide-image") else dashboard.preview
                with source.lock:
                    image = source.image
                if image is None:
                    self.send_error(404)
                else:
                    self._send(image[0], image[1].get("mime", "image/jpeg"))
            elif (asset_path := "/planner" if self.path.startswith("/planner?") else self.path) in FILES:
                asset, content_type = FILES[asset_path]
                self._send(asset.read_bytes(), content_type)
            else:
                self.send_error(404)

        def do_POST(self) -> None:
            if self.path in {"/api/planner/import", "/api/planner/asiair-share", "/api/planner/telescopius"}:
                self._planner()
                return
            simulation_power_state = (
                SIMULATION_POWER_ENDPOINTS.get(self.path) if dashboard.mode == "simulation" else None
            )
            device_read = self.path == "/api/read" and dashboard.device
            if lan is not None or not (simulation_power_state or device_read):
                self.send_error(404)
                return
            expected = self._origin_host()
            if self.headers.get("Host") != expected or self.headers.get("Origin") != f"http://{expected}":
                self.send_error(403)
                return
            if simulation_power_state:
                result, status = dashboard.simulate_power(simulation_power_state)
                self._json(result, status)
            else:
                self._json(dashboard.read_device())

        def _planner(self) -> None:
            expected = self._origin_host()
            if (
                self.headers.get("Host") != expected
                or self.headers.get("Origin") != f"http://{expected}"
                or (lan is not None and ipaddress.IPv4Address(self.client_address[0]) not in lan.network)
            ):
                self.send_error(403)
                return
            length = self.headers.get("Content-Length", "")
            if not length.isascii() or not length.isdecimal() or len(length) > 10:
                self.send_error(411)
                return
            if not 0 < int(length) <= MAX_IMPORT_BYTES:
                self.send_error(413)
                return
            self.connection.settimeout(8)
            try:
                body = self.rfile.read(int(length))
                if self.path == "/api/planner/asiair-share":
                    result = parse_asiair_share(body)
                elif self.path == "/api/planner/import":
                    result = {"targets": import_csv(
                        body,
                        j2000=self.headers.get("X-Coordinate-Epoch") == "J2000",
                        decimal_ra=self.headers.get("X-Decimal-RA", ""),
                    )}
                else:
                    query = _object(json.loads(body))
                    value = query.get("value")
                    if not isinstance(value, str) or query.get("mode") not in ("search", "list"):
                        raise ValueError("Richiesta Telescopius non valida")
                    read = telescopius.search if query["mode"] == "search" else telescopius.observing_list
                    result = {"targets": read(value)}
            except UnicodeError:
                self._json({"error": "Il file deve essere codificato in UTF-8"}, 400)
            except (ValueError, RecursionError, TimeoutError) as exc:
                self._json({"error": str(exc)}, 400)
            except telescopius.TelescopiusError as exc:
                self._json({"error": str(exc)}, 502)
            else:
                self._json(result)

        def _json(self, data: dict[str, Any], status: int = 200) -> None:
            self._send(json.dumps(data, allow_nan=False).encode(), "application/json; charset=utf-8", status)

        def _send(self, payload: bytes, content_type: str, status: int = 200) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'")
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *args: object) -> None:
            pass

    return DashboardHandler


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group()
    source.add_argument("--device", type=ipaddress.ip_address, help="IP per una lettura manuale")
    source.add_argument("--capture", type=Path, help="Snapshot JSON locale")
    source.add_argument("--events", type=ipaddress.ip_address, help="IP per la telemetria push in diretta")
    parser.add_argument(
        "--asiair-address", type=ipaddress.ip_address, default=os.environ.get("AIRCOCKPIT_ASIAIR_ADDRESS") or None,
        help="IP dell’ASIAIR sul Wi-Fi, da mostrare se i dati arrivano tramite relay",
    )
    parser.add_argument("--lan-address", type=ipaddress.IPv4Interface, help="Indirizzo e prefisso Ethernet per la modalità eventi")
    parser.add_argument("--web-port", type=int, default=0, help="Porta HTTP locale, 0 per sceglierla automaticamente")
    parser.add_argument("--relay-telemetry", type=Path, help="Misure datate estratte da una cattura del relay")
    parser.add_argument("--relay-telemetry-port", type=int, default=os.getenv("AIRCOCKPIT_RELAY_PORT") or None,
                        help="Porta HTTP delle misure live sul Raspberry")
    parser.add_argument("--timeout", type=float, default=20)
    args = parser.parse_args()
    if (args.events and args.asiair_address and args.events != args.asiair_address
            and args.relay_telemetry_port is None and os.getenv("AIRCOCKPIT_AUTO_RELAY") == "1"):
        args.relay_telemetry_port = 8091
    if not 0 <= args.web_port <= 65535:
        parser.error("Porta HTTP fuori intervallo")
    if args.relay_telemetry_port is not None and (not args.events or not 1 <= args.relay_telemetry_port <= 65535):
        parser.error("--relay-telemetry-port richiede --events e una porta TCP valida")
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("Il timeout deve essere finito e maggiore di zero")
    lan = args.lan_address
    if lan is not None:
        private_ranges = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
        if not args.events or not any(lan.network.subnet_of(ipaddress.IPv4Network(block)) for block in private_ranges):
            parser.error("--lan-address richiede --events e un indirizzo LAN IPv4 con prefisso privato")
    dashboard = Dashboard(
        str(args.device) if args.device else None,
        args.capture,
        args.timeout,
        str(args.events) if args.events else None,
        str(args.asiair_address) if args.asiair_address else None,
        relay_telemetry=args.relay_telemetry,
        relay_telemetry_port=args.relay_telemetry_port,
    )
    address = str(lan.ip) if lan is not None else "127.0.0.1"
    with ThreadingHTTPServer((address, args.web_port), handler_for(dashboard, lan)) as server:
        if dashboard.events:
            threading.Thread(target=dashboard.monitor, daemon=True).start()
            threading.Thread(target=dashboard.monitor_guide, daemon=True).start()
            threading.Thread(target=dashboard.monitor_mount, daemon=True).start()
            if dashboard.camera_collector:
                threading.Thread(target=dashboard.camera_collector.run, daemon=True).start()
            native = os.getenv("AIRCOCKPIT_NATIVE_PREVIEW") == "1"
            threading.Thread(target=dashboard.preview.monitor, args=(dashboard.events, dashboard.timeout, dashboard.stop_events, native), daemon=True).start()
            if os.getenv("AIRCOCKPIT_GUIDE_PREVIEW") == "1":
                threading.Thread(target=dashboard.guide_preview.monitor, args=(dashboard.events, dashboard.telemetry, dashboard.stop_events), daemon=True).start()
            if dashboard.relay_telemetry_port:
                threading.Thread(target=dashboard.monitor_relay, daemon=True).start()
        print(f"AIRbridge Dashboard · http://{address}:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            dashboard.stop_events.set()


if __name__ == "__main__":
    main()
