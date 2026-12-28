"""Unterschiede zwischen macOS und den übrigen Systemen an einer Stelle.

Copyright (C) 2026 Harald Krichel. Freie Software unter der GNU GPL v3
oder später; siehe LICENSE.
"""

from __future__ import annotations

import errno
import re
import ssl
import sys

IST_MAC = sys.platform == "darwin"

# Für macOS sind das einzelne Dokumente, für os.walk gewöhnliche Ordner.
# In der Fotos-Mediathek lägen sonst Originale UND alle Vorschauen im
# Index, und ein Stern landete in Dateien, die der Fotos-App gehören.
_MAC_PAKETE = (".photoslibrary", ".photolibrary", ".migratedphotolibrary",
               ".aplibrary", ".lrdata", ".lrlibrary", ".app")


def ordner_uebergehen(name: str) -> bool:
    """Versteckte Ordner und (auf dem Mac) Mediatheken-Pakete."""
    return name.startswith(".") or (
        IST_MAC and name.lower().endswith(_MAC_PAKETE))


def datei_uebergehen(name: str) -> bool:
    """„._BILD.JPG": Beiwerk, das macOS auf SD-Karten und
    Netzlaufwerken neben jede Datei legt - endet auf .jpg, ist aber
    keins. Gilt überall, denn solche Karten landen auch unter Windows."""
    return name.startswith("._")


def tasten(text: str) -> str:
    """Tastennamen in einem Anzeigetext auf Mac-Schreibweise bringen.

    Qt legt „Ctrl" auf dem Mac von selbst auf die Befehlstaste; nur die
    Beschriftungen müssen nachziehen.
    """
    if not IST_MAC:
        return text
    text = re.sub(r"\bStrg(?: ?\+ ?(?=[^\s/])| )", "⌘", text)
    text = re.sub(r"\b(?:Umschalt|Umsch|Shift)\+", "⇧", text)
    return text.replace("Pos1 / Ende", "fn+← / fn+→").replace(
        "Bild ↑/↓", "fn+↑/↓")


def netz_hinweis(grund: object) -> str:
    """Zusatz zur Fehlermeldung, wenn macOS das Heimnetz sperrt.

    Seit macOS 15 fragt das System beim ersten Zugriff. Bis zur Antwort
    und nach einem Nein meldet es schlicht „No route to host".
    """
    if IST_MAC and getattr(grund, "errno", None) == errno.EHOSTUNREACH:
        return ("\n\nFalls der Server im eigenen Netz steht: in den "
                "Systemeinstellungen unter Datenschutz & Sicherheit → "
                "Lokales Netzwerk Wimmich erlauben und noch einmal versuchen.")
    return ""


def https_kontext() -> ssl.SSLContext | None:
    """Zertifikatsprüfung; None = Vorgabe von Python.

    Python bringt auf dem Mac keine Stammzertifikate mit, im gebauten
    Programm schlüge jede HTTPS-Verbindung fehl. truststore fragt den
    Schlüsselbund - dort gelten auch selbst eingetragene Zertifikate.
    """
    if not IST_MAC:
        return None
    try:
        import truststore
    except ImportError:
        return None
    return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
