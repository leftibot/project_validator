"""CMake code, judged as a format: formatted, linted, and CMake's own warnings fail CI (`cmake -Werror=dev`).

The build system itself is read by `build_systems.cmake`.
"""

from __future__ import annotations

import re
from dataclasses import replace

from project_validator.ecosystems.model import Ecosystem
from project_validator.facts.analysis import analysed, analyzer
from project_validator.facts.formatting import Enforcement, flagged, format_tool
from project_validator.facts.practices import Practice, PracticeName, Requirement, Wording, always, requirement_reader
from project_validator.facts.settings import file_reader
from project_validator.facts.tools import UNMAINTAINED as UNMAINTAINED_RUN
from project_validator.facts.tools import defined_by, starts, when

CMAKE = "CMake"
CMAKE_ONLY = frozenset({CMAKE})

CMAKE_ECOSYSTEM = Ecosystem(
    label="CMake",
    links={"CMake": "https://cmake.org/"},
    kind="format",
    languages=CMAKE_ONLY,
    source_suffixes={".cmake": CMAKE},
    source_names={"CMakeLists.txt": CMAKE},
    ci_programs=(("cmake",), ("ctest",), ("gersemi",), ("cmake-format",), ("cmake-lint",), ("cmakelint",)),
)

# --- formatting -----------------------------------------------------------------------------------------------------

# gersemi: `--check` checks (`--diff` alone exits 0, #905), `-i` rewrites; `.gersemirc` holds its settings.
GERSEMI_SETTINGS = file_reader("gersemi", (".gersemirc",))
GERSEMI = format_tool(
    name="gersemi",
    languages=CMAKE_ONLY,
    can={Enforcement.CHECK: "gersemi --check .", Enforcement.APPLY: "gersemi -i ."},
    formats=flagged(("gersemi",), checks=("--check",), applies=("-i", "--in-place")),
    style=defined_by(files=(GERSEMI_SETTINGS.name,)),
)
# cmakelang (cmake-format, cmake-lint) was last released in 2020: a run warns, naming the replacement.
UNMAINTAINED = f"{UNMAINTAINED_RUN} (cmakelang, last released 2020)"


# A claim of any tool kind: its Run type differs per kind.
def _unmaintained(claim, replacement: str):  # type: ignore[no-untyped-def]
    # A claim of any tool kind: its Run type differs per kind.
    def claims(command, facts):  # type: ignore[no-untyped-def]
        found = claim(command, facts)
        return None if found is None else replace(found, advisory=f"{UNMAINTAINED}; use {replacement}")

    return claims


# cmake-format (cmakelang): `--check` checks, `-i` rewrites; cmake-lint reads the same configuration.
CMAKE_FORMAT_SETTINGS = file_reader(
    "cmake-format",
    (".cmake-format", ".cmake-format.yaml", ".cmake-format.yml", ".cmake-format.json", ".cmake-format.py"),
)
CMAKE_FORMAT = format_tool(
    name="cmake-format",
    languages=CMAKE_ONLY,
    can={Enforcement.CHECK: "cmake-format --check CMakeLists.txt", Enforcement.APPLY: "cmake-format -i CMakeLists.txt"},
    formats=_unmaintained(flagged(("cmake-format",), checks=("--check",), applies=("-i", "--in-place")), "gersemi"),
    style=defined_by(files=(CMAKE_FORMAT_SETTINGS.name,)),
)

# --- linting --------------------------------------------------------------------------------------------------------

# cmake-lint (configured like cmake-format) and cmakelint (`.cmakelintrc`).
CMAKE_LINT = analyzer(
    name="cmake-lint",
    languages=CMAKE_ONLY,
    how="cmake-lint CMakeLists.txt",
    analyses=when(starts(("cmake-lint",)), lambda: analysed(advisory=f"{UNMAINTAINED}; use cmakelint")),
    rules=defined_by(files=(CMAKE_FORMAT_SETTINGS.name,)),
)
CMAKELINT_SETTINGS = file_reader("cmakelint", (".cmakelintrc",))
CMAKELINT = analyzer(
    name="cmakelint",
    languages=CMAKE_ONLY,
    how="cmakelint CMakeLists.txt",
    analyses=when(starts(("cmakelint",)), analysed),
    rules=defined_by(files=(CMAKELINT_SETTINGS.name,)),
)


# --- warnings as errors ---------------------------------------------------------------------------------------------

# `cmake -Werror=dev` makes CMake's warnings about the project's code errors; a preset says `errors: {dev: true}`.
WERROR_DEV = Requirement(
    name="cmake -Werror=dev",
    runs=re.compile(r"(?<![\w-])cmake\b.*\s-Werror=dev\b"),
    pattern=re.compile(r'"errors"\s*:\s*\{[^{}]*"dev"\s*:\s*true'),
    hints=("-Werror=dev",),
)
CMAKE_PRESET_ERRORS = requirement_reader("CMake preset errors", ("CMakePresets.json",), (WERROR_DEV,))
WARNINGS_AS_ERRORS = Practice(
    name=PracticeName.WARNINGS_AS_ERRORS,
    languages=CMAKE_ONLY,
    requirements=always(WERROR_DEV),
    reads=(CMAKE_PRESET_ERRORS.name,),
    words=Wording(
        kind="warnings as errors",
        searched="CI configuration and CMakePresets.json",
        hint='configure with cmake -Werror=dev (or a preset\'s "errors": {"dev": true}), so CMake\'s warnings fail CI',
    ),
)
