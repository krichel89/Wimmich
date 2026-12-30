"""Farbprofile: alles, was gezeigt und ausgegeben wird, ist sRGB.

Bis 0.4.7 wurden Profile übergangen. Ein Bild in Adobe RGB oder Display
P3 erschien dadurch zu flau, und der Export schrieb dieselben Zahlen ohne
Profil hinaus.

Copyright (C) 2026 Harald Krichel. Freie Software unter der GNU GPL v3
oder später; siehe LICENSE. Ohne jede Gewährleistung.
"""

from __future__ import annotations

import io
from functools import lru_cache

from PIL import Image, ImageCms
from PyQt6.QtGui import QColorSpace, QImage

_INTEROP = 0xA005


@lru_cache(maxsize=1)
def _adobe_rgb() -> bytes:
    return bytes(QColorSpace(QColorSpace.NamedColorSpace.AdobeRgb).iccProfile())


@lru_cache(maxsize=32)
def _ist_srgb(profil: bytes) -> bool:
    raum = QColorSpace.fromIccProfile(profil)
    return (not raum.isValid()
            or raum == QColorSpace(QColorSpace.NamedColorSpace.SRgb))


def profil_von(bild: Image.Image) -> bytes:
    """ICC-Profil eines geöffneten Bildes; leer heißt: nichts umzurechnen.

    Kameras legen bei Adobe RGB KEIN Profil bei, sondern nur die
    Exif-Kennung „R03". Darauf muss man eigens achten.
    """
    try:
        profil = bild.info.get("icc_profile") or b""
        if not profil and bild.getexif().get_ifd(_INTEROP).get(1) == "R03":
            profil = _adobe_rgb()
        return b"" if not profil or _ist_srgb(profil) else profil
    except Exception:
        return b""


def profil_aus(quelle) -> bytes:
    """Wie profil_von, für einen Pfad oder einen Datenstrom."""
    try:
        with Image.open(quelle) as bild:
            return profil_von(bild)
    except Exception:
        return b""


def bild_nach_srgb(bild: Image.Image, profil: bytes) -> Image.Image:
    if not profil or bild.mode not in ("RGB", "CMYK"):
        return bild
    try:
        return ImageCms.profileToProfile(
            bild, ImageCms.ImageCmsProfile(io.BytesIO(profil)),
            ImageCms.createProfile("sRGB"), outputMode="RGB")
    except Exception:
        return bild           # unlesbares Profil: lieber flau als gar nicht


def qimage_nach_srgb(bild: QImage, profil: bytes) -> QImage:
    if not profil:
        return bild
    raum = QColorSpace.fromIccProfile(profil)
    if not raum.isValid():
        return bild
    if bild.format() != QImage.Format.Format_RGB888:
        bild = bild.convertToFormat(QImage.Format.Format_RGB888)
    bild.setColorSpace(raum)
    fertig = bild.convertedToColorSpace(
        QColorSpace(QColorSpace.NamedColorSpace.SRgb))
    return bild if fertig.isNull() else fertig
