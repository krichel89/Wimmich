#!/usr/bin/env python3
"""Wimmich - Startpunkt.

Copyright (C) 2026 Harald Krichel. Freie Software unter der GNU GPL v3
oder später; siehe LICENSE. Ohne jede Gewährleistung.
"""

from __future__ import annotations

import sys

from PyQt6.QtCore import QLibraryInfo, QTranslator
from PyQt6.QtWidgets import QApplication

from wimmich import APP_NAME, __version__, theme
from wimmich.config import Config
from wimmich import crashlog
from wimmich.icon import app_icon
from wimmich.mainwindow import MainWindow
from wimmich.plattform import IST_MAC
from wimmich.splash import Startbild


def main() -> int:
    app = QApplication(sys.argv)
    if "--selbsttest" in sys.argv:
        from wimmich.selbsttest import lauf
        return lauf()
    app.setApplicationName(APP_NAME)
    app.setApplicationVersion(__version__)
    app.setOrganizationName("krichel")
    app.setStyle("Fusion")
    if IST_MAC:
        # Das Programmmenü („Wimmich ausblenden", „Dienste") stellt Qt.
        deutsch = QTranslator(app)
        if deutsch.load("qtbase_de", QLibraryInfo.path(
                QLibraryInfo.LibraryPath.TranslationsPath)):
            app.installTranslator(deutsch)
    # Im Mac-Paket kommt das Symbol aus der .icns; das hier gesetzte
    # verdrängte es im Dock.
    if not (IST_MAC and getattr(sys, "frozen", False)):
        app.setWindowIcon(app_icon())

    # Gespeichertes Erscheinungsbild (hell/dunkel) schon vor dem ersten
    # Fenster anwenden, damit nichts kurz im falschen Thema aufblitzt.
    startup_config = Config()
    theme.set_theme(str(startup_config["theme"] or "dunkel"))
    app.setStyleSheet(theme.STYLESHEET)

    # Fehlerhaken VOR dem ersten Fenster setzen: PyQt6 wuerde das
    # Programm sonst bei jeder unbehandelten Ausnahme in einem Slot
    # kommentarlos beenden.
    fenster: list = []
    crashlog.install(__version__, lambda: fenster[0] if fenster else None)

    # Startbild, solange das Hauptfenster entsteht: Datenbank oeffnen,
    # ggf. migrieren, Ordnerbaum aufbauen, exiftool starten - das dauert
    # sichtbar lange, und vorher passierte auf dem Schirm gar nichts.
    startbild = Startbild()
    startbild.starte("Datenbank wird geöffnet …")
    try:
        window = MainWindow(melde=startbild.melde)
    except Exception:
        startbild.fertig(None)
        raise
    fenster.append(window)
    window.show()
    startbild.fertig(window)
    wache = crashlog.haengerwache(__version__, window)  # noqa: F841
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
