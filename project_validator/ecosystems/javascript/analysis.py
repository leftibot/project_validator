"""JavaScript and TypeScript static analyzers and type checkers, with the configuration behind their rules."""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import replace
from pathlib import PurePosixPath

from project_validator.ecosystems.javascript import (
    DENO_CONFIG_FILES,
    ESLINT_CONFIG_FILES,
    JAVASCRIPT,
    JS_LANGUAGES,
    PACKAGE_JSON,
    TYPESCRIPT,
    vitest_typechecks,
)
from project_validator.ecosystems.json_schema import is_json_schema
from project_validator.facts import Command, Facts, Setting, resolved
from project_validator.facts.analysis import Strictness, analysed, analyzer, fixes, lints, type_checked, type_checker
from project_validator.facts.arguments import has_option, option_values, program
from project_validator.facts.expansion import joined
from project_validator.facts.formatting import Enforcement, flagged, format_tool
from project_validator.facts.limits import Rule, limiter, unlimited
from project_validator.facts.paths import directory_of
from project_validator.facts.security import scanned, scanner
from project_validator.facts.settings import SettingsReader, file_reader, json_settings, matched_settings
from project_validator.facts.suppressions import GLOBAL, Disabler, Marker
from project_validator.facts.tools import ANCHORED, Run, Scoping, combined, defined_by, starts
from project_validator.includes import Chain, follow
from project_validator.limits import TSCONFIG_EXTENDS
from project_validator.tools.limits import function_length_limiters
from project_validator.tools.scanners import multi_language_scanners

ESLINT_FILES = file_reader("eslint", ESLINT_CONFIG_FILES)
OXLINT_FILES = file_reader("oxlint", (".oxlintrc.json",))
TSCONFIG_FILES = ("tsconfig.json", "jsconfig.json")
# The folder of the project file a run reads, in a pattern of that file or of one it extends.
_CONFIG_DIR = "${configDir}"
# A JSON Schema with this name (SchemaStore's) is not configuration.
TYPESCRIPT_SETTINGS = SettingsReader(
    name="TypeScript",
    files=(*TSCONFIG_FILES, "tsconfig.*.json"),
    read=lambda path, text: () if is_json_schema(text) else json_settings("TypeScript", path, text, comments=True),
)
DENO_SETTINGS = SettingsReader(
    name="Deno", files=DENO_CONFIG_FILES, read=lambda path, text: json_settings("Deno", path, text, comments=True)
)
# Published tsconfig bases that turn on strict.
_STRICTEST = re.compile(
    r"@tsconfig/(?:strictest|recommended|node[\w-]*|bun|deno|svelte)\b|@sindresorhus/tsconfig\b|@vue/tsconfig\b"
    r"|@total-typescript/tsconfig\b"
)


# lab's own ESLint configuration, used without an eslint.config.* where it runs, lints only these unless --typescript.
_LAB_DEFAULT_FILES = ("**/*.js", "**/*.cjs", "**/*.mjs")


def _eslint(command: Command, facts: Facts) -> Run | None:
    """eslint, `next lint`, or hapi's `lab -L`, which fails on ESLint's errors and warnings (see `_lab_with`)."""
    if starts(("eslint",), ("next", "lint"))(command):
        return analysed(advisory=fixes(command, facts, ("--fix",)))
    if not _lab_with(command, "-L", "--lint"):
        return None
    flat = [joined(command.directory, name) for name in ESLINT_CONFIG_FILES if name.startswith("eslint.config.")]
    if facts.first_file("eslint", flat) or _lab_with(command, "--typescript"):
        return analysed()
    return replace(analysed(), paths=_LAB_DEFAULT_FILES)


ESLINT = analyzer(
    name="eslint",
    languages=JS_LANGUAGES,
    how="eslint",
    analyses=_eslint,
    rules=defined_by(files=("eslint",)),
)
# xo runs ESLint with its own configuration (package.json's `xo` key, or its defaults).
XO = analyzer(
    name="xo",
    languages=JS_LANGUAGES,
    how="xo",
    analyses=lints(starts(("xo",)), ("--fix",)),
    rules=defined_by(),
)
# standard runs ESLint with fixed rules, formatting included (upstream #486); `--fix` rewrites instead of failing.
# JavaScript only (ts-standard is another tool).
_JAVASCRIPT_ONLY = frozenset({JAVASCRIPT})
STANDARD = combined(
    format_tool(
        name="standard",
        languages=_JAVASCRIPT_ONLY,
        can={Enforcement.CHECK: "standard", Enforcement.APPLY: "standard --fix"},
        formats=flagged(("standard",), applies=("--fix",)),
        style=defined_by(),
    ),
    analyzer(
        name="standard",
        languages=_JAVASCRIPT_ONLY,
        how="standard",
        analyses=lints(starts(("standard",)), ("--fix",)),
        rules=defined_by(),
    ),
)
OXLINT = analyzer(
    name="oxlint",
    languages=JS_LANGUAGES,
    how="oxlint",
    analyses=lints(starts(("oxlint",)), ("--fix", "--fix-suggestions", "--fix-dangerously")),
    rules=defined_by(files=("oxlint",)),
)
DENO_LINT = analyzer(
    name="deno lint",
    languages=JS_LANGUAGES,
    how="deno lint",
    analyses=lints(starts(("deno", "lint")), ("--fix",)),
    rules=defined_by(settings=("Deno",)),
    reads=("Deno",),
)
# `biome lint` lints; `biome check` and `biome ci` also format. Options that write the fixes:
_BIOME_WRITES = ("--write", "--apply", "--fix", "--apply-unsafe")
BIOME = combined(
    format_tool(
        name="biome",
        languages=JS_LANGUAGES,
        can={Enforcement.CHECK: "biome ci", Enforcement.APPLY: "biome format --write"},
        formats=flagged(
            ("biome", "format"),
            ("biome", "check"),
            ("biome", "ci"),
            applies=_BIOME_WRITES,
        ),
        style=defined_by(files=("biome",)),
    ),
    analyzer(
        name="biome",
        languages=JS_LANGUAGES,
        how="biome lint",
        analyses=lints(starts(("biome", "lint"), ("biome", "check"), ("biome", "ci")), _BIOME_WRITES),
        rules=defined_by(files=("biome",)),
    ),
)


def _strict(setting: Setting) -> bool:
    """Whether a setting turns on strict: `"strict": true`, or extending a strict published base."""
    if setting.key == "extends":
        return any(_STRICTEST.search(str(base)) for base in _bases(setting.value))
    return setting.key == "compilerOptions.strict" and setting.value is True


def _bases(value: object) -> tuple[object, ...]:
    return value if isinstance(value, tuple) else (value,)


def tsconfig_read(command: Command) -> str:
    """The configuration tsc reads: `-p`/`--project`'s file or directory, else tsconfig.json where it runs."""
    named = option_values(resolved(command), "-p", "--project", "-b", "--build")
    path = joined(command.directory, named[0]) if named else joined(command.directory, "tsconfig.json")
    return path if path.endswith(".json") else joined(path, "tsconfig.json")


def _extended(path: str, facts: Facts, chain: Chain | None = None) -> list[str]:
    """`path`, then the local configurations it extends, each followed by its own: a later base before an earlier
    one, which it overrides.

    A base past the limit, or a cycle, is not read, and nothing reports it yet.
    """
    chain = chain or Chain.start(path)
    found = [path]
    for setting in facts.settings("TypeScript", paths=[path]):
        bases = _bases(setting.value) if setting.key == "extends" else ()
        for base in reversed([str(base) for base in bases if str(base).startswith(".")]):
            extended = joined(directory_of(path), base)
            reached = follow(chain, extended if extended.endswith(".json") else f"{extended}.json", TSCONFIG_EXTENDS)
            if isinstance(reached, Chain):
                found += _extended(reached.paths[-1], facts, reached)
    return found


def _strict_settings(path: str, facts: Facts) -> list[Setting]:
    """The settings that make tsc strict in `path` and the local configurations it extends."""
    return [
        found
        for file in _extended(path, facts)
        for found in facts.settings("TypeScript", paths=[file])
        if _strict(found)
    ]


def _placed(setting: Setting, project: str) -> list[tuple[str, Setting]]:
    """`setting` with the folder its patterns are relative to: its file's, but the folder of `project`, the project
    file a run reads, for those rooted at `${configDir}`, whichever file sets them."""
    base = directory_of(setting.path)
    patterns = [str(pattern) for pattern in _bases(setting.value)]
    rooted = tuple(found[len(_CONFIG_DIR) :].lstrip("/") or "." for found in patterns if found.startswith(_CONFIG_DIR))
    if not rooted:
        return [(base, setting)]
    rest = tuple(found for found in patterns if not found.startswith(_CONFIG_DIR))
    return [(directory_of(project), replace(setting, value=rooted)), (base, replace(setting, value=rest))]


def _project_file(path: str, facts: Facts) -> str:
    """The project file tsc reads for `path`: a file named so, else the nearest `tsconfig.json` that sets anything, at
    or above `path`'s folder (docs/rules.md section 9)."""
    named = PurePosixPath(path)
    above = (parent / named.name for parent in (named.parent, *named.parent.parents) if named.name == "tsconfig.json")
    return next((str(found) for found in above if facts.settings("TypeScript", paths=[str(found)])), path)


def _project_settings(command: Command, facts: Facts) -> list[tuple[str, Setting]]:
    """What the project file a tsc run reads sets, with what it inherits: each key as the first file sets it, of that
    file and then the ones it extends (`_extended`), with the folder its patterns are relative to. The file is the one
    the run names, else the nearest `tsconfig.json` (`_project_file`)."""
    project = _project_file(tsconfig_read(command), facts)
    found: dict[str, list[tuple[str, Setting]]] = {}
    for file in _extended(project, facts):
        for setting in facts.settings("TypeScript", paths=[file]):
            found.setdefault(setting.key, _placed(setting, project))
    return [placed for settings in found.values() for placed in settings]


# A run reads one project file: its `files`, `include` and `exclude`, each inherited where it does not set it.
TYPESCRIPT_SCOPE = Scoping(
    tools=("tsc",),
    settings="TypeScript",
    excludes=("exclude",),
    includes=("include", "files"),
    how=ANCHORED,
    read=_project_settings,
)


def _lab_with(command: Command, *options: str) -> bool:
    """Whether hapi's lab runs with one of `options` (`-L` lints, `-Y` type checks the TypeScript definitions)."""
    argv = resolved(command)
    return program(argv) == "lab" and has_option(argv, *options)


def _tsc(command: Command, facts: Facts) -> Run | None:
    """tsc, vue-tsc, or zshy, which builds with tsc's compiler API and fails on its errors unless told never to; or
    vitest type checking its test files (see `vitest_typechecks`)."""
    if (typechecked := vitest_typechecks(command, facts)) is not None:
        strict = _strict_settings(_project_file(joined(command.directory, "tsconfig.json"), facts), facts)
        return replace(type_checked(strict=bool(strict), read=strict), paths=typechecked)
    if _lab_with(command, "-Y", "--types"):  # tsc's compiler, always strict, on the definitions and their type tests
        return type_checked(strict=True)
    if not starts(("tsc",), ("vue-tsc",), ("zshy",))(command):
        return None
    if "never" in option_values(resolved(command), "--fail-threshold"):
        return None
    # Strictness is the project file's the run reads, as its reach is (#903).
    strict = _strict_settings(_project_file(tsconfig_read(command), facts), facts)
    return type_checked(strict=bool(strict), read=strict)


def _deno_check(command: Command, facts: Facts) -> Run | None:
    """`deno check`, or `deno test`, which also type checks; Deno is strict by default."""
    if not starts(("deno", "check"), ("deno", "test"))(command):
        return None
    lax = facts.setting("Deno", "compilerOptions.strict")
    return type_checked(strict=lax is None or lax.value is not False, read=[lax] if lax else ())


TSC = type_checker(
    name="tsc",
    languages=frozenset({TYPESCRIPT}),
    can={
        Strictness.CHECKS: "tsc --noEmit",
        Strictness.STRICT: '"strict": true in the compilerOptions of tsconfig.json',
    },
    checks=_tsc,
    configuration=defined_by(settings=("TypeScript",)),
    reads=("TypeScript",),
)
DENO_CHECK = type_checker(
    name="deno check",
    languages=frozenset({TYPESCRIPT}),
    can={Strictness.CHECKS: "deno check", Strictness.STRICT: "deno check (strict by default)"},
    checks=_deno_check,
    configuration=defined_by(settings=("Deno",)),
    reads=("Deno",),
)

# eslint rules other practices ask for, matched by regex since eslint configuration is code: the security plugin
# (or Microsoft's SDL), and max-lines-per-function unless "off" or 0.
_SECURITY_PLUGIN = re.compile(r"\beslint-plugin-security\b|@microsoft/eslint-plugin-sdl\b|\bplugin:security/")
_MAX_LINES_PER_FUNCTION = re.compile(
    r"""["']?max-lines-per-function["']?\s*:(?!\s*\[?\s*(?:["']off["']|0\b))""", re.IGNORECASE
)
# Its limit: the number after the severity, or the options object's `max`.
_MAX_LINES_LIMIT = re.compile(
    r"""["']?max-lines-per-function["']?\s*:\s*\[\s*(?:["']\w+["']|\d)\s*,\s*(?:\{[^}]*?\bmax["']?\s*:\s*)?(\d+)""",
    re.IGNORECASE,
)
ESLINT_RULES = SettingsReader(
    name="eslint rules",
    files=(*ESLINT_CONFIG_FILES, PACKAGE_JSON),
    read=lambda path, text: matched_settings(
        "eslint",
        path,
        text,
        {
            "security plugin": (_SECURITY_PLUGIN, True),
            "max-lines-per-function": (_MAX_LINES_PER_FUNCTION, True),
            "max-lines-per-function.max": (_MAX_LINES_LIMIT, None),
        },
    ),
)


def _eslint_security(command: Command, facts: Facts) -> Run | None:
    if not starts(("eslint",), ("next", "lint"))(command):
        return None
    read = facts.where(Setting, tool="eslint", key="security plugin")
    return scanned(read=read) if read else None


SECURITY_SCANNERS = (
    scanner(
        name="eslint-plugin-security",
        languages=JS_LANGUAGES,
        how="eslint with eslint-plugin-security",
        scans=_eslint_security,
        reads=("eslint rules",),
    ),
    *multi_language_scanners(JS_LANGUAGES),
)
MAX_LINES_PER_FUNCTION = limiter(
    name="eslint's max-lines-per-function",
    languages=JS_LANGUAGES,
    how="eslint with max-lines-per-function on",
    runs=ESLINT.claims,
    rule=Rule(
        describe="max-lines-per-function on in the eslint configuration",
        enabled=lambda facts: facts.where(Setting, tool="eslint", key="max-lines-per-function"),
        unlimited=unlimited("eslint", {"max-lines-per-function.max": None}),
    ),
    reads=("eslint rules",),
)
FUNCTION_LENGTH_LIMITERS = (MAX_LINES_PER_FUNCTION, *function_length_limiters(JS_LANGUAGES))

# Flags `strict` turns on; turning any off lets bugs through.
STRICT_FLAGS = (
    *("noImplicitAny", "strictNullChecks", "strictFunctionTypes", "strictBindCallApply"),
    *("strictPropertyInitialization", "noImplicitThis", "alwaysStrict", "useUnknownInCatchVariables"),
)


def _tsc_disabled(setting: Setting) -> Iterator[tuple[str, str]]:
    """A strict flag tsconfig turns off (`"strictNullChecks": false`)."""
    name = setting.key.removeprefix("compilerOptions.")
    if setting.key.startswith("compilerOptions.") and name in STRICT_FLAGS and setting.value is False:
        yield name, GLOBAL


TSC_DISABLED = Disabler(tool="tsc", settings="TypeScript", disabled=_tsc_disabled)
ESLINT_DISABLE = Marker(
    tool="eslint",
    languages=JS_LANGUAGES,
    pattern=re.compile(
        r"eslint-disable(?:-next-line|-line)?\b(?P<codes>[ \t]+[\w@/,\t -]+?)?(?:\s--(?P<reason>[^\n*]*))?(?:\*/|$)",
        re.MULTILINE,
    ),
    blanket=re.compile(r"/\*\s*eslint-disable\s*\*/"),
)
DENO_LINT_IGNORE = Marker(
    tool="deno lint",
    languages=JS_LANGUAGES,
    pattern=re.compile(r"//\s*deno-lint-ignore(?!-file)(?P<codes>(?:[ \t]+(?!--)[\w-]+)*)(?P<reason>[^\n]*)"),
    blanket=re.compile(r"//\s*deno-lint-ignore-file\s*$", re.MULTILINE),
)
TS_IGNORE = Marker(
    tool="tsc",
    languages=frozenset({TYPESCRIPT}),
    pattern=re.compile(r"@ts-(?:ignore|expect-error)(?P<codes>)(?P<reason>[^\n]*)"),
    blanket=re.compile(r"@ts-nocheck"),
)
