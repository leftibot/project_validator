"""The design shared by the HTML report, the docs site and the project reports.

`assets/theme.css` is the light and dark stylesheet with the status colours; `assets/theme.js` switches the theme and
remembers the choice. Both are package files read once, so the HTML report stays one self-contained file.
"""

from __future__ import annotations

from importlib.resources import files

_ASSETS = files("emptyproof.views") / "assets"


def asset(name: str) -> str:
    """The text of one of the views' assets (`theme.css`, `report.js`)."""
    return (_ASSETS / name).read_text(encoding="utf-8")


STYLESHEET = asset("theme.css")
THEME_SCRIPT = asset("theme.js")

__all__ = ["STYLESHEET", "THEME_SCRIPT", "asset"]
