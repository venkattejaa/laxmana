"""Every theme can be read, and the page and theme.js know the same ones."""

import re
from pathlib import Path

import pytest

import laxmana

ROOT = Path(__file__).parent.parent
WEB = ROOT / "laxmana" / "web"
CSS = (WEB / "app.css").read_text(encoding="utf-8")
THEMES = {name: dict(re.findall(r"--([\w-]+): (#[0-9a-f]{6})", body)) for name, body in re.findall(r"\[data-theme=(\w+)\] \{\n(.*?)\n\}", CSS, re.S)}


def light(colour):
    parts = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(one, two):
    a, b = sorted((light(one), light(two)), reverse=True)
    return (a + 0.05) / (b + 0.05)


def test_the_page_and_the_script_have_the_same_themes():
    names = re.findall(r"(\w+): \"", (WEB / "theme.js").read_text(encoding="utf-8").split("const THEMES = {")[1].split("}")[0])
    assert names == list(THEMES) and len(names) == 8


@pytest.mark.parametrize("name", THEMES)
def test_every_theme_can_be_read(name):
    t = THEMES[name]
    assert set(THEMES["night"]) <= set(t), "a colour is missing"
    for text, behind in (("fg", "bg"), ("fg", "soft"), ("quiet", "bg"), ("quiet", "soft"), ("accent", "bg"), ("accent", "soft"), ("on-accent", "accent"),
                         ("warn", "bg"), ("bad", "bg"), ("bad", "soft"), ("side-fg", "side"), ("side-fg", "side-now"), ("light", "side"), ("amber", "side")):
        assert contrast(t[text], t[behind]) >= 4.5, f"{text} on {behind}: {contrast(t[text], t[behind]):.2f}"
    if name == "contrast":
        assert contrast(t["fg"], t["bg"]) >= 15 and contrast(t["line"], t["bg"]) >= 7
    apart = sum(abs(int(t["warn"][i:i + 2], 16) - int(t["accent"][i:i + 2], 16)) for i in (1, 3, 5))
    assert apart >= 120, "a question must not look like an ordinary button"


def test_the_phone_has_the_same_colours():
    order = "bg fg soft line quiet accent on-accent warn bad side side-fg side-line light amber one two mark-one mark-two three four".split()
    kotlin = (ROOT / "android/app/src/main/java/app/laxmana/Look.kt").read_text(encoding="utf-8")
    phone = {name: (title, dark, colours.split()) for name, title, dark, colours in re.findall(r'Theme\("(\w+)", "([^"]+)", (\w+), "([0-9a-f ]+)"\)', kotlin)}
    titles = dict(re.findall(r'(\w+): "([^"]+)"', (WEB / "theme.js").read_text(encoding="utf-8")))
    schemes = dict(re.findall(r"\[data-theme=(\w+)\] \{\n  color-scheme: (\w+);", CSS))
    assert phone == {name: (titles[name], str(schemes[name] == "dark").lower(), [t[o][1:] for o in order if o in t]) for name, t in THEMES.items()}


def test_the_logo_is_the_same_everywhere():
    """The page and the phone move its four loops, so they have the shapes in their own order. Every number is still the logo's."""
    rounded = lambda shapes: sorted(re.sub(r"\s+", " ", re.sub(r"\d+(\.\d+)?", lambda m: f"{float(m[0]):.1f}", d)).strip() for d in shapes)  # noqa: E731
    logo = rounded(re.findall(r'<path fill="#(?:979daf|ede9dd)" d="([^"]+)"', (ROOT / "docs/logo.svg").read_text(encoding="utf-8")))
    page = (WEB / "index.html").read_text(encoding="utf-8")
    assert len(logo) == 18 and rounded(re.findall(r'<path class="[ab]" d="([^"]+)"', page)) == logo
    assert rounded(re.findall(r'Triple\(\d, \w+, "([^"]+)"\)', (ROOT / "android/app/src/main/java/app/laxmana/Knot.kt").read_text(encoding="utf-8"))) == logo


def test_one_version_everywhere():
    assert f'version = "{laxmana.__version__}"' in (ROOT / "pyproject.toml").read_text(encoding="utf-8").splitlines()
