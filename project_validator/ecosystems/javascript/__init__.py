"""JavaScript: packaged with package.json or deno.json, judged by the Node.js, Deno and Bun versions CI runs.

TypeScript (`ecosystems.typescript`) is a separate ecosystem sharing this profile's build systems, runtimes and tools
(`JS_LANGUAGES`); only it is asked for type checking. JavaScript tool configuration in a TypeScript project is
configuration, not code.

Package scripts CI runs (`npm run lint`) count as CI configuration.
"""

from __future__ import annotations

import posixpath
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, replace
from fnmatch import fnmatchcase
from pathlib import PurePosixPath
from typing import Any

from project_validator import policy_tables, yaml_support
from project_validator.core import Context, Project
from project_validator.ecosystems.model import (
    OWN_ACTION,
    OWN_ACTION_DEFINITION,
    VERSION_FILE_CONTENTS,
    BuildSystem,
    Ecosystem,
    setting_pattern,
    subcommands,
    toolchain_patterns,
)
from project_validator.evidence import json_value
from project_validator.facts import Command, Fact, Facts, Origin, Unknown, resolved
from project_validator.facts.analysis import ANALYSIS
from project_validator.facts.arguments import (
    after_separator,
    before_separator,
    has_option,
    option_values,
    positional,
    program,
    starts_with,
)
from project_validator.facts.audit import audited, auditor
from project_validator.facts.axes import versions_axis
from project_validator.facts.coverage import Granularity, coverage_tool, gated_by, measured, reported
from project_validator.facts.dependencies import Dependencies, PackageManager, lockfile_reader, manifest_reader
from project_validator.facts.exit_status import POSIX
from project_validator.facts.expansion import (
    CommandExpander,
    Expansion,
    Invocation,
    Launched,
    Script,
    found_at,
    joined,
    launcher,
)
from project_validator.facts.formatting import Enforcement, flagged, format_tool
from project_validator.facts.history import package_version_reader
from project_validator.facts.licenses import declared_license_reader
from project_validator.facts.manifests import Unreadable, load_json, nested, read_json
from project_validator.facts.outputs import BuildOutput, directories, ignored_at_top_level
from project_validator.facts.paths import directory_of
from project_validator.facts.practices import (
    Practice,
    PracticeName,
    Requirement,
    Wording,
    advised,
    always,
    met,
    required,
)
from project_validator.facts.settings import (
    Read,
    SettingsReader,
    file_reader,
    json_settings,
    matched_settings,
    plain,
    settings,
    unreadable,
)
from project_validator.facts.shell import quoted
from project_validator.facts.testing import TestFiles, test_runner, tested, tests_of
from project_validator.facts.tools import (
    Claim,
    Run,
    Scoping,
    Tool,
    all_of,
    defined_by,
    known_tools,
    starts,
    when,
    with_option,
)
from project_validator.facts.versions import declared_version_reader, pinned_file
from project_validator.text import pattern
from project_validator.tools.audits import multi_ecosystem_audits
from project_validator.tools.prettier import prettier_tool

JAVASCRIPT = "JavaScript"
TYPESCRIPT = "TypeScript"
PACKAGE_JSON = "package.json"
PNPM_WORKSPACE = "pnpm-workspace.yaml"
DENO_CONFIG_FILES = ("deno.json", "deno.jsonc")
# A package.json with an entry point is a JavaScript package, even with no sources found yet.
ENTRY_POINTS = ("main", "module", "exports", "bin")


def _manifest(text: str) -> dict[str, object]:
    """A package.json's fields; empty unless a JSON object.

    Empty when it does not parse: units carry no unknown, and `PACKAGE_JSON_DEPENDENCIES` reports the file."""
    manifest = read_json(text)
    return manifest if isinstance(manifest, dict) else {}


def _strings(value: object) -> Iterator[str]:
    """The strings in an entry point value (a path, or a map of conditions to paths)."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for found in value.values():
            yield from _strings(found)


def _declared_by_package(_path: str, text: str) -> frozenset[str]:
    """JavaScript if package.json has entry points (package.json alone is common tooling elsewhere); not if they are
    all native addons (`.node`, upstream #483)."""
    manifest = _manifest(text)
    entries = [found for key in ENTRY_POINTS if key in manifest for found in _strings(manifest[key])]
    is_package = any(key in manifest for key in ENTRY_POINTS) and not (
        entries and all(e.endswith(".node") for e in entries)
    )
    return frozenset({JAVASCRIPT}) if is_package else frozenset()


def _named_package(text: str) -> bool:
    """Whether a nested package.json is its own package (has a name), not just `{"type": "module"}`."""
    return "name" in _manifest(text)


def _pnpm_packages(text: str) -> tuple[str, ...]:
    """A pnpm-workspace.yaml's `packages:` globs (`!` excludes)."""
    try:
        declared = yaml_support.load(text)
    except yaml_support.YamlError:
        return ()
    packages = declared.get("packages") if isinstance(declared, dict) else None
    return tuple(str(pattern) for pattern in packages) if isinstance(packages, list) else ()


def _declared_workspace(text: str) -> tuple[str, ...]:
    """The workspace members a package.json or pnpm-workspace.yaml declares, each its own unit."""
    return _workspaces(text) or _pnpm_packages(text)


def _path_dependencies(text: str) -> tuple[str, ...]:
    """The directories of path dependencies (`file:../x`, `link:../x`)."""
    manifest = _manifest(text)
    tables = (manifest.get(kind) for kind in ("dependencies", "devDependencies", "peerDependencies"))
    specs = (spec for table in tables if isinstance(table, dict) for spec in table.values() if isinstance(spec, str))
    return tuple(dict.fromkeys(spec.partition(":")[2] for spec in specs if spec.startswith(("file:", "link:"))))


def _workspaces(text: str) -> tuple[str, ...]:
    """A package.json's `workspaces`, as a list or under `packages`."""
    found = _manifest(text).get("workspaces")
    if isinstance(found, dict):
        found = found.get("packages")
    return tuple(str(member) for member in found) if isinstance(found, list) else ()


NPM = BuildSystem(
    name="npm",
    files=(PACKAGE_JSON, PNPM_WORKSPACE),
    declared_languages=_declared_by_package,
    members=_declared_workspace,
    standalone=_named_package,
    path_dependencies=_path_dependencies,
)
DENO = BuildSystem(name="Deno", files=DENO_CONFIG_FILES, languages=frozenset({TYPESCRIPT}))


def _json_strings(value: object) -> dict[str, str]:
    return {key: item for key, item in value.items() if isinstance(item, str)} if isinstance(value, dict) else {}


# `npm test`, `npm run lint`, `pnpm lint`, `yarn run lint`, `bun run lint`, `deno task lint`.
RUNS_SCRIPT = re.compile(
    r"\bnpm\s+(?:run(?:-script)?\s+(?P<npm>[\w:.-]+)|(?P<npm_lifecycle>test|t|start)\b)"
    r"|\b(?:pnpm|yarn)\s+(?:run\s+)?(?P<pnpm>[\w:.-]+)"
    r"|\bbun\s+run\s+(?P<bun>[\w:.-]+)"
    r"|\bdeno\s+task\s+(?P<deno>[\w:.-]+)"
)
NPM_LIFECYCLE_ALIASES = {"t": "test"}


# npm's script commands, and each package manager's own commands, which are not script names.
_NPM_SCRIPT_COMMANDS = {
    "test": "test",
    "t": "test",
    "tst": "test",
    "start": "start",
    "stop": "stop",
    "restart": "restart",
}
_NPM_RUN = frozenset({"run", "run-script", "rum", "urn"})
_OWN_COMMANDS = {
    "pnpm": frozenset({"install", "i", "add", "remove", "update", "exec", "dlx", "audit", "outdated", "list", "why"}),
    "yarn": frozenset({"install", "add", "remove", "upgrade", "up", "exec", "dlx", "audit", "npm", "workspaces"}),
    "bun": frozenset({"install", "i", "add", "remove", "update", "x", "test", "build", "pm", "audit", "outdated"}),
    "nub": frozenset({"install", "i", "add", "remove", "update", "exec", "x"}),
}
_DIRECTORY_OPTIONS = frozenset({"--prefix", "--cwd", "-C", "--dir"})


@dataclass(frozen=True, slots=True)
class _ScriptRun:
    name: str
    directory: str | None
    # Named with `run` (or npm `test`), so it must exist; otherwise pnpm, yarn and bun may run a binary.
    explicit: bool = False
    # The arguments the package manager gives the script (see `_given`).
    arguments: tuple[str, ...] = ()


# Options that select workspace packages.
_SELECTION_OPTIONS = frozenset({"--filter", "-F", "--workspace", "-w"})
_VALUE_OPTIONS = _DIRECTORY_OPTIONS | _SELECTION_OPTIONS


def _given(argv: tuple[str, ...], named: int) -> tuple[str, ...]:
    """The arguments `argv` gives the script its positional word `named` names (upstream #736): yarn, pnpm and bun
    pass every word after the name; npm passes the positional ones and all that follows `--`, and takes the options
    before it as its own."""
    name = next(at for at, _ in enumerate(argv) if len(positional(argv[: at + 1], _VALUE_OPTIONS)[0]) == named)
    after = argv[name + 1 :]
    if argv[0] != "npm":
        return after
    return (*positional(argv[:1] + before_separator(after), _VALUE_OPTIONS)[0], *after_separator(after))


def _script_named(argv: tuple[str, ...]) -> _ScriptRun | None:
    words, options = positional(argv, _VALUE_OPTIONS)
    if not words:
        return None
    directory = next((value for name, value in options.items() if name in _DIRECTORY_OPTIONS), None)
    program, first = argv[0], words[0]
    if first in _NPM_RUN:
        return _ScriptRun(words[1], directory, explicit=True, arguments=_given(argv, 2)) if len(words) > 1 else None
    if program == "npm" and first not in _NPM_SCRIPT_COMMANDS:
        return None
    if program == "npm":
        return _ScriptRun(_NPM_SCRIPT_COMMANDS[first], directory, explicit=True, arguments=_given(argv, 1))
    if first in _OWN_COMMANDS[program]:
        return None
    return _ScriptRun(first, directory, arguments=_given(argv, 1))


def workspace_members(context: Context, directory: str | None) -> list[str]:
    """The directories of the workspace packages the package.json (or pnpm-workspace.yaml) in `directory` declares."""
    patterns = (
        list(_workspaces(context.project.read_text(path)))
        if context.project.exists(path := joined(directory, PACKAGE_JSON))
        else []
    )
    if context.project.exists(pnpm := joined(directory, PNPM_WORKSPACE)):
        patterns += _pnpm_packages(context.project.read_text(pnpm))
    kept = (pattern for pattern in patterns if not pattern.startswith("!"))  # pragma: no mutate (`!x` matches none)
    globs = [joined(directory, pattern) for pattern in kept]
    manifests = (path for path in context.project.files() if path.endswith(f"/{PACKAGE_JSON}"))
    members = (directory_of(path) for path in manifests)
    return sorted({member for member in members if any(fnmatchcase(member, glob) for glob in globs)})


# Options that run a script across workspace packages (filters are taken as all).
_WORKSPACE_FLAGS = frozenset({"-r", "--recursive", "--filter", "-F", "--workspaces", "-ws", "--workspace", "-w"})


def _selected(command: Command, context: Context, members: list[str]) -> list[str]:
    """The workspace packages `--filter` or `--workspace` name by name or directory; all if any is not exact."""
    selections = option_values(command.argv, *_SELECTION_OPTIONS)
    by_selection = {
        **{posixpath.normpath(member): member for member in members},
        **{name: member for member in members if isinstance(name := _package_name(context, member), str)},
    }
    chosen = [by_selection.get(posixpath.normpath(value) if "/" in value else value) for value in selections]
    if not chosen or None in chosen:
        return members
    return [member for member in members if member in chosen]


def _package_name(context: Context, member: str) -> object:
    return json_value(context, joined(member, PACKAGE_JSON), "name")


# pnpm runs every script whose name a `/regular expression/` matches (`pnpm run "/^build:.*/"`).
_SCRIPT_PATTERN = re.compile(r"/(.+)/")


def _matching(program: str, name: str, scripts: Mapping[str, str]) -> list[str]:
    """The `scripts` that `name` runs: itself, or for pnpm those its regex matches (raises re.error)."""
    expression = _SCRIPT_PATTERN.fullmatch(name) if program == "pnpm" else None
    if expression is None:
        return [name] if name in scripts else []
    pattern = re.compile(expression[1])
    return [script for script in scripts if pattern.search(script)]


def _scripts_in(context: Context, path: str) -> dict[str, str] | Unreadable:
    """The scripts of the package.json at `path`."""
    listed = json_value(context, path, "scripts")
    return listed if isinstance(listed, Unreadable) else _json_strings(listed)


def _with(script: str, arguments: tuple[str, ...]) -> str:
    """The script's text with the `arguments` it is given: a package manager adds them, quoted, to its end."""
    return " ".join((script, *map(quoted, arguments)))


def _in_workspaces(command: Command, context: Context, name: str, arguments: tuple[str, ...] = ()) -> list[Expansion]:
    """Script `name` in each selected workspace package that has it, given `arguments`."""
    found: list[Expansion] = []
    for member in _selected(command, context, workspace_members(context, command.directory)):
        path = joined(member, PACKAGE_JSON)
        if isinstance(scripts := _scripts_in(context, path), Unreadable):
            found.append(scripts.unknown(path, f"the script {name}"))
            continue
        for script in _matching(command.argv[0], name, scripts):
            origin = Origin(path=path, at=("scripts", script))
            found.append(Script(text=_with(scripts[script], arguments), origin=origin, directory=member, shell=POSIX))
    return found


def _scripts_run(scripts: Mapping[str, str], path: str, run: _ScriptRun, names: Mapping[str, bool]) -> Iterator[Script]:
    """The scripts of `names` that `path` defines, each run with `sh -c`. `names` says which one is given the
    arguments: a `pre` or `post` script gets none."""
    for name, given in names.items():
        if name in scripts:
            origin = Origin(path=path, at=("scripts", name))
            text = _with(scripts[name], run.arguments if given else ())
            yield Script(text=text, origin=origin, directory=run.directory, shell=POSIX)


def _package_scripts(command: Command, context: Context) -> Iterator[Expansion] | None:
    """The package.json scripts a package manager command runs, with the arguments it gives them, with npm's and
    yarn's pre and post scripts, and in workspace packages with `-r`, `--filter` or `--workspaces`."""
    if not command.argv or command.argv[0] not in ("npm", *_OWN_COMMANDS) or not (run := _script_named(command.argv)):
        return None
    try:
        if any(word.partition("=")[0] in _WORKSPACE_FLAGS for word in command.argv[1:]):
            return iter(_in_workspaces(command, context, run.name, run.arguments))
        path = joined(run.directory or command.directory, PACKAGE_JSON)
        if isinstance(scripts := _scripts_in(context, path), Unreadable):
            return iter((scripts.unknown(path, f"the script {run.name}"),))
        matching = _matching(command.argv[0], run.name, scripts)
    except re.error as error:
        reason = f"{run.name} is not a regular expression: {error}"
        return iter((Unknown(origin=command.origin, subject=f"the script {run.name}", reason=reason),))
    if not matching:
        return _no_script(command, run, path, context.project.exists(path))
    prefixes = ("pre", "", "post") if command.argv[0] in ("npm", "yarn") else ("",)
    return _scripts_run(
        scripts, path, run, {f"{prefix}{script}": not prefix for script in matching for prefix in prefixes}
    )


# Package managers that stop when `run` names no script (yarn and bun may run a binary of that name instead).
_MISSING_SCRIPT_FAILS = frozenset({"npm", "pnpm"})


def _no_script(command: Command, run: _ScriptRun, path: str, package: bool) -> Iterator[Expansion] | None:
    """What a command naming no script runs: a file (bun), a binary (without `run`), nothing (npm and pnpm stop with
    "Missing script", and every package manager without a package.json), or unknown (a pnpm pattern matching none)."""
    if command.argv[0] == "bun" and run.name.endswith(SOURCE_SUFFIXES):
        return None  # `bun run benchmark.ts` runs the file (upstream #486)
    pattern = run.name.startswith("/") and run.name.endswith("/") and command.argv[0] == "pnpm"
    if not package or (run.explicit and command.argv[0] in _MISSING_SCRIPT_FAILS and not pattern):
        return iter(())  # the step fails, running nothing
    if not run.explicit:
        return _binary(command, run)
    return iter((Unknown(origin=command.origin, subject=f"the script {run.name}", reason=f"{path} has none"),))


def _binary(command: Command, run: _ScriptRun) -> Iterator[Expansion] | None:
    """`yarn c8 yarn test` with no c8 script runs the c8 binary (upstream #188)."""
    if run.name not in command.argv:
        return None
    return iter((Launched(argv=command.argv[command.argv.index(run.name) :]),))


PACKAGE_SCRIPTS = CommandExpander(name="package.json scripts", expand=_package_scripts)
# Shell, package manager and Node programs, never a dependency's binary.
_SHELL_PROGRAMS = frozenset(
    {"node", "npm", "npx", "yarn", "pnpm", "bun", "deno", "sh", "bash", "echo", "cd", "rm", "cp", "mv", "mkdir", "cat"}
    | {"test", "[", "true", "false", "exit", "export", "set", "env", "git", "ln", "touch", "sleep", "printf", "exec"}
)
# A dependency from an unread source: git, a URL, or GitHub shorthand.
_UNREAD_SOURCE = re.compile(r"^(?:git(?:\+[a-z]+)?:|https?:|github:|gitlab:|bitbucket:|[\w.-]+/[\w.-]+(?:#.*)?$)")


def _unread_program(command: Command, context: Context) -> Iterator[Expansion] | None:
    """An unknown program in a package script, when a git or URL dependency may provide it: unknown for the
    package's languages (upstream #273). Registry dependencies' binaries are known."""
    if not command.origin.path.endswith(PACKAGE_JSON) or command.origin.at[:1] != ("scripts",):
        return None
    argv = resolved(command)
    if not argv or "/" in argv[0] or argv[0] in _SHELL_PROGRAMS:
        return None
    specs = {
        name: spec
        for field in DEPENDENCY_FIELDS
        for name, spec in _json_strings(json_value(context, command.origin.path, field)).items()
    }
    unread = [name for name, spec in specs.items() if _UNREAD_SOURCE.match(spec)]
    if not unread or (argv[0] in specs and argv[0] not in unread):
        return None
    if any(tool.claims(command, Facts()) for tool in known_tools()):
        return None
    reason = (
        f"no tool the validator knows is it, and it may come from {unread[0]} ({specs[unread[0]]}), which is not read"
    )
    return iter(
        (Unknown(origin=command.origin, subject=f"the program {argv[0]}", reason=reason, languages=JS_LANGUAGES),)
    )


UNREAD_PROGRAMS = CommandExpander(name="package script programs from unread dependencies", expand=_unread_program)
# Monorepo task runners, which run a script in each workspace package having it.
_TASK_RUNNERS = frozenset({"turbo", "lerna", "nx"})
_TASK_OPTIONS = frozenset({"-t", "--target", "--targets", "--filter", "--scope", "--projects", "-p", "--parallel"})


def _tasks(runner: str, words: list[str], options: dict[str, str]) -> list[str]:
    """The tasks a task runner runs: `turbo run a b` (or `turbo a b`), `lerna run a`, `nx run-many -t a,b`."""
    if runner == "nx":
        targets = options.get("-t") or options.get("--target") or options.get("--targets") or ""
        return [task for task in targets.split(",") if task] if words[:1] in (["run-many"], ["affected"]) else []
    if words[:1] == ["run"]:
        return words[1:]
    return words if runner == "turbo" else []


def _workspace_tasks(command: Command, context: Context) -> list[Expansion] | None:
    """Each workspace package's script for each task a monorepo task runner runs; for nx, also its project.json
    targets and the targets its nx.json plugins infer (`policy/nx.toml`)."""
    argv = resolved(command)
    if (runner := program(argv)) not in _TASK_RUNNERS:
        return None
    words, options = positional(argv, _TASK_OPTIONS)
    nx = policy_tables.load("nx") if runner == "nx" else None
    if nx is not None and words[:1] and (builtin := nx["builtin"].get(words[0])) is not None:
        # Its own origin, so the expansion is not taken for the command running itself.
        origin = replace(command.origin, at=(*command.origin.at, f"nx {words[0]}"))
        return [Invocation(argv=tuple(builtin), line=" ".join(builtin), origin=origin)]
    found: list[Expansion] = []
    for task in _tasks(runner, words, options):
        scripts = _in_workspaces(command, context, task)
        found += scripts
        if nx is not None:
            have = {script.directory for script in scripts if isinstance(script, Script)}
            for member in _selected(command, context, workspace_members(context, command.directory)):
                if member not in have:
                    found += _nx_target(command, context, nx, member, task)
    return found


def _nx_target(command: Command, context: Context, nx: Mapping[str, Any], member: str, task: str) -> list[Expansion]:
    """What nx target `task` runs in project `member`: its project.json definition, else a plugin's inferred one;
    nothing when neither defines it (nx skips such a project)."""
    path = joined(member, "project.json")
    target = json_value(context, path, "targets", task)
    if isinstance(target, Unreadable):
        return [target.unknown(path, f"the nx target {task} of {member}")]
    if isinstance(target, dict):
        return _nx_defined(target, nx, Origin(path=path, at=("targets", task)), member, task)
    return _nx_inferred(context, nx, member, task)


def _nx_defined(
    target: dict[str, Any], nx: Mapping[str, Any], origin: Origin, member: str, task: str
) -> list[Expansion]:
    """What a project.json target runs: its commands, a known executor's command, or unknown."""
    executor = str(target.get("executor", ""))
    options = target.get("options")
    given: dict[str, object] = options if isinstance(options, dict) else {}
    if executor == "nx:run-commands":
        listed = given.get("commands")
        lines = listed if isinstance(listed, list) else [given["command"]] if "command" in given else []
        texts = [text for line in lines if (text := _task(line))]
        return [Script(text=text, origin=origin, directory=member, shell=POSIX) for text in texts]
    if (argv := nx["executors"].get(executor)) is not None:
        return _in_project(argv, origin, member)
    reason = f"its executor {executor or '(none)'} is not read"
    return [Unknown(origin=origin, subject=f"the nx target {task} of {member}", reason=reason)]


def _nx_inferred(context: Context, nx: Mapping[str, Any], member: str, task: str) -> list[Expansion]:
    """What the first known nx.json plugin taking in `member` infers for target `task`; nothing when none does."""
    plugins = json_value(context, "nx.json", "plugins")
    if isinstance(plugins, Unreadable):
        return [plugins.unknown("nx.json", f"the nx target {task} of {member}")]
    for index, plugin in enumerate(plugins if isinstance(plugins, list) else []):
        name = plugin if isinstance(plugin, str) else plugin.get("plugin") if isinstance(plugin, dict) else None
        settings = plugin if isinstance(plugin, dict) else {}
        known = nx["plugins"].get(name)
        if known is None or not _nx_includes(settings, member):
            continue
        options = settings.get("options")
        named: dict[str, object] = options if isinstance(options, dict) else {}
        if task in {named.get(option) for option in known["targets"]}:
            return _in_project(known["argv"], Origin(path="nx.json", at=("plugins", index)), member)
    return []


def _in_project(argv: list[str], origin: Origin, member: str) -> list[Expansion]:
    """A command an nx executor or plugin runs, in the project's folder."""
    return [Script(text=" ".join(argv), origin=origin, directory=member, shell=POSIX)]


def _nx_includes(plugin: Mapping[str, object], member: str) -> bool:
    """Whether an nx.json plugin entry's `include`/`exclude` globs take in project `member`."""
    probe = f"{member}/project.json"
    include, exclude = plugin.get("include"), plugin.get("exclude")
    included = include if isinstance(include, list) else []
    excluded = exclude if isinstance(exclude, list) else []
    inside = not include or any(fnmatchcase(probe, glob) for glob in included if isinstance(glob, str))
    return inside and not any(fnmatchcase(probe, glob) for glob in excluded if isinstance(glob, str))


WORKSPACE_TASKS = CommandExpander(name="workspace task runners", expand=_workspace_tasks)


def _task(value: object) -> str | None:
    if isinstance(value, dict):
        value = value.get("command")
    return value if isinstance(value, str) else None


_DENO_TASK_OPTIONS = frozenset({"--cwd", "--config", "-c", "--filter", "-f"})


def _deno_tasks(command: Command, context: Context) -> Iterator[Expansion] | None:
    """The deno.json task `deno task` runs, from the `--cwd` directory and `--config` file if given."""
    if command.argv[:2] != ("deno", "task"):
        return None
    words, options = positional(command.argv[1:], _DENO_TASK_OPTIONS)
    if not words:
        return None
    name, directory = words[0], joined(command.directory, options.get("--cwd") or ".")
    named = options.get("--config") or options.get("-c")
    path = found_at(context, directory, [named] if named else DENO_CONFIG_FILES)
    defined = json_value(context, path, "tasks", name, comments=True) if path is not None else None
    if path is not None and isinstance(defined, Unreadable):
        return iter((defined.unknown(path, f"the task {name}"),))
    if path is None or (text := _task(defined)) is None:
        return iter((Unknown(origin=command.origin, subject=f"the task {name}", reason="no deno.json defines it"),))
    return iter((Script(text=text, origin=Origin(path=path, at=("tasks", name)), directory=directory),))


DENO_TASKS = CommandExpander(name="deno.json tasks", expand=_deno_tasks)


JS_LANGUAGES = frozenset({JAVASCRIPT, TYPESCRIPT})
PRETTIER_CONFIG_FILES = tuple(
    f"{stem}{suffix}"
    for stem, suffixes in (
        (".prettierrc", ("", ".json", ".json5", ".yaml", ".yml", ".toml", ".js", ".cjs", ".mjs", ".ts")),
        ("prettier.config", (".js", ".cjs", ".mjs", ".ts", ".cts", ".mts")),
    )
    for suffix in suffixes
)


def _read_prettier_key(path: str, text: str) -> Iterator[Fact]:
    """The `prettier` key of package.json: its options, or the name of a shared configuration."""
    document = read_json(text)
    if isinstance(document, Unreadable):
        yield unreadable("prettier", path, document.error)
        return
    if isinstance(document, dict) and "prettier" in document:
        yield from settings("prettier", path, (("prettier", plain(document["prettier"])),))


PRETTIER_FILES = file_reader("prettier", PRETTIER_CONFIG_FILES)
PRETTIER_IN_PACKAGE_JSON = SettingsReader(name="package.json prettier", files=(PACKAGE_JSON,), read=_read_prettier_key)
BIOME_FILES = file_reader("biome", ("biome.json", "biome.jsonc"))


def _read_biome_files(path: str, text: str) -> Iterator[Fact]:
    """biome's file selection: `files.include` and `files.ignore` (biome 1), or `files.includes` (biome 2), whose
    `!` patterns ignore."""
    files = nested(read_json(text, comments=True), "files")
    if not isinstance(files, dict):
        return
    found = _biome_selection(files)
    yield from settings("biome files", path, ((key, value) for key, value in found if value))


def _biome_selection(files: dict[str, Any]) -> tuple[tuple[str, list[str]], tuple[str, list[str]]]:
    """The include and ignore patterns of biome's `files`, each with its key."""
    patterns = [str(found) for key in ("include", "includes") for found in files.get(key) or () if found]
    ignored = [str(found) for found in files.get("ignore") or ()] + [
        found.lstrip("!") for found in patterns if found.startswith("!")
    ]
    included = [found for found in patterns if not found.startswith("!")]
    return ("include", included), ("ignore", ignored)


BIOME_SETTINGS = SettingsReader(name="biome files", files=("biome.json", "biome.jsonc"), read=_read_biome_files)
BIOME_SCOPE = Scoping(tools=("biome",), settings="biome files", excludes=("ignore",), includes=("include",))
DPRINT_FILES = file_reader("dprint", ("dprint.json", ".dprint.json"))
OXFMT_FILES = file_reader("oxfmt", (".oxfmtrc.json", ".oxfmtrc.jsonc"))

# Each has defaults, so no configuration file is needed.
PRETTIER = prettier_tool(JS_LANGUAGES)
DENO_FMT = format_tool(
    name="deno fmt",
    languages=JS_LANGUAGES,
    can={Enforcement.CHECK: "deno fmt --check", Enforcement.APPLY: "deno fmt"},
    formats=flagged(("deno", "fmt"), checks=("--check",)),
    style=defined_by(),
)
OXFMT = format_tool(
    name="oxfmt",
    languages=JS_LANGUAGES,
    can={Enforcement.CHECK: "oxfmt --check", Enforcement.APPLY: "oxfmt"},
    formats=flagged(("oxfmt",), checks=("--check", "--list-different")),
    style=defined_by(files=("oxfmt",)),
)
DPRINT = format_tool(
    name="dprint",
    languages=JS_LANGUAGES,
    can={Enforcement.CHECK: "dprint check", Enforcement.APPLY: "dprint fmt"},
    formats=flagged(("dprint", "check"), ("dprint", "fmt"), checks=("check",)),
    style=defined_by(files=("dprint",)),
)

JS_SUFFIXES = (".js", ".mjs", ".cjs", ".jsx")
TS_SUFFIXES = (".ts", ".mts", ".cts", ".tsx")
SOURCE_SUFFIXES = (*JS_SUFFIXES, *TS_SUFFIXES)
# app.test.ts, app.spec.js, app_test.ts (Deno), anything under __tests__/ (Jest), or in a top-level test/ (mocha, node).
JS_TEST_FILES = TestFiles(
    name="*.test.*, *.spec.*, __tests__/ or test/ files",
    languages=JS_LANGUAGES,
    path=re.compile(r"(?:^|/)(?:[^/]*(?:[._]test|\.spec)\.[^/]+|__tests__/.+)$|^tests?/[^/]+\.[cm]?[jt]sx?$"),
)
# Type tests test declarations (docs/rules.md section 4); only a type test runner runs them.
TYPE_TEST_FILES = TestFiles(
    name="*.test-d.ts type tests", languages=JS_LANGUAGES, path=re.compile(r"\.test-d\.[cm]?tsx?$")
)
# QUnit's CLI runs tests in node (upstream #482); lab is hapi's runner (@hapi/lab).
_JS_RUNNERS = frozenset({"jest", "vitest", "mocha", "ava", "borp", "qunit", "lab"})
# A runner's entry point run by node (`node ./node_modules/jest/bin/jest.js`).
_RUNNER_ENTRY = re.compile(r"(?:^|/)(?:jest/bin/jest|vitest/vitest|mocha/bin/_?mocha|ava/entrypoints/cli)\.[cm]?js$")


def _node_runs_tests(argv: tuple[str, ...]) -> bool:
    """`node --test`, node running a runner's entry point, or node running the test directory (`node test`)."""
    words = [word for word in argv[1:] if not word.startswith("-")]
    return "--test" in argv or any(_RUNNER_ENTRY.search(word) for word in words) or words[:1] in (["test"], ["test/"])


def _js_tests(command: Command, _facts: Facts) -> Run | None:
    """A JavaScript test runner run directly, or `vp test` (upstream #482)."""
    argv = resolved(command)
    name = program(argv)
    runs = (
        name in _JS_RUNNERS
        or starts_with(argv, ("playwright", "test"), ("deno", "test"), ("bun", "test"), ("vp", "test"))
        or (name == "node" and _node_runs_tests(argv))
    )
    return tested() if runs else None


JS_TESTS = test_runner(
    name="a JavaScript test runner",
    languages=JS_LANGUAGES,
    how="jest, vitest, mocha, lab, node --test, deno test, bun test or playwright (or npm test)",
    runs=_js_tests,
    tests=tests_of(JS_TEST_FILES.name),
)


def _js_type_tests(command: Command, facts: Facts) -> Run | None:
    """tsd, lab type checking (`-Y`), or vitest type checking (see `vitest_typechecks`)."""
    argv = resolved(command)
    name = program(argv)
    runs = name == "tsd" or (name == "lab" and has_option(argv, "-Y", "--types"))
    return tested() if runs or vitest_typechecks(command, facts) is not None else None


# Never suggested: type tests are for declarations, and the project choosing them names its runner.
JS_TYPE_TESTS = test_runner(
    name="a type test runner",
    languages=JS_LANGUAGES,
    how="",
    runs=_js_type_tests,
    tests=tests_of(TYPE_TEST_FILES.name, own_runs=True),
)


JEST_CONFIG_FILES = tuple(f"jest.config.{suffix}" for suffix in ("js", "cjs", "mjs", "ts", "mts", "cts", "json"))
VITEST_CONFIG_FILES = tuple(
    f"{tool}.config.{suffix}" for tool in ("vitest", "vite") for suffix in ("js", "cjs", "mjs", "ts", "mts", "cts")
)
_JEST_COLLECTS = re.compile(r"[\"']?collectCoverage[\"']?\s*:\s*true\b")
_VITEST_ENABLES = re.compile(r"\bcoverage\s*:\s*\{[^}]*\benabled\s*:\s*true\b")
# Vitest fails under `coverage.thresholds` (`branches: 90`, or `100: true`); 0 or `100: false` gate nothing
# (upstream #477).
_THRESHOLDS_OFF = "coverage.thresholds off"
_ZERO = r"0+(?:\.0*)?\s*[,}]"
# Vitest type checks the test files with tsc (`typecheck.enabled`, or `--typecheck`), failing on their errors.
_VITEST_TYPECHECKS = re.compile(r"\btypecheck\s*:\s*\{[^}]*\benabled\s*:\s*true\b")
_VITEST_THRESHOLDS = {
    **{
        f"coverage.thresholds.{name}": (
            re.compile(rf"\bthresholds\s*:\s*\{{[^}}]*\b(?:{name}\s*:(?!\s*{_ZERO})|100\s*:\s*true\b)"),
            True,
        )
        for name in ("branches", "lines")
    },
    _THRESHOLDS_OFF: (
        re.compile(
            rf"\bthresholds\s*:\s*\{{[^}}]*\b(?:(?:branches|lines|statements|functions)\s*:\s*{_ZERO}|100\s*:\s*false\b)"
        ),
        True,
    ),
}
BOTH = (Granularity.LINE, Granularity.BRANCH)


def _named_config(name: str) -> Callable[[Command], list[str]]:
    """The `--config` file a `name` command gives, relative to the project."""

    def named(command: Command) -> list[str]:
        argv = resolved(command)
        return (
            [joined(command.directory, path) for path in option_values(argv, "--config", "-c")]
            if program(argv) == name
            else []
        )

    return named


def _runner_settings(
    tool: str, key: str, pattern: re.Pattern[str], more: Mapping[str, tuple[re.Pattern[str], bool]] | None = None
) -> Read:
    """A runner's settings: JSON (or package.json's `jest`) read as is; code matched by `pattern` and `more`."""

    def read(path: str, text: str) -> Iterable[Fact]:
        if path.endswith(PACKAGE_JSON):
            return json_settings(tool, path, text, "jest")
        if path.endswith(".json"):
            return json_settings(tool, path, text)
        return matched_settings(tool, path, text, {key: (pattern, True), **(more or {})})

    return read


# Jest fails under `coverageThreshold` (upstream #796): a `global` number is the least percentage or, when
# negative, the most uncovered items; 0 gates nothing. A glob's or a path's thresholds gate only its files: not counted.
_JEST_GLOBAL = r"\bcoverageThreshold[\"']?\s*:\s*\{(?:[^{}]|\{[^{}]*\})*?\bglobal[\"']?\s*:\s*\{[^}]*\b"
_JEST_THRESHOLDS = {
    **{
        f"coverage.thresholds.{name}": (re.compile(rf"{_JEST_GLOBAL}{name}[\"']?\s*:(?!\s*{_ZERO})"), True)
        for name in ("branches", "lines")
    },
    _THRESHOLDS_OFF: (
        re.compile(rf"{_JEST_GLOBAL}(?:branches|lines|statements|functions)[\"']?\s*:\s*{_ZERO}"),
        True,
    ),
}
_JEST_RUNNER_SETTINGS = _runner_settings("Jest", "collectCoverage", _JEST_COLLECTS)


def _read_jest(path: str, text: str) -> Iterator[Fact]:
    """Jest's settings, and what its `coverageThreshold` gates under the keys of Vitest's thresholds."""
    yield from _JEST_RUNNER_SETTINGS(path, text)
    yield from matched_settings("Jest", path, text, _JEST_THRESHOLDS)


JEST_SETTINGS = SettingsReader(
    name="Jest", files=(*JEST_CONFIG_FILES, PACKAGE_JSON), read=_read_jest, named_by=_named_config("jest")
)
VITEST_SETTINGS = SettingsReader(
    name="Vitest",
    files=VITEST_CONFIG_FILES,
    read=_runner_settings(
        "Vitest",
        "coverage.enabled",
        _VITEST_ENABLES,
        {**_VITEST_THRESHOLDS, "typecheck.enabled": (_VITEST_TYPECHECKS, True)},
    ),
    named_by=_named_config("vitest"),
)


def vitest_typechecks(command: Command, facts: Facts) -> tuple[str, ...] | None:
    """The units a vitest command type checks with tsc (`--typecheck`, or `typecheck.enabled` in its configuration),
    else None: those holding the test files `typecheck.include` selects. What they import is not followed; the units
    they are in are credited (ground-truth rule, 2026-12-06)."""
    argv = resolved(command)
    if program(argv) != "vitest":
        return None
    candidates = _named_config("vitest")(command) or [joined(command.directory, file) for file in VITEST_CONFIG_FILES]
    configuration = facts.first_file("Vitest", candidates)
    enabled = facts.setting("Vitest", "typecheck.enabled", paths=[configuration]) if configuration else None
    flagged = _asks_for_coverage(argv, "--typecheck", "--typecheck.enabled") or argv[1:2] == ("typecheck",)
    if not flagged and (enabled is None or enabled.value is not True):
        return None
    return _typechecked_units(facts, _typecheck_patterns(command, facts, configuration))


def _typecheck_patterns(command: Command, facts: Facts, configuration: str | None) -> list[str]:
    """The globs of the test files vitest type checks: `typecheck.include`, else its default."""
    from project_validator.ecosystems.python.tox import braces

    included = facts.setting("vitest typecheck", "include", paths=filter(None, [configuration]))
    written = included.value if included is not None and isinstance(included.value, tuple) else _VITEST_TYPECHECKED
    base = directory_of(configuration) if configuration else command.directory or "."
    return [joined(base, found) for pattern in written for found in braces(str(pattern))]


def _typechecked_units(facts: Facts, patterns: list[str]) -> tuple[str, ...]:
    """The units holding source files that `patterns` match."""
    from project_validator.facts.structure import SourceFile, Unit
    from project_validator.facts.tools import globbed, owner

    units = tuple(unit.directory for unit in facts.of(Unit))
    files = (source.origin.path for source in facts.of(SourceFile))
    matched = (path for path in files if any(globbed(path, pattern) for pattern in patterns))
    return tuple(dict.fromkeys(owner(directory_of(path), units) for path in matched))


# Vitest's default typecheck.include: `**/*.{test,spec}-d.?(c|m)[jt]s?(x)`.
_VITEST_TYPECHECKED = ("**/*.{test,spec}-d.{ts,tsx,mts,cts,js,jsx,mjs,cjs}",)
_TYPECHECK_INCLUDE = re.compile(r"\btypecheck\s*:\s*\{[^}]*?\binclude\s*:\s*\[([^\]]*)\]")


def _read_vitest_typecheck(path: str, text: str) -> Iterator[Fact]:
    """Vitest's `typecheck.include` patterns, from its configuration's code (literal strings only)."""
    if found := _TYPECHECK_INCLUDE.search(text):
        yield from settings(
            "vitest typecheck", path, [("include", tuple(re.findall(r"[\'\"]([^\'\"]+)[\'\"]", found[1])))]
        )


VITEST_TYPECHECK_SETTINGS = SettingsReader(
    name="vitest typecheck", files=VITEST_CONFIG_FILES, read=_read_vitest_typecheck, named_by=_named_config("vitest")
)


def _asks_for_coverage(argv: tuple[str, ...], *flags: str) -> bool:
    return any(word in flags or word in (f"{flag}=true" for flag in flags) for word in argv)


def _test_runner(name: str, tool: str, flags: tuple[str, ...], files: tuple[str, ...], key: str) -> Claim:
    """A test runner that reports coverage when `flags` ask, or when its configuration turns `key` on."""

    def measures(command: Command, facts: Facts) -> Run | None:
        argv = resolved(command)
        if program(argv) != name:
            return None
        candidates = _named_config(name)(command) or [joined(command.directory, file) for file in files]
        configuration = facts.first_file(tool, candidates) or joined(command.directory, PACKAGE_JSON)
        setting = facts.setting(tool, key, paths=[configuration])
        if not _asks_for_coverage(argv, *flags) and (setting is None or setting.value is not True):
            return None
        gated = _thresholds(facts, tool, configuration)
        off = facts.setting(tool, _THRESHOLDS_OFF, paths=[configuration])
        ungated = f"coverage.thresholds of 0 or off in {off.path}" if off is not None else ""
        return reported(*BOTH, gated=gated, read=[setting] if setting is not None else [], ungated=ungated)

    return measures


def _thresholds(facts: Facts, tool: str, configuration: str) -> tuple[Granularity, ...]:
    """The granularities the configuration's thresholds gate (Vitest's `coverage.thresholds`)."""
    found = {
        granularity
        for granularity, key in ((Granularity.BRANCH, "branches"), (Granularity.LINE, "lines"))
        if (setting := facts.setting(tool, f"coverage.thresholds.{key}", paths=[configuration])) is not None
        and setting.value is True
    }
    return tuple(sorted(found, key=lambda granularity: granularity.rank))


def _instrumenter(name: str) -> Claim:
    """c8 or nyc; `--check-coverage` gates on `--lines` and `--branches` (lines by default)."""

    def measures(command: Command, _: Facts) -> Run | None:
        argv = resolved(command)
        if program(argv) != name:
            return None
        if not has_option(argv, "--check-coverage"):
            return reported(*BOTH)
        if not has_option(argv, "--lines", "--branches"):
            return reported(*BOTH, gated=(Granularity.LINE,))
        gated, ungated, unread = gated_by(argv, {"--lines": Granularity.LINE, "--branches": Granularity.BRANCH})
        return reported(*BOTH, gated=gated, ungated=ungated, unread=unread)

    return measures


def _deno(command: Command, _: Facts) -> Run | None:
    """`deno test --coverage` collects; `deno coverage` reports the collection."""
    argv = resolved(command)
    asked = any(word.partition("=")[0] == "--coverage" for word in argv)
    return measured(*BOTH) if starts_with(argv, ("deno", "test")) and asked else None


_node = when(all_of(starts(("node",)), with_option("--experimental-test-coverage")), lambda: reported(*BOTH))
# Bun measures lines, not branches.
_bun = when(all_of(starts(("bun", "test")), with_option("--coverage")), lambda: reported(Granularity.LINE))


def _reports_branches(name: str, how: str, measures: Claim, reads: tuple[str, ...] = ()) -> Tool:
    return coverage_tool(
        name=name,
        languages=JS_LANGUAGES,
        can={Granularity.LINE: how, Granularity.BRANCH: how},
        measures=measures,
        reads=reads,
    )


# Istanbul and V8 coverage both measure branches. `--check-coverage` fails c8 and nyc under a threshold.
C8 = coverage_tool(
    name="c8",
    languages=JS_LANGUAGES,
    can=dict.fromkeys(BOTH, "c8"),
    measures=_instrumenter("c8"),
    gates={Granularity.LINE: "c8 --check-coverage --lines", Granularity.BRANCH: "c8 --check-coverage --branches"},
)


def _lab(command: Command, _: Facts) -> Run | None:
    """hapi's lab: `-c` measures coverage; `-t [percent]` measures it and fails below the threshold (100 by default)."""
    argv = resolved(command)
    if program(argv) != "lab":
        return None
    if has_option(argv, "-t", "--threshold"):
        return reported(*BOTH, gated=(Granularity.LINE,))
    return reported(*BOTH) if has_option(argv, "-c", "--coverage") else None


LAB = coverage_tool(
    name="lab",
    languages=JS_LANGUAGES,
    can=dict.fromkeys(BOTH, "lab -t 100"),
    measures=_lab,
    gates={Granularity.LINE: "lab -t"},
)
NYC = coverage_tool(
    name="nyc",
    languages=JS_LANGUAGES,
    can=dict.fromkeys(BOTH, "nyc"),
    measures=_instrumenter("nyc"),
    gates={Granularity.LINE: "nyc --check-coverage --lines", Granularity.BRANCH: "nyc --check-coverage --branches"},
)
JEST = coverage_tool(
    name="Jest",
    languages=JS_LANGUAGES,
    can=dict.fromkeys(BOTH, "jest --coverage"),
    measures=_test_runner("jest", "Jest", ("--coverage", "--collectCoverage"), JEST_CONFIG_FILES, "collectCoverage"),
    reads=("Jest",),
    gates={
        Granularity.LINE: "Jest coverageThreshold.global.lines",
        Granularity.BRANCH: "Jest coverageThreshold.global.branches",
    },
)
VITEST = coverage_tool(
    name="Vitest",
    languages=JS_LANGUAGES,
    can=dict.fromkeys(BOTH, "vitest --coverage"),
    measures=_test_runner(
        "vitest", "Vitest", ("--coverage", "--coverage.enabled"), VITEST_CONFIG_FILES, "coverage.enabled"
    ),
    reads=("Vitest",),
    gates={
        Granularity.LINE: "Vitest coverage.thresholds.lines",
        Granularity.BRANCH: "Vitest coverage.thresholds.branches",
    },
)
DENO_TEST = _reports_branches("deno test", "deno test --coverage", _deno)
NODE_TEST = _reports_branches("node --test", "node --test --experimental-test-coverage", _node)
BUN_TEST = coverage_tool(
    name="bun test", languages=JS_LANGUAGES, can={Granularity.LINE: "bun test --coverage"}, measures=_bun
)
# Commands that run a package's binary (`npx c8`), or another command (`nx-cloud record -- nx test`).
PACKAGE_RUNNERS = launcher(
    "package runners",
    (
        ("npx",),
        ("pnpx",),
        ("bunx",),
        ("npm", "exec"),
        ("pnpm", "exec"),
        ("pnpm", "dlx"),
        ("yarn", "exec"),
        ("yarn", "dlx"),
        ("bun", "x"),
        ("nub", "exec"),
        ("nub", "x"),
        # Nx Cloud records the command after `--` and runs it.
        ("nx-cloud", "record", "--"),
    ),
    with_values=frozenset({"-p", "--package", "-c", "--call"}),
)

# node running a package's bin (`node ./node_modules/.bin/jest`) runs that bin, as `npx jest` does (#844). node's
# options that take a value are policy/inert_commands.toml's.
_NODE_LAUNCHES = launcher(
    "node", (("node",),), with_values=frozenset(policy_tables.load("inert_commands")["valued_options"]["node"])
).expand
_PACKAGE_BIN = re.compile(r"(?:^|/)node_modules/\.bin/[^/]+$")


def _node_package_bin(command: Command, context: Context) -> list[Expansion] | None:
    launches = _NODE_LAUNCHES(command, context)  # pragma: no mutate (a launcher reads no context)
    found = list(launches or ())
    launched = found[0] if found else None
    return found if isinstance(launched, Launched) and _PACKAGE_BIN.search(launched.argv[0]) else None


NODE_PACKAGE_BINS = CommandExpander(name="node running a package's bin", expand=_node_package_bin, anywhere=True)

ESLINT_CONFIG_FILES = (
    *(f"eslint.config.{suffix}" for suffix in ("js", "mjs", "cjs", "ts", "mts", "cts")),
    *(f".eslintrc{suffix}" for suffix in ("", ".js", ".cjs", ".json", ".yaml", ".yml")),
)
RUNS_ESLINT = r"(?<![\w-])eslint(?![\w-])(?!\.config)"
RUNS_BIOME_LINT = r"\bbiome\s+(?:lint|check|ci)\b"
RUNS_DENO_LINT = r"\bdeno\s+lint\b"
RUNS_OXLINT = r"(?<![\w-])oxlint(?![\w-])"
# standard is also an English word, so only as the program, after any variables (upstream #486).
RUNS_STANDARD = r"^(?:\S+=\S*\s+)*(?:\S*/)?standard(?![\w-])"

LINTERS = (
    pattern("eslint", RUNS_ESLINT),
    pattern("biome lint", RUNS_BIOME_LINT),
    pattern("deno lint", RUNS_DENO_LINT),
    pattern("oxlint", RUNS_OXLINT),
    pattern("standard", RUNS_STANDARD),
)


def _linters_required(facts: Facts, _compiler: str | None) -> tuple[Requirement, ...]:
    """One linter is enough: the ones that run, else those CI runs where they cannot fail it (upstream #795), else
    eslint. A run counts by what it analyses: biome's formatter is no linter (upstream #762)."""
    linters = tuple(
        # No settings file is read for these requirements: `in_files` and `strict` change nothing here.
        required(linter, in_files=False, tools=(tool,), reached_by=(tool,), aspect=ANALYSIS)  # pragma: no mutate
        # The two tuples have the same length, so `strict` changes nothing.
        for linter, tool in zip(LINTERS, _LINTER_TOOLS, strict=True)  # pragma: no mutate
    )
    running = tuple(linter for linter in linters if met(WARNINGS, linter, facts, None))
    return running or tuple(linter for linter in linters if advised(linter, facts)) or linters[:1]


# The tool for each of LINTERS.
_LINTER_TOOLS = ("eslint", "biome", "deno lint", "oxlint", "standard")


# JavaScript has no compiler warnings; its linters stand in.
WARNINGS = Practice(
    name=PracticeName.WARNINGS,
    languages=JS_LANGUAGES,
    requirements=_linters_required,
    # Any linter meets it, so an unread run of any may hide it met.
    reads=_LINTER_TOOLS,
    words=Wording(
        kind="JavaScript linters",
        hint="run eslint (or biome lint, deno lint or oxlint) in CI",
    ),
)

_LAB_LINTS_STRICTLY = (
    r"(?<![\w-])lab\s(?![^\n]*\s(?:-N|--lint-warnings-threshold)[=\s]+0*[1-9])(?:[^\n]*\s)?(?:-L|--lint)(?![\w-])"
)

WARNINGS_AS_ERRORS = Practice(
    name=PracticeName.WARNINGS_AS_ERRORS,
    languages=JS_LANGUAGES,
    requirements=always(
        required(
            pattern("eslint --max-warnings 0", rf"{RUNS_ESLINT}[^\n]*\s--max-warnings[=\s]+0\b"),
            in_files=False,
            reached_by=("eslint",),
        ),
        required(
            pattern("biome ci", r"\bbiome\s+ci\b|\bbiome\b[^\n]*\s--error-on-warnings\b"),
            in_files=False,
            reached_by=("biome",),
        ),
        # deno lint fails on any finding.
        required(pattern("deno lint", RUNS_DENO_LINT), in_files=False, reached_by=("deno lint",)),
        # standard fails on every error, but a rule in its transition period only warns, and it takes no setting to
        # change that (its README, "What is the difference between warnings and errors?"): the core, not the rest.
        required(pattern("standard", RUNS_STANDARD), in_files=False, reached_by=("standard",), core_only=True),
        required(
            pattern("oxlint --deny-warnings", rf"{RUNS_OXLINT}[^\n]*\s--deny-warnings\b"),
            in_files=False,
            reached_by=("oxlint",),
        ),
        # hapi's lab fails on any lint warning by default (`-N`/`--lint-warnings-threshold` 0); it lints with eslint.
        required(pattern("lab -L", _LAB_LINTS_STRICTLY), in_files=False, reached_by=("eslint",)),
    ),
    any_one=True,
    words=Wording(
        kind="warnings as errors",
        searched="CI configuration or the package scripts it runs",
        hint="run eslint with --max-warnings 0 (or biome ci, deno lint or oxlint --deny-warnings), so that a lint "
        "warning fails CI",
    ),
)


def _npm_audit(command: Command, _facts: Facts) -> Run | None:
    """`npm audit`; `npm audit signatures` checks provenance, not vulnerabilities."""
    argv = resolved(command)
    return audited() if starts(("npm", "audit"))(command) and argv[2:3] != ("signatures",) else None


AUDITORS = (
    auditor(name="npm audit", languages=JS_LANGUAGES, how="npm audit", audits=_npm_audit),
    *(
        auditor(
            name=" ".join(prefix), languages=JS_LANGUAGES, how=" ".join(prefix), audits=when(starts(prefix), audited)
        )
        for prefix in (("pnpm", "audit"), ("yarn", "npm", "audit"), ("bun", "audit"))
    ),
    # yarn classic's own audit.
    auditor(
        name="yarn audit", languages=JS_LANGUAGES, how="yarn audit", audits=when(starts(("yarn", "audit")), audited)
    ),
    *multi_ecosystem_audits(JS_LANGUAGES),
)

LOCKFILES = (
    "package-lock.json",
    "npm-shrinkwrap.json",
    "pnpm-lock.yaml",
    "yarn.lock",
    "bun.lock",
    "bun.lockb",
    "deno.lock",
)
DEPENDENCY_FIELDS = ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies")


JS_PACKAGES = "npm packages"


def _package_json_declares(_path: str, text: str) -> bool:
    manifest = load_json(text)
    return isinstance(manifest, dict) and any(manifest.get(field) for field in DEPENDENCY_FIELDS)


def _deno_declares(_path: str, text: str) -> bool:
    config = load_json(text, comments=True)
    return isinstance(config, dict) and bool(config.get("imports"))


# A dependency on one of the project's own packages.
_OWN = ("workspace:", "file:", "link:", "portal:")


def _package_json_dependencies(_path: str, text: str) -> Dependencies:
    """package.json's dependencies (including peer and optional), and its devDependencies."""
    manifest = load_json(text)

    def named(*fields: str) -> list[str]:
        tables = [manifest.get(field) for field in fields] if isinstance(manifest, dict) else []
        return [
            name
            for table in tables
            if isinstance(table, dict)
            for name, version in table.items()
            if not (isinstance(version, str) and version.startswith(_OWN))
        ]

    return named("dependencies", "peerDependencies", "optionalDependencies"), named("devDependencies")


PACKAGE_JSON_DEPENDENCIES = manifest_reader(
    name="package.json dependencies",
    manager=JS_PACKAGES,
    files=(PACKAGE_JSON,),
    declares=_package_json_declares,
    lists=_package_json_dependencies,
)
DENO_DEPENDENCIES = manifest_reader(
    name="Deno imports", manager=JS_PACKAGES, files=DENO_CONFIG_FILES, declares=_deno_declares
)
JS_LOCKFILES = lockfile_reader(manager=JS_PACKAGES, files=LOCKFILES)
# Lockfiles are not published, so even a library should commit one for CI and contributors.
JS_PACKAGE_MANAGER = PackageManager(
    name=JS_PACKAGES,
    languages=JS_LANGUAGES,
    lock_hint="commit the package manager's lockfile (package-lock.json, pnpm-lock.yaml, yarn.lock, bun.lock or "
    "deno.lock) and install from it in CI (npm ci, pnpm install --frozen-lockfile, yarn install --immutable)",
)


def _package_license(text: str) -> str | None:
    manifest = load_json(text)
    license_ = manifest.get("license") if isinstance(manifest, dict) else None
    return license_ if isinstance(license_, str) else None


PACKAGE_JSON_LICENSE = declared_license_reader(
    name="package.json license", files=(PACKAGE_JSON,), languages=JS_LANGUAGES, declared=_package_license
)


def _engines(text: str) -> Iterator[tuple[str, bool]]:
    """package.json's `engines`: each supported runtime and its range."""
    manifest = load_json(text)
    engines = manifest.get("engines") if isinstance(manifest, dict) else None
    if isinstance(engines, dict):
        found = ((name, value) for name, value in engines.items() if name in _RUNTIMES and isinstance(value, str))
        yield from ((f"{name} {value}", False) for name, value in found)


_RUNTIMES = ("node", "deno", "bun")


def _package_version(text: str) -> Iterator[tuple[str, bool]]:
    manifest = load_json(text)
    version = manifest.get("version") if isinstance(manifest, dict) else None
    if isinstance(version, str):
        yield version, False


PACKAGE_JSON_VERSION = package_version_reader(
    name="package.json version", files=(PACKAGE_JSON,), declares=_package_version
)
ENGINES = declared_version_reader(
    name="package.json engines", files=(PACKAGE_JSON,), language=JAVASCRIPT, declares=_engines
)
NODE_VERSION_FILE = declared_version_reader(
    name=".nvmrc", files=(".nvmrc", ".node-version"), language=JAVASCRIPT, declares=pinned_file
)

NODE_MODULES = BuildOutput(
    languages=JS_LANGUAGES,
    name="node_modules",
    globs=ignored_at_top_level("node_modules"),
    paths=directories("node_modules"),
    hint="consider ignoring node_modules/ (and coverage/ and dist/)",
    # A package manager installs it: with no package.json or Deno configuration there is none (#722).
    build_systems=frozenset({NPM.name, DENO.name}),
    # Not dist/: a JavaScript GitHub Action must commit its bundle.
    artifacts=("node_modules/", "/coverage/", "*.tsbuildinfo"),
)

_VERSION = r"(\d+(?:\.(?:\d+|x))*"
_TOOL_VERSION = re.compile(r"^\s*(?:nodejs|node)\s+v?([\d.]+)", re.MULTILINE)
_BARE_VERSION = re.compile(r"^\s*v?(\d+(?:\.\d+)*)\s*$")


def _setup_node(inputs: Mapping[str, str]) -> str | None:
    """setup-node's `node-version`, else the version in its `node-version-file`."""
    if version := inputs.get("node-version"):
        return version
    text = inputs.get(f"node-version-file{VERSION_FILE_CONTENTS}", "")
    found = _TOOL_VERSION.search(text) or _BARE_VERSION.match(text)
    return found[1] if found else None


# A JavaScript action's `runs:` ... `using: node24`. Each line between matches one way only, or a long composite
# action takes exponential time to reject.
_ACTION_RUNTIME = re.compile(r"^runs:[ \t]*\n(?:[ \t][^\n]*\n)*?[ \t]+using:[ \t]*[\"']?node(\d+)\b", re.MULTILINE)


def _own_action(inputs: Mapping[str, str]) -> str | None:
    """The Node version `uses: ./` runs the repository's own action on; none for composite or Docker actions."""
    found = _ACTION_RUNTIME.search(inputs.get(OWN_ACTION_DEFINITION, ""))
    return found[1] if found else None


def _pnpm_runtime(inputs: Mapping[str, str]) -> str | None:
    """pnpm/setup's `runtime: node@<version>`."""
    runtime, _, version = inputs.get("runtime", "").partition("@")
    return version or None if runtime == "node" else None


RUNTIME_VERSIONS = (
    re.compile(setting_pattern("node-version", rf"{_VERSION}|lts/[\w*-]+|latest|current|node)")),
    re.compile(r"\bnode:(\d+(?:\.\d+)*)"),
    re.compile(setting_pattern("deno-version", rf"v?{_VERSION}|canary|lts|rc)")),
    re.compile(r"\bdenoland/deno:(?:\w+-)?(\d+(?:\.\d+)*)"),
    re.compile(setting_pattern("bun-version", rf"{_VERSION}|latest|canary)")),
    re.compile(r"\boven/bun:(\d+(?:\.\d+)*)"),
)

# JavaScript tool configuration, which is configuration rather than sources in a TypeScript project.
TOOL_CONFIGURATION = (
    "*.config.js",
    "*.config.mjs",
    "*.config.cjs",
    ".*rc.js",
    ".*rc.cjs",
    ".*rc.mjs",
    "gulpfile.js",
    "Gruntfile.js",
    "Jakefile.js",
)


_DEPENDENCY_FIELDS = ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies")


def _test_script(name: str) -> bool:
    return name == "test" or name.startswith(("test:", "test-"))


def _scripts_ci_runs(facts: Facts) -> dict[str, set[str]]:
    """The package.json scripts CI runs, directly or via other scripts, by manifest."""
    found: dict[str, set[str]] = {}
    for command in facts.of(Command):
        # A package.json runs only its scripts, each at ("scripts", name).
        if PurePosixPath(command.origin.path).name == PACKAGE_JSON:
            found.setdefault(command.origin.path, set()).update(map(str, command.origin.at[1:2]))
    return found


def _dependencies(document: Mapping[str, object]) -> set[str]:
    """The names of all packages a package.json depends on."""
    return {name for field in _DEPENDENCY_FIELDS if isinstance(found := document.get(field), Mapping) for name in found}


def _ci_test_packages(project: Project, facts: Facts) -> dict[str, tuple[str, ...]]:
    """Private workspace packages, depended on by none, that CI runs only via test scripts: they exist to test the
    workspace packages they depend on (upstream #374)."""
    from project_validator.facts.structure import Unit  # structure reads the profiles

    manifests: dict[str, Mapping[str, object]] = {}
    for unit in facts.of(Unit):
        path = joined(unit.directory, PACKAGE_JSON)
        if unit.directory != "." and project.exists(path):
            document = read_json(project.read_text(path))
            if isinstance(document, Mapping):
                manifests[unit.directory] = document
    depended = set().union(*map(_dependencies, manifests.values()))
    named = {
        name: directory for directory, document in manifests.items() if isinstance(name := document.get("name"), str)
    }
    run = _scripts_ci_runs(facts)
    return {
        directory: tuple(sorted(named[name] for name in _dependencies(document) if name in named))
        for directory, document in manifests.items()
        if document.get("private") is True and document.get("name") not in depended
        if (scripts := run.get(joined(directory, PACKAGE_JSON))) and all(map(_test_script, scripts))
    }


def ecmascript_ecosystem(language: str, link: str, suffixes: tuple[str, ...]) -> Ecosystem:
    """The ecosystem of JavaScript or TypeScript, which share build systems, runtimes and tools."""
    return Ecosystem(
        label=language,
        links={language: link},
        languages=frozenset({language}),
        build_systems=(NPM, DENO),
        source_suffixes=dict.fromkeys(suffixes, language),
        family="ECMAScript",
        tool_configuration=TOOL_CONFIGURATION if language == JAVASCRIPT else (),
        ci_test_units=_ci_test_packages,
        toolchain=toolchain_patterns(
            "JavaScript runtime",
            more=RUNTIME_VERSIONS,
            # Not bare npx: other ecosystems run tools like jscpd with it.
            programs=(
                *subcommands("npm", "ci", "install", "i", "test", "t", "run"),
                *("pnpm", "yarn", "node"),
                *subcommands("deno", "test", "task", "run", "check", "lint", "fmt"),
                *subcommands("bun", "install", "test", "run"),
            ),
            setup=("deno", "bun"),
            steps=(("actions/setup-node", _setup_node), ("pnpm/setup", _pnpm_runtime), (OWN_ACTION, _own_action)),
        ),
    )


JAVASCRIPT_ECOSYSTEM = ecmascript_ecosystem(
    JAVASCRIPT, "https://developer.mozilla.org/en-US/docs/Web/JavaScript", JS_SUFFIXES
)

RUNTIME_AXIS = versions_axis("runtime version", "JavaScript runtime", JS_LANGUAGES)
