"""Bildansicht mit Einpassung, Zoom und Verschieben.

Portiert aus Cammellos culling_view.CullImageView (PyQt5 → PyQt6). Das
Bedienmuster ist bewusst identisch, damit die Handgriffe aus Cammello
hier weiter sitzen:

  Klick        einpassen ⇄ 100 %, verankert an der Mausposition
  Ziehen       verschieben, solange gezoomt ist
  Doppelklick  Vollbild an/aus
  Mausrad      stufenlos zoomen
"""

from __future__ import annotations

from PyQt6.QtCore import QPointF, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QImage, QPainter, QPixmap
from PyQt6.QtWidgets import (
    QGraphicsPixmapItem, QGraphicsScene, QGraphicsView, QLabel, QPushButton,
)

from . import theme


class ImageView(QGraphicsView):
    """Zeigt ein Bild einpassend oder gezoomt."""

    zoom_requested = pyqtSignal()        # Klick: die volle Ebene wird gebraucht
    zoom_changed = pyqtSignal(float)     # aktueller Faktor, 1.0 = 100 %
    fullscreen_requested = pyqtSignal()
    blaettern = pyqtSignal(int)          # Pfeilknopf im Vollbild: -1 / +1
    vollbild_schliessen = pyqtSignal()   # ✕ im Vollbild

    # Zoombereich: nach unten die Einpassung bzw. 50 % - je nachdem, was
    # kleiner ist -, nach oben 200 %. Frueher waren 5 % bis 800 % erlaubt;
    # damit liess sich das Bild zu einem Punkt schrumpfen oder so weit
    # vergroessern, dass man die Orientierung verlor.
    MIN_ZOOM, MAX_ZOOM = 0.5, 2.0
    # Ein Mausrad-Rastpunkt (120 Einheiten) aendert die Vergroesserung um
    # diesen Faktor. Vorher waren es 1,25 bzw. 0,8 - bei Maeusen, die
    # mehrere Rastpunkte je Bewegung melden, sprang das Bild dadurch.
    WHEEL_STEP = 1.10

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._scene = QGraphicsScene(self)
        self._item = QGraphicsPixmapItem()
        self._item.setTransformationMode(Qt.TransformationMode.SmoothTransformation)
        self._scene.addItem(self._item)
        self.setScene(self._scene)

        self.setRenderHints(
            QPainter.RenderHint.SmoothPixmapTransform | QPainter.RenderHint.Antialiasing
        )
        self.setBackgroundBrush(QColor(theme.VIEWER_BG))
        self.setFrameShape(QGraphicsView.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setDragMode(QGraphicsView.DragMode.NoDrag)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)   # Tasten behandelt das Fenster

        self._fit = True
        self._source: QImage | None = None
        self._press_pos = None
        # Es war Originalgröße verlangt, gezeigt wird aber noch die
        # kleinere Fassung. Kommt die große, wird auf ECHTE 100 % gestellt.
        self._will_original = False
        self._klickstelle: tuple[float, float] | None = None
        # Das Fenster meldet, dass die Originalfassung unterwegs ist
        self.original_kommt = False

        # Statusanzeige unten rechts (Sterne, Farbe) - im Vollbild ist
        # die Statuszeile des Fensters nicht sichtbar.
        self.overlay = _overlay_label(self, 16)
        # Bildangaben oben links, mit i umschaltbar.
        self.info_overlay = _overlay_label(self, 14)
        self._vollbild_bauen()

    # -- Vollbild wie im Salon des Commons -----------------------------
    #
    # Vorlage ist fullView() aus Haralds salon.js: schwarzer Grund, nur
    # das Bild, Klick schaltet zwischen eingepasst und Originalgröße, ein
    # runder Knopf schließt. Dazu Pfeile zum Blättern; Knöpfe und
    # Mauszeiger verschwinden, sobald die Maus ruht.

    RUHE_MS = 2000

    def _vollbild_bauen(self) -> None:
        self._vollbild = False
        rund = ("QPushButton { background: rgba(0,0,0,%s); color: white; "
                "border: none; border-radius: %dpx; font-size: %dpx; "
                "padding: 0; } QPushButton:hover { background: "
                "rgba(70,70,70,200); }")
        self.knopf_zu = QPushButton("✕", self)
        self.knopf_zu.setFixedSize(40, 40)
        self.knopf_zu.setStyleSheet(rund % ("136", 20, 20))
        self.knopf_zu.setToolTip("Vollbild schließen (Esc)")
        self.knopf_zu.clicked.connect(self.vollbild_schliessen)
        self.knopf_zurueck = QPushButton("‹", self)
        self.knopf_weiter = QPushButton("›", self)
        for knopf, schritt, tipp in (
                (self.knopf_zurueck, -1, "Zurück (←)"),
                (self.knopf_weiter, 1, "Weiter (→)")):
            knopf.setFixedSize(44, 76)
            knopf.setStyleSheet(rund % ("102", 4, 34))
            knopf.setToolTip(tipp)
            knopf.clicked.connect(
                lambda _c=False, s=schritt: self.blaettern.emit(s))
        for knopf in self._knoepfe():
            knopf.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            knopf.setCursor(Qt.CursorShape.PointingHandCursor)
            knopf.hide()
        self.lade_hinweis = QLabel("", self)
        self.lade_hinweis.setStyleSheet(
            "background: rgba(0,0,0,153); color: white; padding: 6px 12px; "
            "border-radius: 14px; font-size: 13px;")
        self.lade_hinweis.hide()
        self._ruhe = QTimer(self)
        self._ruhe.setSingleShot(True)
        self._ruhe.setInterval(self.RUHE_MS)
        self._ruhe.timeout.connect(self._maus_ruht)

    def _knoepfe(self) -> tuple[QPushButton, ...]:
        return self.knopf_zu, self.knopf_zurueck, self.knopf_weiter

    def set_vollbild(self, an: bool) -> None:
        self._vollbild = an
        self.setBackgroundBrush(QColor("#000000" if an else theme.VIEWER_BG))
        self.viewport().setMouseTracking(an)
        self.set_lade_hinweis("")
        if an:
            self._maus_regt_sich()
        else:
            self._ruhe.stop()
            for knopf in self._knoepfe():
                knopf.hide()
            self.viewport().unsetCursor()
            # Den Handzeiger zurück, falls noch gezoomt ist
            self.setDragMode(self.dragMode())

    def set_lade_hinweis(self, text: str) -> None:
        self.lade_hinweis.setText(text)
        self.lade_hinweis.adjustSize()
        self.lade_hinweis.setVisible(bool(text))
        self._place_vollbild()

    def _place_vollbild(self) -> None:
        breite, hoehe = self.width(), self.height()
        self.knopf_zu.move(breite - 40 - 12, 10)
        mitte = (hoehe - self.knopf_weiter.height()) // 2
        self.knopf_zurueck.move(0, mitte)
        self.knopf_weiter.move(breite - self.knopf_weiter.width(), mitte)
        self.lade_hinweis.move((breite - self.lade_hinweis.width()) // 2,
                               hoehe - self.lade_hinweis.height() - 16)

    def _maus_regt_sich(self) -> None:
        self._place_vollbild()
        for knopf in self._knoepfe():
            knopf.show()
            knopf.raise_()
        self.viewport().setCursor(Qt.CursorShape.PointingHandCursor if self._fit
                                  else Qt.CursorShape.OpenHandCursor)
        self._ruhe.start()

    def _maus_ruht(self) -> None:
        if not self._vollbild:
            return
        if any(k.underMouse() for k in self._knoepfe()):
            self._ruhe.start()       # nicht unter dem Zeiger wegziehen
            return
        for knopf in self._knoepfe():
            knopf.hide()
        self.viewport().setCursor(Qt.CursorShape.BlankCursor)

    def mouseMoveEvent(self, event) -> None:
        super().mouseMoveEvent(event)
        if self._vollbild:
            if event.buttons():
                self._klickstelle = None
                self._ruhe.start()   # beim Ziehen den Handzeiger lassen
            else:
                self._maus_regt_sich()

    def schieben(self, waagerecht: float, senkrecht: float) -> None:
        """Ausschnitt verschieben, in Bruchteilen der Anzeigefläche."""
        self._klickstelle = None
        for leiste, anteil, laenge in (
                (self.horizontalScrollBar(), waagerecht, self.viewport().width()),
                (self.verticalScrollBar(), senkrecht, self.viewport().height())):
            leiste.setValue(leiste.value() + round(anteil * laenge))

    # -- Inhalt --------------------------------------------------------

    def set_image(self, image: QImage, keep_view: bool = False) -> None:
        """Bild anzeigen.

        keep_view=True tauscht nur die Pixel aus, ohne Zoom und Position
        zurückzusetzen - das passiert, wenn eine andere Auflösung
        nachträglich eintrifft.

        Wichtig dabei: kommt das Bild in ANDERER Pixelgröße (beim
        Reglerziehen wird auf einer verkleinerten Fassung gerechnet),
        muss die Ansicht nachgezogen werden. Sonst springt das Bild
        sichtbar in der Größe, weil die Vergrößerung dieselbe bleibt,
        die Pixelzahl aber nicht.
        """
        before = self._item.pixmap()
        old_width = before.width()

        self._source = image
        pixmap = QPixmap.fromImage(image) if image is not None else QPixmap()
        self._item.setPixmap(pixmap)
        self._scene.setSceneRect(QRectF(pixmap.rect()))

        if not keep_view:
            self.fit()
            return
        if not old_width or not pixmap.width():
            return

        if self._will_original and pixmap.width() >= old_width:
            # „100 %" hieß bisher 100 % der VORSCHAU: kam das Original,
            # blieb nur dieselbe Größe auf dem Schirm stehen, bei einem
            # 45-MP-Bild also 31 %. Jetzt wird nachgezogen, und zwar an
            # der Klickstelle: die Vorschau ist oft zu klein, um sie
            # schon in die Mitte zu rücken.
            stelle = self._klickstelle
            if stelle is None:
                mitte = self.mapToScene(self.viewport().rect().center())
                stelle = (mitte.x() / old_width,
                          mitte.y() / max(1, before.height()))
            self.set_zoom(1.0, anchor=QPointF(stelle[0] * pixmap.width(),
                                              stelle[1] * pixmap.height()))
            return
        if old_width == pixmap.width():
            return

        if self._fit:
            # Eingepasst: schlicht neu einpassen, das Ergebnis sieht gleich aus
            self.fit()
        else:
            # Gezoomt: die Vergrößerung um das Größenverhältnis nachziehen,
            # damit derselbe Bildausschnitt gleich groß stehen bleibt.
            centre = self.mapToScene(self.viewport().rect().center())
            ratio = old_width / pixmap.width()
            scale = pixmap.width() / old_width
            anker = QPointF(centre.x() * scale, centre.y() * scale)
            self.set_zoom(self.zoom_factor() * ratio, anchor=anker)

    def has_image(self) -> bool:
        return self._source is not None and not self._item.pixmap().isNull()

    def clear_image(self) -> None:
        self._source = None
        self._item.setPixmap(QPixmap())
        self._fit = True

    # -- Zoom ----------------------------------------------------------

    @property
    def is_fit(self) -> bool:
        return self._fit

    def zoom_factor(self) -> float:
        return self.transform().m11()

    def _ratios(self):
        pixmap = self._item.pixmap()
        if pixmap.isNull() or not pixmap.width() or not pixmap.height():
            return None
        viewport = self.viewport()
        return (viewport.width() / pixmap.width(),
                viewport.height() / pixmap.height())

    def fit_factor(self) -> float:
        ratios = self._ratios()
        return min(ratios) if ratios else 1.0

    def fit(self) -> None:
        self._fit = True
        self._will_original = False
        self.setDragMode(QGraphicsView.DragMode.NoDrag)
        if not self._item.pixmap().isNull():
            self.fitInView(self._item, Qt.AspectRatioMode.KeepAspectRatio)
        self.zoom_changed.emit(self.zoom_factor())

    def min_zoom(self) -> float:
        """Kleinste erlaubte Vergroesserung.

        Die Einpassung muss immer erreichbar bleiben - bei einem grossen
        Bild in einem kleinen Fenster liegt sie unter 50 %. Bei einem
        kleinen Bild ist 50 % die Grenze.
        """
        return min(self.MIN_ZOOM, self.fit_factor())

    def set_zoom(self, factor: float, anchor=None) -> None:
        """Stufenloser Zoom. 1.0 bedeutet 1:1 in Pixeln."""
        untergrenze = self.min_zoom()
        einpassung = self.fit_factor()
        # Bei einem Bild, das GROESSER ist als das Fenster (jedes Foto),
        # gibt es unterhalb der Einpassung nichts mehr zu sehen - dort
        # wird eingepasst statt weiter zu verkleinern. Ein kleines Bild
        # wird dagegen zum Einpassen vergroessert; dann bleiben die
        # 50 % die Untergrenze, sonst liesse es sich nie verkleinern.
        if einpassung <= 1.0 and factor <= einpassung * 1.001:
            self.fit()
            return
        factor = max(untergrenze, min(self.MAX_ZOOM, factor))
        self._fit = False
        self._will_original = False
        self.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        center = (anchor if anchor is not None
                  else self.mapToScene(self.viewport().rect().center()))
        self.resetTransform()
        self.scale(factor, factor)
        self.centerOn(self._gehalten(center, factor))
        self.zoom_changed.emit(factor)

    def _gehalten(self, center: QPointF, factor: float) -> QPointF:
        """Mittelpunkt so beschneiden, dass das Bild im Fenster bleibt.

        Ohne das wandert das Bild beim Zoomen an der Mausposition aus dem
        Sichtfenster heraus und man sucht es mit gedruecktem Mausknopf
        wieder zusammen. Passt eine Achse ganz ins Fenster, wird auf
        dieser Achse mittig gestellt.
        """
        pixmap = self._item.pixmap()
        if pixmap.isNull() or not factor:
            return center
        breite, hoehe = pixmap.width(), pixmap.height()
        sicht_b = self.viewport().width() / factor
        sicht_h = self.viewport().height() / factor

        if sicht_b >= breite:
            x = breite / 2
        else:
            x = min(max(center.x(), sicht_b / 2), breite - sicht_b / 2)
        if sicht_h >= hoehe:
            y = hoehe / 2
        else:
            y = min(max(center.y(), sicht_h / 2), hoehe - sicht_h / 2)
        return QPointF(x, y)

    def zoom_step(self, direction: int) -> None:
        """Ein Schritt wie in Lightroom (Faktor 1,25)."""
        self.set_zoom(self.zoom_factor() * (1.25 ** direction))

    def zoom_100(self, anchor=None) -> None:
        if not self.original_kommt:
            self.set_zoom(1.0, anchor)
            return
        # Ist die Vorschau kleiner als der Schirm, bliebe set_zoom(1.0)
        # auf „eingepasst" oder verkleinerte sogar, bis das Original da ist.
        self.original_kommt = False
        self.set_zoom(max(1.0, self.fit_factor() * 1.01), anchor)
        self._will_original = not self._fit
        pixmap = self._item.pixmap()
        self._klickstelle = (
            (anchor.x() / pixmap.width(), anchor.y() / pixmap.height())
            if anchor is not None and not pixmap.isNull() else None)

    def toggle_zoom(self, anchor=None) -> None:
        if self._fit:
            self.zoom_100(anchor)
        else:
            self.fit()

    # -- Overlays ------------------------------------------------------

    def set_overlay(self, html: str) -> None:
        self.overlay.setText(html)
        self.overlay.adjustSize()
        self._place_overlay()

    def show_overlay(self, on: bool) -> None:
        self.overlay.setVisible(on)
        if on:
            self._place_overlay()

    def _place_overlay(self) -> None:
        margin = 14
        self.overlay.move(self.width() - self.overlay.width() - margin,
                          self.height() - self.overlay.height() - margin)

    def set_info_overlay(self, html: str) -> None:
        self.info_overlay.setText(html)
        self.info_overlay.adjustSize()
        self.info_overlay.move(14, 14)

    def show_info_overlay(self, on: bool) -> None:
        self.info_overlay.setVisible(on)
        if on:
            self.info_overlay.move(14, 14)

    # -- Ereignisse ----------------------------------------------------

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._fit:
            self.fit()
        elif self.has_image():
            # Wird das Fenster groesser, waere sonst plaetzlich Rand
            # neben dem Bild sichtbar.
            self.set_zoom(self.zoom_factor())
        self._place_overlay()
        self._place_vollbild()

    def wheelEvent(self, event) -> None:
        if not self.has_image():
            return
        delta = event.angleDelta().y()
        if not delta:
            return
        anchor = self.mapToScene(event.position().toPoint())
        # Stufenlos ueber die tatsaechlich gemeldete Radbewegung: ein
        # Rastpunkt sind 120 Einheiten, ein Trackpad meldet weniger.
        schritt = self.WHEEL_STEP ** (delta / 120.0)
        if self._fit:
            self.zoom_requested.emit()
            self.set_zoom(self.fit_factor() * schritt, anchor)
        else:
            self.set_zoom(self.zoom_factor() * schritt, anchor)
        event.accept()

    def mousePressEvent(self, event) -> None:
        if (event.button() == Qt.MouseButton.LeftButton and self._fit
                and self.has_image()):
            # Klick im eingepassten Zustand: auf 100 % an der Klickstelle.
            # Das Fenster schiebt gleich darauf die volle Ebene nach.
            self.zoom_requested.emit()
            self.toggle_zoom(self.mapToScene(event.position().toPoint()))
            event.accept()
            return
        if event.button() == Qt.MouseButton.LeftButton and not self._fit:
            # Im Zoom: Klick ohne Ziehen schaltet zurück (siehe Release).
            self._press_pos = event.position().toPoint()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if (event.button() == Qt.MouseButton.LeftButton and not self._fit
                and self._press_pos is not None
                and (event.position().toPoint()
                     - self._press_pos).manhattanLength() < 4):
            self.fit()
        self._press_pos = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            # Qt liefert den zweiten Druck als dieses Ereignis, der erste
            # hat aber schon auf 100 % gezoomt. Das nehmen wir zurück,
            # damit das Vollbild eingepasst beginnt.
            if not self._fit:
                self.fit()
            self.fullscreen_requested.emit()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)


def _overlay_label(parent: QGraphicsView, size: int) -> QLabel:
    label = QLabel(parent)
    label.setStyleSheet(
        "background: rgba(0, 0, 0, 165); color: white;"
        f"padding: 6px 12px; border-radius: 6px; font-size: {size}px;"
    )
    label.setTextFormat(Qt.TextFormat.RichText)
    label.hide()
    return label
