"""kcov: line coverage, without instrumentation, of what runs under it (`kcov <report directory> <command>`).

Covers shell scripts (via bash's debug trap) and compiled binaries (via debug info); used by Shell and Zig.
"""

from __future__ import annotations

from collections.abc import Callable

from emptyproof.facts import Command, Facts, resolved
from emptyproof.facts.arguments import program
from emptyproof.facts.coverage import Granularity, coverage_tool, reported
from emptyproof.facts.expansion import launcher
from emptyproof.facts.tools import Run, Tool


def kcov_tool(languages: frozenset[str], *, how: str, wrapped: Callable[[Command], bool] | None = None) -> Tool:
    """kcov for `languages`; `wrapped` matches commands that run kcov themselves (`shellspec --kcov`).

    kcov reports lines and gates nothing.
    """

    def measures(command: Command, _facts: Facts) -> Run | None:
        runs = program(resolved(command)) == "kcov" or (wrapped is not None and wrapped(command))
        return reported(Granularity.LINE) if runs else None

    return coverage_tool(name="kcov", languages=languages, can={Granularity.LINE: how}, measures=measures)


# kcov runs the command after its options and report directory (`kcov --include-path=src coverage bats tests`).
KCOV_LAUNCHER = launcher("kcov", (("kcov",),), positionals=1)
