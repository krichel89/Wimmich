"""Metadaten lesen und schreiben über exiftool.

Bewusst kein Python-Metadatenmodul: exiftool ist bei Harald ohnehin
vorhanden, kennt jedes RAW-Format und schreibt XMP so, wie Lightroom es
erwartet. Gelesen wird im Stapel über den -stay_open-Modus.
"""

from __future__ import annotations

import html
import json
import os
import re
import signal
import subprocess
import sys
import threading
from pathlib import Path

from . import drehmarke
from .config import find_exiftool, is_raw
from .marks import clamp_rating

# Pfade gehen als UTF-8 an exiftool - beim Lesen UND beim Schreiben.
_DATEINAMEN = ["-charset", "filename=utf8"]

# So lange darf ein Aufruf dauern, bevor exiftool als hängend gilt.
# Großzügig, denn RAW-Dateien von einem Netzlaufwerk brauchen ihre Zeit.
_GRENZE_GRUND = 60.0
_GRENZE_JE_ARGUMENT = 3.0

# Tags, die wir in den Index übernehmen.
_READ_ARGS = [
    "-j",                    # JSON-Ausgabe
    "-n",                    # Rohwerte statt hübscher Umschreibungen
    "-charset", "filename=utf8",
    "-ImageWidth", "-ImageHeight", "-Orientation",
    "-DateTimeOriginal", "-CreateDate",
    "-Model", "-LensModel", "-LensID",
    "-Rating", "-XMP:Rating",
    "-Label", "-XMP:Label",
    "-ColorTemperature", "-WB_RGGBLevelsAsShot",
    "-Title", "-XMP:Title",
    "-Description", "-ImageDescription", "-Caption-Abstract",
    "-Keywords", "-XMP:Subject",
    "-FNumber", "-ApertureValue", "-ISO", "-FocalLength", "-ExposureTime",
]

_CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0


# -- Schneller Weg ohne exiftool ---------------------------------------

_XMP_RATING = re.compile(r'xmp:Rating\s*=\s*"(-?\d+)"|<xmp:Rating>\s*(-?\d+)')
_XMP_LABEL = re.compile(r'xmp:Label\s*=\s*"([^"]*)"|<xmp:Label>([^<]*)')

# EXIF-Kennungen, ohne Namen aus fremden Bibliotheken
_TAG_DESCRIPTION = 0x010E
_TAG_MODEL = 0x0110
_TAG_EXIF_IFD = 0x8769
_TAG_DATETIME_ORIGINAL = 0x9003
_TAG_LENS_MODEL = 0xA434
_TAG_COLOR_TEMP = 0x9C9C          # kommt praktisch nie vor, daher meist None
_TAG_FNUMBER = 0x829D
_TAG_EXPOSURE_TIME = 0x829A
_TAG_ISO = 0x8827
_TAG_FOCAL_LENGTH = 0x920A


def _as_float(value) -> float | None:
    """IFDRational/Bruch/Zahl zu float - für Blende, Brennweite & Co."""
    if value is None:
        return None
    try:
        return round(float(value), 2)
    except (TypeError, ValueError, ZeroDivisionError):
        return None


def _exposure_text(value) -> str | None:
    """Belichtungszeit als lesbarer Text: '1/200' oder '2.5s'."""
    try:
        seconds = float(value)
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    if not seconds or seconds <= 0:
        return None
    if seconds < 1:
        return f"1/{round(1 / seconds)}"
    return f"{seconds:g}s"


def read_fast(paths: list[str]) -> dict[str, dict]:
    """Metadaten ohne exiftool lesen - für JPEG, TIFF, PNG und Ähnliches.

    Gemessen: 0,11 ms je Datei gegen 2,1 ms mit exiftool im günstigsten
    Fall (200 Dateien in einem Aufruf) und 18 ms bei kleineren Stapeln.
    Das ist der Unterschied zwischen „die Daten sind da" und „die Daten
    kommen irgendwann".

    RAW-Dateien kann Pillow nicht - die gehen weiter über exiftool.
    """
    from PIL import Image

    ergebnis: dict[str, dict] = {}
    for pfad in paths:
        try:
            with Image.open(pfad) as bild:
                breite, hoehe = drehmarke.rohmasse(bild)
                exif = bild.getexif()
                breite, hoehe = _gedreht(breite, hoehe, exif.get(274))
                xmp = bild.info.get("xmp") or b""
                iptc = _iptc(bild)
        except Exception:
            continue

        try:
            unter = exif.get_ifd(_TAG_EXIF_IFD)
        except Exception:
            unter = {}

        aufnahme = unter.get(_TAG_DATETIME_ORIGINAL) or exif.get(306)
        if isinstance(aufnahme, bytes):
            aufnahme = aufnahme.decode("ascii", "ignore")
        if isinstance(aufnahme, str) and len(aufnahme) >= 19:
            aufnahme = aufnahme[:10].replace(":", "-") + " " + aufnahme[11:19]
        else:
            aufnahme = None

        if isinstance(xmp, str):
            xmp = xmp.encode("utf-8", "ignore")
        bewertung, marke = _xmp_marks(xmp)
        titel, text, worte = _texte(xmp, iptc, exif.get(_TAG_DESCRIPTION))

        ergebnis[str(Path(pfad))] = {
            "width": breite, "height": hoehe,
            "taken_at": aufnahme,
            "camera": _text(exif.get(_TAG_MODEL)),
            "lens": _text(unter.get(_TAG_LENS_MODEL)),
            "color_temp": None,
            "aperture": _as_float(unter.get(_TAG_FNUMBER)),
            "iso": _as_int(unter.get(_TAG_ISO)),
            "focal_length": _as_float(unter.get(_TAG_FOCAL_LENGTH)),
            "exposure_time": _exposure_text(unter.get(_TAG_EXPOSURE_TIME)),
            "rating": bewertung,
            "label": marke,
            "title": titel, "caption": text, "keywords": worte,
        }
    return ergebnis


def _xmp_marks(xmp: bytes) -> tuple[int, str | None]:
    """Bewertung und Farbmarkierung aus dem XMP-Block der Datei."""
    if not xmp:
        return 0, None
    text = xmp.decode("utf-8", "ignore")

    bewertung = 0
    treffer = _XMP_RATING.search(text)
    if treffer:
        roh = treffer.group(1) or treffer.group(2)
        try:
            bewertung = clamp_rating(int(float(roh)))
        except (TypeError, ValueError):
            bewertung = 0

    marke = None
    treffer = _XMP_LABEL.search(text)
    if treffer:
        marke = (treffer.group(1) or treffer.group(2) or "").strip() or None
    return bewertung, marke


def _iptc(bild) -> dict:
    """IPTC-Block einer Datei; leer, wenn es keinen gibt."""
    try:
        from PIL import IptcImagePlugin
        return IptcImagePlugin.getiptcinfo(bild) or {}
    except Exception:
        return {}


def _iptc_werte(iptc: dict, nummer: int) -> list[str]:
    roh = iptc.get((2, nummer)) or []
    texte = []
    for wert in roh if isinstance(roh, list) else [roh]:
        try:
            text = bytes(wert).decode("utf-8")
        except UnicodeDecodeError:
            text = bytes(wert).decode("cp1252", "replace")
        if text.strip("\x00 "):
            texte.append(text.strip("\x00 "))
    return texte


def _xmp_liste(text: str, feld: str) -> list[str]:
    """Einträge eines Dublin-Core-Feldes (dc:subject, dc:title …)."""
    block = re.search(rf"<dc:{feld}\b[^>]*>(.*?)</dc:{feld}>", text, re.S)
    if not block:
        return []
    werte = re.findall(r"<rdf:li\b[^>]*>(.*?)</rdf:li>", block.group(1), re.S)
    return [w for w in (html.unescape(w).strip() for w in werte) if w]


def _texte(xmp: bytes, iptc: dict, beschreibung
           ) -> tuple[str | None, str | None, str | None]:
    """Titel, Beschreibung und Stichwörter - XMP zuerst, dann IPTC.

    Bis 0.4.2 blieben die drei bei JPEG immer leer, obwohl das Suchfeld
    sie verspricht: gelesen wurden sie nur über exiftool, also bei RAW.
    """
    text = xmp.decode("utf-8", "ignore") if xmp else ""
    titel = _xmp_liste(text, "title") or _iptc_werte(iptc, 5)
    inhalt = _xmp_liste(text, "description") or _iptc_werte(iptc, 120)
    worte = _xmp_liste(text, "subject") + _iptc_werte(iptc, 25)
    return (titel[0] if titel else None,
            inhalt[0] if inhalt else _text(beschreibung),
            ", ".join(dict.fromkeys(worte)) or None)


def _text(wert) -> str | None:
    if wert is None:
        return None
    if isinstance(wert, bytes):
        wert = wert.decode("utf-8", "ignore")
    wert = str(wert).strip("\x00 ").strip()
    return wert or None


def _toeten(proc: subprocess.Popen) -> None:
    """exiftool samt Unterprozessen beenden.

    Die Windows-Fassung ist nur ein Starter, die Arbeit macht ein
    perl.exe darunter. Stirbt nur der Starter, hält perl die Ausgabe
    weiter offen, und wer daraus liest, wartet immer noch.
    """
    try:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=10,
                           creationflags=_CREATE_NO_WINDOW, check=False)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.kill()
    except OSError:
        pass


class ExifToolError(RuntimeError):
    pass


class ExifToolZeitgrenze(ExifToolError):
    """exiftool hing und musste beendet werden."""


class ExifTool:
    """Dauerläufer-Prozess nach dem dokumentierten -stay_open-Protokoll."""

    def __init__(self, executable: str | None = None) -> None:
        self.executable = executable or find_exiftool()
        self._proc: subprocess.Popen | None = None
        self._lock = threading.Lock()

    @property
    def available(self) -> bool:
        return bool(self.executable)

    def start(self) -> None:
        if self._proc is not None or not self.executable:
            return
        self._proc = subprocess.Popen(
            [self.executable, "-stay_open", "True", "-@", "-"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=_CREATE_NO_WINDOW,
            # eigene Prozessgruppe, damit _toeten() alles erwischt
            start_new_session=sys.platform != "win32",
        )

    def stop(self) -> None:
        with self._lock:
            proc, self._proc = self._proc, None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.write(b"-stay_open\nFalse\n")
                proc.stdin.flush()
            proc.wait(timeout=5)
        except (OSError, ValueError, subprocess.TimeoutExpired):
            proc.kill()

    def execute(self, args: list[str]) -> str:
        """Führt einen exiftool-Aufruf aus und liefert die Ausgabe.

        Ist der Dauerläufer gestorben, wird er EINMAL neu gestartet und
        der Aufruf wiederholt. Früher blieb der tote Prozess stehen, und
        bis zum Neustart des Programms scheiterte jeder weitere Aufruf.
        """
        if any("\n" in a or "\r" in a for a in args):
            # exiftool liest hier ein Argument je Zeile. Ein Zeilenumbruch
            # im Dateinamen (auf dem Mac erlaubt) würde zu eigenen
            # Befehlen, und die träfen auch die übrigen Dateien.
            raise ExifToolError("Zeilenumbruch im Dateinamen")
        try:
            return self._execute(args)
        except ExifToolZeitgrenze:
            # Nicht wiederholen: es hinge an derselben Datei noch einmal.
            self._wegwerfen()
            raise
        except (ExifToolError, OSError, ValueError):
            if not self.executable:
                raise
            self._wegwerfen()
        try:
            return self._execute(args)
        except (OSError, ValueError) as exc:
            self._wegwerfen()
            raise ExifToolError(f"exiftool antwortet nicht: {exc}") from exc
        except ExifToolError:
            self._wegwerfen()
            raise

    def _wegwerfen(self) -> None:
        """Einen toten Prozess vergessen; der nächste Aufruf startet neu."""
        with self._lock:
            proc, self._proc = self._proc, None
        if proc is None:
            return
        _toeten(proc)
        try:
            proc.wait(timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            pass
        for strom in (proc.stdin, proc.stdout):
            try:
                if strom is not None:
                    strom.close()
            except (OSError, ValueError):
                pass

    def _schreibe(self, args: list[str], ziel: Path) -> None:
        """Schreibender Aufruf - mit Blick darauf, ob es geklappt hat.

        exiftool meldet Erfolg nur als Text („1 image files updated").
        Der Zeichensatz für Dateinamen muss hier genauso dabei sein wie
        beim Lesen: ohne ihn nimmt exiftool unter Windows die Codepage
        des Systems und findet Pfade mit Umlauten nicht.
        """
        antwort = self.execute([*_DATEINAMEN, *args, str(ziel)])
        treffer = re.findall(
            r"(\d+) image files (?:updated|created|unchanged)", antwort)
        if not any(int(n) for n in treffer):
            raise ExifToolError("exiftool hat nichts geschrieben "
                                "(Datei gesperrt, schreibgeschützt oder weg?)")

    def _execute(self, args: list[str]) -> str:
        """Ein Aufruf mit Zeitgrenze.

        readline() wartet ohne Ende. Bleibt exiftool an einer Datei
        hängen, stand das Einlesen still, ohne Meldung und ohne Ausweg.
        Nach Ablauf wird der Prozess beendet, readline() kommt zurück,
        und der Aufruf scheitert wie bei einem Absturz.
        """
        if not self.executable:
            raise ExifToolError("exiftool nicht gefunden")
        with self._lock:
            if self._proc is None:
                self.start()
            proc = self._proc
            if proc is None or proc.stdin is None or proc.stdout is None:
                raise ExifToolError("exiftool-Prozess nicht verfügbar")

            abgelaufen = threading.Event()

            def beenden() -> None:
                abgelaufen.set()
                _toeten(proc)

            wecker = threading.Timer(
                _GRENZE_GRUND + _GRENZE_JE_ARGUMENT * len(args), beenden)
            wecker.daemon = True
            wecker.start()
            try:
                payload = "\n".join(args) + "\n-execute\n"
                proc.stdin.write(payload.encode("utf-8"))
                proc.stdin.flush()

                chunks: list[bytes] = []
                while True:
                    line = proc.stdout.readline()
                    if not line:
                        if abgelaufen.is_set():
                            raise ExifToolZeitgrenze(
                                "exiftool antwortete nicht mehr und wurde "
                                "beendet")
                        raise ExifToolError("exiftool hat den Prozess beendet")
                    if line.strip() == b"{ready}":
                        break
                    chunks.append(line)
            finally:
                wecker.cancel()
        return b"".join(chunks).decode("utf-8", errors="replace")

    # -- Lesen ---------------------------------------------------------

    def read_batch(self, paths: list[str]) -> dict[str, dict]:
        """Liest die Tags mehrerer Dateien auf einmal."""
        paths = [p for p in paths if "\n" not in p and "\r" not in p]
        if not paths:
            return {}
        raw = self.execute(_READ_ARGS + list(paths))
        try:
            entries = json.loads(raw) if raw.strip() else []
        except ValueError:
            return {}

        result: dict[str, dict] = {}
        for entry in entries:
            source = entry.get("SourceFile")
            if source:
                result[str(Path(source))] = _normalise(entry)
        return result

    # -- Schreiben -----------------------------------------------------

    def write_marks(self, path: str, rating: int | None = None,
                    label: str | None = None) -> str:
        """Bewertung und/oder Farbmarkierung schreiben.

        RAW-Dateien werden nie angefasst; dafür entsteht ein Sidecar mit
        dem gleichen Basisnamen (Lightroom-Konvention: BILD.xmp).
        Rückgabe: der tatsächlich beschriebene Pfad.

        Eine Ablehnung (-1) wandert nur nach XMP. EXIF:Rating ist auf
        0 bis 5 festgelegt und würde eine -1 nicht überstehen.
        """
        tags: list[str] = []
        if rating is not None:
            rating = clamp_rating(rating)
            tags.append(f"-XMP:Rating={rating}")
        if label is not None:
            tags.append(f"-XMP:Label={label}")
        if not tags:
            return path

        target = Path(path)
        if is_raw(target):
            sidecar = target.with_suffix(".xmp")
            if not sidecar.exists():
                # Sidecar aus der RAW-Datei erzeugen. Achtung: eine
                # Tag-Zuweisung im selben -o-Aufruf wird von exiftool
                # ignoriert (geprüft mit 12.76), deshalb zwei Schritte.
                self.execute([*_DATEINAMEN, "-o", str(sidecar), str(target)])
            self._schreibe(["-overwrite_original", *tags], sidecar)
            return str(sidecar)

        if rating is not None and rating >= 0:
            tags.append(f"-EXIF:Rating={rating}")
        self._schreibe(["-overwrite_original", *tags], target)
        return str(target)

    def write_rating(self, path: str, rating: int) -> str:
        """Nur die Bewertung - für vorhandene Aufrufe erhalten."""
        return self.write_marks(path, rating=rating)

    def extract_preview(self, path: str, dest: str) -> bool:
        """Zieht die größte eingebettete Vorschau aus einer RAW-Datei.

        Läuft bewusst als eigener Prozess: der -stay_open-Kanal liefert
        Text, hier brauchen wir rohe Bytes auf stdout.
        """
        if not self.executable:
            return False
        for tag in ("-JpgFromRaw", "-PreviewImage", "-ThumbnailImage"):
            try:
                result = subprocess.run(
                    [self.executable, "-b", tag, str(path)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.DEVNULL,
                    timeout=30,
                    creationflags=_CREATE_NO_WINDOW,
                )
            except (OSError, subprocess.TimeoutExpired):
                return False
            if result.returncode == 0 and len(result.stdout) > 1024:
                try:
                    Path(dest).write_bytes(result.stdout)
                except OSError:
                    return False
                return True
        return False


def _first(entry: dict, *keys):
    for key in keys:
        value = entry.get(key)
        if value not in (None, ""):
            return value
    return None


def _as_number(value) -> int | None:
    """Farbtemperatur als ganze Zahl, sonst None.

    Nicht jede Datei hat sie: viele JPEGs geben nichts her, bei RAW
    steckt sie meist in den Herstellerdaten. Fehlt sie, rechnet Wimmich
    mit Tageslicht und sagt das auch dazu.
    """
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return None
    return number if 1000 <= number <= 30000 else None


def _as_int(value) -> int | None:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _as_text(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, (list, tuple)):
        return ", ".join(str(v) for v in value if v not in (None, ""))
    return str(value)


def _gedreht(breite, hoehe, ausrichtung):
    """Breite und Hoehe tauschen, wenn die Aufnahme quer gespeichert ist.

    Exif-Ausrichtung 5-8 bedeutet 90°: die Datei enthaelt das Bild
    liegend, angezeigt wird es stehend. Ohne den Tausch haelt Wimmich
    ein Hochformat fuer ein Querformat - im dichten Raster bekaeme es
    dann eine viel zu breite Kachel.
    """
    if drehmarke.wert(ausrichtung) in drehmarke.VIERTEL:
        return hoehe, breite
    return breite, hoehe


def _normalise(entry: dict) -> dict:
    taken = _first(entry, "DateTimeOriginal", "CreateDate")
    if isinstance(taken, str) and len(taken) >= 19:
        # exiftool liefert 2026:08:08 12:00:00 - für Sortierung umbauen
        taken = taken[:10].replace(":", "-") + " " + taken[11:19]
    rating = _first(entry, "Rating", "XMP:Rating")
    try:
        rating = int(float(rating)) if rating is not None else 0
    except (TypeError, ValueError):
        rating = 0

    breite, hoehe = _gedreht(_first(entry, "ImageWidth"),
                             _first(entry, "ImageHeight"),
                             _first(entry, "Orientation"))
    return {
        "width": breite,
        "height": hoehe,
        "taken_at": taken,
        "camera": _as_text(_first(entry, "Model")),
        "lens": _as_text(_first(entry, "LensModel", "LensID")),
        "rating": clamp_rating(rating),
        "label": _as_text(_first(entry, "Label", "XMP:Label")),
        "color_temp": _as_number(_first(entry, "ColorTemperature")),
        "aperture": _as_float(_first(entry, "FNumber", "ApertureValue")),
        "iso": _as_int(_first(entry, "ISO")),
        "focal_length": _as_float(_first(entry, "FocalLength")),
        "exposure_time": _exposure_text(_first(entry, "ExposureTime")),
        "title": _as_text(_first(entry, "Title", "XMP:Title")),
        "caption": _as_text(
            _first(entry, "Description", "Caption-Abstract", "ImageDescription")
        ),
        "keywords": _as_text(_first(entry, "Keywords", "Subject")),
    }
