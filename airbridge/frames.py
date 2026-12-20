"""Optional image readers. No camera selection, exposure or guiding commands."""
import asyncio
import io
import struct
import threading
import time
import zipfile
import zlib

MAX_BYTES = 16 * 1024 * 1024


def _chunk(kind, data):
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


def _gray_png(raw, w, h):
    rows = b"".join(b"\0" + raw[i:i+w] for i in range(0, len(raw), w))
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 0, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", zlib.compress(rows, 1)) + _chunk(b"IEND", b"")


def decode(payload, w, h, dtype):
    if payload.startswith(b"PK\x03\x04") and not (dtype == 2 and len(payload) == w*h):
        try:
            with zipfile.ZipFile(io.BytesIO(payload)) as archive:
                files = archive.infolist()
                if len(files) != 1 or files[0].file_size > MAX_BYTES or files[0].compress_type not in (0, 8):
                    raise ValueError("Archivio immagine non supportato")
                payload = archive.read(files[0])
        except (RuntimeError, zipfile.BadZipFile, zlib.error, EOFError) as exc:
            raise ValueError("Archivio immagine non valido") from exc
    if dtype == 2 and 0 < w <= 8192 and 0 < h <= 8192 and len(payload) == w*h:
        return _gray_png(payload, w, h), "image/png"
    if payload.startswith(b"\xff\xd8\xff") and payload.endswith(b"\xff\xd9"):
        return payload, "image/jpeg"
    if payload.startswith(b"\x89PNG\r\n\x1a\n") and payload.endswith(b"IEND\xaeB\x60\x82"):
        return payload, "image/png"
    raise ValueError("Formato anteprima non riconosciuto")


async def receive(reader, limit=MAX_BYTES):
    for _ in range(40):
        head = await reader.readexactly(80)
        size = int.from_bytes(head[6:10], "big")
        if head[:2] != b"\x03\xc3" or size > limit:
            raise ValueError("Frame non valido")
        w, h = struct.unpack_from(">HH", head, 16)
        payload = await reader.readexactly(size)
        if head[15] == 0 and not w and not h and payload == b"there is no image now":
            # Mini 3.1 returns a terminal reply, not an intermediate heartbeat.
            raise ValueError("Nessuna immagine corrente sul Mini")
        if head[15] == 1 or (not w and size in (0, 4, 21)):
            continue
        return decode(payload, w, h, head[14])
    raise ValueError("Immagine assente")


async def current(host, timeout, port=4800):
    reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), timeout)
    try:
        async with asyncio.timeout(max(90, timeout)):
            writer.write(b'{"id":0,"method":"get_current_img"}\r\n')
            await writer.drain()
            frame = asyncio.create_task(receive(reader))
            try:
                while not (await asyncio.wait([frame], timeout=4))[0]:
                    writer.write(b'{"id":1,"method":"test_connection"}\r\n')
                    await writer.drain()
                return frame.result()
            finally:
                frame.cancel()
                await asyncio.gather(frame, return_exceptions=True)
    finally:
        writer.close()


class GuidePreview:
    def __init__(self):
        self.lock = threading.Lock()
        self.image = None
        self.status = "disabled"

    async def stream(self, host, active, port=4500):
        reader, writer = await asyncio.wait_for(asyncio.open_connection(host, port), 5)
        try:
            if not active():
                return
            # Subscribe on this socket only. Closing it ends our subscription.
            writer.write(b'{"id":2,"method":"begin_streaming"}\r\n')
            await writer.drain()
            last = None
            while active():
                data, mime = await asyncio.wait_for(receive(reader, 2 * 1024 * 1024), 15)
                now = time.time()
                if active() and (last is None or now - last >= 2):
                    with self.lock:
                        self.image = (data, {"mime": mime, "received_at": now})
                        self.status = "ok"
                    last = now
        finally:
            writer.close()

    def monitor(self, host, telemetry, stop):
        def active():
            with telemetry.lock:
                return bool(not stop.is_set() and telemetry.guide_window and telemetry.guide
                            and time.time() - telemetry.guide["at"] < 20)

        while not stop.is_set():
            if not active():
                self.status = "waiting"
                stop.wait(2)
                continue
            try:
                self.status = "connecting"
                asyncio.run(self.stream(host, active))
            except (OSError, EOFError, ValueError):
                self.status = "unavailable"
                stop.wait(30)
