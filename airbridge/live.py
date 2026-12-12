"""ASIAIR push telemetry, with an optional read-only keepalive."""

import asyncio
import json
from collections.abc import Callable, Collection

from .client import HEARTBEAT_SECONDS, MAX_FRAME_BYTES, Message
from .telemetry import EVENTS


async def listen(
    host: str,
    port: int,
    timeout: float,
    on_event: Callable[[Message], None],
    on_connect: Callable[[], None] = lambda: None,
    *,
    on_contact: Callable[[], None] = lambda: None,
    heartbeat: float | None = HEARTBEAT_SECONDS,
    event_names: Collection[str] = EVENTS,
) -> None:
    loop = asyncio.get_running_loop()
    async with asyncio.timeout(timeout):
        reader, writer = await asyncio.open_connection(host, port, limit=MAX_FRAME_BYTES)
    try:
        on_connect()
        next_heartbeat = loop.time() + heartbeat if heartbeat is not None else float("inf")
        idle_timeout = max(timeout, 2 * heartbeat) if heartbeat is not None else max(timeout, 60)
        deadline = loop.time() + idle_timeout
        request_id = 1
        last_reply_id = 0
        while loop.time() < deadline:
            if heartbeat is not None and loop.time() >= next_heartbeat:
                payload = {"id": request_id, "method": "test_connection"}
                writer.write((json.dumps(payload) + "\r\n").encode())
                async with asyncio.timeout_at(deadline):
                    await writer.drain()
                request_id += 1
                next_heartbeat = loop.time() + heartbeat
            try:
                async with asyncio.timeout_at(min(deadline, next_heartbeat)):
                    line = await reader.readline()
            except TimeoutError:
                continue
            if not line:
                return
            try:
                message = json.loads(line.decode("utf-8"))
            except (ValueError, RecursionError):
                continue
            if isinstance(message, dict):
                deadline = loop.time() + idle_timeout
                kind = message.get("Event")
                supported_event = isinstance(kind, str) and kind in event_names
                reply_id = message.get("id")
                heartbeat_reply = (
                    kind is None and type(reply_id) is int and last_reply_id < reply_id < request_id
                    and ("result" in message or "code" in message or "error" in message)
                )
                if heartbeat_reply:
                    last_reply_id = reply_id
                if supported_event or kind == "Version" or heartbeat_reply:
                    on_contact()
                if supported_event:
                    on_event(message)
    finally:
        writer.close()
        try:
            async with asyncio.timeout(timeout):
                await writer.wait_closed()
        except (OSError, TimeoutError):
            pass
