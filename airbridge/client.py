"""Async read-only ASIAIR imaging RPC client."""

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from itertools import count
from typing import Any

Message = dict[str, Any]
MAX_FRAME_BYTES = 4 * 1024 * 1024
HEARTBEAT_SECONDS = 5
LOG = logging.getLogger(__name__)


class ProtocolError(Exception):
    """The connection ended or returned an invalid protocol frame."""


class AuthenticationRequired(ProtocolError):
    """The firmware requested authentication."""


class RemoteError(ProtocolError):
    def __init__(self, method: str, response: Message):
        self.method = method
        self.response = response
        self.code = response.get("code")
        error = response.get("error")
        if isinstance(error, dict) and not self.code:
            self.code = error.get("code")
        super().__init__(f"{method}: ASIAIR ha rifiutato la richiesta (codice {self.code})")

    @property
    def method_unavailable(self) -> bool:
        return self.code in (103, -32601)


def _reject_constant(value: str) -> None:
    raise ValueError(f"Costante JSON non valida ({value})")


class ASIAIRClient:
    """One diagnostic connection. Requests run sequentially, even across callers."""

    def __init__(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
        timeout: float,
        on_event: Callable[[Message], None] | None,
    ):
        self._reader = reader
        self._writer = writer
        self._timeout = timeout
        self._on_event = on_event
        self._lock = asyncio.Lock()
        self._ids = count(1)
        self.version_event: Message | None = None

    @classmethod
    @asynccontextmanager
    async def connect(
        cls,
        host: str,
        port: int = 4700,
        timeout: float = 5,
        on_event: Callable[[Message], None] | None = None,
    ) -> AsyncIterator["ASIAIRClient"]:
        try:
            async with asyncio.timeout(timeout):
                reader, writer = await asyncio.open_connection(host, port, limit=MAX_FRAME_BYTES)
        except TimeoutError as exc:
            raise ProtocolError("Timeout di connessione TCP") from exc
        client = cls(reader, writer, timeout, on_event)
        try:
            await client._check_authentication()
            yield client
        finally:
            writer.close()
            try:
                async with asyncio.timeout(timeout):
                    await writer.wait_closed()
            except (OSError, TimeoutError):
                LOG.debug("Chiusura TCP incompleta")

    async def _check_authentication(self) -> None:
        try:
            reply = await self._request("get_verify_str", [])
        except RemoteError as exc:
            if not exc.method_unavailable:
                raise
            await self._check_legacy_verification()
            return
        challenge = reply["result"]
        if isinstance(challenge, dict):
            challenge = challenge.get("str")
        if isinstance(challenge, str) and challenge.strip():
            raise AuthenticationRequired(
                "Il firmware richiede autenticazione. Serve un accesso approvato da ZWO."
            )
        raise ProtocolError("Risposta alla verifica dell'autenticazione non riconosciuta")

    async def _check_legacy_verification(self) -> None:
        try:
            reply = await self._request("pi_is_verified")
        except RemoteError as exc:
            if exc.method_unavailable:
                return
            raise
        verified = reply["result"]
        if verified is False or (type(verified) is int and verified == 0):
            raise AuthenticationRequired("ASIAIR segnala che la connessione non è verificata.")
        if verified is not True and not (type(verified) is int and verified == 1):
            raise ProtocolError("Stato di verifica ASIAIR non riconosciuto")

    async def test_connection(self) -> Message:
        return await self._request("test_connection")

    async def system_info(self) -> Message:
        return await self._request("pi_get_info")

    async def mount_info(self) -> Message:
        return await self._request("scope_get_info")

    async def guide_gain(self) -> Message:
        return await self._request("get_gain")

    async def guide_binning(self) -> Message:
        return await self._request("get_camera_binning")

    async def guide_exposure(self) -> Message:
        return await self._request("get_exposure")

    async def guide_equipment(self) -> Message:
        return await self._request("get_connected")

    async def guide_sensor(self) -> Message:
        return await self._request("get_camera_info")

    async def guide_status(self) -> Message:
        return await self._request("get_app_state")

    async def guide_settings(self) -> Message:
        return await self._request("get_setting")

    async def camera_temperature(self) -> Message:
        return await self._request("get_control_value", ["Temperature"])

    async def cooler_power(self) -> Message:
        return await self._request("get_control_value", ["CoolPowerPerc"])

    async def focuser_info(self) -> Message:
        return await self._request("get_focuser_info")

    async def power_supply(self) -> Message:
        return await self._request("get_power_supply")

    async def disk_volume(self) -> Message:
        return await self._request("get_disk_volume")

    async def status(self) -> Message:
        return await self._request("get_app_state")

    async def plans(self) -> Message:
        return await self._request("list_plan")

    async def plan(self, plan_id: int) -> Message:
        if type(plan_id) is not int or plan_id < 0:
            raise ValueError("L'ID del piano deve essere un intero non negativo")
        return await self._request("get_plan", [plan_id])

    async def enabled_plan(self) -> Message:
        return await self._request("get_enabled_plan")

    async def _request(self, method: str, params: list[int | str] | None = None) -> Message:
        async with self._lock:
            try:
                async with asyncio.timeout(self._timeout):
                    return await self._exchange(method, params)
            except TimeoutError as exc:
                raise ProtocolError(f"Timeout in attesa della risposta a {method}") from exc

    async def _exchange(self, method: str, params: list[int | str] | None) -> Message:
        request_id = next(self._ids)
        request: Message = {"id": request_id, "method": method}
        if params is not None:
            request["params"] = params
        self._writer.write((json.dumps(request, separators=(",", ":")) + "\r\n").encode())
        await self._writer.drain()
        while True:
            reply = await self._read_frame()
            if reply is None or type(reply.get("id")) is not int or reply["id"] != request_id:
                continue
            if reply.get("method", method) != method:
                raise ProtocolError(f"Metodo inatteso nella risposta a {method}")
            if reply.get("code", 0) != 0 or reply.get("error") is not None:
                raise RemoteError(method, reply)
            if "result" not in reply:
                raise ProtocolError(f"Risposta senza result per {method}")
            return reply

    async def _read_frame(self) -> Message | None:
        try:
            raw = await self._reader.readuntil(b"\n")
        except asyncio.IncompleteReadError as exc:
            detail = " dopo un frame incompleto" if exc.partial else ""
            raise ProtocolError(f"Connessione chiusa dall'ASIAIR{detail}") from exc
        except asyncio.LimitOverrunError as exc:
            raise ProtocolError("Frame ASIAIR oltre il limite di 4 MiB") from exc
        if not raw.strip():
            return None
        try:
            message = json.loads(raw.decode("utf-8"), parse_constant=_reject_constant)
        except (ValueError, RecursionError) as exc:
            raise ProtocolError("Frame ASIAIR con JSON non valido") from exc
        if not isinstance(message, dict):
            raise ProtocolError("Frame ASIAIR privo di oggetto JSON")
        if message.get("id") is None:
            kind = message.get("Event") or message.get("method")
            if kind == "Version":
                self.version_event = message
            if isinstance(kind, str) and self._on_event is not None:
                self._on_event(message)
        return message

    async def watch(self, seconds: float) -> None:
        """Read native events on this connection and keep it alive with test_connection."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + seconds
        heartbeat = loop.time() + HEARTBEAT_SECONDS
        while loop.time() < deadline:
            async with self._lock:
                try:
                    async with asyncio.timeout_at(min(deadline, heartbeat)):
                        await self._read_frame()
                except TimeoutError:
                    pass
            if heartbeat <= loop.time() < deadline:
                await self.test_connection()
                heartbeat = loop.time() + HEARTBEAT_SECONDS
