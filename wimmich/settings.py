"""Einstellungsfenster.

Drei Reiter: Bibliothek (Ordner verwalten), Ansicht, Immich.
Der Dialog ändert nichts von selbst - er liefert am Ende ein Wörterbuch
mit den neuen Werten, plus die Liste der Ordner, die entfernt werden
sollen. Das Aufräumen macht das Hauptfenster, weil dazu die Datenbank
gehört.
"""

from __future__ import annotations

from pathlib import Path

from PyQt6.QtCore import Qt
from PyQt6.QtWidgets import (
    QAbstractItemView, QCheckBox, QComboBox, QDialog, QDialogButtonBox,
    QFileDialog, QFormLayout, QFrame, QHBoxLayout, QHeaderView, QInputDialog,
    QLabel, QLineEdit, QListWidget, QListWidgetItem, QMessageBox, QPushButton,
    QScrollArea, QSpinBox, QTabWidget, QTreeWidget, QTreeWidgetItem,
    QVBoxLayout, QWidget,
)

from . import marks, theme
from .config import Serverkonto
from .immich import ImmichClient, ImmichError, normalise_base_url

# Die Rechte, die Wimmich am Immich-Schlüssel braucht - in Immichs eigener
# Gruppierung und Reihenfolge, damit sich die Liste dort von oben nach
# unten abhaken lässt. Immich bietet nur Kreuzchen, kein Einfügefeld; ein
# Kopierblock wäre also nutzlos.
#
# asset.view fehlte lange und war die Ursache der 403 bei Server-
# Vorschauen (Diagnose 0.3.29): es ist von asset.read und asset.download
# GETRENNT.
IMMICH_RECHTE: tuple[tuple[str, tuple[tuple[str, str], ...]], ...] = (
    ("asset", (
        ("read", "Bilder und ihre Angaben lesen (Abgleich, Suche)"),
        ("view", "Vorschauen vom Server anzeigen - ohne dies: 403"),
        ("download", "Originale vom Server holen"),
        ("upload", "fehlende Bilder hochladen"),
        ("delete", "Bilder in Immichs Papierkorb legen"),
    )),
    ("album", (
        ("read", "Alben und ihren Inhalt lesen"),
        ("create", "neues Album anlegen"),
        ("update", "Album umbenennen"),
        ("delete", "Album löschen"),
    )),
    ("albumAsset", (
        ("create", "Bilder in ein Album legen"),
        ("delete", "Bilder aus einem Album nehmen"),
    )),
    ("albumUser", (
        ("create", "Album für ein anderes Immich-Konto freigeben"),
    )),
    ("sharedLink", (
        ("create", "öffentlichen Link zu einem Album anlegen"),
        ("read", "vorhandene Freigaben auflisten"),
        ("update", "Freigabe nachträglich ändern"),
        ("delete", "Freigabe zurücknehmen"),
    )),
    ("person", (
        ("read", "Personen aus Immichs Gesichtserkennung holen"),
        ("update", "Person umbenennen (Erkunden → Personen)"),
        ("merge", "zwei Personen zusammenführen"),
    )),
    ("user", (
        ("read", "eigener Anmeldename und die Kontenliste beim Freigeben"),
    )),
    ("server", (
        ("about", "Serverversion bei „Verbindung prüfen“"),
    )),
)

RECHTE_ANZAHL = sum(len(rechte) for _, rechte in IMMICH_RECHTE)


class SettingsDialog(QDialog):
    """Alles, was man einstellen kann, an einer Stelle."""

    def __init__(self, config, parent=None) -> None:
        super().__init__(parent)
        self.config = config
        self.removed_folders: list[str] = []
        # Arbeitskopie: alles wird erst beim Speichern übernommen.
        self._konten: list[Serverkonto] = config.server_liste()
        self._spalten_konten: list[Serverkonto] = []
        self._zuordnung: dict[str, list[str]] = {
            pfad: list(kennungen)
            for pfad, kennungen in config.ordner_zuordnung().items()}
        self._offenes_konto = -1     # welcher Server gerade im Formular steht

        self.setWindowTitle("Einstellungen")
        self.setMinimumSize(620, 480)

        layout = QVBoxLayout(self)
        self.tabs = QTabWidget()
        self.tabs.addTab(self._library_tab(), "Bibliothek")
        self.tabs.addTab(self._view_tab(), "Ansicht")
        self.tabs.addTab(self._immich_tab(), "Immich")
        layout.addWidget(self.tabs)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save
            | QDialogButtonBox.StandardButton.Cancel
        )
        # Qt beschriftet die Knöpfe je nach Systemsprache; hier fest auf Deutsch
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Speichern")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Abbrechen")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    # -- Reiter Bibliothek ---------------------------------------------

    def _library_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)

        layout.addWidget(_hint(
            "Wimmich liest diese Ordner. Es wird nichts verschoben, "
            "umbenannt oder gelöscht."
        ))

        # Eine Zeile je Ordner, eine Spalte je Server. Das Kreuzchen
        # sagt: aus diesem Ordner geht etwas auf diesen Server. OHNE
        # Kreuzchen wird von dort NICHTS hochgeladen.
        self.folder_list = QTreeWidget()
        self.folder_list.setRootIsDecorated(False)
        self.folder_list.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection
        )
        self.folder_list.itemSelectionChanged.connect(self._update_buttons)
        layout.addWidget(self.folder_list, 1)
        self._ordner_spalten_aufbauen(self.config.libraries)

        row = QHBoxLayout()
        add_button = QPushButton("Ordner hinzufügen")
        add_button.clicked.connect(self._add_folder)
        row.addWidget(add_button)

        self.remove_button = QPushButton("Aus Wimmich entfernen")
        self.remove_button.clicked.connect(self._remove_folder)
        self.remove_button.setEnabled(False)
        row.addWidget(self.remove_button)
        row.addStretch(1)
        layout.addLayout(row)

        self.library_note = QLabel("")
        self.library_note.setStyleSheet(
            f"color: {theme.TEXT_MUTED}; font-size: 14px;"
        )
        self.library_note.setWordWrap(True)
        layout.addWidget(self.library_note)
        return page

    # -- Ordner x Server ------------------------------------------------

    def _ordner_pfade(self) -> list[str]:
        wurzel = self.folder_list.invisibleRootItem()
        return [wurzel.child(i).text(0) for i in range(wurzel.childCount())]

    def _ordner_spalten_aufbauen(self, pfade: list[str] | None = None) -> None:
        """Tabelle neu aufziehen - nötig, sobald sich die Serverliste ändert.

        Die Kreuzchen werden dabei mitgenommen: sie stehen in
        _zuordnung, nicht im Widget. Sonst wäre jede Änderung an der
        Serverliste ein stiller Datenverlust.
        """
        if pfade is None:
            pfade = self._ordner_pfade()
        self._merke_zuordnung()
        self.folder_list.clear()
        # Merken, welche Server zu den Spalten gehören: _merke_zuordnung
        # liest die Kreuzchen später gegen genau diese Reihenfolge.
        self._spalten_konten = list(self._konten)
        kopf = ["Ordner"] + [k.anzeige for k in self._konten]
        self.folder_list.setColumnCount(len(kopf))
        self.folder_list.setHeaderLabels(kopf)
        self.folder_list.header().setSectionResizeMode(
            0, QHeaderView.ResizeMode.Stretch)
        for pfad in pfade:
            eintrag = QTreeWidgetItem([pfad])
            eintrag.setToolTip(0, pfad)
            zugeordnet = self._zuordnung.get(pfad, [])
            for spalte, konto in enumerate(self._konten, start=1):
                eintrag.setCheckState(
                    spalte,
                    Qt.CheckState.Checked if konto.kennung in zugeordnet
                    else Qt.CheckState.Unchecked)
                eintrag.setToolTip(spalte, f"Hochladen auf {konto.anzeige}")
            self.folder_list.addTopLevelItem(eintrag)
        for spalte in range(1, len(kopf)):
            self.folder_list.resizeColumnToContents(spalte)
        if hasattr(self, "library_note"):
            self.library_note.setText(self._ordner_hinweis())

    def _merke_zuordnung(self) -> None:
        """Kreuzchen aus der Tabelle in _zuordnung sichern."""
        wurzel = self.folder_list.invisibleRootItem()
        if self.folder_list.columnCount() < 2:
            return
        for i in range(wurzel.childCount()):
            eintrag = wurzel.child(i)
            gewaehlt = [k.kennung for spalte, k in enumerate(self._spalten_konten,
                                                             start=1)
                        if eintrag.checkState(spalte) == Qt.CheckState.Checked]
            self._zuordnung[eintrag.text(0)] = gewaehlt

    def _ordner_hinweis(self) -> str:
        if not self._konten:
            return ("Noch kein Immich-Server eingetragen — es wird nichts "
                    "hochgeladen. Server anlegen im Reiter Immich.")
        ohne = [p for p in self._ordner_pfade() if not self._zuordnung.get(p)]
        if ohne:
            return (f"{len(ohne)} Ordner ohne Serverkreuzchen — aus diesen "
                    "wird nichts hochgeladen.")
        return ""

    def _update_buttons(self) -> None:
        self.remove_button.setEnabled(bool(self.folder_list.selectedItems()))

    def _add_folder(self) -> None:
        folder = QFileDialog.getExistingDirectory(self, "Fotoordner wählen")
        if not folder:
            return
        folder = str(Path(folder).resolve())
        if folder in self._ordner_pfade():
            return
        # Bei genau einem Server ist die Zuordnung eindeutig - sonst
        # stünde der neue Ordner ohne Kreuzchen da und niemand
        # verstünde, warum nichts hochgeht.
        self._merke_zuordnung()
        self._zuordnung[folder] = ([self._konten[0].kennung]
                                   if len(self._konten) == 1 else [])
        self._ordner_spalten_aufbauen([*self._ordner_pfade(), folder])
        if folder in self.removed_folders:
            self.removed_folders.remove(folder)

    def _remove_folder(self) -> None:
        items = self.folder_list.selectedItems()
        if not items:
            return
        names = "\n".join(item.text(0) for item in items)
        answer = QMessageBox.question(
            self, "Ordner entfernen",
            f"Diese Ordner aus Wimmich entfernen?\n\n{names}\n\n"
            "Die Bilder auf der Platte bleiben unangetastet — es "
            "verschwinden nur die Einträge aus dem Index.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._merke_zuordnung()
        wurzel = self.folder_list.invisibleRootItem()
        for item in items:
            self.removed_folders.append(item.text(0))
            self._zuordnung.pop(item.text(0), None)
            wurzel.removeChild(item)
        self.library_note.setText(
            f"{len(self.removed_folders)} Ordner werden beim Speichern entfernt."
        )
        self._update_buttons()

    # -- Reiter Ansicht ------------------------------------------------

    def _view_tab(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        form.setSpacing(10)

        self.theme_box = QComboBox()
        self.theme_box.addItem("Dunkel", "dunkel")
        self.theme_box.addItem("Hell", "hell")
        index = self.theme_box.findData(self.config["theme"] or "dunkel")
        self.theme_box.setCurrentIndex(max(0, index))
        form.addRow("Erscheinungsbild", self.theme_box)

        self.grid_size = QSpinBox()
        self.grid_size.setRange(90, 400)
        self.grid_size.setSingleStep(10)
        self.grid_size.setValue(int(self.config["grid_size"]))
        self.grid_size.setSuffix(" px")
        form.addRow("Kachelgröße", self.grid_size)

        self.thumb_size = QSpinBox()
        self.thumb_size.setRange(128, 512)
        self.thumb_size.setSingleStep(32)
        self.thumb_size.setValue(int(self.config["thumb_size"]))
        self.thumb_size.setSuffix(" px")
        form.addRow("Vorschau im Cache", self.thumb_size)
        form.addRow("", _hint(
            "Eine geänderte Vorschaugröße wirkt erst nach dem Leeren "
            "des Vorschau-Caches."
        ))

        self.prefer_raw = QCheckBox("RAW vertritt den Stapel (sonst JPEG)")
        self.prefer_raw.setChecked(bool(self.config["prefer_raw"]))
        form.addRow("Stapel", self.prefer_raw)

        self.label_set = QComboBox()
        for code, labels in marks.LABEL_SETS.items():
            self.label_set.addItem(f"{code}  ({', '.join(labels[:3])} …)", code)
        index = self.label_set.findData(self.config["label_set"] or "de")
        self.label_set.setCurrentIndex(max(0, index))
        form.addRow("Farbmarkierungen", self.label_set)
        form.addRow("", _hint(
            "Muss zur Sprache des Farbmarkierungssatzes in Lightroom passen, "
            "sonst zeigt Lightroom die Markierung weiß an. Gelesen wird "
            "immer in allen Sprachen."
        ))

        self.write_xmp = QCheckBox(
            "Bewertungen und Farben in die Datei schreiben (XMP)"
        )
        self.write_xmp.setChecked(bool(self.config["write_xmp"]))
        form.addRow("Metadaten", self.write_xmp)
        return page

    # -- Reiter Immich -------------------------------------------------

    def _immich_tab(self) -> QWidget:
        """Der Reiter steckt in einem Rollbereich.

        Mit der Rechteliste ist er höher als das Fenster; ohne
        Rollbereich zöge er die Mindestgröße des Dialogs mit hoch
        (gemessen 0.3.41: 489 → 704 px).
        """
        page = QWidget()
        layout = QVBoxLayout(page)

        # -- Serverliste --
        layout.addWidget(_hint(
            "Wimmich kann mehrere Immich-Server bedienen. Das Kreuzchen "
            "blendet einen Server samt seinen Alben und Personen aus, ohne "
            "ihn zu löschen. Welcher Ordner auf welchen Server geht, steht "
            "im Reiter Bibliothek."))

        self.server_list = QListWidget()
        self.server_list.setMaximumHeight(120)
        self.server_list.currentRowChanged.connect(self._server_gewechselt)
        self.server_list.itemChanged.connect(self._sichtbarkeit_gewechselt)
        layout.addWidget(self.server_list)

        knopfreihe = QHBoxLayout()
        neu_knopf = QPushButton("Server hinzufügen")
        neu_knopf.clicked.connect(self._server_hinzufuegen)
        knopfreihe.addWidget(neu_knopf)
        self.server_weg_knopf = QPushButton("Server entfernen")
        self.server_weg_knopf.clicked.connect(self._server_entfernen)
        knopfreihe.addWidget(self.server_weg_knopf)
        knopfreihe.addStretch(1)
        layout.addLayout(knopfreihe)
        layout.addWidget(_trennlinie())

        form = QFormLayout()
        form.setSpacing(10)

        self.name_edit = QLineEdit("")
        self.name_edit.setPlaceholderText("Zuhause, Büro, Archiv …")
        self.name_edit.textChanged.connect(self._namen_nachziehen)
        form.addRow("Name", self.name_edit)

        self.url_edit = QLineEdit("")
        self.url_edit.setPlaceholderText("https://fotos.example.de")
        form.addRow("Serveradresse", self.url_edit)

        self.key_edit = QLineEdit("")
        self.key_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_edit.setPlaceholderText("API-Schlüssel aus den Kontoeinstellungen")
        form.addRow("Schlüssel", self.key_edit)

        self.upload_box = QCheckBox("Fehlende Bilder hochladen")
        form.addRow("", self.upload_box)

        self.people_box = QCheckBox("Personen holen (Gesichtserkennung des Servers)")
        form.addRow("", self.people_box)

        self.auto_box = QCheckBox("Laufend abgleichen, solange die Verbindung steht")
        form.addRow("", self.auto_box)

        self.interval = QSpinBox()
        self.interval.setRange(1, 720)
        self.interval.setSuffix(" Minuten")
        form.addRow("Abstand", self.interval)

        self.watch_box = QCheckBox("Auf Änderungen in den Ordnern reagieren")
        self.watch_box.setChecked(bool(self.config["watch_folders"]))
        form.addRow("", self.watch_box)
        layout.addLayout(form)
        self._server_felder = (self.name_edit, self.url_edit, self.key_edit,
                               self.upload_box, self.people_box, self.auto_box,
                               self.interval)

        layout.addWidget(_hint(
            "Der Schlüssel steht in Immich unter Kontoeinstellungen → "
            "API-Schlüssel. Am besten einen eigenen nur für Wimmich, mit "
            "genau diesen Rechten:"
        ))

        layout.addWidget(self._rechte_block())
        layout.addWidget(_trennlinie())

        self.result_label = QLabel("")
        self.result_label.setWordWrap(True)
        layout.addWidget(self.result_label)

        test_button = QPushButton("Verbindung prüfen")
        test_button.clicked.connect(self._test)
        layout.addWidget(test_button)

        layout.addWidget(_hint(
            "Die Ordner auf der Platte bleiben führend, Immich ist der "
            "Spiegel. Vom Server geholt werden Vorschauen; Originale nur "
            "auf ausdrücklichen Wunsch. Der Schlüssel liegt im Klartext in "
            "der config.json im Benutzerprofil."
        ))
        layout.addStretch(1)

        self._serverliste_fuellen()

        rollbereich = QScrollArea()
        rollbereich.setWidget(page)
        rollbereich.setWidgetResizable(True)
        rollbereich.setFrameShape(QFrame.Shape.NoFrame)
        return rollbereich

    # -- Serververwaltung ------------------------------------------------

    def _serverliste_fuellen(self, auswahl: int = 0) -> None:
        gesperrt = self.server_list.blockSignals(True)
        self.server_list.clear()
        for konto in self._konten:
            eintrag = QListWidgetItem(
                f"{konto.anzeige}   {konto.url}" if konto.url else konto.anzeige)
            eintrag.setFlags(eintrag.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            eintrag.setCheckState(Qt.CheckState.Checked if konto.sichtbar
                                  else Qt.CheckState.Unchecked)
            eintrag.setToolTip("Kreuzchen weg: Server bleibt eingetragen, "
                               "taucht aber nirgends mehr auf.")
            self.server_list.addItem(eintrag)
        self.server_list.blockSignals(gesperrt)
        self._offenes_konto = -1
        if self._konten:
            self.server_list.setCurrentRow(min(auswahl, len(self._konten) - 1))
        else:
            self._formular_fuellen(None)
        self.server_weg_knopf.setEnabled(bool(self._konten))

    def _formular_fuellen(self, konto: Serverkonto | None) -> None:
        an = konto is not None
        for feld in self._server_felder:
            feld.setEnabled(an)
        self.name_edit.setText(konto.name if an else "")
        self.url_edit.setText(konto.url if an else "")
        self.key_edit.setText(konto.key if an else "")
        self.upload_box.setChecked(konto.upload if an else True)
        self.people_box.setChecked(konto.people if an else True)
        self.auto_box.setChecked(konto.auto if an else True)
        self.interval.setValue(int(konto.interval_min) if an else 15)
        erledigt = konto.rechte_ok if an else []
        for voll, box in self.rechte_boxen.items():
            box.setChecked(voll in erledigt)
            box.setEnabled(an)
        self.result_label.setText("")

    def _formular_sichern(self) -> None:
        """Das offene Formular in die Arbeitskopie zurückschreiben.

        Muss VOR jedem Wechsel laufen - sonst wäre der eben getippte
        Schlüssel weg, sobald ein anderer Server angeklickt wird.
        """
        if not (0 <= self._offenes_konto < len(self._konten)):
            return
        konto = self._konten[self._offenes_konto]
        konto.name = self.name_edit.text().strip()
        konto.url = normalise_base_url(self.url_edit.text())
        konto.key = self.key_edit.text().strip()
        konto.upload = self.upload_box.isChecked()
        konto.people = self.people_box.isChecked()
        konto.auto = self.auto_box.isChecked()
        konto.interval_min = self.interval.value()
        konto.rechte_ok = [name for name, box in self.rechte_boxen.items()
                           if box.isChecked()]

    def _server_gewechselt(self, zeile: int) -> None:
        self._formular_sichern()
        self._offenes_konto = zeile
        self._formular_fuellen(self._konten[zeile]
                               if 0 <= zeile < len(self._konten) else None)

    def _sichtbarkeit_gewechselt(self, eintrag: QListWidgetItem) -> None:
        zeile = self.server_list.row(eintrag)
        if 0 <= zeile < len(self._konten):
            self._konten[zeile].sichtbar = (
                eintrag.checkState() == Qt.CheckState.Checked)

    def _namen_nachziehen(self, text: str) -> None:
        """Den Namen sofort in Liste und Spaltenkopf zeigen."""
        zeile = self._offenes_konto
        if not (0 <= zeile < len(self._konten)):
            return
        self._konten[zeile].name = text.strip()
        eintrag = self.server_list.item(zeile)
        if eintrag is not None:
            gesperrt = self.server_list.blockSignals(True)
            eintrag.setText(f"{self._konten[zeile].anzeige}   "
                            f"{self._konten[zeile].url}".rstrip())
            self.server_list.blockSignals(gesperrt)
        kopf = self.folder_list.headerItem()
        if kopf is not None and zeile + 1 < self.folder_list.columnCount():
            kopf.setText(zeile + 1, self._konten[zeile].anzeige)

    def _naechste_kennung(self) -> str:
        """Kennung, die weder vergeben noch in dieser Sitzung schon neu ist."""
        return self.config.naechste_serverkennung(
            k.kennung for k in self._konten)

    def _server_hinzufuegen(self) -> None:
        name, ok = QInputDialog.getText(self, "Server hinzufügen",
                                        "Name (frei wählbar):")
        if not ok:
            return
        self._formular_sichern()
        self._konten.append(Serverkonto(kennung=self._naechste_kennung(),
                                        name=name.strip()))
        self._ordner_spalten_aufbauen()
        self._serverliste_fuellen(len(self._konten) - 1)
        self.url_edit.setFocus()

    def _server_entfernen(self) -> None:
        zeile = self.server_list.currentRow()
        if not (0 <= zeile < len(self._konten)):
            return
        konto = self._konten[zeile]
        antwort = QMessageBox.question(
            self, "Server entfernen",
            f"„{konto.anzeige}\u201c aus Wimmich entfernen?\n\n"
            "Auf dem Server selbst ändert sich nichts. Seine Alben und "
            "Personen verschwinden beim nächsten Abgleich aus Wimmich.\n\n"
            "Nur ausblenden geht auch: das Kreuzchen in der Liste.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No)
        if antwort != QMessageBox.StandardButton.Yes:
            return
        self._formular_sichern()
        self._konten.pop(zeile)
        self._offenes_konto = -1
        for pfad, kennungen in self._zuordnung.items():
            self._zuordnung[pfad] = [k for k in kennungen
                                     if k != konto.kennung]
        self._ordner_spalten_aufbauen()
        self._serverliste_fuellen(max(0, zeile - 1))

    # -- Rechteliste ---------------------------------------------------

    def _rechte_block(self) -> QWidget:
        """Die nötigen Rechte zum Abhaken, in Immichs Gruppierung.

        Die Kreuzchen ändern nichts - Wimmich kann in Immich keine Rechte
        setzen. Sie merken sich nur, was schon erledigt ist, und stehen
        beim nächsten Öffnen wieder da.
        """
        block = QWidget()
        spalte = QVBoxLayout(block)
        spalte.setContentsMargins(0, 0, 0, 0)
        spalte.setSpacing(6)

        titel = QLabel(f"Nötige Rechte am Schlüssel ({RECHTE_ANZAHL})")
        titel.setStyleSheet("font-weight: 600;")
        spalte.addWidget(titel)
        spalte.addWidget(_hint(
            "Immich hat dort nur Kreuzchen — diese Liste ist zum Abhaken. "
            "Fehlt asset.view, bleiben Server-Vorschauen leer (403)."
        ))

        # Die Kreuzchen gehören zum GEWÄHLTEN Server und werden von
        # _formular_fuellen() gesetzt - jeder Schlüssel hat seine eigenen
        # Rechte.
        erledigt: list[str] = []
        self.rechte_boxen: dict[str, QCheckBox] = {}

        for gruppe, rechte in IMMICH_RECHTE:
            zeile = QHBoxLayout()
            zeile.setSpacing(12)
            name = QLabel(gruppe)
            name.setMinimumWidth(120)
            name.setStyleSheet(f"color: {theme.TEXT_MUTED};")
            zeile.addWidget(name)
            for recht, wozu in rechte:
                voll = f"{gruppe}.{recht}"
                box = QCheckBox(recht)
                box.setToolTip(f"{voll} — {wozu}")
                box.setChecked(voll in erledigt)
                self.rechte_boxen[voll] = box
                zeile.addWidget(box)
            zeile.addStretch(1)
            spalte.addLayout(zeile)
        return block

    def _test(self) -> None:
        url = normalise_base_url(self.url_edit.text())
        if not url or not self.key_edit.text().strip():
            self._say("Adresse und Schlüssel werden beide gebraucht.", False)
            return
        self.result_label.setText("Wird geprüft …")
        self.result_label.repaint()

        try:
            info = ImmichClient(url, self.key_edit.text()).connect()
        except ImmichError as exc:
            self._say(str(exc), False)
            return

        parts = [f"Verbunden mit Immich {info.version or '(Version unbekannt)'}"]
        if info.user:
            parts.append(f"als {info.user}")
        if not info.plural_paths:
            parts.append("— älterer Server, Endpunkte in Einzahl erkannt")
        self._say(" ".join(parts), True)

    def _say(self, text: str, good: bool) -> None:
        colour = "#5ac37a" if good else "#ff6b6b"
        self.result_label.setStyleSheet(f"color: {colour}; font-size: 14px;")
        self.result_label.setText(text)

    # -- Ergebnis ------------------------------------------------------

    def values(self) -> dict:
        self._merke_zuordnung()
        pfade = self._ordner_pfade()
        return {
            "libraries": pfade,
            "theme": self.theme_box.currentData(),
            "grid_size": self.grid_size.value(),
            "thumb_size": self.thumb_size.value(),
            "prefer_raw": self.prefer_raw.isChecked(),
            "label_set": self.label_set.currentData(),
            "write_xmp": self.write_xmp.isChecked(),
            "watch_folders": self.watch_box.isChecked(),
            # Nur Ordner, die es noch gibt, und nur Kreuzchen für Server,
            # die es noch gibt - sonst wüchse die Zuordnung mit jeder
            # entfernten Zeile weiter.
            "ordner_server": {
                pfad: [k for k in self._zuordnung.get(pfad, [])
                       if k in {konto.kennung for konto in self._konten}]
                for pfad in pfade if self._zuordnung.get(pfad)},
        }

    def server_uebernehmen(self, config) -> None:
        """Die bearbeitete Serverliste in die Konfiguration schreiben.

        Gehört NICHT in values(): dort steht, was unverändert in die
        config.json geht; hier wird eine Liste von Serverkonten
        geschrieben. Läuft NACH values(), damit die Ordnerzuordnung
        schon auf die neuen Kennungen zeigt.
        """
        self._formular_sichern()
        config.server_speichern(self._konten)


def _trennlinie() -> QFrame:
    linie = QFrame()
    linie.setFrameShape(QFrame.Shape.HLine)
    linie.setStyleSheet(f"color: {theme.BORDER};")
    return linie


def _hint(text: str) -> QLabel:
    label = QLabel(text)
    label.setStyleSheet(f"color: {theme.TEXT_MUTED}; font-size: 14px;")
    label.setWordWrap(True)
    return label
