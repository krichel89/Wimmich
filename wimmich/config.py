"""Konfiguration, Pfade und unterstützte Dateitypen."""

from __future__ import annotations

import json
import os
import shutil
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

APP_DIRNAME = "Wimmich"

# Kennung, die der bisher EINZIGE Server bei der Umstellung auf mehrere
# Server bekommt. Der Wert steht doppelt: hier und in db.ALTSERVER. Er
# darf sich nicht ändern, sonst finden die Zeilen in photo_assets ihren
# Server nicht mehr.
ERSTER_SERVER = "s1"

# Endungen, die als Bild gelten. RAW getrennt, weil sie anders geöffnet werden.
RAW_EXTS = {
    ".nef", ".nrw",          # Nikon
    ".cr2", ".cr3", ".crw",  # Canon
    ".arw", ".srf", ".sr2",  # Sony
    ".raf",                  # Fujifilm
    ".orf",                  # Olympus / OM
    ".rw2",                  # Panasonic
    ".pef",                  # Pentax
    ".dng",                  # Adobe / diverse
    ".iiq", ".3fr", ".fff",  # Phase One / Hasselblad
}
HEIF_EXTS = {".heic", ".heif"}
BITMAP_EXTS = {".jpg", ".jpeg", ".png", ".tif", ".tiff", ".webp"} | HEIF_EXTS
IMAGE_EXTS = RAW_EXTS | BITMAP_EXTS


def _base_dir(kind: str) -> Path:
    """kind ist 'config' oder 'cache'. Ergibt einen plattformüblichen Pfad."""
    if sys.platform == "win32":
        root = os.environ.get("LOCALAPPDATA") or os.environ.get("APPDATA") or Path.home()
        return Path(root) / APP_DIRNAME / kind
    if sys.platform == "darwin":
        if kind == "cache":
            return Path.home() / "Library" / "Caches" / APP_DIRNAME
        return Path.home() / "Library" / "Application Support" / APP_DIRNAME
    xdg = os.environ.get("XDG_CACHE_HOME" if kind == "cache" else "XDG_CONFIG_HOME")
    root = Path(xdg) if xdg else Path.home() / (".cache" if kind == "cache" else ".config")
    return root / APP_DIRNAME.lower()


CONFIG_DIR = _base_dir("config")
CACHE_DIR = _base_dir("cache")
THUMB_DIR = CACHE_DIR / "thumbs"
DB_PATH = CONFIG_DIR / "index.sqlite3"
CONFIG_PATH = CONFIG_DIR / "config.json"
SICHERUNG_PATH = CONFIG_DIR / "config.sicherung.json"

DEFAULTS = {
    "libraries": [],          # Liste absoluter Ordnerpfade
    "excluded": [],           # Ordner, die Wimmich übergeht (samt Unterordnern)
    "thumb_size": 256,        # Kantenlänge der Cache-Vorschau in Pixeln
    "grid_size": 180,         # Kachelgröße im Raster
    "exiftool": "",           # leer = im PATH suchen
    "write_xmp": True,        # Bewertungen zusätzlich in Datei/Sidecar schreiben
    "stack_raw_jpeg": True,   # RAW und JPEG derselben Aufnahme als eine Kachel
    "prefer_raw": True,       # welche Datei den Stapel vertritt
    "label_set": "de",        # Sprache der Lightroom-Farbmarkierungen
    "sort_desc": False,       # Sortierrichtung merken (↓ absteigend)
    "show_subfolders": True,  # Ordneransicht zeigt Unterordner mit an
    "theme": "dunkel",        # "dunkel" oder "hell"
    # Rasteransicht: dichte Kacheln, und was darauf steht
    "grid_packed": True,      # Kacheln dicht an dicht, ohne Beschriftungsband
    "show_filenames": False,  # Dateiname unter der Kachel
    "show_stars": True,       # Bewertung auf der Kachel
    "show_labels": True,      # Farbmarkierung auf der Kachel
    "show_stack_badge": True,  # RAW+JPG-Abzeichen
    "group_by": "month",      # "month", "day" oder "none" - Datumsgruppierung
    "year_bar": True,         # Jahresleiste rechts neben dem Raster
    "download_dir": "",       # zuletzt gewaehltes Ziel fuer geholte Originale
    # Bearbeitungsspalte in der Lupe. Vorgabe AUS: sie ist 300 px breit,
    # die fehlen sonst dem Bild. Das Stiftsymbol in der Kopfzeile holt
    # sie hervor.
    "edit_panel": False,
    # Filterleiste ueber dem Raster. Vorgabe AUS - sie kostet eine Zeile
    # ueber dem Bild und wird selten gebraucht.
    "filter_bar": False,
    "zoom_slider": False,     # Zoomregler in der Lupe einblenden
    # Vorlaeufige Sammlung: Pfade und Server-Kennungen, die per Hand
    # zusammengetragen wurden. Bleibt ueber Neustarts erhalten, ist aber
    # bewusst KEIN Album - nichts davon geht auf den Server.
    "sammlung": [],
    "sammlung_remote": [],
    "diashow_sekunden": 4,     # Zoomregler in der Lupe einblenden
    "export_dir": "",         # zuletzt gewaehlter Zielordner des Stapel-Exports
    "verschieben_dir": "",    # zuletzt gewaehltes Ziel beim Verschieben
    # Immich. Der Schlüssel liegt im Klartext in dieser Datei - sie steht
    # im Benutzerprofil und ist nur für den angemeldeten Benutzer lesbar,
    # aber sie ist keine Schlüsselverwaltung. Wer mehr will, vergibt in
    # Immich einen eigenen Schlüssel mit wenigen Rechten für Wimmich.
    # ALTLAST: das einzelne Serverpaar. Bleibt stehen, damit eine alte
    # config.json beim ersten Start uebernommen werden kann (siehe
    # _alten_server_uebernehmen). Gelesen wird ab Schema 12 nur noch
    # "immich_server".
    "immich_url": "",
    "immich_key": "",
    # Mehrere Immich-Server. Je Eintrag ein Wörterbuch mit den Feldern
    # aus Serverkonto. Die Kennung ist kurz, stabil und wird NIE wieder
    # vergeben - sie steht auch in der Datenbank (photo_assets.server).
    "immich_server": [],
    # Zuordnung Ordner -> Server. Schlüssel ist ein Bibliothekspfad,
    # Wert eine Liste von Serverkennungen. Ein Ordner darf mehreren
    # Servern zugeordnet sein; ein Ordner OHNE Zuordnung wird nirgends
    # hochgeladen (Entscheidung vom 18.08.2026).
    "ordner_server": {},
    # Höchste je vergebene Servernummer - damit eine Kennung nach dem
    # Entfernen eines Servers wirklich nie wiederkommt.
    "immich_letzte_nummer": 0,
    "immich_upload": True,    # fehlende Bilder hochladen
    "immich_people": True,    # Personen vom Server holen
    "immich_auto": True,      # laufend abgleichen, solange die Verbindung steht
    "immich_interval_min": 15,
    "watch_folders": True,    # auf Änderungen in den Bibliotheksordnern reagieren
    # Reine Merkliste: welche der nötigen Immich-Rechte im Einstellungs-
    # fenster schon abgehakt sind. Ändert nichts am Verhalten - Wimmich
    # kann in Immich keine Rechte setzen.
    "immich_rechte_ok": [],
}


def _lies_json(pfad: Path) -> dict | None:
    """Wörterbuch aus einer JSON-Datei - None, wenn sie nichts taugt."""
    try:
        daten = json.loads(pfad.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return daten if isinstance(daten, dict) else None


def _nur_fuer_mich(pfad: Path) -> None:
    """Rechte einschränken; auf Windows wirkungslos (dort gelten ACLs)."""
    try:
        os.chmod(pfad, 0o600)
    except OSError:
        pass


def _servernummer(kennung: str) -> int:
    """„s12" -> 12, alles andere 0."""
    rest = str(kennung)[1:]
    return int(rest) if str(kennung).startswith("s") and rest.isdecimal() else 0


@dataclass
class Serverkonto:
    """Ein Immich-Server, wie er in der config.json steht.

    kennung ist kurz und unveränderlich ("s1", "s2", ...) und taucht in
    der Datenbank wieder auf. name ist frei wählbar und dient nur der
    Anzeige. sichtbar=False blendet den Server komplett aus, ohne ihn zu
    löschen (Wunsch vom 18.08.2026).
    """

    kennung: str
    name: str = ""
    url: str = ""
    key: str = ""
    sichtbar: bool = True
    upload: bool = True
    people: bool = True
    auto: bool = True
    interval_min: int = 15
    rechte_ok: list[str] = field(default_factory=list)

    @property
    def eingerichtet(self) -> bool:
        return bool(self.url and self.key)

    @property
    def anzeige(self) -> str:
        """Was im Baum und in Meldungen steht."""
        if self.name:
            return self.name
        wirt = self.url.split("//", 1)[-1].split("/", 1)[0]
        return wirt or self.kennung

    def als_dict(self) -> dict:
        return {
            "kennung": self.kennung, "name": self.name, "url": self.url,
            "key": self.key, "sichtbar": bool(self.sichtbar),
            "upload": bool(self.upload), "people": bool(self.people),
            "auto": bool(self.auto), "interval_min": int(self.interval_min),
            "rechte_ok": list(self.rechte_ok),
        }

    @classmethod
    def aus_dict(cls, roh: dict) -> "Serverkonto":
        """Aus der Konfiguration lesen, ohne einem Müllwert zu trauen."""
        rechte = roh.get("rechte_ok")
        try:
            interval = int(roh.get("interval_min", 15))
        except (TypeError, ValueError):
            interval = 15
        return cls(
            kennung=str(roh.get("kennung") or ""),
            name=str(roh.get("name") or ""),
            url=str(roh.get("url") or ""),
            key=str(roh.get("key") or ""),
            sichtbar=bool(roh.get("sichtbar", True)),
            upload=bool(roh.get("upload", True)),
            people=bool(roh.get("people", True)),
            auto=bool(roh.get("auto", True)),
            interval_min=interval,
            rechte_ok=[str(r) for r in rechte] if isinstance(rechte, list) else [],
        )


class Config:
    def __init__(self) -> None:
        self._data = dict(DEFAULTS)
        # Für das Fenster: was beim Laden schiefging, leer = alles gut.
        self.ladehinweis = ""
        self._datei_gut = False       # taugt die Datei als Sicherung?
        self._nicht_speichern = False
        self.load()

    def load(self) -> None:
        if CONFIG_PATH.exists():
            stored = _lies_json(CONFIG_PATH)
            self._datei_gut = stored is not None
            if stored is None:
                stored = self._retten()
            for key, value in stored.items():
                if key in DEFAULTS:
                    self._data[key] = value
        self._alten_server_uebernehmen()

    def _retten(self) -> dict:
        """config.json ist unlesbar: beiseitelegen, Sicherung nehmen.

        Früher startete Wimmich hier still mit leeren Vorgaben, und das
        nächste Speichern überschrieb die Datei - Bibliotheken, Server
        und Schlüssel waren weg.
        """
        ablage = CONFIG_PATH.with_name(
            f"config.kaputt-{time.strftime('%Y%m%d-%H%M%S')}.json")
        try:
            shutil.copy2(CONFIG_PATH, ablage)
            _nur_fuer_mich(ablage)
        except OSError as exc:
            # Nicht einmal kopierbar (gesperrt, Laufwerk weg): dann wird
            # in dieser Sitzung auch nichts überschrieben.
            self._nicht_speichern = True
            self.ladehinweis = (
                f"Die Einstellungen sind gerade nicht lesbar: {exc}\n\n"
                "Änderungen an den Einstellungen werden in dieser Sitzung "
                "nicht gespeichert. Bitte Wimmich neu starten.")
            return _lies_json(SICHERUNG_PATH) or {}
        gesichert = _lies_json(SICHERUNG_PATH)
        self.ladehinweis = (
            "Die Einstellungsdatei war beschädigt. "
            + ("Wimmich hat die letzte Sicherung genommen."
               if gesichert is not None else
               "Eine Sicherung gibt es nicht, Wimmich startet mit leeren "
               "Einstellungen.")
            + f"\n\nDie beschädigte Datei liegt noch hier:\n{ablage}")
        return gesichert or {}

    def save(self) -> None:
        if self._nicht_speichern:
            return
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        if self._datei_gut and CONFIG_PATH.exists():
            try:
                shutil.copy2(CONFIG_PATH, SICHERUNG_PATH)
                _nur_fuer_mich(SICHERUNG_PATH)
            except OSError:
                pass          # ohne Sicherung geht es auch
        tmp = CONFIG_PATH.with_suffix(".json.tmp")
        # Von Anfang an nur für mich, nicht erst nach dem Schreiben
        tmp.unlink(missing_ok=True)
        griff = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with open(griff, "w", encoding="utf-8") as datei:
            datei.write(json.dumps(self._data, indent=2, ensure_ascii=False))
            datei.flush()
            os.fsync(datei.fileno())    # sonst nach Stromausfall leer
        # In dieser Datei steht der Immich-Schlüssel im Klartext - sie geht
        # niemanden sonst etwas an. Auf Windows läuft das ins Leere (dort
        # gelten ACLs), schadet aber nicht.
        _nur_fuer_mich(tmp)
        tmp.replace(CONFIG_PATH)
        self._datei_gut = True

    def __getitem__(self, key: str):
        return self._data.get(key, DEFAULTS.get(key))

    def __setitem__(self, key: str, value) -> None:
        self._data[key] = value
        self.save()

    @property
    def libraries(self) -> list[str]:
        return list(self._data.get("libraries", []))

    def add_library(self, path: str) -> bool:
        path = str(Path(path).resolve())
        libs = self.libraries
        if path in libs:
            return False
        libs.append(path)
        self["libraries"] = libs
        return True

    def remove_library(self, path: str) -> None:
        self["libraries"] = [p for p in self.libraries if p != path]

    @property
    def excluded(self) -> list[str]:
        return list(self._data.get("excluded", []))

    def exclude(self, path: str) -> bool:
        path = str(Path(path).resolve())
        current = self.excluded
        if path in current:
            return False
        current.append(path)
        self["excluded"] = current
        return True

    def include_again(self, path: str) -> None:
        self["excluded"] = [p for p in self.excluded if p != path]

    # -- Immich-Server -------------------------------------------------

    def server_liste(self) -> list[Serverkonto]:
        """Alle eingetragenen Server, in der gespeicherten Reihenfolge."""
        roh = self._data.get("immich_server") or []
        if not isinstance(roh, list):
            return []
        konten = [Serverkonto.aus_dict(e) for e in roh if isinstance(e, dict)]
        return [k for k in konten if k.kennung]

    def server(self, kennung: str) -> Serverkonto | None:
        for konto in self.server_liste():
            if konto.kennung == kennung:
                return konto
        return None

    def sichtbare_server(self) -> list[Serverkonto]:
        """Server, die eingerichtet und nicht ausgeblendet sind.

        Nur diese tauchen im Baum auf, nur diese werden abgeglichen.
        """
        return [k for k in self.server_liste() if k.sichtbar and k.eingerichtet]

    def server_speichern(self, konten: list[Serverkonto]) -> None:
        self.kennungen_merken([k.kennung for k in self.server_liste()]
                              + [k.kennung for k in konten])
        self["immich_server"] = [k.als_dict() for k in konten]

    def kennungen_merken(self, kennungen) -> None:
        """Diese Kennungen gelten ab jetzt als verbraucht."""
        hoechste = max((_servernummer(k) for k in kennungen), default=0)
        if hoechste > int(self["immich_letzte_nummer"] or 0):
            self["immich_letzte_nummer"] = hoechste

    def naechste_serverkennung(self, auch_vergeben=()) -> str:
        """Kennung, die noch nie vergeben war.

        Zählt stur hoch, auch über entfernte Server hinweg - eine einmal
        benutzte Kennung wird nie wiederverwendet, sonst erbte ein neuer
        Server die Bilder des alten. auch_vergeben nennt Kennungen, die
        im Einstellungsfenster schon stehen, aber noch nicht gespeichert
        sind.
        """
        nummern = [_servernummer(k.kennung) for k in self.server_liste()]
        nummern += [_servernummer(k) for k in auch_vergeben]
        nummern.append(int(self["immich_letzte_nummer"] or 0))
        return f"s{max(nummern) + 1}"

    def server_hinzufuegen(self, name: str, url: str, key: str) -> Serverkonto:
        konto = Serverkonto(kennung=self.naechste_serverkennung(),
                            name=name.strip(), url=url.strip(), key=key.strip())
        konten = self.server_liste()
        konten.append(konto)
        self.server_speichern(konten)
        return konto

    def server_ersetzen(self, konto: Serverkonto) -> None:
        """Einen vorhandenen Eintrag überschreiben (gleiche Kennung)."""
        konten = [konto if k.kennung == konto.kennung else k
                  for k in self.server_liste()]
        self.server_speichern(konten)

    def server_entfernen(self, kennung: str) -> None:
        """Server aus der Liste nehmen und aus allen Zuordnungen lösen.

        Die Spuren in der Datenbank bleiben stehen - sie gehören zu
        einer Kennung, die nicht neu vergeben wird, und stören dort
        niemanden. Wer sie los sein will, gleicht neu ab.
        """
        self.server_speichern([k for k in self.server_liste()
                               if k.kennung != kennung])
        zuordnung = {pfad: [s for s in liste if s != kennung]
                     for pfad, liste in self.ordner_zuordnung().items()}
        self["ordner_server"] = {pfad: liste
                                 for pfad, liste in zuordnung.items()
                                 if liste}

    # -- Ordner <-> Server ----------------------------------------------

    def ordner_zuordnung(self) -> dict[str, list[str]]:
        roh = self._data.get("ordner_server") or {}
        if not isinstance(roh, dict):
            return {}
        sauber: dict[str, list[str]] = {}
        for pfad, liste in roh.items():
            if isinstance(liste, list):
                sauber[str(pfad)] = [str(s) for s in liste if s]
        return sauber

    def server_fuer_ordner(self, pfad: str) -> list[str]:
        """Serverkennungen, denen dieser Bibliotheksordner zugeordnet ist."""
        return list(self.ordner_zuordnung().get(str(pfad), []))

    def ordner_fuer_server(self, kennung: str) -> list[str]:
        """Bibliotheksordner, die auf diesen Server gehören.

        Nur Ordner, die es auch als Bibliothek gibt - eine Zuordnung zu
        einem inzwischen entfernten Ordner zählt nicht mehr.
        """
        libs = self.libraries
        zuordnung = self.ordner_zuordnung()
        return [p for p in libs if kennung in zuordnung.get(p, [])]

    def ordner_zuordnen(self, pfad: str, kennungen: list[str]) -> None:
        zuordnung = self.ordner_zuordnung()
        pfad = str(Path(pfad).resolve())
        if kennungen:
            zuordnung[pfad] = list(dict.fromkeys(kennungen))
        else:
            zuordnung.pop(pfad, None)
        self["ordner_server"] = zuordnung

    def _alten_server_uebernehmen(self) -> None:
        """Einmalig: aus dem einzelnen Serverpaar wird Server ERSTER_SERVER.

        Läuft nur, solange es noch gar keine Serverliste gibt. Alle
        bestehenden Bibliotheken werden ihm zugeordnet - sonst stünde
        nach dem Versionswechsel plötzlich der Upload still. Die Kennung
        muss ERSTER_SERVER sein, weil die Datenbankmigration die alten
        Zeilen genau darauf stempelt.
        """
        if self._data.get("immich_server"):
            return
        url = str(self._data.get("immich_url") or "")
        key = str(self._data.get("immich_key") or "")
        if not (url and key):
            return
        rechte = self._data.get("immich_rechte_ok")
        konto = Serverkonto(
            kennung=ERSTER_SERVER, name="", url=url, key=key,
            upload=bool(self._data.get("immich_upload", True)),
            people=bool(self._data.get("immich_people", True)),
            auto=bool(self._data.get("immich_auto", True)),
            interval_min=int(self._data.get("immich_interval_min", 15) or 15),
            rechte_ok=[str(r) for r in rechte] if isinstance(rechte, list) else [],
        )
        self._data["immich_server"] = [konto.als_dict()]
        self._data["ordner_server"] = {
            p: [ERSTER_SERVER] for p in self.libraries}
        self.save()

    def pfade_nachziehen(self, alt: str, neu: str) -> None:
        """Nach einem Ordnerumzug alle Pfade in der Konfiguration umschreiben.

        Betroffen sind vier Stellen: die Bibliotheksordner selbst, die
        ausgeschlossenen Ordner, die Zuordnung Ordner -> Server und die
        vorläufige Sammlung. Bliebe eine davon stehen, zeigte sie ins
        Leere - aus einem Ordner ohne Zuordnung wird zum Beispiel nichts
        mehr hochgeladen, ohne dass man sähe, warum.

        Ein einziges save() am Ende, nicht vier.
        """
        alt = str(alt).rstrip("/\\")
        neu = str(neu).rstrip("/\\")
        if not alt or alt == neu:
            return
        praefix = alt + os.sep

        def um(pfad: str) -> str:
            pfad = str(pfad)
            if pfad == alt:
                return neu
            if pfad.startswith(praefix):
                return neu + pfad[len(alt):]
            return pfad

        self._data["libraries"] = [um(p) for p in self.libraries]
        self._data["excluded"] = [um(p) for p in self.excluded]
        self._data["ordner_server"] = {um(p): liste for p, liste
                                       in self.ordner_zuordnung().items()}
        self._data["sammlung"] = [um(p) for p in
                                  (self._data.get("sammlung") or [])]
        self.save()

    def sammlung_nachziehen(self, paare) -> None:
        """Einzeln verschobene Bilder in der Sammlung umschreiben."""
        sammlung = self._data.get("sammlung") or []
        neu = dict(paare)
        if any(p in neu for p in sammlung):
            self["sammlung"] = [neu.get(p, p) for p in sammlung]

    def is_excluded(self, path: str) -> bool:
        """Auch Unterordner eines ausgeschlossenen Ordners sind draußen."""
        path = str(Path(path))
        for blocked in self.excluded:
            if path == blocked or path.startswith(blocked.rstrip("/\\") + os.sep):
                return True
        return False


def bundled_exiftool() -> Path | None:
    """Beigelegtes exiftool in einer gebauten Fassung.

    PyInstaller entpackt mitgegebene Dateien nach sys._MEIPASS - bei
    --onedir ist das der Unterordner _internal, bei --onefile ein
    Temporärverzeichnis. In beiden Fällen liegt exiftool dort unter
    exiftool/. Im normalen Python-Lauf gibt es _MEIPASS nicht, dann
    liefert die Funktion None und es wird im PATH gesucht.
    """
    base = getattr(sys, "_MEIPASS", None)
    if not base:
        return None
    name = "exiftool.exe" if sys.platform == "win32" else "exiftool"
    candidate = Path(base) / "exiftool" / name
    return candidate if candidate.exists() else None


def find_exiftool(configured: str = "") -> str | None:
    """Pfad zu exiftool, in dieser Reihenfolge.

    1. was in den Einstellungen steht
    2. das beigelegte exiftool der gebauten Fassung
    3. der PATH des Systems

    Die beigelegte Fassung hat Vorrang vor dem PATH, damit eine
    Standalone-Fassung sich immer gleich verhält - unabhängig davon, ob
    auf dem Rechner zufällig ein anderes (womöglich älteres) exiftool
    installiert ist.
    """
    if configured:
        return configured if Path(configured).exists() else None
    bundled = bundled_exiftool()
    if bundled is not None:
        return str(bundled)
    return shutil.which("exiftool") or shutil.which("exiftool.exe")


def ensure_dirs() -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    THUMB_DIR.mkdir(parents=True, exist_ok=True)


def is_raw(path: str | Path) -> bool:
    return Path(path).suffix.lower() in RAW_EXTS


def is_image(path: str | Path) -> bool:
    return Path(path).suffix.lower() in IMAGE_EXTS
