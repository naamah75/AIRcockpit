"""Import target coordinates into an AIRcockpit draft."""

import csv
import io
import math
import re
from typing import Any

MAX_IMPORT_BYTES = 256 * 1024
MAX_TARGETS = 250
_SEXAGESIMAL = re.compile(
    r"""([+-]?\d+)(?:\s*[:h°]\s*|\s+)(\d+)(?:\s*[:m']\s*|\s+)(\d+(?:[.,]\d+)?)[s"]?"""
)
_SYMBOLS = str.maketrans({"º": "°", "−": "-", "’": "'", "′": "'", "″": '"', "”": '"'})


def target(name: str, ra: float, dec: float, angle: float | None = None) -> dict[str, Any]:
    if not name.strip():
        raise ValueError("Il target deve avere un nome")
    if not 0 <= ra < 24 or not -90 <= dec <= 90:
        raise ValueError("RA fuori da [0, 24) ore o DEC fuori da [-90, 90] gradi")
    if angle is not None and not math.isfinite(angle):
        raise ValueError("Angolo di posizione non valido")
    return {
        "name": name.strip(), "ra_hours": ra, "dec_deg": dec,
        "position_angle_east_deg": angle, "sequences": [],
    }


def _coordinate(value: str, axis: str, decimal_ra: str = "") -> float:
    value = value.strip().lower().replace("hr", "h").translate(_SYMBOLS)
    if (match := _SEXAGESIMAL.fullmatch(value)):
        if (axis == "RA" and "°" in value) or (axis == "DEC" and "h" in value):
            raise ValueError(f"{axis} con unità incompatibile")
        major, minute, seconds = match.groups()
        minutes, seconds_float = int(minute), float(seconds.replace(",", "."))
        if minutes >= 60 or seconds_float >= 60:
            raise ValueError(f"{axis} con minuti o secondi fuori intervallo")
        magnitude = abs(int(major)) + minutes / 60 + seconds_float / 3600
        return -magnitude if major.startswith("-") else magnitude
    degree_suffix = value.endswith("°")
    hour_suffix = value.endswith("h")
    try:
        number = float(value.rstrip("°h").strip().replace(",", "."))
    except ValueError:
        raise ValueError(f"{axis} non riconosciuta") from None
    if axis == "DEC":
        if hour_suffix:
            raise ValueError("DEC con unità incompatibile")
        return number
    if degree_suffix:
        return number / 15
    if hour_suffix or decimal_ra == "hours":
        return number
    if decimal_ra == "degrees":
        return number / 15
    raise ValueError("Indica l’unità della RA decimale")


def parse_asiair_share(data: bytes) -> dict[str, Any]:
    reader = csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""), skipinitialspace=True, strict=True)
    plan_name = ""
    targets = []
    try:
        headers = [value.strip().casefold() for value in next(reader, [])]
        if headers != ["plan", "ra", "dec", "angle"]:
            raise ValueError("Incolla il testo completo di Plan → Share, inclusa l’intestazione.")
        for values in reader:
            if not any(value.strip() for value in values):
                continue
            if len(values) not in (3, 4):
                raise ValueError(f"Riga {reader.line_num} ASIAIR con numero di colonne errato.")
            if len(targets) >= MAX_TARGETS:
                raise ValueError(f"Il piano supera {MAX_TARGETS} target.")
            first, separator, second = values[0].partition("|")
            name, target_name = first.strip(), second.strip() if separator else first.strip()
            if not 1 <= len(name) <= 160 or not 1 <= len(target_name) <= 160:
                raise ValueError(f"Riga {reader.line_num} con nome del piano o del target non valido.")
            if plan_name and name != plan_name:
                raise ValueError("Incolla un piano ASIAIR alla volta.")
            plan_name = name
            try:
                ra = _coordinate(values[1], "RA")
                dec = _coordinate(values[2], "DEC")
                angle_text = values[3].strip().rstrip("°º") if len(values) == 4 else ""
                angle = float(angle_text.replace(",", ".")) if angle_text else None
                if angle is not None and not math.isfinite(angle):
                    raise ValueError("Angolo ASIAIR non valido.")
                item = target(target_name, ra, dec)
            except ValueError as exc:
                raise ValueError(f"Riga {reader.line_num}: {exc}") from exc
            item.update(coordinate_epoch="unspecified", asiair_angle_deg=angle)
            targets.append(item)
    except csv.Error as exc:
        raise ValueError(f"Testo ASIAIR non leggibile alla riga {reader.line_num}.") from exc
    if not targets:
        raise ValueError("Il testo condiviso non contiene target.")
    return {"name": plan_name, "targets": targets}


def import_csv(data: bytes, *, j2000: bool = False, decimal_ra: str = "") -> list[dict[str, Any]]:
    source = data.decode("utf-8-sig")
    try:
        dialect = csv.Sniffer().sniff(source.splitlines()[0], delimiters=",;\t")
        reader = csv.reader(io.StringIO(source, newline=""), dialect, strict=True)
        headers = [header.strip().casefold() for header in next(reader)]
        if len(set(headers)) != len(headers):
            raise ValueError("Il CSV ha intestazioni duplicate")
        coordinates = ("right ascension (j2000)", "declination (j2000)")
        if not all(column in headers for column in coordinates):
            coordinates = ("ra", "dec")
            if not all(column in headers for column in coordinates):
                raise ValueError("Servono le colonne RA/DEC del framing o le coordinate J2000 della lista")
            if not j2000:
                raise ValueError("Conferma J2000 per le coordinate del framing")
        records = []
        for values in reader:
            if not any(value.strip() for value in values):
                continue
            if len(values) != len(headers):
                raise ValueError(f"Riga {reader.line_num} con numero di colonne errato")
            if len(records) >= MAX_TARGETS + 1:
                raise ValueError(f"Il CSV supera {MAX_TARGETS} target")
            records.append((reader.line_num, dict(zip(headers, values))))
    except (csv.Error, IndexError, StopIteration) as exc:
        raise ValueError("CSV non leggibile. Scarica l’esportazione del framing o della lista Telescopius.") from exc

    mosaic = any(row.get("pane", "").strip().casefold().startswith("pane ") for _, row in records)
    targets = []
    for line, row in records:
        pane = row.get("pane", "").strip()
        if mosaic and pane.casefold() == "center":
            continue
        name = next(
            (row[column].strip() for column in ("label", "catalogue entry", "familiar name", "name", "pane")
             if row.get(column, "").strip()),
            f"Target {len(targets) + 1}",
        )
        try:
            ra = _coordinate(row[coordinates[0]], "RA", decimal_ra)
            dec = _coordinate(row[coordinates[1]], "DEC")
            angle_text = row.get("position angle (east)", "").strip().rstrip("°º")
            angle = float(angle_text.replace(",", ".")) if angle_text else None
            targets.append(target(name, ra, dec, angle))
        except ValueError as exc:
            raise ValueError(f"Riga {line}: {exc}") from exc
    if not targets or len(targets) > MAX_TARGETS:
        raise ValueError(f"Il CSV deve contenere da 1 a {MAX_TARGETS} target")
    return targets
