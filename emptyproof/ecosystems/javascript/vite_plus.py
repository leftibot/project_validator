"""Vite+ (`vp`), a front end to the Oxc tools and Vitest (upstream #486).

`vp lint`, `vp fmt` and `vp test` run oxlint, oxfmt and vitest with the remaining arguments. `vp check` runs
`oxfmt --check` and oxlint on its paths, or with `--fix` formats and fixes instead.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from emptyproof.facts import Command, resolved
from emptyproof.facts.arguments import program
from emptyproof.facts.exit_status import POSIX
from emptyproof.facts.expansion import CommandExpander, Expansion, Launched, Script
from emptyproof.facts.shell import quoted

if TYPE_CHECKING:
    from emptyproof.core import Context

_RUNS = {"lint": "oxlint", "fmt": "oxfmt", "test": "vitest"}


def _vite_plus(command: Command, _: Context) -> list[Expansion] | None:
    argv = resolved(command)
    if program(argv) != "vp" or len(argv) < 2:
        return None
    subcommand, rest = argv[1], argv[2:]
    if subcommand in _RUNS:
        return [Launched(argv=(_RUNS[subcommand], *rest))]
    if subcommand != "check":
        return None
    # Inline scripts, not launches: `oxfmt --check` is no shorter than `vp check` (see `expansion._followed`).
    paths = tuple(word for word in rest if not word.startswith("-"))
    runs = (("oxfmt",), ("oxlint", "--fix")) if "--fix" in rest else (("oxfmt", "--check"), ("oxlint",))
    lines = (" ".join(quoted(word) for word in (*run, *paths)) for run in runs)
    return [Script(text=line, origin=command.origin, shell=POSIX, inline=True) for line in lines]


VITE_PLUS = CommandExpander(name="Vite+", expand=_vite_plus)
