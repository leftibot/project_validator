"""Cargo's `[workspace.lints]`, which apply only to the crates that opt in with `[lints] workspace = true` (#589)."""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterator, Mapping
from dataclasses import replace

from project_validator.core import Context
from project_validator.ecosystems.rust import cargo_argv
from project_validator.facts import Command, Fact, Facts, Origin, resolved
from project_validator.facts.build import BuildTarget
from project_validator.facts.manifests import Unreadable, read_toml
from project_validator.facts.paths import directory_of, joined
from project_validator.facts.scopes import Reached, reached_below
from project_validator.facts.settings import toml_settings
from project_validator.facts.tools import owner, within

MANIFEST = "Cargo.toml"
# The files that hold a crate's own lint and build settings: its manifest and its crate roots' attributes (#913).
CRATE_FILES = (MANIFEST, "lib.rs", "main.rs")


def _manifest(context: Context, path: str) -> Mapping[str, object]:
    """The parsed manifest at `path`; empty if missing or unreadable (its own readers report that)."""
    if not context.project.exists(path):
        return {}
    document = read_toml(context.project.read_text(path))
    return {} if isinstance(document, Unreadable) else document


def _opts_in(manifest: Mapping[str, object]) -> bool:
    lints = manifest.get("lints")
    return isinstance(lints, Mapping) and lints.get("workspace") is True


def _workspace_of(context: Context, crate: str, manifest: Mapping[str, object]) -> str | None:
    """The workspace manifest a crate belongs to: `package.workspace`, else the nearest one at or above it."""
    package = manifest.get("package")
    named = package.get("workspace") if isinstance(package, Mapping) else None
    directory = posixpath.dirname(crate)
    if isinstance(named, str):
        path = posixpath.normpath(posixpath.join(directory, named, MANIFEST))
        return path if "workspace" in _manifest(context, path) else None
    while True:
        path = posixpath.join(directory, MANIFEST) if directory else MANIFEST
        if "workspace" in (manifest if path == crate else _manifest(context, path)):
            return path
        if not directory:
            return None
        directory = posixpath.dirname(directory)


def lint_inheritors(context: Context) -> Iterator[tuple[str, str]]:
    """(crate manifest, workspace manifest) for each crate that opts in to its workspace's lints."""
    for path in context.project.files():
        if posixpath.basename(path) != MANIFEST:
            continue
        manifest = _manifest(context, path)
        if _opts_in(manifest) and (workspace := _workspace_of(context, path, manifest)) is not None:
            yield path, workspace


def inherited_settings(context: Context, tool: str, table: str) -> Iterator[Fact]:
    """`[workspace.lints.<table>]` as settings of `tool` in each crate that inherits it, where they apply."""
    for crate, workspace in lint_inheritors(context):
        text = context.project.read_text(workspace)
        # The workspace manifest parsed (`lint_inheritors` read it), so each fact is a setting.
        for fact in toml_settings(tool, workspace, text, "workspace", "lints", table):
            yield replace(fact, origin=Origin(path=crate, at=("lints", "workspace")))


def package_reach(path: str, facts: Facts, *, below: bool = False) -> Reached:
    """The packages a setting in `path` reaches: Cargo configuration's, every package below its folder when CI
    compiles with cargo there or below (Cargo reads it from where it runs and above, #968); a manifest's (its
    `[lints]`, inherited `[workspace.lints]` counted in the inheriting manifest) or crate root's, its own package, or
    with `below` (a workspace's profiles) also those under it (#589).

    A known limit (docs/rules.md, 2026-12-27): reach is per package, not per run, so with `cd one && cargo check` and
    a root `cargo build`, the root build counts `one/.cargo/` though it never reads it."""
    folder = directory_of(path)
    if posixpath.basename(folder) == ".cargo":
        configured = directory_of(folder)
        if not _cargo_runs_in(configured, facts):
            return Reached("Cargo", frozenset())
        return reached_below("Cargo", facts, configured, below=True)
    return reached_below("Cargo", facts, crate_of(path, facts), below=below)


# The cargo subcommands that compile, and so read the rustflags Cargo configuration sets.
CARGO_COMPILES = frozenset({"build", "check", "test", "clippy", "run", "rustc", "nextest", "llvm-cov", "tarpaulin"})


_COMPILING = frozenset(("cargo", name) for name in CARGO_COMPILES)


def _cargo_runs_in(folder: str, facts: Facts) -> bool:
    """Whether CI compiles with cargo in `folder` or below it, so it reads the `.cargo/` there (`cargo fmt` reads no
    rustflags); any run reads the root's."""
    if folder == ".":
        return True
    runs = (command for command in facts.of(Command) if cargo_argv(resolved(command))[:2] in _COMPILING)
    # `joined` normalises the folder (None is the root).
    return any(within(joined(command.directory, "."), folder) for command in runs)  # pragma: no mutate (any path in it)


def crate_of(path: str, facts: Facts) -> str:
    """The folder of the Cargo package a file belongs to: the deepest package holding it, "." when none does (#913)."""
    packages = tuple(target.directory for target in facts.where(BuildTarget, build_system="Cargo"))
    return owner(directory_of(path), packages)


# A TOML table header (`[workspace.lints.rust]`), and whether it is one of the workspace lint tables.
_HEADER = re.compile(r"^[ \t]*\[(?!\[)[ \t]*([^\]\n]*)\][ \t]*(?:#[^\n]*)?$", re.MULTILINE)
_WORKSPACE_LINTS = re.compile(r"""["']?workspace["']?\s*\.\s*["']?lints["']?\s*(?:\.|$)""")


def workspace_lint_tables(text: str) -> tuple[str, str]:
    """A manifest's text split in two: without its `[workspace.lints]` tables, and those tables alone."""
    own: list[str] = []
    inherited: list[str] = []
    start, keep = 0, True
    for header in _HEADER.finditer(text):
        (own if keep else inherited).append(text[start : header.start()])
        start, keep = header.start(), not _WORKSPACE_LINTS.match(header[1].strip())
    (own if keep else inherited).append(text[start:])
    return "".join(own), "".join(inherited)
