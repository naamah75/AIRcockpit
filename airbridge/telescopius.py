"""Read-only Telescopius catalogue and observing lists (REST API v2.3)."""

import json
import os
import re
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .planner import MAX_TARGETS, target

BASE = "https://api.telescopius.com/v2.3"
MAX_RESPONSE_BYTES = 2 * 1024 * 1024


class TelescopiusError(Exception):
    pass


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def api_key_file() -> Path | None:
    location = os.environ.get("TELESCOPIUS_API_KEY_FILE")
    return Path(location) if location else None


def api_key() -> str:
    if (location := api_key_file()) is not None:
        try:
            return location.read_text(encoding="ascii").strip()
        except FileNotFoundError:
            pass
    return os.environ.get("TELESCOPIUS_API_KEY", "").strip()


def _get(path: str) -> dict:
    try:
        key = api_key()
    except (OSError, UnicodeError):
        raise TelescopiusError("Impossibile leggere la chiave Telescopius dalle impostazioni.") from None
    if not key:
        raise TelescopiusError("Configura la chiave in Impostazioni oppure tramite TELESCOPIUS_API_KEY.")
    request = Request(f"{BASE}{path}", headers={
        "Authorization": f"Key {key}", "Accept": "application/json", "User-Agent": "AIRcockpit",
    })
    try:
        with build_opener(_NoRedirect()).open(request, timeout=8) as response:
            body = response.read(MAX_RESPONSE_BYTES + 1)
        if len(body) > MAX_RESPONSE_BYTES:
            raise TelescopiusError("La risposta Telescopius supera il limite di importazione")
        result = json.loads(body)
        if not isinstance(result, dict):
            raise ValueError
        return result
    except HTTPError as exc:
        exc.close()
        raise TelescopiusError(f"Telescopius ha restituito HTTP {exc.code}") from None
    except (URLError, OSError):
        raise TelescopiusError("Telescopius non raggiungibile") from None
    except (ValueError, RecursionError):
        raise TelescopiusError("Risposta Telescopius non leggibile") from None


def _targets(data: dict, key: str, *, is_search: bool) -> list[dict]:
    items = data.get(key)
    if not isinstance(items, list):
        raise TelescopiusError("Formato Telescopius non riconosciuto")
    if len(items) > MAX_TARGETS:
        raise TelescopiusError(f"La risposta supera {MAX_TARGETS} target")
    targets = []
    try:
        for item in items:
            if is_search:
                obj = item["object"]
                name = obj.get("main_id") or obj["main_name"]
                targets.append(target(name, obj["ra"], obj["dec"]))
            else:
                name = item.get("name") or item["object_id"]
                targets.append(target(name, item["ra_hr"], item["dec"], item.get("position_angle_east")))
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        raise TelescopiusError("Un target Telescopius non contiene coordinate di catalogo utilizzabili") from None
    return targets


def search(name: str) -> list[dict]:
    name = name.strip()
    if not 1 <= len(name) <= 120:
        raise ValueError("Inserisci da 1 a 120 caratteri per cercare un oggetto")
    query = urlencode({"name": name, "types": "DEEP_SKY_OBJECT", "results_per_page": 12})
    data = _get(f"/targets/search?{query}")
    return _targets(data, "page_results" if "page_results" in data else "objects", is_search=True)


def observing_list(list_id: str) -> list[dict]:
    list_id = list_id.strip()
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", list_id):
        raise ValueError("Inserisci l’ID della lista Telescopius")
    return _targets(_get(f"/target-lists/{list_id}"), "targets", is_search=False)
