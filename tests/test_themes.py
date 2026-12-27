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


def test_one_version_everywhere():
    assert f'version = "{laxmana.__version__}"' in (ROOT / "pyproject.toml").read_text(encoding="utf-8").splitlines()
