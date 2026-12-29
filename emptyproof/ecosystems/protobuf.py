"""Protobuf `.proto` schemas, judged by buf or protoc: they compile (`buf build`, `protoc`, Bazel `proto_library`),
lint (`buf lint`), are formatted (`buf format --diff --exit-code`), declare `syntax` (or `edition`) and `package`, and
are checked for breaking changes (`buf breaking`). `bufbuild/buf-action` does all four unless told otherwise.
`buf.lock` as a dependency rule waits for #24."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from pathlib import PurePosixPath

from emptyproof import yaml_support
from emptyproof.build_systems.bazel.build import BAZEL_NAME, bazel_command
from emptyproof.core import Project
from emptyproof.ecosystems.model import Ecosystem
from emptyproof.facts import Command, Facts, Setting, resolved
from emptyproof.facts.analysis import analysed, analyzer
from emptyproof.facts.declaration import Declaration, Declares, declaring
from emptyproof.facts.expansion import Action
from emptyproof.facts.formatting import Enforcement, flagged, format_tool
from emptyproof.facts.schema import compatibility_checked, compatibility_checker, validated, validator
from emptyproof.facts.settings import SettingsReader, yaml_settings
from emptyproof.facts.tools import Definition, Run, defined_by, starts, when

PROTOBUF = "Protobuf"
PROTOBUF_ONLY = frozenset({PROTOBUF})

PROTOBUF_ECOSYSTEM = Ecosystem(
    label="Protobuf",
    links={"Protobuf": "https://protobuf.dev/"},
    kind="format",
    languages=PROTOBUF_ONLY,
    source_suffixes={".proto": PROTOBUF},
    ci_programs=(("buf",), ("protoc",), ("grpc_tools.protoc",)),
    ci_usage=re.compile(r"(?<![\w-])buf-(?:setup-)?action\b"),
)

BUF_SETTINGS = SettingsReader(
    name="buf", files=("buf.yaml", "buf.yml", "buf.work.yaml"), read=lambda path, text: yaml_settings("buf", path, text)
)


def _lint_section(facts: Facts) -> Iterator[str]:
    """The buf configurations with a `lint` section, which sets the rules (else buf lint's defaults apply)."""
    for setting in facts.where(Setting, tool="buf"):
        if setting.key == "lint" or setting.key.startswith("lint."):
            yield setting.path


_LINT_RULES = Definition(found=_lint_section)

# --- Declaration ----------------------------------------------------------------------------------------------------

_SYNTAX = re.compile(r'^\s*(syntax|edition)\s*=\s*"([^"]*)"\s*;', re.MULTILINE)
_PACKAGE = re.compile(r"^\s*package\s+([\w.]+)\s*;", re.MULTILINE)


def proto_files(project: Project) -> Iterator[str]:
    return (path for path in project.files() if PurePosixPath(path).suffix == ".proto")


def _read_proto(text: str) -> Declaration:
    """A `.proto` file's `syntax` or `edition` (without it, proto2 with a warning) and `package` (else global)."""
    syntax, package = _SYNTAX.search(text), _PACKAGE.search(text)
    names = {
        syntax[1] if syntax else "syntax": syntax[2] if syntax else None,
        "package": package[1] if package else None,
    }
    return declaring(names)


_BUF_CONFIGURATIONS = ("buf.yaml", "buf.yml")
# The rule categories that hold PACKAGE_DEFINED (buf lint's default is STANDARD).
_PACKAGE_RULES = frozenset({"PACKAGE_DEFINED", "MINIMAL", "BASIC", "STANDARD", "DEFAULT"})


def _module_configuration(project: Project, path: str) -> tuple[str, Mapping[str, object]] | None:
    """The nearest `buf.yaml` above `path`, with its directory, as a mapping (None without one that parses)."""
    for directory in PurePosixPath(path).parents:
        for name in _BUF_CONFIGURATIONS:
            if project.exists(found := str(directory / name)):
                try:
                    loaded = yaml_support.load(project.read_text(found))
                except yaml_support.YamlError:
                    return None
                return (str(directory), loaded) if isinstance(loaded, Mapping) else None
    return None


def _lint(configuration: Mapping[str, object], module: str, path: str) -> object:
    """The `lint` section that applies to `path`: its v2 module's (`modules: [{path, lint}]`), or the file's."""
    modules = configuration.get("modules")
    for entry in modules if isinstance(modules, list) else ():
        if isinstance(entry, Mapping) and "lint" in entry and _holds(module, entry.get("path", "."), path):
            return entry["lint"]
    return configuration.get("lint")


def _holds(module: str, directory: object, path: str) -> bool:
    return PurePosixPath(path).is_relative_to(PurePosixPath(module, str(directory)))


def _words(value: object) -> frozenset[str]:
    return frozenset(map(str, value)) if isinstance(value, list) else frozenset()


def _package_waived(project: Project, path: str) -> Iterator[str]:
    """`package`, when `path`'s buf module does not lint with `PACKAGE_DEFINED` (not in `lint.use`, or excepted)."""
    found = _module_configuration(project, path)
    lint = _lint(found[1], found[0], path) if found is not None else None
    if not isinstance(lint, Mapping):
        return
    use = _words(lint.get("use"))
    if "PACKAGE_DEFINED" in _words(lint.get("except")) or (use and not use & _PACKAGE_RULES):
        yield "package"


PROTOBUF_DECLARES = Declares(
    format=PROTOBUF,
    what="syntax (or edition) and package",
    find=proto_files,
    read=_read_proto,
    waived=_package_waived,
)

# `buf build` compiles every module; protoc compiles the files it is given.
BUF_BUILD = validator(
    name="buf build",
    languages=PROTOBUF_ONLY,
    how="buf build (or bufbuild/buf-action)",
    validates=when(starts(("buf", "build")), validated),
)
PROTOC = validator(
    name="protoc",
    languages=PROTOBUF_ONLY,
    how="protoc --proto_path=proto proto/**/*.proto",
    validates=when(starts(("protoc",), ("grpc_tools.protoc",)), validated),
)


def _bazel_proto(command: Command, facts: Facts) -> Run | None:
    """`bazel build` (or test) where BUILD files define proto_library rules, which protoc compiles."""
    found = bazel_command(resolved(command))
    if found is None or found[0] not in ("build", "test", "coverage"):
        return None
    rules = (setting.value for setting in facts.where(Setting, tool=BAZEL_NAME, key="rules"))
    return validated() if any(isinstance(kinds, tuple) and "proto_library" in kinds for kinds in rules) else None


# Bazel's proto_library compiles its schemas with protoc during the build.
BAZEL_PROTO_LIBRARY = validator(
    name="Bazel proto_library",
    languages=PROTOBUF_ONLY,
    how="bazel build //... over proto_library rules",
    validates=_bazel_proto,
    reads=(BAZEL_NAME,),
)
# `buf breaking` compares the module with `--against` (`.git#branch=main`, or the registry).
BUF_BREAKING = compatibility_checker(
    name="buf breaking",
    languages=PROTOBUF_ONLY,
    how="buf breaking --against .git#branch=main (or bufbuild/buf-action)",
    checks=when(starts(("buf", "breaking")), compatibility_checked),
)
# buf lint has the STANDARD rules by default; buf.yaml's `lint` section sets the project's.
BUF_LINT = analyzer(
    name="buf lint",
    languages=PROTOBUF_ONLY,
    how="buf lint",
    analyses=when(starts(("buf", "lint")), analysed),
    rules=_LINT_RULES,
)
# `buf format --diff` only prints; `--exit-code` makes it fail. `-w` rewrites the files.
BUF_FORMAT = format_tool(
    name="buf format",
    languages=PROTOBUF_ONLY,
    can={Enforcement.CHECK: "buf format --diff --exit-code", Enforcement.APPLY: "buf format -w"},
    formats=flagged(("buf", "format"), checks=("--exit-code",), applies=("-w", "--write")),
    style=defined_by(),
)


def _buf_action(inputs: Mapping[str, str]) -> tuple[tuple[str, ...], ...]:
    """`bufbuild/buf-action` builds, and lints, formats and checks breaking changes unless an input says `false`."""
    commands: list[tuple[str, ...]] = [("buf", "build")]
    for step, command in (
        ("lint", ("buf", "lint")),
        ("format", ("buf", "format", "--diff", "--exit-code")),
        ("breaking", ("buf", "breaking")),
    ):
        if inputs.get(step, "true").strip().lower() != "false":
            commands.append(command)
    return tuple(commands)


BUF_ACTION = Action(name="bufbuild/buf-action", runs=_buf_action)
