"""Hintergrundarbeit: Ordner einlesen und Metadaten nachziehen.

Läuft in einem eigenen QThread. Der Scanner berührt keine Dateien
schreibend - er liest nur und füllt den Index.
"""

from __future__ import annotations

import os
import unicodedata
from pathlib import Path

from PyQt6.QtCore import QObject, pyqtSignal, pyqtSlot

from .config import IMAGE_EXTS, RAW_EXTS
from .db import Database

from .exif import ExifTool, read_fast
from .plattform import datei_uebergehen, ordner_uebergehen

_METADATA_BATCH = 400
_COMMIT_EVERY = 500
# exiftool in kleinen Stapeln: bleibt es an einer Datei hängen, sind nur
# diese betroffen, und die Zeitgrenze (exif.py) greift früh genug.
_EXIFTOOL_BATCH = 50


class ScanWorker(QObject):
    """Durchläuft Bibliotheksordner und füllt den Index."""

    progress = pyqtSignal(str, int)      # Meldung, Anzahl bisher
    ordner_beginnt = pyqtSignal(str)     # Ordnerpfad
    folder_done = pyqtSignal(str, int)   # Ordnerpfad, Anzahl Bilder
    finished = pyqtSignal(int, int)      # gefunden, entfernt
    failed = pyqtSignal(str)

    def __init__(self, db_path, exiftool_path: str | None = None,
                 excluded: list[str] | None = None) -> None:
        super().__init__()
        self._db_path = db_path
        self._exiftool_path = exiftool_path
        self._excluded = [str(Path(p)) for p in (excluded or [])]
        self._db: Database | None = None
        self._exif: ExifTool | None = None
        self._cancel = False
        self._done = 0          # bisher gelesene Metadatensätze
        self._gewarnt = False   # exiftool-Hinweis nur einmal

    def cancel(self) -> None:
        self._cancel = True

    @pyqtSlot(list)
    def scan(self, roots: list[str]) -> None:
        try:
            self._db = Database(self._db_path)
            self._exif = ExifTool(self._exiftool_path or None)
            found = 0
            removed = 0
            self._besucht: set[str] = set()

            for root in roots:
                if self._cancel:
                    break
                root_path = Path(root)
                if not root_path.is_dir():
                    continue
                for folder, count, gone in self._walk(root_path):
                    found += count
                    removed += gone
                    # Metadaten gleich hinterher, Ordner für Ordner. Vorher
                    # lief das erst NACH dem gesamten Durchlauf - bei einer
                    # großen Bibliothek standen die Bilder deshalb lange
                    # unter „ohne Aufnahmedatum".
                    if count:
                        self._read_metadata(begrenzt=True)
                    self.folder_done.emit(folder, count)
                    self.progress.emit(f"Eingelesen: {folder}", found)
                if self._cancel:
                    break

                removed += self._verschwundene_ordner(root_path)

            self._db.commit()
            if not self._cancel:
                self._read_metadata()      # Rest nachziehen
            if not self._cancel:
                self._texte_nachlesen()
            self._db.commit()
            self.finished.emit(found, removed)
        except Exception as exc:  # Hintergrundthread darf nicht still sterben
            import traceback
            self.failed.emit(f"{exc}\n\n{traceback.format_exc()}")
        finally:
            if self._exif is not None:
                self._exif.stop()
            if self._db is not None:
                self._db.close()

    # -- Ordnerdurchlauf -----------------------------------------------

    def _verschwundene_ordner(self, wurzel: Path) -> int:
        """Einträge aus Ordnern entfernen, die es nicht mehr gibt.

        os.walk kommt an einem gelöschten Ordner nie vorbei, seine
        Bilder blieben deshalb für immer im Index. Vorsicht bei
        Netzlaufwerken: entfernt wird nur, solange die Wurzel selbst
        noch antwortet.
        """
        weg = 0
        for ordner in self._db.ordner_unter(str(wurzel)):
            if ordner in self._besucht or Path(ordner).exists():
                continue
            if not wurzel.is_dir():
                break
            weg += self._db.delete_missing(ordner, set())
        return weg

    def _texte_nachlesen(self) -> None:
        """Einmalig: Titel und Stichwörter aus schon gelesenen JPEGs.

        Bis 0.4.2 wurden sie nicht gelesen, und was einmal als gelesen
        gilt, kommt nie wieder dran. Angefasst werden NUR die drei
        Textfelder - Bewertungen, die allein im Index stehen, bleiben.
        """
        if self._db.merker("texte_nachgelesen"):
            return
        zeilen = self._db.ohne_texte()
        for i in range(0, len(zeilen), _METADATA_BATCH):
            if self._cancel:
                return
            teil = zeilen[i:i + _METADATA_BATCH]
            gelesen = read_fast([z["path"] for z in teil])
            for zeile in teil:
                meta = gelesen.get(str(Path(zeile["path"]))) or {}
                if meta.get("title") or meta.get("caption") or meta.get("keywords"):
                    self._db.texte_nachtragen(zeile["id"], meta)
            self._db.commit()
            self.progress.emit(
                f"Titel und Stichwörter: {min(i + _METADATA_BATCH, len(zeilen))} "
                f"von {len(zeilen)}", self._done)
        self._db.merker_setzen("texte_nachgelesen", "1")

    def _walk(self, root: Path):
        for dirpath, dirnames, filenames in os.walk(root):
            if self._cancel:
                return
            dirnames[:] = sorted(d for d in dirnames if not ordner_uebergehen(d))

            folder = str(Path(dirpath))
            self._besucht.add(folder)
            if self._is_excluded(folder):
                # Nicht hineinlaufen: der ganze Zweig bleibt draußen
                dirnames[:] = []
                continue
            self.ordner_beginnt.emit(folder)
            seen: set[str] = set()
            # ERST alle Dateien ansehen, DANN schreiben. Vorher stand jedes
            # stat() zwischen zwei Schreibbefehlen, und damit blieb die
            # Datenbank für bis zu 500 Dateien gesperrt. Auf langsamen
            # Laufwerken sind das viele Sekunden, und so lange stand das
            # Fenster, sobald es selbst etwas schreiben wollte (Stern,
            # Blättern in der Lupe, Maße einer Kachel). Gemessen bei 8 ms
            # je Datei: 25 s Stillstand für einen Stern.
            gefunden: list[tuple[str, str, str, os.stat_result]] = []

            for name in sorted(filenames):
                ext = Path(name).suffix.lower()
                if ext not in IMAGE_EXTS or datei_uebergehen(name):
                    continue
                full = str(Path(dirpath) / name)
                # Gesehen ist gesehen, auch wenn stat() gleich scheitert:
                # bricht das Netzlaufwerk mitten im Ordner weg, dürfen
                # die übrigen Zeilen nicht als verschwunden gelten.
                seen.add(full)
                try:
                    stat = os.stat(full)
                except OSError:
                    continue
                gefunden.append((full, name, ext, stat))
                if len(gefunden) % _COMMIT_EVERY == 0:
                    if self._cancel:
                        return
                    self.progress.emit(
                        f"Sehe nach: {folder} ({len(gefunden)} Dateien)",
                        len(gefunden))

            count = len(gefunden)
            for i in range(0, count, _COMMIT_EVERY):
                for full, name, ext, stat in gefunden[i:i + _COMMIT_EVERY]:
                    self._db.upsert_file(
                        path=full,
                        folder=folder,
                        # Der Mac liefert „ü" gern als u + Trema. Der Pfad
                        # bleibt, wie er ist; Anzeige und Suche nicht.
                        filename=unicodedata.normalize("NFC", name),
                        ext=ext,
                        is_raw=ext in RAW_EXTS,
                        filesize=stat.st_size,
                        mtime=stat.st_mtime,
                    )
                self._db.commit()

            gone = self._db.delete_missing(folder, seen) if seen or count == 0 else 0
            if count or gone:
                yield folder, count, gone

        self._db.commit()

    def _is_excluded(self, folder: str) -> bool:
        for blocked in self._excluded:
            if folder == blocked or folder.startswith(blocked.rstrip("/\\") + os.sep):
                return True
        return False

    # -- Metadaten -----------------------------------------------------

    def _read_metadata(self, begrenzt: bool = False) -> None:
        """Metadaten nachziehen.

        Zwei Wege, und der schnelle ist der Normalfall:

          * JPEG, TIFF und Ähnliches liest Pillow direkt - 0,4 ms je
            Datei. Aufnahmedatum, Kamera, Objektiv, Maße, Bewertung und
            Farbmarkierung stehen damit ohne fremdes Programm bereit.
          * RAW-Dateien und alles, was Pillow nicht öffnen konnte, gehen
            über exiftool.

        Früher lief ALLES über exiftool. Das kostete bei kleinen Stapeln
        18 ms je Datei, weil der Prozessstart nicht ins Gewicht fällt,
        wenn nur 60 Dateien folgen.

        begrenzt=True verarbeitet nur einen Durchgang - so bleibt der
        Ordnerdurchlauf zügig und die Daten trudeln trotzdem laufend ein.
        """
        while not self._cancel:
            rows = self._db.pending_metadata(_METADATA_BATCH)
            if not rows:
                break

            schnell = [r for r in rows if not r["is_raw"]]
            langsam = [r for r in rows if r["is_raw"]]

            gelesen: dict[str, dict] = {}
            if schnell:
                try:
                    gelesen = read_fast([r["path"] for r in schnell])
                except Exception:
                    gelesen = {}
                # Was Pillow nicht öffnen konnte, kommt zu exiftool
                langsam += [r for r in schnell
                            if str(Path(r["path"])) not in gelesen]

            if langsam:
                if self._exif and self._exif.available:
                    gelesen.update(
                        self._mit_exiftool([r["path"] for r in langsam]))
                elif not self._gewarnt:
                    self._gewarnt = True
                    self.progress.emit(
                        "exiftool nicht gefunden - RAW-Dateien bleiben ohne "
                        "Aufnahmedatum", 0)

            extra = self._read_sidecars(rows)

            for row in rows:
                meta = gelesen.get(str(Path(row["path"])))
                zusatz = extra.get(row["id"])
                if meta is not None and zusatz:
                    # Sidecar gewinnt: dort steht, was Lightroom oder wir
                    # zuletzt geschrieben haben.
                    for key, value in zusatz.items():
                        if value not in (None, "", 0) or key == "rating":
                            meta[key] = value
                # Auch Unlesbares als erledigt markieren, sonst Endlosschleife -
                # aber ohne zu überschreiben, was schon bekannt ist.
                if meta is None:
                    self._db.metadaten_unlesbar(row["id"])
                else:
                    self._db.store_metadata(row["id"], meta)
                self._done += 1

            self._db.commit()
            self.progress.emit(f"Metadaten gelesen: {self._done}", self._done)
            if begrenzt:
                return

    def _mit_exiftool(self, pfade: list[str]) -> dict[str, dict]:
        """In kleinen Stapeln lesen; reißt EINE Datei exiftool mit,
        geht dieser Stapel einzeln weiter."""
        ergebnis: dict[str, dict] = {}
        for i in range(0, len(pfade), _EXIFTOOL_BATCH):
            teil = pfade[i:i + _EXIFTOOL_BATCH]
            if self._cancel:
                break
            try:
                ergebnis.update(self._exif.read_batch(teil))
                continue
            except Exception:
                pass
            for pfad in teil:
                if self._cancel:
                    break
                try:
                    ergebnis.update(self._exif.read_batch([pfad]))
                except Exception:
                    continue
        return ergebnis

    def _read_sidecars(self, rows) -> dict[int, dict]:
        """Liest vorhandene XMP-Sidecars zu RAW-Dateien.

        exiftool liest beim Aufruf auf die RAW-Datei den danebenliegenden
        Sidecar nicht mit - Bewertungen aus Lightroom oder aus Wimmich
        selbst waeren sonst nach dem nächsten Durchlauf wieder weg.
        """
        wanted: dict[str, int] = {}
        for row in rows:
            if not row["is_raw"]:
                continue
            sidecar = Path(row["path"]).with_suffix(".xmp")
            if sidecar.exists():
                wanted[str(sidecar)] = row["id"]
        if not wanted or not self._exif or not self._exif.available:
            return {}

        data = self._mit_exiftool(list(wanted))
        result: dict[int, dict] = {}
        for sidecar_path, photo_id in wanted.items():
            meta = data.get(str(Path(sidecar_path)))
            if meta:
                result[photo_id] = {
                    key: meta.get(key)
                    for key in ("rating", "label", "title", "caption", "keywords")
                }
        return result
