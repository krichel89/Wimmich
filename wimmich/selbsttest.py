"""Prüflauf des gebauten Programms: Wimmich --selbsttest

Prüft genau das, was beim Packen stillschweigend verlorengeht. Der
Build ruft ihn auf; Rückgabewert 0 heißt, alles ist da.

Copyright (C) 2026 Harald Krichel. Freie Software unter der GNU GPL v3
oder später; siehe LICENSE.
"""

from __future__ import annotations

import sys
import urllib.error
import urllib.request


def _exiftool() -> str:
    from .config import bundled_exiftool, find_exiftool
    from .exif import ExifTool
    if getattr(sys, "frozen", False) and bundled_exiftool() is None:
        raise RuntimeError("liegt nicht im Paket")
    werkzeug = ExifTool(find_exiftool())
    try:
        return f"{werkzeug.execute(['-ver']).strip()} ({werkzeug.executable})"
    finally:
        werkzeug.stop()


def _qt_jpeg() -> str:
    from PyQt6.QtGui import QImageReader
    formate = [bytes(f).decode() for f in QImageReader.supportedImageFormats()]
    if "jpeg" not in formate:
        raise RuntimeError(f"fehlt, vorhanden: {formate}")
    return "vorhanden"


def _rawpy() -> str:
    import rawpy
    return f"rawpy {rawpy.__version__}, LibRaw {rawpy.libraw_version}"


# 16 x 16 Bildpunkte in Rot
_HEIC_PROBE = (
    "AAAAHGZ0eXBoZWljAAAAAG1pZjFoZWljbWlhZgAAAXxtZXRhAAAAAAAAACFoZGxyAAAA"
    "AAAAAABwaWN0AAAAAAAAAAAAAAAAAAAAACJpbG9jAAAAAERAAAEAAQAAAAABoAABAAAA"
    "AAAAADMAAAAjaWluZgAAAAAAAQAAABVpbmZlAgAAAAABAABodmMxAAAAAA5waXRtAAAA"
    "AAABAAAA/GlwcnAAAADcaXBjbwAAAHVodmNDAQNwAAAAkAAAAAAAHvAA/P34+AAADwNg"
    "AAEAGEABDAH//wNwAAADAJAAAAMAAAMAHroCQGEAAQApQgEBA3AAAAMAkAAAAwAAAwAe"
    "oCCBBZbqrprm4CGgwIAAAAyAAAADAIRiAAEABkQBwXPBiQAAABNjb2xybmNseAABAA0A"
    "BoAAAAAUaXNwZQAAAAAAAABAAAAAQAAAAChjbGFwAAAAEAAAAAEAAAAQAAAAAf///9AA"
    "AAAC////0AAAAAIAAAAQcGl4aQAAAAADCAgIAAAAGGlwbWEAAAAAAAAAAQABBYECAwWE"
    "AAAAO21kYXQAAAAvKAGvEyFkY0D1JyL//2q6n/rQWf9v9lhZ3K6AwVvy+sD2ZJvA86qR"
    "noCHaacwFXg=")


def _heic() -> str:
    import base64
    import io

    from PIL import Image

    from . import drehmarke
    if not drehmarke.HAVE_HEIF:
        raise RuntimeError("pillow-heif fehlt")
    import pillow_heif
    with Image.open(io.BytesIO(base64.b64decode(_HEIC_PROBE))) as bild:
        rot, gruen, _blau = bild.convert("RGB").getpixel((8, 8))
    if rot < 150 or gruen > 90:
        raise RuntimeError("falsch gelesen")
    return f"pillow-heif {pillow_heif.__version__}"


def _https() -> str:
    from .plattform import https_kontext
    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=https_kontext()))
    anfrage = urllib.request.Request("https://github.com/", method="HEAD",
                                     headers={"User-Agent": "Wimmich"})
    try:
        with opener.open(anfrage, timeout=20) as antwort:
            return f"Zertifikat gültig (Status {antwort.status})"
    except urllib.error.HTTPError as exc:
        return f"Zertifikat gültig (Status {exc.code})"


def lauf() -> int:
    fehler = 0
    for name, pruefung in (("exiftool", _exiftool), ("Qt-JPEG", _qt_jpeg),
                           ("RAW", _rawpy), ("HEIC", _heic),
                           ("HTTPS", _https)):
        try:
            print(f"ok     {name}: {pruefung()}", flush=True)
        except Exception as exc:
            fehler += 1
            print(f"FEHLER {name}: {exc}", flush=True)
    return 1 if fehler else 0
