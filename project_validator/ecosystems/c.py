"""C, and the shape of a C-family ecosystem (`c_family_ecosystem`) that C++ also uses.

C and C++ are separate ecosystems sharing build systems, CI programs and tools (`c_family`). C is judged on its own
flags (`CMAKE_C_FLAGS`, `c_std`), never C++'s. A project with none of its build systems is judged as CMake. Objective-C
is judged with C, and Objective-C++ with C++, each on its own flags (docs/rules.md section 4).
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from types import MappingProxyType

from project_validator.build_systems.autotools import AUTOTOOLS
from project_validator.build_systems.bazel.build import BAZEL
from project_validator.build_systems.cmake.build import CMAKE
from project_validator.build_systems.meson.build import MESON
from project_validator.build_systems.plain_make import MAKE
from project_validator.ecosystems.model import Ecosystem

# What shows a CI job builds C or C++ (not just runs on a runner with a compiler): build tools, sources, compilers.
CI_PROGRAMS = tuple(
    (program,)
    for program in (
        # Not make, which runs anything (`make lint` in a Python project), nor bare devenv, which is also Nix's;
        # Visual Studio's names a solution (see CI_USAGE).
        *("cmake", "ctest", "meson", "ninja", "msbuild", "bazel", "bazelisk", "conan", "vcpkg"),
        *("xmake", "premake", "premake4", "premake5", "scons"),
    )
)
CI_USAGE = re.compile(
    r"\.(?:c|cc|cpp|cxx)\b|\bg\+\+(?!-multilib)|\bgcc\b(?!-multilib)|\bclang(?:\+\+|-cl)?\b|\bcl\.exe\b"
    r"|\bdevenv(?:\.exe|\.com)?\s+\S+\.sln\b"
)


# The suffixes only one of the two languages uses.
C_SOURCES = {".c": "C"}
CXX_SOURCES = dict.fromkeys((".cpp", ".cc", ".cxx", ".hpp", ".hh", ".hxx", ".ixx", ".cppm"), "C++")
# Headers and .inc files take the language of the sources around them (see `facts.structure`). Other ecosystems
# use some of these suffixes, so they count only once the project is recognised as C or C++.
SHARED_HEADERS = (".h", ".inc")
CXX_TEMPLATES = dict.fromkeys((".inl", ".ipp", ".tpp", ".txx"), "C++")
# Objective-C and Objective-C++ sources; `.m` is also MATLAB's, so they count only in a C or C++ project.
OBJECTIVE_SOURCES = {".m": "Objective-C", ".mm": "Objective-C++"}


def c_family_ecosystem(
    language: str,
    link: str,
    sources: Mapping[str, str],
    objective: tuple[str, str],
    ambiguous: Mapping[str, str] = MappingProxyType({}),
) -> Ecosystem:
    """The ecosystem of C or C++, which also judges its `objective` language (name, link): its `sources`, the shared
    headers, the Objective-C suffixes, and any more `ambiguous` suffixes."""
    objective_language, objective_link = objective
    return Ecosystem(
        label=language,
        links={language: link, objective_language: objective_link},
        languages=frozenset({language, objective_language}),
        build_systems=(CMAKE, MESON, BAZEL, AUTOTOOLS, MAKE),
        ci_programs=CI_PROGRAMS,
        ci_usage=CI_USAGE,
        source_suffixes=dict(sources),
        ambiguous_suffixes={**dict.fromkeys(SHARED_HEADERS, language), **OBJECTIVE_SOURCES, **ambiguous},
        family="C family",
    )


C = c_family_ecosystem(
    "C",
    "https://en.wikipedia.org/wiki/C_(programming_language)",
    C_SOURCES,
    ("Objective-C", "https://en.wikipedia.org/wiki/Objective-C"),
)
