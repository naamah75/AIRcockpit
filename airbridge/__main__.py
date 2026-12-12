"""Windows-friendly CLI for ASIAIR Phase 1 diagnostics."""

import argparse
import asyncio
import ipaddress
import json
import logging
import math
import sys
from collections.abc import Awaitable, Callable
from contextlib import AbstractContextManager, nullcontext
from datetime import UTC, datetime
from pathlib import Path
from typing import TextIO

from .client import ASIAIRClient, AuthenticationRequired, Message, ProtocolError, RemoteError
from .simulator import simulator


def _positive_seconds(value: str) -> float:
    seconds = float(value)
    if not math.isfinite(seconds) or seconds <= 0:
        raise argparse.ArgumentTypeError("Indica un numero finito di secondi maggiore di zero")
    return seconds


def _tcp_port(value: str) -> int:
    port = int(value)
    if port not in range(1, 65536):
        raise argparse.ArgumentTypeError("Indica una porta TCP tra 1 e 65535")
    return port


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="AIRbridge — diagnostica ASIAIR in sola lettura")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--host", type=ipaddress.ip_address, help="Indirizzo IP del proprio ASIAIR")
    source.add_argument("--simulate", action="store_true", help="Usa dati simulati su loopback")
    parser.add_argument("--port", type=_tcp_port, metavar="PORTA", default=4700)
    parser.add_argument("--timeout", type=_positive_seconds, default=5, metavar="SECONDI")
    parser.add_argument("--output", type=Path, help="Salva il risultato in un nuovo file JSON o JSONL")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("probe", help="Verifica connessione e disponibilità delle letture")
    commands.add_parser("status", help="Legge lo stato della sessione")
    commands.add_parser("telemetry", help="Legge temperatura, cooler, EAF, alimentazione e spazio disco")
    commands.add_parser("plans", help="Elenca i piani salvati")
    plan = commands.add_parser("plan", help="Legge un piano per ID")
    plan.add_argument("id", type=int)
    commands.add_parser("enabled-plan", help="Legge il piano abilitato")
    watch = commands.add_parser("watch", help="Registra gli eventi nativi in JSONL")
    watch.add_argument("--seconds", type=_positive_seconds, default=30)
    args = parser.parse_args()
    if args.command == "plan" and args.id < 0:
        parser.error("L'ID del piano deve essere un intero non negativo")
    return args


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _write(stream: TextIO, message: Message, *, indent: int | None = None) -> None:
    print(json.dumps(message, indent=indent, allow_nan=False), file=stream, flush=True)


async def _read_responses(
    reads: tuple[tuple[str, Callable[[], Awaitable[Message]]], ...],
) -> tuple[dict[str, str], dict[str, Message]]:
    responses: dict[str, Message] = {}
    capabilities: dict[str, str] = {}
    for name, read in reads:
        try:
            responses[name] = await read()
            capabilities[name] = "responded"
        except RemoteError as exc:
            responses[name] = exc.response
            capabilities[name] = "method_unavailable" if exc.method_unavailable else "rejected"
    return capabilities, responses


async def _probe(client: ASIAIRClient) -> Message:
    connection = await client.test_connection()
    capabilities, responses = await _read_responses((
        ("pi_get_info", client.system_info),
        ("get_app_state", client.status),
        ("list_plan", client.plans),
        ("get_enabled_plan", client.enabled_plan),
    ))
    version = client.version_event or {}
    firmware = version.get("firmware_ver_string")
    return {
        "capabilities": capabilities,
        "firmware": firmware if isinstance(firmware, str) and firmware else None,
        "version_event": client.version_event,
        "responses": {"test_connection": connection, **responses},
    }


async def _snapshot(args: argparse.Namespace, client: ASIAIRClient) -> Message:
    match args.command:
        case "probe":
            return await _probe(client)
        case "status":
            return {"response": await client.status()}
        case "telemetry":
            capabilities, responses = await _read_responses((
                ("camera_temperature", client.camera_temperature),
                ("cooler_power", client.cooler_power),
                ("focuser", client.focuser_info),
                ("power_supply", client.power_supply),
                ("disk_volume", client.disk_volume),
            ))
            return {"capabilities": capabilities, "responses": responses}
        case "plans":
            return {"response": await client.plans()}
        case "plan":
            return {"response": await client.plan(args.id)}
        case "enabled-plan":
            return {"response": await client.enabled_plan()}
    raise AssertionError(f"Comando non gestito: {args.command}")


def _destination(path: Path | None) -> AbstractContextManager[TextIO]:
    if path is None:
        return nullcontext(sys.stdout)
    path.parent.mkdir(parents=True, exist_ok=True)
    return path.open("x", encoding="utf-8", newline="\n")


async def _watch(args: argparse.Namespace, host: str, port: int, mode: str) -> None:
    with _destination(args.output) as stream:
        def record(event: Message) -> None:
            _write(stream, {"timestamp": _now(), "mode": mode, "kind": "event", "event": event})

        async with ASIAIRClient.connect(host, port, args.timeout, record) as client:
            await client.test_connection()
            _write(stream, {"timestamp": _now(), "mode": mode, "kind": "connected"})
            await client.watch(args.seconds)
            _write(stream, {"timestamp": _now(), "mode": mode, "kind": "completed"})


async def _run(args: argparse.Namespace) -> None:
    mode = "simulation" if args.simulate else "device"
    endpoint = simulator() if args.simulate else nullcontext((str(args.host), args.port))
    async with endpoint as (host, port):
        if args.command == "watch":
            await _watch(args, host, port, mode)
            return
        async with ASIAIRClient.connect(host, port, args.timeout) as client:
            data = await _snapshot(args, client)
        with _destination(args.output) as stream:
            _write(stream, {"timestamp": _now(), "mode": mode, **data}, indent=2)


def main() -> int:
    args = _arguments()
    logging.basicConfig(level=logging.WARNING, format="%(message)s")
    try:
        asyncio.run(_run(args))
    except (OSError, ProtocolError, ValueError) as exc:
        failure = {"timestamp": _now(), "event": type(exc).__name__, "message": str(exc)}
        if isinstance(exc, RemoteError):
            failure.update(method=exc.method, code=exc.code)
        logging.error(json.dumps(failure))
        return 3 if isinstance(exc, AuthenticationRequired) else 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
