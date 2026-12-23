"""Exact versions a project pins its tools at (upstream #412). Shown beside each tool CI runs; never judged.

Pins come from committed files (`PinnedTool`, e.g. pre-commit's `rev:`) and from CI: install commands with an exact
version (`pip install black==24.8.0`) or an action's `version` input.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass

from project_validator import policy_tables
from project_validator.facts import ActionStep, Command, Fact, Facts, resolved
from project_validator.facts.arguments import positional, program

# `cargo install`'s options that take a value (`--root /opt/tools`).
_CARGO_INSTALL_VALUED = frozenset(policy_tables.load("command_lines")["cargo_install_options_with_a_value"])
# An exact version: `v0.6.9`, `1.0.0-rc.1`. Not a range, nor a major alone.
EXACT = re.compile(r"v?(?P<version>\d+(?:\.\d+)+(?:[-+][\w.]+)?)")
# `rev: 0123abcd...  # frozen: v1.2.3`: a commit, and the tag it is.
_FROZEN = re.compile(r"rev:\s*['\"]?(?P<rev>[0-9a-f]{7,40})['\"]?\s*#\s*frozen:\s*(?P<version>\S+)")


@dataclass(frozen=True, slots=True, kw_only=True)
class PinnedTool(Fact):
    """A tool package or pre-commit hook pinned at an exact version."""

    package: str
    version: str


def exact(text: str) -> str:
    """The exact version in `text` without a leading `v`; "" for a range or anything else."""
    found = EXACT.fullmatch(text.strip())
    return found["version"] if found else ""


def frozen_tags(text: str) -> dict[str, str]:
    """The tag each commit `rev:` in a pre-commit configuration's `text` is, as its `# frozen:` comment says."""
    return {found["rev"]: found["version"] for found in _FROZEN.finditer(text)}


def hook_version(rev: object, frozen: dict[str, str]) -> str:
    """The exact version a pre-commit repository's `rev:` pins, or the tag its commit is; "" if neither."""
    written = str(rev)  # no `rev:` (None) is no version
    return exact(frozen.get(written, written))


def older_than(version: str, release: tuple[int, ...]) -> bool:
    """Whether the exact `version` (`0.5.7`, `1.0.0-rc.1`) comes before `release`."""
    numbers = re.match(r"\d+(?:\.\d+)*", version)
    return numbers is not None and tuple(int(number) for number in numbers[0].split(".")) < release


_PYTHON_PIN = re.compile(r"(?P<package>[A-Za-z0-9][\w.-]*)(?:\[[^\]]*\])?==(?P<version>[^\s;,]+)")
_NODE_PIN = re.compile(r"(?P<package>@?[\w.-]+(?:/[\w.-]+)?)@(?P<version>[^\s@]+)")
_PYTHON_INSTALLERS = frozenset({"pip", "pip3", "pipx", "uv", "python", "python3", "py"})
_NODE_INSTALLERS = frozenset({"npm", "pnpm", "yarn", "bun", "npx", "pnpx", "bunx"})


def _go(argv: tuple[str, ...]) -> Iterator[tuple[str, str]]:
    """`go install .../golangci-lint@v1.59.1`: the last path part that is not a major version (`/v2`)."""
    for word in argv[2:]:
        path, at, version = word.rpartition("@")
        if at and (parts := [part for part in path.split("/") if not re.fullmatch(r"v\d+", part)]):
            yield parts[-1], version


def _cargo(argv: tuple[str, ...]) -> Iterator[tuple[str, str]]:
    """`cargo install cargo-audit --version 0.20.0` (or `--version=0.20.0`, `cargo-audit@0.20.0`)."""
    crates, options = positional(argv[1:], _CARGO_INSTALL_VALUED)
    version = options.get("--version") or ""
    for crate in crates:
        name, at, pinned = crate.partition("@")
        if at or version:
            yield name, pinned or version


def _command(argv: tuple[str, ...]) -> Iterator[tuple[str, str]]:
    name = program(argv)
    if name in _PYTHON_INSTALLERS and "install" in argv:
        yield from ((found["package"], found["version"]) for word in argv if (found := _PYTHON_PIN.fullmatch(word)))
    elif name in _NODE_INSTALLERS:
        words = argv[1:] if name.endswith("x") else argv[2:] if len(argv) > 1 else ()
        yield from ((found["package"], found["version"]) for word in words if (found := _NODE_PIN.fullmatch(word)))
    elif argv[:2] == ("go", "install"):
        yield from _go(argv)
    elif argv[:2] == ("cargo", "install"):
        yield from _cargo(argv)


def _action(step: ActionStep) -> Iterator[tuple[str, str]]:
    """An action's `version` input, for the tool it is named after (`golangci-lint-action`, `setup-ruff`)."""
    name = step.uses.partition("@")[0].rsplit("/", 1)[-1]
    if version := step.inputs.get("version"):
        yield name.removesuffix("-action").removeprefix("setup-"), version


def normal(package: str) -> str:
    """A package name for comparison: lower case, `_` and spaces as `-`."""
    return re.sub(r"[_\s]+", "-", package.strip().lower())


def pins(facts: Facts) -> dict[str, set[str]]:
    """Each package (`normal`) and its exact pinned versions, from the project's files and CI."""
    found: dict[str, set[str]] = {}
    pairs = [
        *((pin.package, pin.version) for pin in facts.of(PinnedTool)),
        *(pair for command in facts.of(Command) for pair in _command(resolved(command))),
        *(pair for step in facts.of(ActionStep) for pair in _action(step)),
    ]
    for package, version in pairs:
        if pinned := exact(version):
            found.setdefault(normal(package), set()).add(pinned)
    return found


__all__ = ["EXACT", "PinnedTool", "exact", "normal", "pins"]
