"""Wie herum gehört ein Bild? Eine Antwort für Raster, Lupe und Maße.

Bis 0.4.6 hatte jede Stelle ihren eigenen Weg: das Raster ließ Pillow
drehen, die Lupe Qt, die Maße rechnete exif.py. Bei gewöhnlichen
Aufnahmen kam dasselbe heraus, bei anderen nicht (Zahlen im README,
Abschnitt 0.4.7).

Die Werte sind die der Exif-Marke 274: 1 = steht aufrecht, 3 = auf dem
Kopf, 6 und 8 = eine Vierteldrehung, 2, 4, 5, 7 = gespiegelt.

Copyright (C) 2026 Harald Krichel. Freie Software unter der GNU GPL v3
oder später; siehe LICENSE. Ohne jede Gewährleistung.
"""

from __future__ import annotations

import io
import os
import re
import threading
from pathlib import Path

from PIL import Image

from .config import is_raw

try:
    import pillow_heif
    pillow_heif.register_heif_opener()
    HAVE_HEIF = True
except ImportError:  # pragma: no cover
    HAVE_HEIF = False

try:
    import rawpy
    HAVE_RAWPY = True
except ImportError:  # pragma: no cover
    rawpy = None
    HAVE_RAWPY = False

# Pillow lehnt sonst alles über rund 179 Millionen Bildpunkte ab, also auch
# große Panoramen. Ganz ohne Grenze wäre eine kaputte Datei gefährlich.
Image.MAX_IMAGE_PIXELS = 500_000_000

MARKE = 274
VIERTEL = (5, 6, 7, 8)

# LibRaw zählt anders als Exif: 5 = gegen, 6 = im Uhrzeigersinn
_VON_LIBRAW = {0: 1, 3: 3, 5: 8, 6: 6}
_ZU_LIBRAW = {1: 0, 3: 3, 8: 5, 6: 6}

_GRIFFE = {
    2: Image.Transpose.FLIP_LEFT_RIGHT,
    3: Image.Transpose.ROTATE_180,
    4: Image.Transpose.FLIP_TOP_BOTTOM,
    5: Image.Transpose.TRANSPOSE,
    6: Image.Transpose.ROTATE_270,
    7: Image.Transpose.TRANSVERSE,
    8: Image.Transpose.ROTATE_90,
}

_XMP_MARKE = re.compile(rb'tiff:Orientation\s*(?:=\s*["\']|>)\s*([1-8])')


def wert(roh) -> int:
    """Marke als Zahl 1 bis 8, alles Unbrauchbare als 1.

    Alte Programme haben sie auch als Byte oder als Text geschrieben;
    exiftool liest das, Pillow reicht es roh durch.
    """
    if isinstance(roh, (tuple, list)):
        roh = roh[0] if roh else None
    if isinstance(roh, bytes):
        roh = roh.strip(b"\0 ")
        if len(roh) == 1 and 1 <= roh[0] <= 8:
            return roh[0]
        roh = roh.decode("ascii", "ignore")
    try:
        zahl = int(float(str(roh).strip("\0 ")))
    except (TypeError, ValueError):
        return 1
    return zahl if 1 <= zahl <= 8 else 1


def aus_bild(bild: Image.Image) -> int:
    """Marke eines geöffneten Bildes (Exif, ersatzweise XMP)."""
    try:
        return wert(bild.getexif().get(MARKE, 1))
    except Exception:
        return 1


def aufrichten(bild: Image.Image, marke: int) -> Image.Image:
    griff = _GRIFFE.get(marke)
    return bild.transpose(griff) if griff is not None else bild


def rohmasse(bild: Image.Image) -> tuple[int, int]:
    """Gespeicherte Größe, ohne Drehung.

    Bei TIFF gibt Pillow die Größe schon gedreht heraus; wer dann noch
    einmal dreht, landet wieder bei der falschen.
    """
    if bild.format == "TIFF":
        marken = getattr(bild, "tag_v2", None) or {}
        breite, hoehe = marken.get(256), marken.get(257)
        if breite and hoehe:
            return int(breite), int(hoehe)
    return bild.size


# -- RAW ---------------------------------------------------------------

def aus_beiwagen(pfad: str) -> int | None:
    """Drehung aus der XMP-Datei neben einer RAW-Aufnahme.

    Lightroom und Bridge fassen die RAW-Datei selbst nicht an. Wer dort
    ein Bild aufrichtet, hinterlässt das nur hier.
    """
    try:
        daten = Path(pfad).with_suffix(".xmp").read_bytes()
    except OSError:
        return None
    treffer = _XMP_MARKE.search(daten)
    return int(treffer.group(1)) if treffer else None


_lagen: dict[str, tuple[float, tuple[int, bool | None]]] = {}
_schloss = threading.Lock()


def _raw_lage(pfad: str) -> tuple[int, bool | None]:
    """(Marke der RAW-Datei, liegt der Sensor quer?)"""
    try:
        stand = os.stat(pfad).st_mtime
    except OSError:
        return 1, None
    with _schloss:
        bekannt = _lagen.get(pfad)
    if bekannt is not None and bekannt[0] == stand:
        return bekannt[1]
    lage: tuple[int, bool | None] | None = None
    if HAVE_RAWPY:
        try:
            with rawpy.imread(pfad) as raw:
                groesse = raw.sizes
                lage = (_VON_LIBRAW.get(groesse.flip, 1),
                        groesse.iwidth >= groesse.iheight)
        except Exception:
            lage = None
    if lage is None:
        # Kann LibRaw nichts damit anfangen: die meisten RAW-Formate
        # sind im Kern TIFF, ihren Kopf liest auch Pillow.
        try:
            with Image.open(pfad) as bild:
                lage = (aus_bild(bild), None)
        except Exception:
            lage = (1, None)
    with _schloss:
        _lagen[pfad] = (stand, lage)
    return lage


def fuer_raw_vorschau(pfad: str, breite: int, hoehe: int,
                      eigene: int = 1) -> int:
    """Wie die eingebettete Vorschau einer RAW-Datei zu drehen ist.

    `eigene` ist die Marke IN der Vorschau. Verlassen kann man sich auf
    sie nicht: manche Kameras lassen sie weg. Umgekehrt legen manche
    Programme die Vorschau schon aufrecht ab; dann steht sie hochkant,
    obwohl der Sensor quer liegt, und darf nicht noch einmal kippen.
    """
    beiwagen = aus_beiwagen(pfad)
    marke, quer = _raw_lage(pfad)
    if beiwagen is not None:
        marke = beiwagen
    elif marke == 1:
        marke = eigene
    if (marke in VIERTEL and quer is not None and breite != hoehe
            and (breite > hoehe) != quer):
        return 1
    return marke


def marke_der_vorschau(daten: bytes) -> int:
    try:
        with Image.open(io.BytesIO(daten)) as bild:
            return aus_bild(bild)
    except Exception:
        return 1


def entwickler_angaben(pfad: str) -> dict:
    """Zusatz für rawpy.postprocess(): die Drehung aus dem Beiwagen."""
    beiwagen = aus_beiwagen(pfad)
    if beiwagen in _ZU_LIBRAW:
        return {"user_flip": _ZU_LIBRAW[beiwagen]}
    return {}


def vergessen() -> None:
    with _schloss:
        _lagen.clear()


# -- Auskunft ----------------------------------------------------------

def auskunft(pfad: str) -> str:
    """Alle Drehangaben zu einer Datei in einer Zeile, für die Diagnose."""
    teile = []
    if is_raw(pfad):
        marke, _quer = _raw_lage(pfad)
        teile.append(f"RAW-Datei {marke}")
        beiwagen = aus_beiwagen(pfad)
        teile.append(f"XMP daneben {beiwagen if beiwagen else 'ohne Angabe'}")
    else:
        try:
            with Image.open(pfad) as bild:
                roh = bild.getexif().get(MARKE)
                breite, hoehe = rohmasse(bild)
            teile.append(f"in der Datei {roh if roh else 'keine Angabe'}")
            teile.append(f"gespeichert {breite}×{hoehe}")
        except Exception as fehler:
            teile.append(f"nicht lesbar ({type(fehler).__name__})")
    # Picasa hat Drehungen nicht ins Bild geschrieben, sondern in eine
    # versteckte Datei im selben Ordner. Wimmich wertet sie nicht aus,
    # aber hier soll man sehen, wenn es sie gibt.
    for name in (".picasa.ini", "Picasa.ini"):
        try:
            text = (Path(pfad).parent / name).read_text("utf-8", "replace")
        except OSError:
            continue
        abschnitt = text.partition(f"[{Path(pfad).name}]")[2].partition("\n[")[0]
        dreh = re.search(r"^rotate=(.*)$", abschnitt, re.MULTILINE)
        teile.append(f"Picasa {dreh.group(1).strip() if dreh else 'ohne Drehung'}")
        break
    return ", ".join(teile)
