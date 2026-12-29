"""Sanduhr in der Mitte des Rasters, solange geladen wird.

Sie nimmt keine Mausklicks an: wer schon etwas sieht, kann darunter
weiterarbeiten.

Copyright (C) 2026 Harald Krichel. Freie Software unter der GNU GPL v3
oder später; siehe LICENSE. Ohne jede Gewährleistung.
"""

from __future__ import annotations

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer
from PyQt6.QtGui import QColor, QFont, QPainter, QPen, QPolygonF
from PyQt6.QtWidgets import QWidget

_TAKT_MS = 50
_RIESELN = 1.5       # Sekunden, bis der Sand unten ist
_KIPPEN = 0.4        # Sekunden für das Umdrehen


class Sanduhr(QWidget):
    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._text = ""
        self._zeit = 0.0
        self._takt = QTimer(self)
        self._takt.setInterval(_TAKT_MS)
        self._takt.timeout.connect(self._weiter)
        self.hide()

    def zeige(self, text: str) -> None:
        if text != self._text or not self.isVisible():
            self._text = text
            self.mittig()
        if not self.isVisible():
            self._zeit = 0.0
            self.show()
            self.raise_()
            self._takt.start()

    def weg(self) -> None:
        if self.isVisible():
            self._takt.stop()
            self.hide()

    def mittig(self) -> None:
        flaeche = self.parentWidget().rect()
        breite = self.fontMetrics().horizontalAdvance(self._text)
        breite = max(170, min(breite + 48, flaeche.width() - 20))
        self.resize(breite, 112)
        self.move(flaeche.center() - self.rect().center())
        self.update()

    def _weiter(self) -> None:
        self._zeit = (self._zeit + _TAKT_MS / 1000) % (_RIESELN + _KIPPEN)
        self.update()

    def paintEvent(self, _event) -> None:
        maler = QPainter(self)
        maler.setRenderHint(QPainter.RenderHint.Antialiasing)
        maler.setPen(Qt.PenStyle.NoPen)
        maler.setBrush(QColor(0, 0, 0, 190))
        maler.drawRoundedRect(QRectF(self.rect()), 14, 14)

        gerieselt = min(1.0, self._zeit / _RIESELN)
        kippt = max(0.0, (self._zeit - _RIESELN) / _KIPPEN)
        maler.save()
        maler.translate(self.width() / 2, 44)
        maler.rotate(180 * kippt)
        self._uhr(maler, gerieselt)
        maler.restore()

        schrift = QFont(self.font())
        maler.setFont(schrift)
        maler.setPen(QColor(255, 255, 255))
        zeile = self.fontMetrics().elidedText(
            self._text, Qt.TextElideMode.ElideMiddle, self.width() - 24)
        maler.drawText(QRectF(12, 80, self.width() - 24, 22),
                       Qt.AlignmentFlag.AlignCenter, zeile)

    @staticmethod
    def _uhr(maler: QPainter, gerieselt: float) -> None:
        halb, hoch = 15.0, 24.0
        sand = QColor(240, 180, 41)
        maler.setPen(Qt.PenStyle.NoPen)
        maler.setBrush(sand)
        # Oben: ein Dreieck, das zur Taille hin schrumpft
        rest = 1.0 - gerieselt
        if rest > 0.02:
            oben = rest ** 0.5 * 0.85
            maler.drawPolygon(QPolygonF([
                QPointF(-halb * oben, -hoch * oben),
                QPointF(halb * oben, -hoch * oben), QPointF(0, 0)]))
        # Unten: dasselbe, was oben fehlt, als wachsender Haufen
        if gerieselt > 0.02:
            leer = (1.0 - gerieselt * 0.72) ** 0.5
            maler.drawPolygon(QPolygonF([
                QPointF(-halb * leer, hoch * leer),
                QPointF(halb * leer, hoch * leer),
                QPointF(halb, hoch), QPointF(-halb, hoch)]))
        if 0.0 < gerieselt < 1.0:
            maler.drawRect(QRectF(-0.8, 0, 1.6, hoch - 1))
        glas = QPen(QColor(255, 255, 255), 2.4)
        glas.setCapStyle(Qt.PenCapStyle.RoundCap)
        glas.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        maler.setPen(glas)
        maler.setBrush(Qt.BrushStyle.NoBrush)
        maler.drawPolygon(QPolygonF([
            QPointF(-halb, -hoch), QPointF(halb, -hoch),
            QPointF(-halb, hoch), QPointF(halb, hoch)]))
        maler.drawLine(QPointF(-halb - 4, -hoch), QPointF(halb + 4, -hoch))
        maler.drawLine(QPointF(-halb - 4, hoch), QPointF(halb + 4, hoch))
