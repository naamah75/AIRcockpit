"""Loopback-only ASIAIR sample data for offline diagnostics."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from .client import MAX_FRAME_BYTES, Message

PLAN_ID = 1
PLAN: Message = {
    "id": PLAN_ID,
    "plan_name": "SIMULAZIONE M42",
    "enable": False,
    "targets": [
        {
            "id": 1,
            "target_name": "M42",
            "target_coord": [5.588, -5.391],
            "seqs": [{"type": "light", "exp": 60, "repeat": 20, "lapsed": 0}],
        }
    ],
}
RESULTS: Message = {
    "test_connection": 0,
    "pi_is_verified": True,
    "pi_get_info": {"model": "AIRbridge Simulator"},
    "get_app_state": {"page": "plan", "capture": {"state": "idle", "is_working": False}},
    "get_focuser_info": {"state": "idle", "temperature": 15.5, "position": 1000},
    "get_power_supply": [[12.0, 0.5], [12.0, 0.5], [0, 0]],
    "get_disk_volume": {"freeMB": 256, "totalMB": 1024},
    "list_plan": [{"id": PLAN_ID, "plan_name": PLAN["plan_name"], "enable": False, "target_cnt": 1}],
    "get_enabled_plan": None,
}
CONTROL_VALUES = {"Temperature": -100, "CoolPowerPerc": 20}


async def _send(writer: asyncio.StreamWriter, message: Message) -> None:
    writer.write(json.dumps(message).encode() + b"\r\n")
    await writer.drain()


async def _serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        await _send(writer, {"Event": "Version", "firmware_ver_string": "simulated"})
        while line := await reader.readline():
            request = json.loads(line)
            method = request.get("method")
            reply = {"jsonrpc": "2.0", "id": request.get("id"), "method": method, "code": 0}
            if method == "get_control_value":
                params = request.get("params")
                if params in (["Temperature"], ["CoolPowerPerc"]):
                    name = params[0]
                    reply["result"] = {"name": name, "value": CONTROL_VALUES[name]}
                else:
                    reply.update(code=103, error="Controllo non disponibile nel simulatore")
            elif method in RESULTS:
                reply["result"] = RESULTS[method]
            elif method == "get_plan" and request.get("params") == [PLAN_ID]:
                reply["result"] = PLAN
            elif method == "get_plan":
                reply.update(code=1, error="Piano simulato inesistente")
            else:
                reply.update(code=103, error="Metodo non disponibile nel simulatore")
            await _send(writer, reply)
            if method == "test_connection":
                await _send(writer, {"Event": "SimulatedStatus", "state": "idle"})
    except (OSError, ValueError):
        pass
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except OSError:
            pass


@asynccontextmanager
async def simulator(*, peer_host: str | None = None) -> AsyncIterator[tuple[str, int]]:
    host = "127.0.0.1"

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if peer_host is not None and writer.get_extra_info("peername")[0] != peer_host:
            writer.close()
            await writer.wait_closed()
            return
        await _serve(reader, writer)

    server = await asyncio.start_server(serve, host, 0, limit=MAX_FRAME_BYTES)
    async with server:
        yield host, server.sockets[0].getsockname()[1]
