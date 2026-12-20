"""AIRcockpit settings through a local page and fixed administrative SSH commands."""

import argparse
import json
import re
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import NamedTemporaryFile

from . import telescopius

ASSETS = Path(__file__).with_name("dashboard_ui")
SETTINGS_HOST = "127.0.0.1:3003"
FILES = {
    "/i18n.js": ("i18n.js", "text/javascript"),
    "/": ("settings.html", "text/html"),
    "/settings.js": ("settings.js", "text/javascript"),
    "/style.css": ("style.css", "text/css"),
}
MAX_REQUEST_BYTES = 1024


def validate_key(value: str) -> str:
    key = value.strip()
    if not re.fullmatch(r"[!-~]{1,256}", key):
        raise ValueError("Inserisci una chiave Telescopius valida, senza spazi.")
    return key


def save_key(destination: Path, value: str) -> None:
    key = validate_key(value)
    temporary = None
    try:
        with NamedTemporaryFile(dir=destination.parent, mode="w", encoding="ascii", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(key + "\n")
        temporary.replace(destination)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def handler_for(configured, store) -> type[BaseHTTPRequestHandler]:
    class SettingsHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.headers.get("Host") != SETTINGS_HOST:
                self.send_error(403)
            elif self.path == "/api/settings":
                try:
                    self._json({"service": "aircockpit-settings", "configured": configured()})
                except (OSError, RuntimeError):
                    self._json({"error": "Impossibile leggere la configurazione su Ubuntu via SSH."}, 502)
            elif self.path in FILES:
                name, mime = FILES[self.path]
                self._send((ASSETS / name).read_bytes(), mime, 200)
            else:
                self.send_error(404)

        def do_POST(self) -> None:
            if self.headers.get("Host") != SETTINGS_HOST or self.headers.get("Origin") != f"http://{SETTINGS_HOST}":
                self.send_error(403)
                return
            if self.path != "/api/settings":
                self.send_error(404)
                return
            if self.headers.get_content_type() != "application/json":
                self.send_error(415)
                return
            length = self.headers.get("Content-Length", "")
            if not length.isascii() or not length.isdecimal() or len(length) > 4 or not 1 <= int(length) <= MAX_REQUEST_BYTES:
                self.send_error(413)
                return
            try:
                body = json.loads(self.rfile.read(int(length)))
                if not isinstance(body, dict) or not isinstance(body.get("key"), str):
                    raise ValueError
                store(validate_key(body["key"]))
            except (ValueError, RecursionError):
                self._json({"error": "Inserisci una chiave Telescopius valida, senza spazi."}, 400)
            except (OSError, RuntimeError):
                self._json({"error": "Impossibile salvare la configurazione su Ubuntu via SSH."}, 502)
            else:
                self._json({"service": "aircockpit-settings", "configured": True})

        def _json(self, data: dict, status: int = 200) -> None:
            self._send(json.dumps(data).encode(), "application/json", status)

        def _send(self, payload: bytes, mime: str, status: int) -> None:
            self.send_response(status)
            self.send_header("Content-Type", f"{mime}; charset=utf-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format: str, *args: object) -> None:
            pass

    return SettingsHandler


class SettingsServer(ThreadingHTTPServer):
    def get_request(self):
        connection, address = super().get_request()
        connection.settimeout(8)
        return connection, address


def _ssh_settings(target: str, identity: Path | None, key: str | None = None) -> bool:
    command = ["ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes", "-o", "ConnectTimeout=5"]
    if identity is not None:
        command.extend(["-i", str(identity)])
    command.extend(["--", target, "docker", "exec", "-i", "airbridge-dashboard",
                    "python", "-m", "airbridge.settings_admin", "--read" if key is None else "--write"])
    try:
        reply = subprocess.run(
            command, input=key or "", text=True, capture_output=True, timeout=10, check=True,
        )
    except subprocess.SubprocessError:
        raise RuntimeError("Comando SSH delle impostazioni non riuscito.") from None
    status = reply.stdout.strip()
    if status not in {"configured", "empty"}:
        raise RuntimeError("Risposta SSH delle impostazioni non riconosciuta.")
    return status == "configured"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--read", action="store_true")
    mode.add_argument("--write", action="store_true")
    mode.add_argument("--ssh-target")
    parser.add_argument("--identity", type=Path)
    args = parser.parse_args()
    if args.ssh_target:
        if not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_-]*@[A-Za-z0-9][A-Za-z0-9.-]*", args.ssh_target):
            parser.error("Indirizzo SSH non valido. Usa utente@server.")
        handler = handler_for(
            lambda: _ssh_settings(args.ssh_target, args.identity),
            lambda key: _ssh_settings(args.ssh_target, args.identity, key),
        )
        with SettingsServer(("127.0.0.1", 3003), handler) as server:
            server.serve_forever()
        return
    path = telescopius.api_key_file()
    if path is None:
        parser.error("Il servizio non ha una directory per le impostazioni.")
    try:
        if args.write:
            raw = sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1)
            if len(raw) > MAX_REQUEST_BYTES:
                raise ValueError
            save_key(path, raw.decode("ascii"))
        print("configured" if telescopius.api_key() else "empty")
    except (OSError, ValueError):
        parser.exit(1, "Impossibile accedere alle impostazioni Telescopius.\n")


if __name__ == "__main__":
    main()
