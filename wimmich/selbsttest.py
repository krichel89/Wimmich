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
                           ("RAW", _rawpy), ("HTTPS", _https)):
        try:
            print(f"ok     {name}: {pruefung()}", flush=True)
        except Exception as exc:
            fehler += 1
            print(f"FEHLER {name}: {exc}", flush=True)
    return 1 if fehler else 0
