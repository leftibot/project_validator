"""What a project layout is: a minimal project of one kind, and what it is recognised as."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from emptyproof.ecosystems import C_FAMILY


@dataclass(frozen=True, slots=True, kw_only=True)
class ProjectLayout:
    """A kind of project: its files, and the languages, formats and build systems they map to.

    `formats` names only what the layout is about, not its build files (`Cargo.toml`) or the CI a test adds.
    """

    name: str
    files: Mapping[str, str]
    languages: frozenset[str]
    build_systems: frozenset[str]
    formats: frozenset[str] = frozenset()
    # Checks that apply to the layout's languages and are reported as SKIP here: ones its profile cannot judge, and
    # the dependency audit where its files declare no dependency (upstream #722).
    skipped: frozenset[str] = frozenset()
    # The profile module the layout belongs to (it names the fixtures); set when layouts are collected.
    profile: str = ""

    @property
    def uses_cmake(self) -> bool:
        return "CMake" in self.build_systems

    @property
    def gets_c_family_checks(self) -> bool:
        """The C-family checks run for C and C++ projects only."""
        return bool(self.languages & C_FAMILY)
