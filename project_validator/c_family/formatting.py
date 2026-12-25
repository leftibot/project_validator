"""clang-format, the C and C++ formatter, plus astyle and uncrustify; each takes its rules only from its own file."""

from __future__ import annotations

import re
from collections.abc import Mapping

from project_validator.ecosystems.model import C_FAMILY
from project_validator.facts import Command, Facts, resolved
from project_validator.facts.arguments import has_option, program, starts_with
from project_validator.facts.expansion import Action, fixed_runs
from project_validator.facts.formatting import Enforcement, format_tool, formatted
from project_validator.facts.settings import file_reader
from project_validator.facts.suppressions import formatter_marker
from project_validator.facts.tools import Run, defined_by

CLANG_FORMAT_FILES = file_reader("clang-format", (".clang-format", "_clang-format"))
_CLANG_FORMAT = re.compile(r"clang-format(?:-\d+(?:\.\d+)*)?")


def _clang_format(command: Command, facts: Facts) -> Run | None:
    """Check: `clang-format --dry-run -Werror`, `git clang-format --diff`, run-clang-format. Apply: `clang-format -i`,
    `git clang-format` (changed lines)."""
    argv = resolved(command)
    name = program(argv)
    if name in ("run-clang-format", "run-clang-format.py"):
        return formatted(command, facts, checks=True)
    if starts_with(argv, ("git", "clang-format")):
        return formatted(command, facts, checks=has_option(argv, "--diff"))
    if not _CLANG_FORMAT.fullmatch(name):
        return None
    dry_run = has_option(argv, "--dry-run", "-n")
    errors = has_option(argv, "--Werror", "-Werror")
    return formatted(command, facts, checks=dry_run and errors, applies=has_option(argv, "-i"))


CLANG_FORMAT = format_tool(
    name="clang-format",
    languages=C_FAMILY,
    can={Enforcement.CHECK: "clang-format --dry-run -Werror", Enforcement.APPLY: "clang-format -i"},
    formats=_clang_format,
    style=defined_by(files=("clang-format",), default=False),
)


CLANG_FORMAT_OFF = formatter_marker(
    "clang-format",
    C_FAMILY,
    "C++",
    switches=(r"(?://|/\*)\s*clang-format\s+off\b", r"(?://|/\*)\s*clang-format\s+on\b"),
)


_CHECKS = (("clang-format", "--dry-run", "-Werror"),)


# What `strtobool`, which the lint action's script reads `inplace` with, takes as true.
_TRUE = frozenset({"1", "on", "t", "true", "y", "yes"})


def _lints_formatting(inputs: Mapping[str, str]) -> tuple[tuple[str, ...], ...]:
    """With `inplace` the action rewrites the files (`clang-format -i`) and fails on none (upstream #728)."""
    rewrites = "inplace" in inputs and inputs["inplace"].lower() in _TRUE
    return (("clang-format", "-i"),) if rewrites else _CHECKS


CLANG_FORMAT_LINT_ACTION = Action(name="DoozyX/clang-format-lint-action", runs=_lints_formatting)
CLANG_FORMAT_ACTION = Action(name="jidicula/clang-format-action", runs=fixed_runs(*_CHECKS))


# Artistic Style and uncrustify are recognised, never suggested (clang-format is).
# `astyle` only rewrites files (options from `.astylerc` or `--project=<file>`); it cannot fail on unformatted code, so
# it enforces only if a later step fails on the diff or commits it.
ASTYLE_FILES = file_reader("astyle", (".astylerc", "_astylerc"))


def _astyle(command: Command, facts: Facts) -> Run | None:
    argv = resolved(command)
    if program(argv) != "astyle":
        return None
    return formatted(command, facts, checks=False, applies=not has_option(argv, "--dry-run", "-n"))


ASTYLE = format_tool(
    name="astyle",
    languages=C_FAMILY,
    can={Enforcement.APPLY: ""},
    formats=_astyle,
    style=defined_by(files=("astyle",), default=False),
)

# uncrustify: `--check` fails on a file it would change; `--replace` rewrites files.
UNCRUSTIFY_FILES = file_reader("uncrustify", ("uncrustify.cfg", ".uncrustify.cfg"))


def _uncrustify(command: Command, facts: Facts) -> Run | None:
    argv = resolved(command)
    if program(argv) != "uncrustify":
        return None
    return formatted(
        command, facts, checks=has_option(argv, "--check"), applies=has_option(argv, "--replace", "--no-backup")
    )


UNCRUSTIFY = format_tool(
    name="uncrustify",
    languages=C_FAMILY,
    can={Enforcement.CHECK: "", Enforcement.APPLY: ""},
    formats=_uncrustify,
    style=defined_by(files=("uncrustify",), default=False),
)
