"""Fetch just the native JPEG of the last completed ASIAIR exposure."""

import asyncio
import json
import struct
import threading
import time
from pathlib import PurePosixPath
from typing import Any

from .frames import current

MAGIC = b"\x03\xc3\x00\x02\x00\x50"
MAX_JPEG_TRANSFER = 8 * 1024 * 1024
JPEG_TIMEOUT_SECONDS = 90
IMAGE_ROOTS = {"Autorun", "Plan", "Preview", "Live"}


def image_path(value: Any) -> str | None:
    if not isinstance(value, str) or not 1 <= len(value) <= 1024 or any(ord(char) < 32 for char in value):
        return None
    path = PurePosixPath(value)
    parts = path.parts
    valid_root = (
        parts[:3] == ("/", "boot", "Image")
        or parts[:3] in {("/", "mnt", "udisk"), ("/", "mnt", "sdcard")}
        or (bool(parts) and parts[0] in IMAGE_ROOTS)
    )
    if not valid_root or not IMAGE_ROOTS.intersection(parts[:-1]) or ".." in parts or "\\" in value:
        return None
    return str(path) if path.suffix.lower() in {".fit", ".fits"} else None


async def _frame(reader: asyncio.StreamReader, limit: int) -> bytes:
    header = await reader.readexactly(80)
    if header[:6] != MAGIC:
        raise ValueError("Header binario ASIAIR sconosciuto")
    length = struct.unpack_from(">I", header, 6)[0]
    if length > limit:
        raise ValueError("Anteprima oltre il limite")
    return await reader.readexactly(length)


async def read_preview(host: str, port: int, path: str, timeout: float) -> bytes:
    reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
    try:
        async with asyncio.timeout(timeout):
            writer.write(b'{"id":1,"method":"test_connection"}\r\n')
            await writer.drain()
            handshake = await _frame(reader, 32 * 1024)
            if handshake.lstrip().startswith(b"{"):
                result = json.loads(handshake)
                if result.get("error") or result.get("code", 0) != 0:
                    raise ValueError("Canale immagini non disponibile")
        # A slow image transfer should not consume the connection/handshake budget.
        async with asyncio.timeout(max(timeout, JPEG_TIMEOUT_SECONDS)):
            request = {"id": 2, "method": "get_img_file_in_jpg", "params": [path]}
            writer.write((json.dumps(request) + "\r\n").encode())
            await writer.drain()
            payload = await _frame(reader, MAX_JPEG_TRANSFER)
            start = payload.find(b"\xff\xd8\xff")
            end = payload.rfind(b"\xff\xd9")
            if start < 0 or end < start + 3:
                raise ValueError("Nessuna anteprima JPEG ricevuta")
            return payload[start:end + 2]
    finally:
        writer.close()


class Preview:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.pending: tuple[str, float] | None = None
        self.requested: str | None = None
        self.image: tuple[bytes, dict[str, Any]] | None = None
        self.status = "waiting"

    def saved(self, path: str, stamp: float) -> None:
        with self.lock:
            if path != self.requested:
                self.requested = path
                self.pending = (path, stamp)
                self.wake.set()

    def monitor(self, host: str, timeout: float, stop: threading.Event, native=False) -> None:
        while not stop.is_set():
            if not self.wake.wait(1):
                continue
            with self.lock:
                pending, self.pending = self.pending, None
                self.wake.clear()
            if pending is None:
                continue
            path, stamp = pending
            if native:
                try:
                    payload, mime = asyncio.run(current(host, timeout))
                except (OSError, EOFError, ValueError):
                    if stop.is_set():
                        return
                else:
                    # The current frame has no confirmed association with the saved FITS.
                    with self.lock:
                        self.image = (payload, {"filename": "Fotogramma corrente · 4800",
                                               "at": stamp, "received_at": time.time(), "mime": mime})
                        self.status = "ok"
                    continue
            try:
                payload = asyncio.run(read_preview(host, 4801, path, timeout))
            except (OSError, EOFError, ValueError):
                with self.lock:
                    self.status = "unavailable"
                if stop.wait(15):
                    return
                continue
            with self.lock:
                self.image = (payload, {"filename": PurePosixPath(path).name, "at": stamp, "received_at": time.time()})
                self.status = "ok"
