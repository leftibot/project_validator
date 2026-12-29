"""Bazel files (Starlark), judged as a format: buildifier formats and lints them.

The build system itself is read by `build_systems.bazel`. A plain `BUILD` file does not mean Bazel: Pants uses it too.
"""

from __future__ import annotations

from emptyproof.ecosystems.model import Ecosystem
from emptyproof.facts import Command, Facts, resolved
from emptyproof.facts.analysis import analysed, analyzer
from emptyproof.facts.arguments import option_values, starts_with
from emptyproof.facts.formatting import Enforcement, format_tool, formatted
from emptyproof.facts.settings import file_reader
from emptyproof.facts.tools import Run, combined, defined_by, when

BAZEL = "Bazel"
BAZEL_ONLY = frozenset({BAZEL})

BAZEL_ECOSYSTEM = Ecosystem(
    label="Bazel",
    links={"Bazel": "https://bazel.build/"},
    kind="format",
    languages=BAZEL_ONLY,
    source_suffixes={".bazel": BAZEL, ".bzl": BAZEL, ".bzlmod": BAZEL},
    source_names={"WORKSPACE": BAZEL},
    # rc files hold options, not Starlark: nothing to format.
    ambiguous_suffixes={".bazelrc": None},
    ci_programs=(("bazel",), ("bazelisk",), ("buildifier",)),
)

# buildifier's formatting is fixed; `.buildifier.json` sets file types and which warnings it reports.
BUILDIFIER_SETTINGS = file_reader("buildifier", (".buildifier.json",))
_BUILDIFIER = ("buildifier",)


def _last(argv: tuple[str, ...], *names: str) -> str | None:
    values = option_values(argv, *names)
    return values[-1] if values else None


def _formats(command: Command, facts: Facts) -> Run | None:
    """buildifier's `-mode=check` and `-mode=diff` (`-d`) check; no mode or `-mode=fix` rewrites."""
    argv = resolved(command)
    if starts_with(argv, _BUILDIFIER) is None:
        return None
    mode = _last(argv, "-mode", "--mode") or ("diff" if "-d" in argv[1:] else "fix")
    return formatted(command, facts, checks=mode in {"check", "diff"}, applies=mode == "fix")


def _lints(command: Command) -> bool:
    """buildifier lints with `-lint=warn`, or `-lint=fix` (which reports what it cannot fix)."""
    argv = resolved(command)
    return starts_with(argv, _BUILDIFIER) is not None and _last(argv, "-lint", "--lint") in {"warn", "fix"}


# One program that formats and lints.
BUILDIFIER = combined(
    format_tool(
        name="buildifier",
        languages=BAZEL_ONLY,
        can={Enforcement.CHECK: "buildifier -mode=check -r .", Enforcement.APPLY: "buildifier -r ."},
        formats=_formats,
        style=defined_by(files=(BUILDIFIER_SETTINGS.name,)),
    ),
    analyzer(
        name="buildifier",
        languages=BAZEL_ONLY,
        how="buildifier -lint=warn -mode=check -r .",
        analyses=when(_lints, analysed),
        rules=defined_by(files=(BUILDIFIER_SETTINGS.name,)),
    ),
)
