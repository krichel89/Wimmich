"""Fehleraufzeichnung.

Warum es das gibt: PyQt6 beendet das Programm HART, sobald in einem Slot
eine unbehandelte Python-Ausnahme auftritt - ohne Meldung, ohne Spur.
Genau das erzeugt „Abstürze, die nicht reproduzierbar sind": der Fehler
war da, aber niemand hat ihn je gesehen.

Ein eigener sys.excepthook fängt das ab. Er schreibt den vollständigen
Rückverfolgungspfad in eine Datei, zeigt ihn einmal an - und kehrt dann
zurück, statt abzubrechen. Dadurch bleibt das Programm am Leben, und der
Fehler ist beim nächsten Mal belegbar.

Copyright (C) 2026 Harald Krichel. Freie Software unter der GNU GPL v3
oder später; siehe LICENSE. Ohne jede Gewährleistung.
"""

from __future__ import annotations

import sys
import threading
import time
import traceback
from pathlib import Path

from .config import CONFIG_DIR

LOG_PATH = CONFIG_DIR / "fehler.log"
MAX_BYTES = 512 * 1024        # darüber wird die Datei einmal umgebrochen

_gemeldet: set[str] = set()
_dialog_offen = False


def log_path() -> Path:
    return LOG_PATH


def _kuerzen() -> None:
    """Datei nicht endlos wachsen lassen."""
    try:
        if LOG_PATH.exists() and LOG_PATH.stat().st_size > MAX_BYTES:
            alt = LOG_PATH.with_suffix(".log.alt")
            alt.unlink(missing_ok=True)
            LOG_PATH.replace(alt)
    except OSError:
        pass


def schreibe(text: str, kopf: str = "") -> None:
    """Einen Eintrag anhängen. Schlägt das fehl, ist das kein Drama."""
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        _kuerzen()
        with open(LOG_PATH, "a", encoding="utf-8") as datei:
            datei.write(f"\n{'=' * 70}\n{time.strftime('%Y-%m-%d %H:%M:%S')}"
                        f"{'  ' + kopf if kopf else ''}\n{text}\n")
    except OSError:
        pass


def _signatur(typ, wert, spur) -> str:
    """Kurzkennung, damit derselbe Fehler nicht zehnmal ein Fenster öffnet."""
    letzte = traceback.extract_tb(spur)[-1] if spur else None
    ort = f"{letzte.filename}:{letzte.lineno}" if letzte else "?"
    return f"{typ.__name__}|{ort}"


def install(app_version: str = "", parent_getter=None) -> None:
    """Eigenen Fehlerhaken setzen.

    parent_getter liefert - wenn vorhanden - das Fenster für die Meldung.
    Es wird bewusst als Funktion übergeben: beim Setzen des Hakens gibt
    es das Hauptfenster noch nicht.
    """
    vorher = sys.excepthook

    def haken(typ, wert, spur):
        if issubclass(typ, KeyboardInterrupt):
            vorher(typ, wert, spur)
            return

        text = "".join(traceback.format_exception(typ, wert, spur))
        schreibe(text, kopf=f"Wimmich {app_version}")
        sys.stderr.write(text)

        kennung = _signatur(typ, wert, spur)
        if kennung in _gemeldet:
            return                      # schon gezeigt - nur noch protokollieren
        _gemeldet.add(kennung)
        _zeige_meldung(typ, wert, parent_getter)

    sys.excepthook = haken

    # Faeden haben ihren EIGENEN Haken. Ohne den hier verschwindet jede
    # Ausnahme aus einem Lade- oder Abgleichfaden restlos: kein Fenster,
    # kein Logeintrag, nur eine Kachel, die nie erscheint.
    def faden_haken(args):
        if issubclass(args.exc_type, KeyboardInterrupt):
            return
        text = "".join(traceback.format_exception(
            args.exc_type, args.exc_value, args.exc_traceback))
        name = getattr(args.thread, "name", "?")
        schreibe(text, kopf=f"Wimmich {app_version} (Faden {name})")

    threading.excepthook = faden_haken


def protokolliere(kopf: str = "") -> None:
    """Die gerade behandelte Ausnahme in die Logdatei schreiben.

    Fuer Stellen, die einen Fehler abfangen MUESSEN (sonst stuerzt ein
    Pool-Faden ab), ihn aber nicht verschweigen sollen.
    """
    schreibe(traceback.format_exc(), kopf=kopf)


# -- Hänger ------------------------------------------------------------
#
# Eine Ausnahme hinterlässt eine Spur, ein Hänger nicht: das Fenster
# steht, und im Protokoll ist nichts. Deshalb schlägt hier im Fensterfaden
# ein Zeitgeber, und ein eigener Faden sieht nach, ob er noch schlägt.

HAENGER_SEKUNDEN = 5.0
_herz = 0.0


def haengerwache(app_version: str = "", parent=None):
    """Steht das Fenster länger als fünf Sekunden, kommt eine Zeile ins
    Protokoll, wo ALLE Fäden gerade stecken. Je Hänger ein Eintrag.

    Offene Dialoge zählen nicht: sie haben eine eigene Ereignisschleife,
    und der Zeitgeber läuft darin weiter. Rückgabe: der Zeitgeber.
    """
    from PyQt6.QtCore import QTimer

    fensterfaden = threading.get_ident()

    def schlag() -> None:
        global _herz
        _herz = time.monotonic()

    schlag()
    geber = QTimer(parent)
    geber.setInterval(500)
    geber.timeout.connect(schlag)
    geber.start()

    def wache() -> None:
        gemeldet = 0.0
        while True:
            zuvor = time.monotonic()
            time.sleep(1.0)
            jetzt = time.monotonic()
            if jetzt - zuvor > 5.0:
                continue            # der Rechner hat geschlafen
            if jetzt - _herz < HAENGER_SEKUNDEN or gemeldet == _herz:
                continue
            gemeldet = _herz
            namen = {f.ident: f.name for f in threading.enumerate()}
            teile = []
            for kennung, rahmen in sys._current_frames().items():
                if kennung == threading.get_ident():
                    continue
                name = ("FENSTER" if kennung == fensterfaden
                        else namen.get(kennung, str(kennung)))
                teile.append(f"--- {name}\n"
                             + "".join(traceback.format_stack(rahmen)))
            teile.sort(key=lambda t: not t.startswith("--- FENSTER"))
            schreibe("\n".join(teile),
                     kopf=f"Wimmich {app_version}: Fenster steht still")

    threading.Thread(target=wache, name="Haengerwache", daemon=True).start()
    return geber


def _zeige_meldung(typ, wert, parent_getter) -> None:
    """Meldung anzeigen - ohne dabei selbst einen Fehler auszulösen."""
    global _dialog_offen
    if _dialog_offen:
        return
    try:
        from PyQt6.QtWidgets import QApplication, QMessageBox
        if QApplication.instance() is None:
            return
        eltern = None
        if parent_getter is not None:
            try:
                eltern = parent_getter()
            except Exception:
                eltern = None

        _dialog_offen = True
        box = QMessageBox(eltern)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Da ist etwas schiefgegangen")
        box.setText(
            "Wimmich läuft weiter, aber eine Aktion ist fehlgeschlagen:\n\n"
            f"{typ.__name__}: {wert}"
        )
        box.setInformativeText(
            f"Der vollständige Bericht steht in:\n{LOG_PATH}\n\n"
            "Diese Meldung erscheint je Fehlerart nur einmal je Sitzung."
        )
        box.exec()
    except Exception:
        pass                            # Melden darf nie selbst abstürzen
    finally:
        _dialog_offen = False
