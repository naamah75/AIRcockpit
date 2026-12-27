"""Bounded read-only telemetry for the session monitor."""

import json
import math
import threading
import time
from collections import deque
from pathlib import Path
from statistics import pstdev
from typing import Any

EVENTS = frozenset({
    "Exposure", "Sequence", "SaveImage", "Target", "MeridianFlip", "AutoFocus",
    "PiStatus", "CoolerPower", "Temperature", "EAFStatusChange", "Alert", "Warning",
})
GUIDE_EVENTS = frozenset({"StartGuiding", "GuidingStopped", "GuideStep"})
GUIDE_STATES = ("Stopped", "Selected", "Calibrating", "Guiding", "LostLock", "Paused", "Looping")
GUIDE_WINDOW = 50
SERIES = ("star_hfd_px", "camera_c", "eaf_c", "controller_c", "alt_deg")
LOGGED = frozenset({"Exposure", "Sequence", "SaveImage", "Target", "MeridianFlip", "AutoFocus", "Alert", "Warning"})


def bounded(value: Any, minimum: float, maximum: float) -> int | float | None:
    return value if type(value) in (int, float) and minimum <= value <= maximum else None


def text(value: Any) -> str | None:
    return value[:180] if isinstance(value, str) and value else None


def integer(value: Any, minimum: int, maximum: int) -> int | None:
    return value if type(value) is int and minimum <= value <= maximum else None


def selected_text(choices: Any, index: Any) -> str | None:
    if isinstance(choices, list) and type(index) is int and 0 <= index < len(choices):
        return text(choices[index])
    return None


def read_relay_snapshot(path: Path) -> list[dict[str, Any]]:
    try:
        with path.open(encoding="utf-8") as file:
            snapshot = json.loads(file.read(4097))
    except (OSError, ValueError):
        return []
    return relay_entries(snapshot)


def relay_entries(snapshot: Any, *, live: bool = False) -> list[dict[str, Any]]:
    """Validate measurements from live or saved passive traffic."""
    if not isinstance(snapshot, dict) or snapshot.get("schema") != "aircockpit-relay/1":
        return []
    power = snapshot.get("power")
    now = time.time()
    entries = []
    if isinstance(power, dict) and (stamp := bounded(power.get("at"), 1, now + 30)) is not None:
        volts = bounded(power.get("volts"), 0, 60)
        amps = bounded(power.get("amps"), 0, 100)
        if volts is not None and amps is not None:
            entries.append({
                "at": stamp, "event": "PowerSupply", "source": "relay_capture",
                "readings": {"input_voltage_v": volts, "input_current_a": amps, "power_w": volts * amps},
            })
    storage = snapshot.get("storage")
    if isinstance(storage, dict) and (stamp := bounded(storage.get("at"), 1, now + 30)) is not None:
        total = bounded(storage.get("total_mb"), 1, 100_000_000)
        free = bounded(storage.get("free_mb"), 0, total) if total is not None else None
        if free is not None:
            entries.append({
                "at": stamp, "event": "Storage", "source": "relay_capture",
                "readings": {"storage_free_mb": free, "storage_total_mb": total},
            })
    for section, key, field, minimum, maximum, source, kind in (
        ("eaf", "eaf_c", "celsius", -60, 100, "relay_capture", "EAFStatusChange"),
        ("camera", "camera_c", "celsius", -100, 100, "app_capture", "Temperature"),
        ("cooler", "cooler_pct", "percent", 0, 100, "app_capture", "CoolerPower"),
        ("guide_gain", "guide_gain", "value", 0, 1000, "app_capture", "GuideGain"),
        ("guide_bin", "guide_bin", "value", 1, 16, "app_capture", "GuideBinning"),
        ("camera_gain", "camera_gain", "value", 0, 1000, "app_capture", "CameraGain"),
        ("camera_bin", "camera_bin", "value", 1, 16, "app_capture", "CameraBinning"),
        ("camera_exposure", "camera_exposure_s", "value", 0, 86400, "app_capture", "CameraExposure"),
        ("camera_target", "camera_target_c", "value", -60, 50, "app_capture", "CameraTarget"),
        ("focal_length", "focal_length_mm", "value", 1, 50_000, "relay_capture", "FocalLength"),
        ("camera_name", "camera_name", "value", None, None, "app_capture", "CameraName"),
        ("dither", "dither_interval", "interval", 1, 1000, "app_capture", "Dither"),
    ):
        measurement = snapshot.get(section)
        if not isinstance(measurement, dict):
            continue
        stamp = bounded(measurement.get("at"), 1, now + 30)
        raw = measurement.get(field)
        value = text(raw) if section == "camera_name" else bounded(raw, minimum, maximum)
        readings = {key: value} if value is not None else {}
        if section == "eaf":
            for name, key, minimum in (("position", "eaf_position", 0), ("max_position", "eaf_limit", 1)):
                position = measurement.get(name)
                if type(position) is int and minimum <= position <= 10_000_000:
                    readings[key] = position
        if section == "dither":
            settle = bounded(measurement.get("settle_arcsec"), 0, 100)
            if settle is not None:
                readings["dither_settle"] = settle
            if type(measurement.get("enabled")) is bool:
                readings["dither_enabled"] = measurement["enabled"]
        if stamp is not None and readings:
            if measurement.get("source") in ("app_capture", "relay_capture"):
                source = measurement["source"]
            entries.append({"at": stamp, "event": kind, "source": source, "readings": readings})
    if live:
        for entry in entries:
            entry["source"] = "relay_live"
    return entries


class Telemetry:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.metrics: dict[str, dict[str, Any]] = {}
        self.history = {name: deque(maxlen=1440) for name in SERIES}
        self.log: deque[dict[str, Any]] = deque(maxlen=120)
        self.last_readings: dict[str, dict[str, Any]] = {}
        self.image: dict[str, Any] | None = None
        self.exposure: dict[str, Any] | None = None
        self.guide: dict[str, Any] | None = None
        self.guide_trace = deque(maxlen=180)
        self.guide_window: deque[tuple[float, float] | None] = deque(maxlen=GUIDE_WINDOW)

    def put(self, name: str, value: Any, stamp: float, source: str | None = None) -> None:
        if value is None:
            return
        self.metrics[name] = {"value": value, "at": stamp}
        if source:
            self.metrics[name]["source"] = source
        if name in self.history:
            points = self.history[name]
            if points and int(points[-1][0] / 30) == int(stamp / 30):
                points[-1] = (stamp, value)
            else:
                points.append((stamp, value))

    def record_readings(self, kind: str, stamp: float, values: dict[str, Any], source: str | None = None) -> None:
        readings = {key: value for key, value in values.items() if value is not None}
        if not readings:
            return
        previous = self.last_readings.get(kind)
        if previous and readings == previous["readings"] and stamp - previous["at"] < 15:
            return
        entry = {"at": stamp, "event": kind, "readings": readings}
        if source:
            entry["source"] = source
        self.last_readings[kind] = entry
        self.log.append(entry)

    def update_readings(
        self, kind: str, stamp: float, values: dict[str, Any], source: str | None = None,
    ) -> None:
        for key, value in values.items():
            self.put(key, value, stamp, source)
        self.record_readings(kind, stamp, values, source)

    def guide_reading(self, kind: str, result: Any, stamp: float) -> None:
        info = result if isinstance(result, dict) else {}
        match kind:
            case "GuideGain":
                readings = {
                    "guide_gain": bounded(info.get("val"), 0, 1000),
                    "guide_gain_min": bounded(info.get("min"), 0, 1000),
                    "guide_gain_max": bounded(info.get("max"), 0, 1000),
                }
            case "GuideBinning":
                readings = {
                    "guide_bin": integer(info.get("bin"), 1, 16),
                    "guide_bin_max": integer(info.get("max_bin"), 1, 16),
                }
            case "GuideExposure":
                readings = {"guide_exposure_ms": integer(result, 1, 86_400_000)}
            case "GuideEquipment":
                camera = info.get("camera")
                readings = {"guide_name": text(camera.get("name")) if isinstance(camera, dict) else None}
            case "GuideSensor":
                readings = {"guide_pixel_um": bounded(info.get("pixel_size_um"), 0.01, 1000)}
                size = info.get("full_size")
                if isinstance(size, list) and len(size) == 2:
                    readings["guide_sensor_width"] = integer(size[0], 1, 100_000)
                    readings["guide_sensor_height"] = integer(size[1], 1, 100_000)
            case "GuideState":
                readings = {"guide_state": result if result in GUIDE_STATES else None}
            case "GuideSettings":
                readings = {
                    "guide_focal_length_mm": bounded(info.get("focallength"), 1, 50_000),
                    "guide_calibration_duration": integer(info.get("cali_dur"), 0, 86_400_000),
                    "guide_max_ra_duration": integer(info.get("max_ra_dur"), 0, 86_400_000),
                    "guide_max_dec_duration": integer(info.get("max_dec_dur"), 0, 86_400_000),
                    "guide_max_calibration_distance": bounded(info.get("max_cali_dist"), 0, 100_000),
                    "guide_min_star_hfd": bounded(info.get("min_star_hfd"), 0, 100_000),
                }
                for name, key in (
                    ("multi_star_mode", "guide_multi_star"),
                    ("use_dark", "guide_dark"),
                    ("subframe", "guide_subframe"),
                    ("lock_pos_sticky", "guide_sticky_lock"),
                    ("auto_load_calibration", "guide_auto_load_calibration"),
                    ("auto_rotate_calibration", "guide_auto_rotate_calibration"),
                    ("rotator_is_reversed", "guide_rotator_reversed"),
                    ("requires_ra_flip", "guide_requires_ra_flip"),
                    ("requires_dec_flip", "guide_requires_dec_flip"),
                    ("snap_mode", "guide_snap_mode"),
                ):
                    if type(info.get(name)) is bool:
                        readings[key] = info[name]
            case _:
                return
        with self.lock:
            fresh = {key: value for key, value in readings.items() if stamp > self.metrics.get(key, {}).get("at", 0)}
            self.update_readings(kind, stamp, fresh, "direct")

    def reset_guide_window(self) -> None:
        with self.lock:
            self.guide_window.clear()
            self.guide_trace.clear()

    def guide_event(self, event: dict[str, Any], stamp: float) -> None:
        kind = event.get("Event")
        if kind in ("StartGuiding", "GuidingStopped"):
            self.reset_guide_window()
            self.guide_reading("GuideState", "Guiding" if kind == "StartGuiding" else "Stopped", stamp)
            return
        if kind != "GuideStep":
            return
        ra = bounded(event.get("RADistanceRaw"), -1_000_000, 1_000_000)
        dec = bounded(event.get("DECDistanceRaw"), -1_000_000, 1_000_000)
        dither, settle = event.get("IsDither", 0), event.get("IsSettle", 0)
        if ra is None or dec is None or any(type(flag) not in (int, bool) for flag in (dither, settle)):
            return

        with self.lock:
            self.guide_window.append(None if dither or settle else (ra, dec))
            self.guide_trace.append((stamp, ra, dec, bool(dither or settle)))
            samples = [point for point in self.guide_window if point is not None]
            rms_ra = pstdev(point[0] for point in samples) if len(samples) >= 2 else None
            rms_dec = pstdev(point[1] for point in samples) if len(samples) >= 2 else None
            ra_direction = event.get("RADirection")
            dec_direction = event.get("DECDirection")
            step = {
                "at": stamp,
                "ra_error": ra,
                "dec_error": dec,
                "distance_unit": None,
                "ra_direction": ra_direction if ra_direction in ("East", "West") else None,
                "dec_direction": dec_direction if dec_direction in ("North", "South") else None,
                "ra_duration_ms": bounded(event.get("RADuration"), 0, 60_000),
                "dec_duration_ms": bounded(event.get("DECDuration"), 0, 60_000),
                "dither": bool(dither),
                "settle": bool(settle),
                "rms_ra": rms_ra,
                "rms_dec": rms_dec,
                "rms_total": math.hypot(rms_ra, rms_dec) if rms_ra is not None and rms_dec is not None else None,
                "rms_samples": len(samples),
                "rms_window": GUIDE_WINDOW,
            }
            quality = {
                "frame": integer(event.get("Frame"), 0, 100_000_000),
                "snr": bounded(event.get("SNR"), 0, 100_000),
                "star_mass": bounded(event.get("StarMass"), 0, 10_000_000_000),
                "error_code": integer(event.get("ErrorCode"), 0, 65_535),
            }
            self.guide = {**step, **{key: value for key, value in quality.items() if value is not None}}

    def relay(self, snapshot: Any) -> None:
        self.ingest(snapshot, "relay_live")

    def ingest(self, snapshot: Any, source: str) -> None:
        with self.lock:
            for entry in relay_entries(snapshot, live=True):
                stamp = entry["at"]
                readings = {
                    key: value for key, value in entry["readings"].items()
                    if stamp > self.metrics.get(key, {}).get("at", 0)
                }
                for key, value in readings.items():
                    self.put(key, value, stamp, source)
                self.record_readings(entry["event"], stamp, readings, source)

    def mount(self, state: dict[str, Any], stamp: float) -> None:
        ra = bounded(state.get("RA"), 0, 24)
        dec = bounded(state.get("Dec"), -90, 90)
        alt = bounded(state.get("Alt"), -90, 90)
        az = bounded(state.get("Az"), 0, 360)
        lst = bounded(state.get("sidereal_time"), 0, 24)
        tracking = state.get("is_enable_track") is True
        input_voltage = bounded(state.get("input_voltage"), 0, 60000)
        mount_details = {
            "mount_model": text(state.get("model")),
            "mount_tracking": state.get("is_enable_track") if type(state.get("is_enable_track")) is bool else None,
            "mount_home": state.get("is_home_succeed") if type(state.get("is_home_succeed")) is bool else None,
            "mount_motion": text(state.get("move_status")),
            "mount_tracking_mode": selected_text(state.get("track_mode_list"), state.get("track_mode_index")),
            "mount_voltage_v": input_voltage / 1000 if input_voltage is not None else None,
            "mount_guide_rate": bounded(state.get("guide_rate"), 0, 10),
            "mount_firmware": text(state.get("fw_ver")),
            "mount_run_mode": text(state.get("run_mode")),
            "mount_slew_rate": selected_text(state.get("slew_rate_list"), state.get("slew_rate_index")),
            "mount_half_speed": state.get("is_half_speed") if type(state.get("is_half_speed")) is bool else None,
            "mount_beep_volume": selected_text(state.get("beep_volume_list"), state.get("beep_volume_index")),
            "sidereal_time_hours": lst,
        }
        # A sidereal hour is shorter than a civil hour. This is the transit
        # estimate, which can differ from the configured flip delay.
        hour_angle = ((lst - ra + 12) % 24) - 12 if lst is not None and ra is not None else None
        transit_s = -hour_angle * 3600 / 1.00273790935 if tracking and hour_angle is not None else None
        with self.lock:
            for name, value in (
                ("ra_hours", ra), ("dec_deg", dec), ("az_deg", az),
                ("alt_deg", alt if tracking else None), ("mount_alt_deg", alt),
                ("transit_seconds", transit_s), ("pier_side", text(state.get("pier_side"))),
            ):
                if value is None and name == "transit_seconds":
                    self.metrics.pop(name, None)
                self.put(name, value, stamp)
            for name, value in mount_details.items():
                if value is None:
                    self.metrics.pop(name, None)
                else:
                    self.put(name, value, stamp)
            self.record_readings("Mount", stamp, {"ra_hours": ra, "dec_deg": dec, "mount_alt_deg": alt, "az_deg": az})

    def focuser(self, state: dict[str, Any], stamp: float) -> None:
        if state.get("state") == "close":
            return
        temperature = bounded(state.get("temperature_c", state.get("temperature", state.get("temp"))), -60, 100)
        position = state.get("position")
        with self.lock:
            self.update_readings("EAFStatusChange", stamp, {
                "eaf_c": temperature,
                "eaf_position": position if type(position) is int and 0 <= position <= 10_000_000 else None,
            })

    def event(self, event: dict[str, Any], stamp: float) -> None:
        kind = event.get("Event")
        if not isinstance(kind, str) or kind not in EVENTS:
            return
        state = text(event.get("state"))
        with self.lock:
            if kind in LOGGED:
                entry = {"at": stamp, "event": kind, "state": state}
                if not self.log or any(entry[k] != self.log[-1].get(k) for k in ("event", "state")) or stamp - self.log[-1]["at"] > 5:
                    self.log.append(entry)
            if kind == "PiStatus":
                self.update_readings(kind, stamp, {
                    "controller_c": bounded(event.get("temp"), -50, 125),
                    "input_voltage_v": bounded(event.get("input_voltage_v"), 0, 60),
                    "input_current_a": bounded(event.get("input_current_a"), 0, 100),
                    "power_w": bounded(event.get("total_power_w"), 0, 1000),
                })
                for flag in ("is_overtemp", "is_undervolt", "is_over_current"):
                    if event.get(flag) is True and self.metrics.get(flag, {}).get("value") is not True:
                        self.log.append({"at": stamp, "event": "PiStatus", "state": flag})
                    if type(event.get(flag)) is bool:
                        self.put(flag, event[flag], stamp)
            elif kind in ("Exposure", "Temperature"):
                if kind == "Exposure" and state:
                    microseconds = bounded(event.get("exp_us"), 1, 86_400_000_000)
                    self.exposure = {"state": state, "at": stamp}
                    if state == "start" and microseconds is not None:
                        self.exposure["ends_at"] = stamp + microseconds / 1_000_000
                temperature = event.get("camera_temperature_c")
                if temperature is None and kind == "Temperature":
                    temperature = event.get("value")
                self.update_readings("Temperature", stamp, {
                    "camera_c": bounded(temperature, -100, 100),
                })
            elif kind == "CoolerPower":
                self.update_readings(kind, stamp, {
                    "cooler_pct": bounded(event.get("power_pct", event.get("value")), 0, 100),
                })
            elif kind == "EAFStatusChange":
                self.update_readings(kind, stamp, {"eaf_c": bounded(event.get("temperature_c"), -60, 100)})
            elif kind == "MeridianFlip":
                countdown = bounded(event.get("remaining_seconds"), 0, 86400)
                if countdown is None:
                    self.metrics.pop("flip_seconds", None)
                self.put("flip_seconds", countdown, stamp)
                self.put("flip_state", state, stamp)
            elif kind == "SaveImage" and state == "complete":
                filename = text(event.get("filename"))
                if filename:
                    self.image = {"filename": filename.replace("\\", "/").rsplit("/", 1)[-1], "at": stamp}
                self.put("star_hfd_px", bounded(event.get("hfd_px"), 0.1, 200), stamp)

    def view(self) -> dict[str, Any]:
        now = time.time()
        cutoff = now - 12 * 3600
        with self.lock:
            return {
                "metrics": self.metrics.copy(),
                "history": {name: [point for point in values if point[0] >= cutoff] for name, values in self.history.items()},
                "log": list(reversed(self.log)),
                "last_image": self.image,
                "exposure": self.exposure,
                "guide": self.guide,
                "guide_trace": list(self.guide_trace),
            }
