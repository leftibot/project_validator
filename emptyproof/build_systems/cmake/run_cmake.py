"""lukka/run-cmake (upstream #478): the CMake commands the action runs, from its inputs.

v4 runs the given presets in order (workflow, configure, build, test, package), each with its additional arguments
written as a list (`"['-DX=1', '-DY=2']"`). v3 configures the named `CMakeLists.txt` into its build directory and
builds there when `buildWithCMake` is set.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Mapping

from emptyproof.facts.expansion import Action
from emptyproof.facts.shell import ShellSyntaxError, split_words

# Each preset input and its command, in the order the action runs them.
_PRESETS = (
    ("workflowPreset", ("cmake", "--workflow")),
    ("configurePreset", ("cmake",)),
    ("buildPreset", ("cmake", "--build")),
    ("testPreset", ("ctest",)),
    ("packagePreset", ("cpack",)),
)
_LIST = re.compile(r"\s*\[(.*)\]\s*", re.DOTALL)
_ITEM = re.compile(r"\s*(?:'([^']*)'|\"([^\"]*)\")\s*(?:,|$)")


def _arguments(written: str) -> tuple[str, ...]:
    """The words of an additional-arguments input: `"['-DX=1', '-DY=a b']"`."""
    if not written.strip():
        return ()
    found = _LIST.fullmatch(written)
    if found is None:
        raise ShellSyntaxError(f"the additional arguments {written!r} are not a list")
    words, rest = [], found[1].strip()
    while rest:
        item = _ITEM.match(rest)
        if item is None:
            raise ShellSyntaxError(f"the additional arguments {written!r} are not a list of quoted strings")
        words.append(item[1] if item[1] is not None else item[2])
        rest = rest[item.end() :]
    return tuple(words)


def _presets(inputs: Mapping[str, str]) -> tuple[tuple[str, ...], ...]:
    return tuple(
        (*command, "--preset", inputs[name], *_arguments(inputs.get(f"{name}AdditionalArgs", "")))
        for name, command in _PRESETS
        if inputs.get(name)
    )


def _v3(inputs: Mapping[str, str]) -> tuple[tuple[str, ...], ...]:
    """v3's configure and build commands."""
    source = posixpath.dirname(inputs.get("cmakeListsTxtPath", "")) or "."
    build = inputs.get("buildDirectory")
    directory = ("-B", build) if build else ()
    build_type = (f"-DCMAKE_BUILD_TYPE={inputs['cmakeBuildType']}",) if inputs.get("cmakeBuildType") else ()
    configure = ("cmake", "-S", source, *directory, *build_type, *split_words(inputs.get("cmakeAppendedArgs", "")))
    if inputs.get("buildWithCMake", "").strip().lower() != "true":
        return (configure,)
    return configure, ("cmake", "--build", build or ".", *split_words(inputs.get("buildWithCMakeArgs", "")))


def _run_cmake(inputs: Mapping[str, str]) -> tuple[tuple[str, ...], ...]:
    """The commands lukka/run-cmake runs."""
    if "cmakeListsOrSettingsJson" in inputs:
        return _v3(inputs)
    return _presets(inputs)


RUN_CMAKE_ACTION = Action(name="lukka/run-cmake", runs=_run_cmake)

__all__ = ["RUN_CMAKE_ACTION"]
