"""Dateien und Ordner verschieben - aus Wimmich heraus.

Bis 0.4.0 hat Wimmich die Bibliothek nur GELESEN. Hier wird zum ersten
Mal auf der Platte umgeräumt, deshalb sind die Regeln streng:

  * Es wird NIE etwas überschrieben. Liegt am Ziel schon eine Datei
    dieses Namens, bleibt die Quelle stehen und der Fall kommt in die
    Fehlerliste.
  * Ein XMP-Sidecar gehört zur RAW-Datei und reist mit. Bliebe er
    zurück, verlöre die Aufnahme Bewertung und Marke.
  * Erwartbare Fälle (Ziel belegt, Datei gesperrt, kein Schreibrecht)
    sind KEIN Absturz: sie landen in der Fehlerliste, nicht im
    fehler.log, und halten den Rest des Laufs nicht auf.
  * Der Index wird nicht hier nachgezogen. Das Fenster bekommt die
    Paare (alt, neu) in Häppchen gemeldet und schreibt sie in die
    Datenbank - sonst schriebe ein zweiter Faden in eine Verbindung,
    die ihm nicht gehört.

Copyright (C) 2026 Harald Krichel. Freie Software unter der GNU GPL v3
oder später; siehe LICENSE. Ohne jede Gewährleistung.
"""

from __future__ import annotations

import errno
import os
import shutil
from pathlib import Path

from PyQt6.QtCore import QObject, pyqtSignal

from . import crashlog
from .config import is_raw

# So viele Paare auf einmal ans Fenster. Nicht eins nach dem anderen
# (bei 5000 Dateien 5000 Signale), aber auch nicht erst am Schluss:
# stürzt das Programm mittendrin ab, sind höchstens diese Dateien im
# Index nicht nachgezogen - und die holt der nächste Durchlauf.
HAEPPCHEN = 100


class VerschiebeFehler(Exception):
    """Erwartbarer Fall - gehört in die Fehlerliste, nicht ins Protokoll."""


def sidecar_von(pfad: Path) -> Path | None:
    """Der XMP-Sidecar einer RAW-Datei, falls es ihn gibt.

    Nur bei RAW: exif.py legt Sidecars ausschließlich dort an. Bei einem
    JPEG hieße BILD.xmp der Sidecar der RAW-Datei daneben - die würde
    man dem JPEG mitgeben und der RAW-Datei wegnehmen.
    """
    if not is_raw(pfad):
        return None
    begleiter = pfad.with_suffix(".xmp")
    return begleiter if begleiter.exists() else None


def pruefe_ziel(quelle: Path, ziel: Path) -> None:
    """Wirft VerschiebeFehler, wenn dieser Umzug nicht gehen kann."""
    if not quelle.exists():
        raise VerschiebeFehler("Datei gibt es nicht mehr")
    if ziel.exists():
        raise VerschiebeFehler("Zieldatei gibt es dort schon")
    if quelle.resolve() == ziel.resolve():
        raise VerschiebeFehler("Quelle und Ziel sind derselbe Ort")


def _anderes_laufwerk(exc: OSError) -> bool:
    """Scheiterte das Umbenennen nur an der Laufwerksgrenze?"""
    # 17 = ERROR_NOT_SAME_DEVICE unter Windows
    return exc.errno == errno.EXDEV or getattr(exc, "winerror", None) == 17


def verschiebe_datei(quelle: Path, ziel: Path) -> None:
    """Eine Datei umziehen, ohne je etwas Halbes zu hinterlassen.

    Auf demselben Laufwerk ist das ein Umbenennen. Über Laufwerksgrenzen
    wird unter einem Hilfsnamen kopiert und erst die fertige Kopie
    umbenannt - bricht das Kopieren ab (Platte voll, Netz weg), liegt am
    Ziel keine angefangene Bilddatei, und die Quelle ist unberührt.
    """
    try:
        os.rename(quelle, ziel)
        return
    except OSError as exc:
        if not _anderes_laufwerk(exc):
            raise
    teil = ziel.with_name(ziel.name + ".wimmich-teil")
    try:
        shutil.copy2(quelle, teil)
        if teil.stat().st_size != quelle.stat().st_size:
            raise VerschiebeFehler("Kopie ist unvollständig")
        os.rename(teil, ziel)
    except BaseException:
        teil.unlink(missing_ok=True)
        raise
    try:
        quelle.unlink()
    except OSError:
        if quelle.exists():
            ziel.unlink(missing_ok=True)  # sonst läge das Bild doppelt
        raise


def verschiebe_ordner(quelle: Path, ziel: Path) -> str:
    """Einen Ordner umziehen. Ergebnis: Hinweis, leer = alles glatt.

    Über Laufwerksgrenzen wird erst vollständig kopiert und dann
    gelöscht. Scheitert das Kopieren, verschwindet die halbe Kopie
    wieder und die Quelle ist unberührt. Scheitert erst das Löschen
    (eine Datei ist noch offen), liegt am Ziel trotzdem alles - der
    Umzug gilt dann als gelungen, und der Rest wird gemeldet.
    """
    try:
        os.rename(quelle, ziel)
        return ""
    except OSError as exc:
        if not _anderes_laufwerk(exc):
            raise
    teil = ziel.with_name(ziel.name + ".wimmich-teil")
    if teil.exists():
        raise VerschiebeFehler(f"Am Ziel liegt noch ein Rest: {teil}")
    try:
        shutil.copytree(quelle, teil, symlinks=True)
        os.rename(teil, ziel)
    except shutil.Error as exc:
        shutil.rmtree(teil, ignore_errors=True)
        erste = exc.args[0][0] if exc.args and exc.args[0] else ("", "", "")
        raise VerschiebeFehler(
            f"Kopieren fehlgeschlagen: {erste[0]}: {erste[2]}") from exc
    except BaseException:
        shutil.rmtree(teil, ignore_errors=True)
        raise
    shutil.rmtree(quelle, ignore_errors=True)
    if quelle.exists():
        return (f"Am alten Ort ließ sich nicht alles löschen:\n{quelle}\n\n"
                "Am neuen Ort ist alles vollständig. Den Rest bitte von Hand "
                "löschen, sonst tauchen die Bilder beim Einlesen doppelt auf.")
    return ""


def liegt_darin(ordner: Path, moeglicher_unterordner: Path) -> bool:
    """Liegt der zweite Pfad im ersten (oder ist es derselbe)?

    Wird gebraucht, damit sich ein Ordner nicht in sich selbst
    verschieben lässt - das löscht auf manchen Dateisystemen den
    Inhalt, statt einen Fehler zu geben.
    """
    try:
        a = ordner.resolve()
        b = moeglicher_unterordner.resolve()
    except OSError:
        a, b = ordner, moeglicher_unterordner
    return a == b or str(b).startswith(str(a).rstrip("/\\") + os.sep)


def neue_pfade(alt_wurzel: str, neu_wurzel: str,
               pfade: list[str]) -> list[tuple[str, str]]:
    """Pfade unterhalb einer verschobenen Wurzel umschreiben.

    Rein rechnerisch, ohne die Platte zu fragen: nach dem Umzug eines
    Ordners heißt jede Datei darunter genauso, nur mit neuem Anfang.
    """
    alt = str(alt_wurzel).rstrip("/\\")
    neu = str(neu_wurzel).rstrip("/\\")
    paare = []
    for pfad in pfade:
        rest = str(pfad)[len(alt):].lstrip("/\\")
        paare.append((str(pfad), str(Path(neu) / rest) if rest else neu))
    return paare


class DateienWorker(QObject):
    """Verschiebt einzelne Bilddateien in einem eigenen Faden."""

    fortschritt = pyqtSignal(int, int)      # erledigt, gesamt
    umgezogen = pyqtSignal(list)            # [(alt, neu), ...] als Häppchen
    fertig = pyqtSignal(int, list)          # Anzahl, Fehlermeldungen

    def __init__(self, auftraege: list[tuple[str, str]]) -> None:
        super().__init__()
        self._auftraege = auftraege
        self._abbruch = False

    def abbrechen(self) -> None:
        self._abbruch = True

    def run(self) -> None:
        fehler: list[str] = []
        paare: list[tuple[str, str]] = []
        gesamt = len(self._auftraege)
        erledigt = 0
        for i, (quelle_s, ziel_s) in enumerate(self._auftraege, start=1):
            if self._abbruch:
                break
            quelle, ziel = Path(quelle_s), Path(ziel_s)
            try:
                pruefe_ziel(quelle, ziel)
                ziel.parent.mkdir(parents=True, exist_ok=True)
                begleiter = sidecar_von(quelle)
                begleiter_ziel = ziel.with_suffix(".xmp") if begleiter else None
                if begleiter_ziel is not None and begleiter_ziel.exists():
                    raise VerschiebeFehler("XMP-Sidecar liegt dort schon")
                verschiebe_datei(quelle, ziel)
                if begleiter is not None and begleiter_ziel is not None:
                    try:
                        verschiebe_datei(begleiter, begleiter_ziel)
                    except (OSError, VerschiebeFehler):
                        # Das Bild ist schon drüben - das ist der
                        # wichtigere Teil. Der Sidecar bleibt liegen und
                        # wird gemeldet.
                        fehler.append(f"{quelle.name}: XMP-Sidecar blieb liegen")
                paare.append((str(quelle), str(ziel)))
                erledigt += 1
            except VerschiebeFehler as exc:
                fehler.append(f"{quelle.name}: {exc}")
            except OSError as exc:
                fehler.append(f"{quelle.name}: {exc.strerror or exc}")
            except Exception:
                # Nur hier ins Protokoll: alles Erwartbare ist oben
                # abgefangen, das hier wäre ein echter Fehler.
                crashlog.protokolliere("Datei verschieben")
                fehler.append(f"{quelle.name}: unerwarteter Fehler")
            if len(paare) >= HAEPPCHEN:
                self.umgezogen.emit(paare)
                paare = []
            if i % 20 == 0 or i == gesamt:
                self.fortschritt.emit(i, gesamt)
        if paare:
            self.umgezogen.emit(paare)
        self.fortschritt.emit(gesamt, gesamt)
        self.fertig.emit(erledigt, fehler)


class OrdnerWorker(QObject):
    """Verschiebt einen ganzen Ordner samt Inhalt.

    Auf demselben Laufwerk ist das ein einziger Aufruf und dauert
    Millisekunden; über Laufwerksgrenzen wird Datei für Datei kopiert -
    deshalb läuft auch das im eigenen Faden.
    """

    fertig = pyqtSignal(str, str, str)      # alt, neu, Fehlergrund ("" = gut)

    def __init__(self, quelle: str, ziel: str) -> None:
        super().__init__()
        self._quelle = quelle
        self._ziel = ziel
        # Gesetzt, wenn der Umzug gelang, am alten Ort aber etwas blieb
        self.hinweis = ""

    def run(self) -> None:
        quelle, ziel = Path(self._quelle), Path(self._ziel)
        try:
            if not quelle.is_dir():
                raise VerschiebeFehler("Ordner gibt es nicht mehr")
            if ziel.exists():
                raise VerschiebeFehler("Am Ziel gibt es diesen Ordner schon")
            if liegt_darin(quelle, ziel):
                raise VerschiebeFehler(
                    "Ein Ordner kann nicht in sich selbst wandern")
            ziel.parent.mkdir(parents=True, exist_ok=True)
            self.hinweis = verschiebe_ordner(quelle, ziel)
        except VerschiebeFehler as exc:
            self._melde(str(exc))
            return
        except OSError as exc:
            self._melde(str(exc.strerror or exc))
            return
        except Exception:
            crashlog.protokolliere("Ordner verschieben")
            self._melde("unerwarteter Fehler")
            return
        self._melde("")

    def _melde(self, grund: str) -> None:
        self.fertig.emit(self._quelle, self._ziel, grund)
