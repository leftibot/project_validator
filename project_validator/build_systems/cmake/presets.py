"""CMake presets: the cache variables each configure preset sets or inherits, on the hosts its condition allows."""

from __future__ import annotations

import json
import posixpath
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass

from project_validator.build_configurations import build_type_kinds
from project_validator.build_systems.cmake.build import cmake_configures, definitions
from project_validator.build_systems.cmake.commands import variable_facts
from project_validator.build_systems.cmake.conditions import PLATFORM
from project_validator.facts import Command, Fact, Facts, Origin, Unknown, resolved
from project_validator.facts.arguments import option_values
from project_validator.facts.build import BuildSetting
from project_validator.facts.conditions import ALWAYS, NEVER, Condition, both, either, negated, requiring
from project_validator.facts.manifests import load_json
from project_validator.facts.paths import joined

PRESET_FILES = ("CMakePresets.json", "CMakeUserPresets.json")
_HOST = "${hostSystemName}"

type Preset = Mapping[str, object]


def _value(value: object) -> str | None:
    """A cache variable's value: a string, a boolean, or `{"type": ..., "value": ...}`; None unsets it."""
    if isinstance(value, Mapping):
        value = value.get("value")
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    return None if value is None else str(value)


def _inherited(preset: Preset) -> list[str]:
    inherits = preset.get("inherits", [])
    return (
        [inherits]
        if isinstance(inherits, str)
        else [name for name in inherits if isinstance(name, str)]
        if isinstance(inherits, list)
        else []
    )


def _variables(name: str, presets: Mapping[str, Preset], seen: frozenset[str] = frozenset()) -> dict[str, str | None]:
    """A preset's cache variables: its own over inherited ones, earlier parents first."""
    if name in seen or name not in presets:
        return {}
    found: dict[str, str | None] = {}
    for parent in reversed(_inherited(presets[name])):
        found |= _variables(parent, presets, seen | {name})
    own = presets[name].get("cacheVariables", {})
    return found | ({key: _value(value) for key, value in own.items()} if isinstance(own, Mapping) else {})


_UNKNOWN_CONDITION = "the preset's condition"
_HOST_TESTS = ("equals", "notEquals", "inList", "notInList")


def _host(condition: Mapping[str, object], kind: str) -> Condition:
    """`equals`, `notEquals`, `inList` or `notInList` of `${hostSystemName}`: the platforms it allows."""
    hosts = [condition.get("rhs")] if kind in ("equals", "notEquals") else condition.get("list")
    allowed = PLATFORM.listed(str(host) for host in hosts) if isinstance(hosts, list) else NEVER
    return negated(allowed) if kind.startswith("not") else allowed


def _combined(condition: Mapping[str, object], kind: object) -> Condition | None:
    """`anyOf`, `allOf` and `not` of other conditions, and `const`; None for another kind."""
    if kind in ("anyOf", "allOf") and isinstance(conditions := condition.get("conditions"), list):
        return (either if kind == "anyOf" else both)(*(_condition(found) for found in conditions))
    if kind == "not":
        return negated(_condition(condition.get("condition")))
    if kind == "const":
        return ALWAYS if condition.get("value") else NEVER
    return None


def _condition(condition: object) -> Condition:
    """The builds (host systems) a preset's `condition` allows."""
    if condition is None or isinstance(condition, bool):
        return NEVER if condition is False else ALWAYS
    if not isinstance(condition, Mapping):
        return requiring(_UNKNOWN_CONDITION)
    kind = condition.get("type")
    if isinstance(kind, str) and kind in _HOST_TESTS and _HOST in (condition.get("lhs"), condition.get("string")):
        return _host(condition, kind)
    found = _combined(condition, kind)
    return requiring(_UNKNOWN_CONDITION) if found is None else found


def _presets(text: str) -> dict[str, Preset]:
    """The configure presets of a presets file, by name."""
    data = load_json(text)
    presets = data.get("configurePresets", []) if isinstance(data, Mapping) else []
    return {
        preset["name"]: preset
        for preset in presets
        if isinstance(preset, Mapping) and isinstance(preset.get("name"), str)
    }


@dataclass(frozen=True, slots=True, kw_only=True)
class ConfigurePreset(Fact):
    """A visible configure preset a presets file defines, whatever it sets (#767)."""

    name: str


def preset_facts(files: Mapping[str, str]) -> Iterator[Fact]:
    """The settings of the visible configure presets in `files` (path -> text); a directory's two files share them."""
    by_directory: dict[str, dict[str, tuple[str, Preset]]] = {}
    for path, text in files.items():
        try:
            found = _presets(text)
        except (json.JSONDecodeError, AttributeError) as error:
            yield Unknown(
                origin=Origin(path=path),
                subject="the CMake presets",
                reason=str(error),
                hides="settings",
                tools=("CMake",),
            )
            continue
        by_directory.setdefault(posixpath.dirname(path), {}).update(
            (name, (path, preset)) for name, preset in found.items()
        )
    for named in by_directory.values():
        presets = {name: preset for name, (_, preset) in named.items()}
        for name, (path, preset) in named.items():
            if not preset.get("hidden"):
                yield ConfigurePreset(origin=Origin(path=path, at=("configurePresets", name)), name=name)
                builds = both(requiring(f"configured with the {name} preset"), _condition(preset.get("condition")))
                for variable, value in _variables(name, presets).items():
                    if value is not None:
                        origin = Origin(path=path, at=("configurePresets", name, "cacheVariables", variable))
                        yield from variable_facts(origin, variable, value, builds)


def preset_build_types(command: Command, read: Callable[[str], str | None]) -> frozenset[str]:
    """The build type of the configure preset a `cmake --preset` configure names, from the presets files beside the
    source tree, when it gives none with `-D` (#767)."""
    argv = resolved(command)
    if not cmake_configures(argv) or "CMAKE_BUILD_TYPE" in definitions(argv):
        return frozenset()
    if not (named := option_values(argv, "--preset")):
        return frozenset()
    presets: dict[str, Preset] = {}
    for name in PRESET_FILES:
        text = read(joined(command.directory, name))
        try:
            presets |= _presets(text) if text is not None else {}
        except (json.JSONDecodeError, AttributeError):  # the presets are unknown: Unknown facts say why
            return frozenset()
    found = _variables(named[0], presets).get("CMAKE_BUILD_TYPE")
    return build_type_kinds(found) if found else frozenset()


def preset_read(facts: Facts, preset: str) -> bool:
    """Whether configure preset `preset` is the project's, defined in its presets file (#767)."""
    return any(found.name == preset for found in facts.of(ConfigurePreset))


def whole_build_settings(facts: Facts, name: str, *, preset: bool | None) -> Iterator[BuildSetting]:
    """CMake's settings called `name` for the whole build: those in a preset, those not, or (None) both."""
    for setting in facts.where(BuildSetting, build_system="CMake", name=name, target=None):
        if preset in (None, posixpath.basename(setting.origin.path) in PRESET_FILES):
            yield setting


__all__ = [
    "PRESET_FILES",
    "ConfigurePreset",
    "preset_build_types",
    "preset_facts",
    "preset_read",
    "whole_build_settings",
]
