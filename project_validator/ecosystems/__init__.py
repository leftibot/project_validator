"""The registry of ecosystems (languages and formats): built-in profiles, then plugins'.

Every module here except `model` is a profile defining one ecosystem; they are discovered, not listed.
"""

from __future__ import annotations

import importlib
import pkgutil
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from fnmatch import fnmatchcase
from pathlib import Path
from types import ModuleType

from project_validator.components import component_cache, forget, isolated_plugins
from project_validator.core import Check
from project_validator.ecosystems.model import (
    C_AND_CXX,
    C_FAMILY,
    BuildSystem,
    Ecosystem,
    Kind,
    ToolchainPatterns,
    ecosystems_for,
    languages_of,
    toolchain_patterns,
)


def _profiles() -> dict[str, Ecosystem]:
    """Profile module name -> the ecosystem it defines, in module name order."""
    modules = sorted(info.name for info in pkgutil.iter_modules(__path__) if info.name != "model")
    found = {name: _defined_in(importlib.import_module(f"{__name__}.{name}")) for name in modules}
    return {name: ecosystem for name, ecosystem in found.items() if ecosystem is not None}


def _defined_in(module: ModuleType) -> Ecosystem | None:
    return next((value for value in vars(module).values() if isinstance(value, Ecosystem)), None)


# Built-in profiles by module name, which also names their fixtures and documentation.
PROFILES = _profiles()
BUILT_IN = tuple(PROFILES.values())

_registered: list[Ecosystem] = list(BUILT_IN)


class RegistryError(Exception):
    pass


def registered() -> tuple[Ecosystem, ...]:
    """Every known ecosystem: built-in ones, then plugins' in registration order."""
    return tuple(_registered)


def link(name: str) -> str | None:
    """The web page of the language, format or ecosystem `name`, if any (upstream #411)."""
    return next((ecosystem.links[name] for ecosystem in _registered if name in ecosystem.links), None)


def page_of(name: str) -> str | None:
    """The built-in profile module (and documentation page) for `name`; None for plugins, which have no page."""
    return next(
        (module for module, found in PROFILES.items() if name == found.label or name in found.languages),
        None,
    )


def formats() -> frozenset[str]:
    """The names of every known format."""
    return languages_of(ecosystem for ecosystem in _registered if ecosystem.kind == "format")


def _build_file_claims(ecosystems: Iterable[Ecosystem]) -> Iterator[tuple[str, BuildSystem, Ecosystem]]:
    for ecosystem in ecosystems:
        for system in ecosystem.build_systems:
            for name in system.files:
                yield name, system, ecosystem


def _suffix_claims(ecosystems: Iterable[Ecosystem]) -> Iterator[tuple[str, bool, Ecosystem]]:
    """(suffix or source name, whether it is unambiguous, the ecosystem claiming it)."""
    for ecosystem in ecosystems:
        yield from ((suffix, True, ecosystem) for suffix in ecosystem.source_suffixes or {})
        yield from ((name, True, ecosystem) for name in ecosystem.source_names or {})
        yield from ((suffix, False, ecosystem) for suffix in ecosystem.ambiguous_suffixes or {})


def claim_conflicts(ecosystems: Iterable[Ecosystem]) -> list[str]:
    """Where `ecosystems` claim the same files: a build file of two build systems, or a source suffix or name one
    claims outright and another claims too (ambiguous suffixes may be shared)."""
    ecosystems = tuple(ecosystems)
    conflicts = []
    build_files: dict[str, BuildSystem] = {}
    for name, system, ecosystem in _build_file_claims(ecosystems):
        known = build_files.setdefault(name, system)
        if known is not system:
            conflicts.append(f"{ecosystem.label}: build file {name} is already claimed by {known.name}")
        elif clashing := next(
            (other for other, owner in build_files.items() if owner is not system and _globs_overlap(name, other)),
            None,
        ):
            conflicts.append(
                f"{ecosystem.label}: build file {name} overlaps {clashing} of {build_files[clashing].name}"
            )
    claimed: dict[str, tuple[bool, Ecosystem]] = {}
    for suffix, outright, ecosystem in _suffix_claims(ecosystems):
        known_outright, claimant = claimed.setdefault(suffix, (outright, ecosystem))
        if claimant is not ecosystem and (outright or known_outright):
            kind = "source suffix" if suffix.startswith(".") else "source name"
            conflicts.append(f"{ecosystem.label}: {kind} {suffix} is already claimed by {claimant.label}")
    return conflicts


def _globs_overlap(name: str, other: str) -> bool:
    """Whether one build file glob matches the other (`*.csproj` and `app.csproj`)."""
    return fnmatchcase(name, other) or fnmatchcase(other, name)


def register(ecosystem: Ecosystem) -> None:
    """Add a plugin's ecosystem, replacing a plugin one with the same label (a reload).

    Built-in ecosystems are never replaced, and an ecosystem must not claim another's files.
    """
    if ecosystem in _registered:
        return
    if any(built_in.label == ecosystem.label for built_in in BUILT_IN):
        raise RegistryError(f"{ecosystem.label} is a built-in ecosystem")
    others = [known for known in _registered if known.label != ecosystem.label]
    if conflicts := [
        conflict for conflict in claim_conflicts([*others, ecosystem]) if conflict.startswith(f"{ecosystem.label}:")
    ]:
        raise RegistryError("; ".join(conflicts))
    replaced = [index for index, known in enumerate(_registered) if known.label == ecosystem.label]
    if replaced:
        _registered[replaced[0]] = ecosystem
    else:
        _registered.append(ecosystem)
    forget()


@contextmanager
def isolated_registry() -> Iterator[None]:
    """For tests: undo registrations and plugin components made inside, on exit."""
    saved = list(_registered)
    try:
        with isolated_plugins():
            yield
    finally:
        _registered[:] = saved
        forget()


@contextmanager
def without(labels: frozenset[str]) -> Iterator[None]:
    """For tests: the registry without the ecosystems `labels`, restored on exit."""
    with isolated_registry():
        _registered[:] = [ecosystem for ecosystem in _registered if ecosystem.label not in labels]
        forget()
        yield


def families() -> tuple[frozenset[str], ...]:
    """The languages of each family of ecosystems (see `Ecosystem.family`)."""
    found: dict[str, frozenset[str]] = {}
    for ecosystem in _registered:
        if ecosystem.family is not None:
            found[ecosystem.family] = found.get(ecosystem.family, frozenset()) | ecosystem.languages
    return tuple(found.values())


def build_systems() -> tuple[BuildSystem, ...]:
    return tuple(system for ecosystem in _registered for system in ecosystem.build_systems)


@component_cache
def applies_to(selected: Check) -> tuple[str, ...]:
    """The labels of the ecosystems `selected` judges; none for a check that judges every project."""
    if selected.languages:
        return tuple(ecosystem.label for ecosystem in _registered if ecosystem.languages & selected.languages)
    return ()


def is_build_tree(directory: Path) -> bool:
    """Whether `directory` holds build output, which is never part of the sources."""
    return any(system.is_build_tree(directory) for system in build_systems() if system.is_build_tree is not None)


__all__ = [
    "BUILT_IN",
    "C_AND_CXX",
    "C_FAMILY",
    "PROFILES",
    "BuildSystem",
    "Ecosystem",
    "Kind",
    "RegistryError",
    "ToolchainPatterns",
    "applies_to",
    "build_systems",
    "claim_conflicts",
    "ecosystems_for",
    "families",
    "formats",
    "is_build_tree",
    "isolated_registry",
    "languages_of",
    "link",
    "page_of",
    "register",
    "registered",
    "toolchain_patterns",
]
