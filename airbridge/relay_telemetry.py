"""Publish only measured ASIAIR telemetry from passive traffic on the relay."""

import argparse
import ipaddress
import json
import shutil
import struct
import subprocess
import threading
from pathlib import Path
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, HTTPServer


SCHEMA = "aircockpit-relay/1"
MAX_LINE = 128 * 1024
MAX_FLOWS = 32
CAMERA_CONTROLS = {
    "Gain": ("camera_gain", 0, 1000, 1),
    "Exposure": ("camera_exposure", 1, 86_400_000_000, 1_000_000),
    "TargetTemp": ("camera_target", -60, 50, 1),
}


def number(value, lower, upper):
    return type(value) in (float, int) and lower <= value <= upper


def measurement(reply, stamp, port=4700):
    if not isinstance(reply, dict) or reply.get("code") != 0:
        return None
    result = reply.get("result")
    method = reply.get("method")
    if port == 4400:
        if not isinstance(result, dict):
            return None
        if method == "get_gain" and number(result.get("val"), 0, 1000):
            return "guide_gain", {"at": stamp, "value": result["val"]}
        if method == "get_camera_binning" and type(result.get("bin")) is int and 1 <= result["bin"] <= 16:
            return "guide_bin", {"at": stamp, "value": result["bin"]}
        return None
    if method == "get_camera_bin" and type(result) is int and 1 <= result <= 16:
        return "camera_bin", {"at": stamp, "value": result}
    if method == "get_focal_length" and number(result, 1, 50_000):
        return "focal_length", {"at": stamp, "value": result}
    if method == "get_power_supply" and isinstance(result, list):
        if len(result) != 3 or result[0] != result[1] or result[2] != [0, 0]:
            return None
        pair = result[0]
        if not isinstance(pair, list) or len(pair) != 2:
            return None
        volts, amps = pair
        if number(volts, 0, 60) and number(amps, 0, 100):
            return "power", {"at": stamp, "volts": volts, "amps": amps}
    if isinstance(result, dict):
        value = result.get("value")
        if method == "get_control_value":
            name = result.get("name")
            if name == "Temperature" and number(value, -1000, 1000):
                return "camera", {"at": stamp, "celsius": value / 10}
            if name == "CoolPowerPerc" and number(value, 0, 100):
                return "cooler", {"at": stamp, "percent": value}
            if isinstance(name, str) and name in CAMERA_CONTROLS:
                key, minimum, maximum, divisor = CAMERA_CONTROLS[name]
                if number(value, minimum, maximum):
                    return key, {"at": stamp, "value": value / divisor}
        if method == "get_camera_state":
            name = result.get("name")
            if isinstance(name, str) and 1 <= len(name) <= 80:
                return "camera_name", {"at": stamp, "value": name}
        if method == "get_disk_volume":
            free, total = result.get("freeMB"), result.get("totalMB")
            if number(total, 1, 100_000_000) and number(free, 0, total):
                return "storage", {"at": stamp, "free_mb": free, "total_mb": total}
        if method == "get_dither":
            reading = {}
            for key, field, minimum, maximum in (
                ("interval", "interval", 1, 1000), ("settle_arcsec", "settle_arcsec", 0, 100),
            ):
                if number(result.get(field), minimum, maximum):
                    reading[key] = result[field]
            if type(result.get("enable")) is bool:
                reading["enabled"] = result["enable"]
            if reading:
                return "dither", {"at": stamp, **reading}
        if method == "get_focuser_info" and result.get("state") != "close":
            reading = {}
            temperature = result.get("temperature")
            position = result.get("position")
            if number(temperature, -60, 100):
                reading["celsius"] = temperature
            if type(position) is int and 0 <= position <= 10_000_000:
                reading["position"] = position
            limit = result.get("max_step")
            if type(limit) is int and 1 <= limit <= 10_000_000:
                reading["max_position"] = limit
            if reading:
                return "eaf", {"at": stamp, **reading}
    return None


def packets(stream):
    header = stream.read(24)
    formats = {
        b"\xd4\xc3\xb2\xa1": ("<", 1_000_000),
        b"\xa1\xb2\xc3\xd4": (">", 1_000_000),
        b"\x4d\x3c\xb2\xa1": ("<", 1_000_000_000),
        b"\xa1\xb2\x3c\x4d": (">", 1_000_000_000),
    }
    if len(header) != 24 or header[:4] not in formats:
        raise ValueError("Invalid PCAP header")
    endian, precision = formats[header[:4]]
    link_type = struct.unpack_from(endian + "I", header, 20)[0] & 0xFFFF
    if link_type not in (1, 101):
        raise ValueError("IPv4 Ethernet or raw IP PCAP required")
    while record := stream.read(16):
        seconds, fraction, size, _ = struct.unpack(endian + "IIII", record)
        if size > 262144:
            raise ValueError("Oversized PCAP record")
        frame = stream.read(size)
        if len(frame) != size:
            raise ValueError("Truncated PCAP record")
        yield seconds + fraction / precision, frame, link_type


def tcp_payload(frame, device, link_type):
    if link_type == 1 and frame[12:14] != b"\x08\x00":
        return None
    ip = frame[14:] if link_type == 1 else frame
    if len(ip) < 40 or ip[0] >> 4 != 4 or ip[9] != 6 or ip[12:16] != device:
        return None
    if int.from_bytes(ip[6:8], "big") & 0x3FFF:
        return None
    tcp = ip[(ip[0] & 15) * 4:int.from_bytes(ip[2:4], "big")]
    if len(tcp) < 20:
        return None
    source, peer, seq = struct.unpack_from("!HHI", tcp)
    if source not in (4400, 4700):
        return None
    offset = (tcp[12] >> 4) * 4
    if not 20 <= offset <= len(tcp):
        return None
    return (source, ip[16:20], peer), seq, tcp[13], tcp[offset:]


def read_measurements(stream, device):
    flows = OrderedDict()
    for stamp, frame, link_type in packets(stream):
        packet = tcp_payload(frame, device, link_type)
        if not packet:
            continue
        key, seq, flags, data = packet
        port = key[0]
        if flags & 2:
            flows.pop(key, None)
            seq = (seq + 1) & 0xFFFFFFFF
        if data:
            expected, pending = flows.get(key, (seq, b""))
            gap = (seq - expected + 2**31) % 2**32 - 2**31
            if gap > 0:
                pending = b""
            tail = data[max(0, -gap):]
            if tail:
                lines = (pending + tail).split(b"\n")
                pending = lines.pop()
                flows[key] = ((seq + len(data)) & 0xFFFFFFFF, pending if len(pending) <= MAX_LINE else b"")
                flows.move_to_end(key)
                if len(flows) > MAX_FLOWS:
                    flows.popitem(last=False)
                for line in lines:
                    if len(line) > MAX_LINE or not any(marker in line for marker in (
                        b'"get_control_value"', b'"get_power_supply"', b'"get_focuser_info"',
                        b'"get_gain"', b'"get_camera_binning"',
                        b'"get_camera_bin"', b'"get_focal_length"', b'"get_camera_state"',
                        b'"get_disk_volume"', b'"get_dither"',
                    )):
                        continue
                    try:
                        reading = measurement(json.loads(line), stamp, port)
                    except (ValueError, RecursionError):
                        continue
                    if reading:
                        yield reading
        if flags & 5:
            flows.pop(key, None)


def client_presence(rows, listen, peer, android):
    """Classify incoming sessions on the LAN sockets, never the proxy's outgoing connections."""
    external = set()
    for row in rows.splitlines():
        if not row.strip():
            continue
        local, remote = row.split()[-2:]
        address, port = local.rsplit(":", 1)
        sender = str(ipaddress.IPv4Address(remote.rsplit(":", 1)[0]))
        if address == listen and port in ("4400", "4700") and sender not in (peer, listen):
            external.add(sender)
    if external.intersection(android):
        return "connected"
    if external:
        return "unidentified"
    return "disconnected" if android else "none"


def read_presence(listen, peer):
    try:
        try:
            config = Path("/etc/airbridge/android-clients").read_text(encoding="ascii")
        except FileNotFoundError:
            config = ""
        android = {str(ipaddress.IPv4Address(item)) for item in config.split()}
        result = subprocess.run(
            ["ss", "-Htn4", "state", "established", "( sport = :4700 or sport = :4400 )"],
            capture_output=True, text=True, timeout=0.6, check=True,
        )
        return client_presence(result.stdout, listen, peer, android)
    except (OSError, ValueError, subprocess.SubprocessError):
        return "unknown"


def handler_for(snapshot, lock, peer):
    class Handler(BaseHTTPRequestHandler):
        timeout = 3

        def do_GET(self):
            if self.client_address[0] != peer or self.path != "/telemetry":
                self.send_error(404)
                return
            presence = read_presence(self.server.server_address[0], peer)
            with lock:
                payload = json.dumps({**snapshot, "android_client": presence}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *_):
            pass

    return Handler


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--listen", type=ipaddress.IPv4Address, required=True)
    parser.add_argument("--peer", type=ipaddress.IPv4Address, required=True)
    parser.add_argument("--device", type=ipaddress.IPv4Address, required=True)
    if __package__:
        from .wifi_config import hotspot_interface
    else:
        from wifi_config import hotspot_interface
    parser.add_argument("--interface", default=hotspot_interface())
    parser.add_argument("--port", type=int, default=8091)
    args = parser.parse_args()
    tcpdump = shutil.which("tcpdump")
    if not tcpdump:
        parser.error("tcpdump is required")
    snapshot = {"schema": SCHEMA}
    lock = threading.Lock()
    capture = [
        tcpdump, "-n", "-p", "-i", args.interface, "-U", "-w", "-",
        "ip", "src", "host", str(args.device), "and", "(tcp src port 4400 or tcp src port 4700)",
    ]
    with HTTPServer((str(args.listen), args.port), handler_for(snapshot, lock, str(args.peer))) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        with subprocess.Popen(capture, stdout=subprocess.PIPE) as process:
            try:
                for key, value in read_measurements(process.stdout, args.device.packed):
                    with lock:
                        if value["at"] > snapshot.get(key, {}).get("at", 0):
                            snapshot[key] = value
            finally:
                process.terminate()
    raise SystemExit("Passive capture stopped")


if __name__ == "__main__":
    main()
