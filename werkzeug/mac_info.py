"""Info.plist des Mac-Pakets ergänzen: mac_info.py INFO.PLIST VERSION

Ohne die Begründungstexte verweigert macOS den Zugriff auf Fotoordner,
externe Platten und das Heimnetz teils ohne jede Rückfrage. Muss VOR der
Signatur laufen, die Info.plist gehört dazu.
"""

from __future__ import annotations

import plistlib
import sys
from pathlib import Path

_ORDNER = "Wimmich zeigt die Fotos aus den Ordnern, die du als Bibliothek wählst."


def main() -> None:
    pfad, version = Path(sys.argv[1]), sys.argv[2]
    daten = plistlib.loads(pfad.read_bytes())
    daten.update({
        "CFBundleShortVersionString": version,
        "CFBundleVersion": version,
        "CFBundleDevelopmentRegion": "de",
        "CFBundleLocalizations": ["de"],
        "LSApplicationCategoryType": "public.app-category.photography",
        # Untergrenze der PyQt6-Pakete (macosx_14_0)
        "LSMinimumSystemVersion": "14.0",
        "NSHighResolutionCapable": True,
        "NSHumanReadableCopyright": "© 2026 Harald Krichel, GNU GPL v3 oder später",
        "NSDesktopFolderUsageDescription": _ORDNER,
        "NSDocumentsFolderUsageDescription": _ORDNER,
        "NSDownloadsFolderUsageDescription": _ORDNER,
        "NSRemovableVolumesUsageDescription": _ORDNER,
        "NSNetworkVolumesUsageDescription": _ORDNER,
        "NSLocalNetworkUsageDescription":
            "Wimmich verbindet sich mit deinem Immich-Server im eigenen Netz.",
    })
    pfad.write_bytes(plistlib.dumps(daten))


if __name__ == "__main__":
    main()
