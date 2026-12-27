"""Makes every icon file from the logo in docs/logo.svg. Needed only when the logo changes:

    uv run --group page python packaging/icons.py

The logo is Venkatteja's own design. Change the colours or the space around it here, not its shapes."""

import re
import struct
import xml.etree.ElementTree as ET
from pathlib import Path

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).parent.parent
SVG = "{http://www.w3.org/2000/svg}"
FRONT = "#979daf"
LOOPS = [0, 1, 1, 3, 0, 2, 2, 3, 3, 2, 2, 3, 1, 0, 1, 3, 0, 2]  # each shape's loop, clockwise from the top left


def shapes() -> list[tuple[str, str]]:
    """The knot as (colour, path), without the TM, which nobody could read in an icon."""
    knot = next(g for g in ET.parse(ROOT / "docs" / "logo.svg").iter(SVG + "g") if g.get("id") == "knot")
    return [(p.get("fill"), p.get("d")) for p in knot]


def for_the_phone() -> str:
    """The shapes as Kotlin, because the phone app moves each loop of the knot by itself."""
    lines = []
    for (colour, d), loop in zip(shapes(), LOOPS, strict=True):
        short = re.sub(r"\s+", " ", re.sub(r"\d+\.\d+", lambda m: f"{float(m[0]):.1f}".removesuffix(".0"), d))
        lines.append(f'    Triple({loop}, {str(colour == FRONT).lower()}, "{short}"),')
    return ("// Made by packaging/icons.py from docs/logo.svg\npackage app.laxmana\n\n"
            "/** Which of the four loops, whether it is the front of the ribbon, and the shape. */\ninternal val KNOT = listOf(\n" + "\n".join(lines) + "\n)\n")


def tile(size: int, space: float, round_corners: bool = True) -> str:
    """The knot on a black tile. space is the empty part on each side."""
    inner = size * (1 - 2 * space)
    paths = "".join(f'<path fill="{c}" d="{d}"/>' for c, d in shapes())
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}">'
            f'<rect width="{size}" height="{size}" rx="{size * 0.22 if round_corners else 0}" fill="#000"/>'
            f'<svg x="{size * space}" y="{size * space}" width="{inner}" height="{inner}" viewBox="200 205 512 502">{paths}</svg></svg>')


def main():
    out = ROOT / "packaging" / "icons"
    out.mkdir(exist_ok=True)
    with sync_playwright() as p:
        browser = p.chromium.launch(channel="msedge")

        def png(svg: str, size: int) -> bytes:
            page = browser.new_page(viewport={"width": size, "height": size})
            page.set_content(f'<body style="margin:0;background:transparent">{svg}</body>')
            data = page.screenshot(omit_background=True)
            page.close()
            return data

        # Windows: all sizes in one file
        sizes = [16, 20, 24, 32, 40, 48, 64, 128, 256]
        pictures = [png(tile(s, 0.04 if s < 48 else 0.09), s) for s in sizes]
        head, at = struct.pack("<HHH", 0, 1, len(sizes)), 6 + 16 * len(sizes)
        for s, data in zip(sizes, pictures):
            head += struct.pack("<BBBBHHII", s % 256, s % 256, 0, 0, 1, 32, len(data), at)
            at += len(data)
        (out / "Laxmana.ico").write_bytes(head + b"".join(pictures))

        # Mac: the tile has more air around it, as in Apple's own icons. packaging/mac/build.sh makes the other sizes.
        mac = tile(824, 0.1)
        (out / "mac.png").write_bytes(png(f'<div style="padding:100px;line-height:0">{mac}</div>', 1024))
        # For the menu bar only the shape counts. macOS colours it.
        knot = "".join(f'<path d="{d}"/>' for _, d in shapes())
        (out / "menu.png").write_bytes(png(f'<svg width="36" height="36" viewBox="196 196 520 520">{knot}</svg>', 36))
        browser.close()

    # Android draws the shapes itself. 108 is the whole icon and the middle 66 are always visible.
    scale = 58 / 512
    x, y = 54 - (200 + 256) * scale, 54 - (205 + 251) * scale
    paths = "\n".join(f'        <path android:fillColor="{c.upper()}" android:pathData="{d}" />' for c, d in shapes())
    res = ROOT / "android" / "app" / "src" / "main" / "res" / "drawable"
    (res / "ic_knot.xml").write_text(f'''<?xml version="1.0" encoding="utf-8"?>
<!-- Made by packaging/icons.py from docs/logo.svg -->
<vector xmlns:android="http://schemas.android.com/apk/res/android"
    android:width="108dp" android:height="108dp" android:viewportWidth="108" android:viewportHeight="108">
    <group android:scaleX="{scale:.5f}" android:scaleY="{scale:.5f}" android:translateX="{x:.3f}" android:translateY="{y:.3f}">
{paths}
    </group>
</vector>
''', encoding="utf-8", newline="\n")
    one = re.sub(r"\s+", " ", " ".join(d for _, d in shapes()))
    (res / "ic_knot_mono.xml").write_text(f'''<?xml version="1.0" encoding="utf-8"?>
<!-- Made by packaging/icons.py from docs/logo.svg. Android colours it: themed icons and the status bar. -->
<vector xmlns:android="http://schemas.android.com/apk/res/android"
    android:width="108dp" android:height="108dp" android:viewportWidth="108" android:viewportHeight="108">
    <group android:scaleX="{scale:.5f}" android:scaleY="{scale:.5f}" android:translateX="{x:.3f}" android:translateY="{y:.3f}">
        <path android:fillColor="#FFFFFF" android:pathData="{one}" />
    </group>
</vector>
''', encoding="utf-8", newline="\n")
    (res / "ic_laxmana.xml").write_text(f'''<?xml version="1.0" encoding="utf-8"?>
<!-- Made by packaging/icons.py from docs/logo.svg. The small picture in the status bar. -->
<vector xmlns:android="http://schemas.android.com/apk/res/android"
    android:width="24dp" android:height="24dp" android:viewportWidth="520" android:viewportHeight="520">
    <group android:translateX="-196" android:translateY="-196">
        <path android:fillColor="#FFFFFF" android:pathData="{one}" />
    </group>
</vector>
''', encoding="utf-8", newline="\n")
    (ROOT / "android/app/src/main/java/app/laxmana/Knot.kt").write_text(for_the_phone(), encoding="utf-8", newline="\n")
    for f in sorted(out.iterdir()):
        print(f.name, f.stat().st_size)


if __name__ == "__main__":
    main()
