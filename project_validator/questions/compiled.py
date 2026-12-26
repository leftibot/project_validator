"""Which source files no CI build compiles (#717, docs/reading.md): no target lists one, or every target
that does is behind a switch no CI configure turns on. Said only where the build files settle it; not known where
a target's sources were not all read."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from project_validator import policy_tables
from project_validator.facts import Facts
from project_validator.facts.build import BuildTarget
from project_validator.facts.compiled import Unlisted
from project_validator.facts.structure import BuildFile, SourceFile
from project_validator.job_configurations import configured, may_build
from project_validator.policy import both
from project_validator.questions.reach import product_files
from project_validator.words import folder


@dataclass(frozen=True, slots=True, kw_only=True)
class Uncompiled:
    """The product files of a language in a unit that no CI build compiles, each as `path: why`, and the share of
    the product lines that some build may compile, of those not lost already. `unread`: the targets whose sources
    were not all read, each as `name (entries)`: one may compile any of the files, so with any it is not known."""

    files: tuple[str, ...]
    compiled: float
    unread: tuple[str, ...] = ()


def uncompiled(
    language: str, unit: str, facts: Facts, *, lost: frozenset[str], auxiliary: tuple[str, ...] = ()
) -> Uncompiled | None:
    """The product files of `language` in `unit` (or its `auxiliary` code, see `product_files`) that no CI build
    compiles; None when there is none to name, or the
    build files do not settle it: more than one build system may build the language (one naming no language may
    build any). Its share is of the lines not in the files `lost` already (#932)."""
    builds = {found.build_system for found in facts.of(BuildFile) if _may_compile(found, language)}
    targets = [target for target in facts.of(BuildTarget) if target.build_system in builds]
    if len(builds) != 1:
        return None
    unlisted = {found.origin.path for found in facts.of(Unlisted)}
    sources = product_files(language, unit, facts, auxiliary=auxiliary)
    found = {source: why for source in sources if (why := _why(source.path, targets, unlisted, facts))}
    if not sum(source.lines for source in found):  # files with no lines hold nothing to compile
        return None
    unread = tuple(_unread(target) for target in targets if not target.settled)
    return Uncompiled(files=tuple(found.values()), compiled=_share(sources, found, lost), unread=unread)


def _share(sources: list[SourceFile], left_out: Mapping[SourceFile, str], lost: frozenset[str]) -> float:
    """The share of the lines of the `sources` not `lost` already that some build may compile."""
    kept = [source for source in sources if source.path not in lost]
    missing = sum(source.lines for source in kept if source in left_out)
    return 1 - missing / total if (total := sum(source.lines for source in kept)) else 1.0


def _unread(target: BuildTarget) -> str:
    """`tools (${MORE})`, a target and the source entries that name no file; `tools (none is listed)`."""
    return f"{target.name} ({', '.join(target.unread or ()) or 'none is listed'})"


def _may_compile(found: BuildFile, language: str) -> bool:
    """Whether a build file's build system may compile `language`: it names it, or it names none and is not one
    that compiles no C or C++ (`policy/compiled_sources.toml`)."""
    foreign = policy_tables.load("compiled_sources")["not_native"]
    return language in found.languages or (not found.languages and found.build_system not in foreign)


def _why(path: str, targets: list[BuildTarget], unlisted: set[str], facts: Facts) -> str:
    """`path: why`, for a file no CI build compiles; "" for one a build may compile."""
    if path in unlisted:
        return f"{path}: no target lists it"
    listing = [target for target in targets if path in target.sources]
    if listing and not any(may_build(target, facts) for target in listing):
        return f"{path}: {_behind(listing, facts)}"
    return ""


def _behind(targets: list[BuildTarget], facts: Facts) -> str:
    """`no CI configure builds its target used (it needs DEMO_BUILD_EXAMPLES)`, or `(none configures examples/)` for
    a target of a CMake project no CI job configures."""
    reached = [target for target in targets if configured(target, facts)]
    needs = dict.fromkeys(" and ".join(sorted(needed)) for target in reached for needed in target.requires)
    apart = dict.fromkeys(root for target in targets if target not in reached for root in target.roots)
    its, they = ("its target", "it needs") if len(targets) == 1 else ("its targets", "they need")
    why = [f"{they} {' or '.join(needs)}"] * bool(needs) + [f"none configures {both(map(folder, apart))}"] * bool(apart)
    return f"no CI configure builds {its} {both(target.name for target in targets)} ({'; '.join(why)})"


__all__ = ["Uncompiled", "uncompiled"]
