"""The C and C++ standards a build sets (upstream #412), shown as supported language versions; never judged.

Sources: CMake's `CMAKE_CXX_STANDARD`, a target's `CXX_STANDARD` (and C equivalents), and Meson's `cpp_std`/`c_std`."""

from __future__ import annotations

from collections.abc import Iterator

from emptyproof.facts import Facts
from emptyproof.facts.build import BuildSetting
from emptyproof.facts.versions import DeclaredVersion, VersionsDeclared

# Setting name -> (language, whether the value is a number like CMake's `20` rather than a name like Meson's `c++20`).
_STANDARDS = {
    "CMAKE_CXX_STANDARD": ("C++", True),
    "CXX_STANDARD": ("C++", True),
    "CMAKE_C_STANDARD": ("C", True),
    "C_STANDARD": ("C", True),
    "cpp_std": ("C++", False),
    "c_std": ("C", False),
}


def _standards(facts: Facts) -> Iterator[DeclaredVersion]:
    for setting in facts.of(BuildSetting):
        if (found := _STANDARDS.get(setting.name)) is None or not setting.value:
            continue
        language, numbered = found
        version = f"{language}{setting.value}" if numbered else setting.value
        yield DeclaredVersion(origin=setting.origin, language=language, version=version)


STANDARDS = VersionsDeclared(name="the C and C++ standards a build sets", read=_standards)

__all__ = ["STANDARDS"]
