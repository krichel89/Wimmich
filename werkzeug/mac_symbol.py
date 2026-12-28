"""Mac-Symbol als Iconset schreiben: mac_symbol.py ZIELORDNER

macOS rundet Programmsymbole nicht selbst. Die Blende steht deshalb auf
einem weißen Grund in Apples Form (824 von 1024 Punkten, Superellipse) -
dieselbe Rechnung wie bei Cammello.
"""

from __future__ import annotations

import io
import sys
from pathlib import Path

from PIL import Image, ImageDraw

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from wimmich.icon import icon_bytes

GROSS, KOERPER, BLENDE = 1024, 824, 640


def superellipse(kante: int, n: float = 5.0, fein: int = 4) -> Image.Image:
    gross = kante * fein
    maske = Image.new("L", (gross, gross), 0)
    stift = ImageDraw.Draw(maske)
    a = gross / 2.0
    for y in range(gross):
        dx = (1.0 - (abs(y + 0.5 - a) / a) ** n) ** (1.0 / n)
        stift.line([(a - dx * a, y), (a + dx * a, y)], fill=255)
    return maske.resize((kante, kante), Image.Resampling.LANCZOS)


def symbol() -> Image.Image:
    bild = Image.new("RGBA", (GROSS, GROSS), (0, 0, 0, 0))
    grund = Image.new("RGBA", (KOERPER, KOERPER), (255, 255, 255, 255))
    grund.putalpha(superellipse(KOERPER))
    rand = (GROSS - KOERPER) // 2
    bild.paste(grund, (rand, rand))
    blende = Image.open(io.BytesIO(icon_bytes())).convert("RGBA")
    blende = blende.resize((BLENDE, BLENDE), Image.Resampling.LANCZOS)
    rand = (GROSS - BLENDE) // 2
    bild.alpha_composite(blende, (rand, rand))
    return bild


def main() -> None:
    ziel = Path(sys.argv[1])
    ziel.mkdir(parents=True, exist_ok=True)
    bild = symbol()
    for kante in (16, 32, 128, 256, 512):
        for faktor, zusatz in ((1, ""), (2, "@2x")):
            px = kante * faktor
            bild.resize((px, px), Image.Resampling.LANCZOS).save(
                ziel / f"icon_{kante}x{kante}{zusatz}.png")


if __name__ == "__main__":
    main()
