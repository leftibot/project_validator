"""Stable ids for checks, places, next steps and languages, built only here (upstream #550).

Every output (JSON, HTML, Markdown, project report pages) names a thing alike, so a link from one view finds it in
another. A detail's file and line are its own (`core.Detail`).

The ids (`docs/architecture.md`, "Ids and locations"):

    check-<check>                          a check:      check-coverage
    check-<check>--<ecosystem>--<unit>     a place:      check-coverage--cpp--root, check-coverage--c--libs-core
    check-<check>--<ecosystem>--<unit>--auxiliary
                                           its auxiliary code: check-static-analysis--cpp--root--auxiliary
    check-<check>--<ecosystem>             a place of the whole project: check-ci-present--python
    check-<check>--project                 the whole project's own result: check-license--project
    step-<check>--<ecosystem>--<unit>      a next step, named like its place: step-coverage--csharp--root
    step-unread-<digest>                   the next step for one unread item, by its text: step-unread-3f2a9c01d4e5
    language-<language>                    a language's or format's view: language-cpp, language-csharp
    loss-<cause>                           a cause of lost points: loss-failing

The site (`SITE`) anchors a check on its Checks page by its id (`checks_url`), and on an ecosystem's page by its
name (`ecosystem_url`).

Each part is a `key`: lower case, `+` as `p`, `#` as `sharp`, a leading `.` as `dot`, and any other run of
non-word characters as one `-`, so `--` only separates parts. The root unit is `root`; the whole project's unit is
left out, and its ecosystem "" is `project`. Ecosystem, language and format keys are distinct (tested); directories
differing only in separators or case would collide, which no project's units do.
"""

from __future__ import annotations

import hashlib
import re

ROOT = "root"  # the root unit's key
# The documentation site that reports link to; the site itself makes these links relative (`tests/build_site.py`).
SITE = "https://cpp-best-practices.github.io/project_validator/"
CHECKS_PAGE = f"{SITE}docs/checks.html"
PROJECT = "project"  # the key of the whole project's own gates, which no ecosystem's are
AUXILIARY = "auxiliary"  # the last part of an auxiliary place's id

_OTHER = re.compile(r"[^a-z0-9_]+")


def key(name: str) -> str:
    """`name` as a part of an id: `cpp` for C++, `csharp` for C#, `dotnet` for .NET, `libs-core` for libs/core."""
    lowered = name.lower().replace("+", "p").replace("#", "sharp")
    if lowered.startswith("."):
        lowered = "dot" + lowered[1:]
    return _OTHER.sub("-", lowered).strip("-")


def _where(ecosystem: str, unit: str, *, auxiliary: bool) -> str:
    """`cpp--root`: a place's ecosystem and unit, the whole project's unit left out; `--auxiliary` for its auxiliary
    code, which a unit places apart from its product code (#934)."""
    parts = [key(ecosystem) or PROJECT]
    if unit:
        parts.append(ROOT if unit == "." else key(unit))
    if auxiliary:
        parts.append(AUXILIARY)
    return "--".join(parts)


def check_id(check: str) -> str:
    """`check-coverage`: where a check's result is."""
    return f"check-{key(check)}"


def place_id(check: str, ecosystem: str, unit: str, *, auxiliary: bool = False) -> str:
    """`check-coverage--cpp--root`: a check's result for an ecosystem in a unit ("" for the whole project), or for its
    auxiliary code."""
    return f"{check_id(check)}--{_where(ecosystem, unit, auxiliary=auxiliary)}"


def step_id(check: str, ecosystem: str, unit: str, *, auxiliary: bool = False) -> str:
    """`step-coverage--cpp--root`: the next step for a check's place."""
    return f"step-{key(check)}--{_where(ecosystem, unit, auxiliary=auxiliary)}"


def unread_step_id(unread: str) -> str:
    """`step-unread-3f2a9c01d4e5`: the next step for an unread item, from its detail's text (which names its file)."""
    return f"step-unread-{hashlib.sha256(unread.encode()).hexdigest()[:12]}"


def language_id(language: str) -> str:
    """`language-cpp`: a language's or format's view."""
    return f"language-{key(language)}"


def loss_id(cause: str) -> str:
    """`loss-failing`: the points a cause costs."""
    return f"loss-{key(cause)}"


def checks_url(check: str) -> str:
    """`check`'s section on the site's Checks page."""
    return f"{CHECKS_PAGE}#{check_id(check)}"


def ecosystem_url(page: str, check: str = "") -> str:
    """The site's page for ecosystem profile `page` (`cpp`), at `check`'s section if given."""
    return f"{SITE}docs/ecosystems/{page}.html" + (f"#{key(check)}" if check else "")


__all__ = [
    "CHECKS_PAGE",
    "PROJECT",
    "ROOT",
    "SITE",
    "check_id",
    "checks_url",
    "ecosystem_url",
    "key",
    "language_id",
    "loss_id",
    "place_id",
    "step_id",
    "unread_step_id",
]
