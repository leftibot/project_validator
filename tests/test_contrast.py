"""The report's and site's colours reach WCAG 2.2's 4.5:1 text contrast in both themes (upstream #467).

The luminance and contrast formulas are WCAG's own, so no dependency is needed.
"""

from __future__ import annotations

import re
import unittest
from pathlib import Path

THEME = Path(__file__).resolve().parent.parent / "emptyproof" / "views" / "assets" / "theme.css"
NORMAL_TEXT = 4.5
STATUSES = ("pass", "warn", "fail", "error", "skip")
# Each text colour on each surface; each status on its soft background; text and links in `.why`; text on the accent.
PAIRS = (
    *(
        (text, ground)
        for text in ("text", "muted", "accent", "accent-2", *STATUSES)
        for ground in ("bg", "surface", "surface-2")
    ),
    *((status, f"{status}-soft") for status in STATUSES),
    ("text", "accent-soft"),
    ("accent", "accent-soft"),
    ("surface", "accent"),
    ("surface", "accent-2"),
)


def colours(css: str, selector: str) -> dict[str, str]:
    """The `--name: #rrggbb` custom properties of the first rule whose selector starts with `selector`."""
    start = css.index(selector + " {")
    return dict(re.findall(r"--([\w-]+):\s*(#[0-9a-fA-F]{6})\b", css[start : css.index("}", start)]))


def luminance(colour: str) -> float:
    """WCAG's relative luminance of an `#rrggbb` colour."""
    channels = [int(colour[index : index + 2], 16) / 255 for index in (1, 3, 5)]
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(first: str, second: str) -> float:
    """WCAG's contrast ratio of two colours, from 1 to 21."""
    lighter, darker = sorted((luminance(first), luminance(second)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


class ContrastTests(unittest.TestCase):
    def setUp(self) -> None:
        css = THEME.read_text(encoding="utf-8")
        self.themes = {
            "light": colours(css, ":root"),
            "dark (the system's)": colours(css, '  :root:not([data-theme="light"])'),
            "dark (chosen)": colours(css, ':root[data-theme="dark"]'),
        }

    def test_the_formulas(self) -> None:
        self.assertAlmostEqual(contrast("#000000", "#ffffff"), 21.0)
        self.assertAlmostEqual(contrast("#777777", "#ffffff"), 4.48, places=2)

    def test_every_text_colour_is_readable_on_its_backgrounds(self) -> None:
        for theme, found in self.themes.items():
            for text, ground in PAIRS:
                with self.subTest(theme=theme, text=text, on=ground):
                    self.assertGreaterEqual(contrast(found[text], found[ground]), NORMAL_TEXT)

    def test_both_dark_themes_are_one(self) -> None:
        self.assertEqual(self.themes["dark (the system's)"], self.themes["dark (chosen)"])
