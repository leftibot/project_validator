"""C, C++, Objective-C and Objective-C++ compiled without compiler extensions (`-std=c++20`, not `-std=gnu++20`).

CMake: `CMAKE_<LANG>_EXTENSIONS` off (CMake files, preset or command line) or a target's `<LANG>_EXTENSIONS` off.
Meson: a standard `cpp_std` (`c_std`); Objective-C takes `c_std` and Objective-C++ `cpp_std`, Meson having no options of
their own."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterator

from project_validator.build_systems.cmake.conditions import constant
from project_validator.build_systems.cmake.presets import whole_build_settings
from project_validator.ecosystems.model import C_FAMILY
from project_validator.facts import Facts
from project_validator.facts.build import BuildSetting
from project_validator.facts.practices import Evidence, Found, Practice, PracticeName, Requirement, Wording, always
from project_validator.facts.structure import SourceFile

_FALSE = r"(?i:OFF|FALSE|NO|N|0)\b"


def _settings(build_system: str, name: str, *, target: bool, value: str = "") -> Found:
    """`build_system` settings called `name`, on a target or the whole build, whose value is false or, if given,
    matches `value`."""

    def found(facts: Facts, _compiler: str | None) -> Iterator[Evidence]:
        for setting in facts.where(BuildSetting, build_system=build_system, name=name):
            off = re.fullmatch(value, setting.value) if value else constant(setting.value) is False
            if off and (setting.target is not None) == target:
                yield Evidence(
                    setting.origin.path, setting.applies.requires, f"{name}={setting.value}" if value else None
                )

    return found


def _build_off(name: str, *, preset: bool) -> Found:
    """CMake variable `name` set false for the whole build, in a preset or not."""

    def found(facts: Facts, _compiler: str | None) -> Iterator[Evidence]:
        for setting in whole_build_settings(facts, name, preset=preset):
            if constant(setting.value) is False:
                yield Evidence(setting.origin.path, setting.applies.requires)

    return found


def _sources_of(language: str) -> Callable[[Facts], str | None]:
    """Skip `language` when all C-family sources are in the other language."""

    def skipped(facts: Facts) -> str | None:
        languages = {source.language for source in facts.of(SourceFile)} & C_FAMILY
        return f"no {language} sources are compiled" if languages and language not in languages else None

    return skipped


def _requirements(cmake: str, std: str, standard: str, example: str) -> tuple[Requirement, ...]:
    """CMake settings (whole build via files, command line or preset; or a target) and Meson's standard option."""
    return (
        Requirement(
            name=f"set(CMAKE_{cmake}_EXTENSIONS OFF)",
            found=_build_off(f"CMAKE_{cmake}_EXTENSIONS", preset=False),
        ),
        Requirement(
            name=f"-DCMAKE_{cmake}_EXTENSIONS=OFF", runs=re.compile(rf"-DCMAKE_{cmake}_EXTENSIONS(?::BOOL)?={_FALSE}")
        ),
        Requirement(
            name=f"CMAKE_{cmake}_EXTENSIONS OFF in a preset",
            found=_build_off(f"CMAKE_{cmake}_EXTENSIONS", preset=True),
        ),
        Requirement(name=f"{cmake}_EXTENSIONS OFF", found=_settings("CMake", f"{cmake}_EXTENSIONS", target=True)),
        Requirement(
            name=f"{std}={example}",
            runs=re.compile(rf"(?<![\w-])(?:-D\s*)?{std}\s*=\s*{standard}(?![\w+])"),
            found=_settings("Meson", std, target=False, value=standard),
        ),
    )


def _practice(language: str, cmake: str, std: str, standard: str, example: str) -> Practice:
    """The practice for `language`, given CMake's language name (CXX), Meson's `std` option (cpp_std), a regex of its
    `standard` values without extensions, and an `example` value."""
    global_setting, target_setting = f"set(CMAKE_{cmake}_EXTENSIONS OFF)", f"{cmake}_EXTENSIONS OFF"
    requirements = _requirements(cmake, std, standard, example)
    return Practice(
        name=PracticeName.EXTENSIONS,
        languages=frozenset({language}),
        requirements=always(*requirements),
        any_one=True,
        reads=("CMake", "Meson"),
        skipped=_sources_of(language),
        words=Wording(
            kind=f"{language} standard settings",
            hint=f"compile with -std={example}, not its GNU dialect (CMake: {global_setting}; Meson: default_options: "
            f"['{std}={example}'])",
            passed=f"{language} compiler extensions are disabled with {{found}}",
            failed=f"{language} compiler extensions are never disabled",
            question=f"whether {language} compiler extensions are disabled",
            # Each whole-build setting: a target's own (`C_EXTENSIONS OFF`) gets the advice (#838).
            preferred=tuple(requirement.name for requirement in requirements if requirement.name != target_setting),
            preference=f"consider {global_setting} so that every target has extensions disabled",
        ),
    )


CXX_EXTENSIONS = _practice("C++", "CXX", "cpp_std", r"c\+\+\w+", "c++20")
C_EXTENSIONS = _practice("C", "C", "c_std", r"c\d\w*", "c17")
OBJCXX_EXTENSIONS = _practice("Objective-C++", "OBJCXX", "cpp_std", r"c\+\+\w+", "c++20")
OBJC_EXTENSIONS = _practice("Objective-C", "OBJC", "c_std", r"c\d\w*", "c17")
