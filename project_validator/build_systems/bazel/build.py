"""Bazel as a build system (upstream #207), recognised by `MODULE.bazel`, `WORKSPACE` or `BUILD.bazel`.

BUILD files are read for their rule kinds and test rules (any `*_test`), which `bazel test`/`coverage` runs. A test
rule tests the language of its sources, else its kind's (`cc_test`: C and C++), else an unknown one.

`--compilation_mode` (`-c`) is the build type: `dbg` Debug, `opt` Release, `fastbuild` (default) neither. `bazel-*`
output directories are build trees.
"""

from __future__ import annotations

import posixpath
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import cast

from project_validator.build_systems.bazel.syntax import Rule, rules
from project_validator.build_systems.model import BuildSystem
from project_validator.facts import Command, Fact, Facts, Origin, PartlyRead, Setting, Unknown, resolved
from project_validator.facts.arguments import option_values
from project_validator.facts.build import BuildUse, CompilerOption, disjuncts
from project_validator.facts.conditions import only
from project_validator.facts.settings import SettingsReader, unreadable
from project_validator.facts.testing import test_runner, tested
from project_validator.facts.tools import Definition, Run
from project_validator.parsing import ParseError

BAZEL_NAME = "Bazel"
_PROGRAMS = frozenset({"bazel", "bazelisk"})
# Subcommands that build, and so have a compilation mode.
_BUILDING = frozenset({"build", "test", "run", "coverage"})
_TESTING = frozenset({"test", "coverage"})
_MODES = {"dbg": "debug", "opt": "release"}


def bazel_command(argv: tuple[str, ...]) -> tuple[str, tuple[str, ...]] | None:
    """A bazel (or bazelisk) command's subcommand and later words, past startup options; None if there is none."""
    if not argv or Path(argv[0]).name not in _PROGRAMS:
        return None
    for index, word in enumerate(argv[1:], start=1):
        if not word.startswith("-"):
            return word, argv[index + 1 :]
    return None


def bazel_build_types(command: Command) -> frozenset[str]:
    """The build types a bazel command builds: its last `--compilation_mode` (`-c`)."""
    found = bazel_command(resolved(command))
    if found is None or found[0] not in _BUILDING:
        return frozenset()
    modes = option_values(("bazel", *found[1]), "-c", "--compilation_mode")
    return frozenset({_MODES[modes[-1]]}) if modes and modes[-1] in _MODES else frozenset()


WORKSPACE_FILES = ("MODULE.bazel", "WORKSPACE", "WORKSPACE.bazel")


def _is_build_tree(directory: Path) -> bool:
    """Bazel's output directory links at the workspace top (`bazel-bin`, `bazel-<workspace>`)."""
    return directory.name.startswith("bazel-") and any((directory.parent / name).exists() for name in WORKSPACE_FILES)


BAZEL = BuildSystem(
    name=BAZEL_NAME,
    files=(*WORKSPACE_FILES, "BUILD.bazel"),
    is_build_tree=_is_build_tree,
    build_types=bazel_build_types,
)


# The languages common test rules test; other kinds (a macro, `api_cc_test`) go by their sources.
_KIND_LANGUAGES: dict[str, frozenset[str]] = {
    "cc_test": frozenset({"C", "C++"}),
    "swift_test": frozenset({"Swift"}),
    "py_test": frozenset({"Python"}),
    "sh_test": frozenset({"Shell"}),
    "go_test": frozenset({"Go"}),
    "java_test": frozenset({"Java"}),
    "rust_test": frozenset({"Rust"}),
    "kt_jvm_test": frozenset({"Kotlin"}),
}


def _sources(build_file: str, rule: Rule) -> tuple[str, ...]:
    """The files a rule's `srcs` lists, from the workspace top; labels (`:gen`) and computed sources are left out."""
    listed = rule.attributes.get("srcs")
    if not isinstance(listed, list):
        return ()
    directory = posixpath.dirname(build_file)
    return tuple(
        posixpath.normpath(posixpath.join(directory, source))
        for source in listed
        if isinstance(source, str) and not source.startswith((":", "//", "@"))
    )


def _test_rule(path: str, rule: Rule, name: str) -> Iterator[Fact]:
    """A test rule's kind and sources; unknown when neither tells its language."""
    sources = _sources(path, rule)
    origin = Origin(path=path, at=(name,))
    yield Setting(origin=Origin(path=path), tool=BAZEL_NAME, key=f"test.{name}", value=(rule.kind, *sources))
    if not sources and rule.kind not in _KIND_LANGUAGES:
        reason = f"its kind, {rule.kind}, and its sources do not say which language it tests"
        yield Unknown(
            origin=origin, subject=f"the Bazel test rule {name}", reason=reason, hides="settings", tools=(BAZEL_NAME,)
        )


_OPTIONS = ("copts", "linkopts")


def _read_build_file(path: str, text: str) -> Iterator[Fact]:
    """The kinds of rule a BUILD file calls, its test rules, and the compiler and linker options its rules list."""
    found, problems = rules(text)
    if problems and not found:
        first = problems[0]
        line = first.span.line if first.span else None  # pragma: no mutate (`rules` gives each problem a span)
        yield unreadable(BAZEL_NAME, path, ParseError(first.reason, line))
        return
    for problem in problems:  # read in part: the rules read are kept (#853)
        yield PartlyRead(origin=Origin(path=path, span=problem.span), subject=f"the file {path}", reason=problem.reason)
    kinds = tuple(sorted({rule.kind for rule in found if rule.kind != "load"}))
    if kinds:
        yield Setting(origin=Origin(path=path), tool=BAZEL_NAME, key="rules", value=kinds)
    for rule in found:
        if rule.kind.endswith("_test") and rule.name is not None:
            yield from _test_rule(path, rule, rule.name)
        yield from _options(path, rule)


# The languages a rule's `copts` are options of, by its kind's prefix; C and C++ for the rest (`cc_library`, macros).
# swift_library's are Swift's, which ecosystems/swift.py reads from the BUILD file's text.
_COPTS_LANGUAGES = {"objc_": ("Objective-C", "Objective-C++"), "swift_": ()}


def _options(path: str, rule: Rule) -> Iterator[BuildUse | CompilerOption]:
    """The words a rule's `copts` and `linkopts` list, as written (`-pthread`); and, for the C family, as compiler
    and linker options counting build-wide (#817)."""
    prefix = next((prefix for prefix in _COPTS_LANGUAGES if rule.kind.startswith(prefix)), None)
    languages = _COPTS_LANGUAGES[prefix] if prefix is not None else ("C", "C++")
    for kind in _OPTIONS:
        listed = rule.attributes.get(kind)
        words = [word for word in listed if isinstance(word, str)] if isinstance(listed, list) else []
        origin = Origin(path=path, at=(rule.name or rule.kind, kind))
        yield from (BuildUse(origin=origin, build_system=BAZEL_NAME, kind=kind, name=word) for word in words)
        for word in words:  # a swift_ rule's languages are none: its options give no compiler option
            for applies in disjuncts(only("languages", languages)):
                yield CompilerOption(
                    origin=origin, build_system=BAZEL_NAME, option=word, applies=applies, linking=kind == "linkopts"
                )


BAZEL_BUILD_FILES = SettingsReader(name=BAZEL_NAME, files=("BUILD", "BUILD.bazel"), read=_read_build_file)


def _tests_of(language: str) -> Callable[[Facts], Iterator[str]]:
    """The BUILD files defining a test rule of `language`, by its sources, else by its kind."""

    def found(facts: Facts) -> Iterator[str]:
        from project_validator.facts.structure import SourceFile  # structure reads the profiles, which define runners

        languages = {source.path: source.language for source in facts.of(SourceFile) if source.language}
        for setting in facts.where(Setting, tool=BAZEL_NAME):
            if not setting.key.startswith("test."):
                continue
            kind, *sources = cast(tuple[str, ...], setting.value)
            tested_languages = frozenset(languages[source] for source in sources if source in languages)
            if language in (tested_languages or _KIND_LANGUAGES.get(kind, frozenset())):
                yield setting.path

    return found


def _bazel_test(command: Command, _facts: Facts) -> Run | None:
    found = bazel_command(resolved(command))
    return tested() if found is not None and found[0] in _TESTING else None


# `bazel test` per language: it runs that language's test rules.
BAZEL_TEST = tuple(
    test_runner(
        name="bazel test",
        languages=frozenset({language}),
        how="bazel test",
        runs=_bazel_test,
        tests=Definition(
            found=_tests_of(language),
            default=False,
            describe="tests defined by Bazel test rules (cc_test, swift_test, sh_test, …) in BUILD files",
        ),
        reads=(BAZEL_NAME,),
    )
    for language in ("C", "C++", "Objective-C", "Objective-C++", "Swift")
)


__all__ = [
    "BAZEL",
    "BAZEL_BUILD_FILES",
    "BAZEL_NAME",
    "BAZEL_TEST",
    "WORKSPACE_FILES",
    "bazel_build_types",
    "bazel_command",
]
