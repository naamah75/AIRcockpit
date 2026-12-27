"""Opt-in read-only measurements using the public client's normal access checks."""

import asyncio
import time

from .client import ASIAIRClient, AuthenticationRequired, ProtocolError, RemoteError
from .relay_telemetry import measurement


class CameraCollector:
    def __init__(self, host, timeout, telemetry, stop, *, port=4700):
        self.host = host
        self.port = port
        self.timeout = min(timeout, 12)
        self.telemetry = telemetry
        self.stop = stop
        self.state = "idle"

    async def cycle(self, client):
        count = 0
        for read, method, expected in (
            (client.camera_temperature, "get_control_value", "camera"),
            (client.cooler_power, "get_control_value", "cooler"),
            (client.focuser_info, "get_focuser_info", "eaf"),
            (client.power_supply, "get_power_supply", "power"),
            (client.disk_volume, "get_disk_volume", "storage"),
        ):
            if self.stop.is_set():
                break
            try:
                reply = await read()
            except RemoteError as error:
                if error.method_unavailable:
                    continue
                raise
            sample = measurement({"method": method, "code": 0, "result": reply.get("result")}, time.time())
            if sample and sample[0] == expected:
                self.telemetry.ingest({"schema": "aircockpit-relay/1", expected: sample[1]}, "direct_4700")
                count += 1
        return count

    async def collect(self):
        self.state = "connecting"
        async with ASIAIRClient.connect(self.host, self.port, self.timeout) as client:
            while not self.stop.is_set():
                count = await self.cycle(client)
                self.state = "ok" if count == 5 else "partial" if count else "no_data"
                if not count:
                    return
                if await asyncio.to_thread(self.stop.wait, 10):
                    return

    def run(self):
        while not self.stop.is_set():
            try:
                asyncio.run(self.collect())
                return
            except AuthenticationRequired:
                self.state = "authentication_required"
                return
            except RemoteError:
                self.state = "rejected"
                return
            except (OSError, ProtocolError):
                self.state = "unavailable"
                self.stop.wait(120)
