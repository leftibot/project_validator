"""tox: the commands `tox -e <envs>` runs, from tox.ini, tox.toml or `[tool.tox]` in pyproject.toml.

An environment runs its own section's commands (`[testenv:lint]`) or `[testenv]`'s, whose lines may depend on
factors (`mypy: mypy src` runs in `3.12-mypy`). Section names and env lists expand braces (`3.1{0-3}-tests`). A
factor from a CI variable (`$PYTHON-mypy`) is unknown; the others still choose lines. `tox` without `-e` runs
`env_list`.
"""

from __future__ import annotations

import configparser
import re
from collections.abc import Iterator, Mapping
from pathlib import PurePosixPath

from project_validator.core import Context
from project_validator.facts import Command, Origin, Unknown, resolved
from project_validator.facts.arguments import before_separator, positional, program
from project_validator.facts.expansion import CommandExpander, Expansion, Script, found_at
from project_validator.facts.manifests import Unreadable, nested, read_toml, table_at
from project_validator.facts.paths import directory_of
from project_validator.templates import Syntax

_FILES = ("tox.ini", "tox.toml", "pyproject.toml")
_RUNS = frozenset({"run", "r", "run-parallel", "p", "exec", "e"})
_OPTIONS = frozenset(
    {
        "-e",
        "--env",
        "-f",
        "--factors",
        "-c",
        "--conf",
        "-m",
        "--labels",
        "--root",
        "--workdir",
        "-x",
        "--override",
        "--installpkg",
        "--result-json",
        "--hashseed",
        "--skip-env",
        "--discover",
        "--runner",
        "--exit-and-dump-after",
        "--skip-missing-interpreters",
    }
)
_RANGE = re.compile(r"^(\d+)-(\d+)$")
_BRACES = re.compile(r"\{([^{}]*)\}")
# A tox substitution becomes its default (`{posargs:-n auto}`), else "." (`{toxinidir}`).
_SUBSTITUTION = Syntax(re.compile(r"\{(?P<name>\w+)(?::(?P<default>[^{}]*))?\}"))


def braces(text: str) -> list[str]:
    """`text` with brace groups expanded: `{a,b}` into alternatives, `{0-3}` into a number range."""
    match = _BRACES.search(text)
    if match is None:
        return [text]
    alternatives: list[str] = []
    for part in match[1].split(","):
        found = _RANGE.match(part.strip())
        alternatives += [str(n) for n in range(int(found[1]), int(found[2]) + 1)] if found else [part.strip()]
    return [
        result
        for alternative in alternatives
        for result in braces(text[: match.start()] + alternative + text[match.end() :])
    ]


def _names(value: object) -> list[str]:
    """Environment names from an env list: comma or newline separated, braces expanded, comments left out."""
    text = "\n".join(map(str, value)) if isinstance(value, list) else str(value or "")
    entries = (entry.split("#", 1)[0].strip() for line in text.splitlines() for entry in _top_level_split(line))
    return [name for entry in entries if entry for name in braces(entry)]


def _top_level_split(line: str) -> list[str]:
    """`line` split at the commas outside braces."""
    parts, depth, current = [], 0, ""
    for character in line:
        depth += {"{": 1, "}": -1}.get(character, 0)
        if character == "," and depth == 0:
            parts.append(current)
            current = ""
        else:
            current += character
    return [*parts, current]


def _holds(condition: str, factors: set[str]) -> bool:
    """Whether a factor condition holds: comma-separated alternatives of `-`-joined factors, `!` negating one.
    A factor from a variable is unknown and does not decide."""
    for alternative in (option for part in _top_level_split(condition) for option in braces(part.strip())):
        wanted = [factor for factor in alternative.split("-") if factor]
        if all((factor[1:] not in factors) if factor.startswith("!") else factor in factors for factor in wanted):
            return True
    return False


def _commands(lines: str, factors: set[str]) -> Iterator[str]:
    """The lines of an INI `commands` value that run in an environment with `factors`."""
    for raw in lines.replace("\\\n", " ").splitlines():
        line = raw.strip()
        condition, colon, rest = line.partition(":")
        if colon and rest.startswith(" ") and re.fullmatch(r"[\w.,!{}\- ]+", condition):
            if _holds(condition.strip(), factors):
                yield rest.strip()
        elif line:
            yield line


def _ini(text: str) -> configparser.ConfigParser | None:
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read_string(text)
    except configparser.Error:
        return None
    return parser


def _pattern(name: str) -> re.Pattern[str]:
    """An environment name as a pattern, where a variable part (`$PYTHON-tests`) matches anything."""
    return re.compile(
        "".join(".+" if part.startswith("$") else re.escape(part) for part in re.split(r"(\$\{?\w+\}?)", name))
    )


def _ini_envs(parser: configparser.ConfigParser, name: str) -> list[tuple[str, str]]:
    """The sections defining environment `name`'s commands (each name it may be), with them; else `[testenv]`."""
    wanted = _pattern(name)
    own = [
        (section, parser.get(section, "commands"))
        for section in parser.sections()
        if section.startswith("testenv:")
        and parser.has_option(section, "commands")
        and any(wanted.fullmatch(found) for found in braces(section.removeprefix("testenv:")))
    ]
    if own or not (parser.has_section("testenv") and parser.has_option("testenv", "commands")):
        return own
    return [("testenv", parser.get("testenv", "commands"))]


def _toml_tables(path: str, text: str) -> Mapping[str, object] | None:
    """tox.toml, or pyproject.toml's `[tool.tox]`; None when it does not parse (the caller's unknown) or is empty."""
    document = read_toml(text)
    if isinstance(document, Unreadable):
        return None
    found = table_at(document, "tool", "tox") if PurePosixPath(path).name == "pyproject.toml" else document
    return found or None


def _toml_env(tables: Mapping[str, object], name: str) -> tuple[str, list[str]] | None:
    """The table defining environment `name`'s commands (each a list of arguments), and those commands."""
    own = nested(tables, "env", name)
    for key, table in ((f"env.{name}", own), ("env_run_base", tables.get("env_run_base"))):
        commands = table.get("commands") if isinstance(table, Mapping) else None
        if isinstance(commands, list):
            return key, [" ".join(_toml_words(command)) for command in commands if isinstance(command, list)]
    return None


def _toml_words(value: object) -> list[str]:
    """The words a tox.toml command argument stands for: a string, a list of them, or a replacement table: posargs
    (its default, since CI passes none) or env (its default, else the variable)."""
    if isinstance(value, list):
        return [word for item in value for word in _toml_words(item)]
    if isinstance(value, Mapping) and value.get("replace") == "posargs":
        return _toml_words(value.get("default", []))
    if isinstance(value, Mapping) and value.get("replace") == "env" and isinstance(value.get("name"), str):
        return _toml_words(value["default"]) if "default" in value else [f"${value['name']}"]
    return [str(value)]


def _substituted(line: str) -> str:
    return _SUBSTITUTION.substituted(line, lambda reference: "." if reference.default is None else reference.default)


def _env_commands(
    found: configparser.ConfigParser | None, tables: Mapping[str, object] | None, name: str
) -> list[tuple[str, list[str]]]:
    """The command lines environment `name` runs, with the section or table defining them."""
    if found is not None:
        return [(section, list(_commands(lines, set(name.split("-"))))) for section, lines in _ini_envs(found, name)]
    defined = _toml_env(tables, name) if tables is not None else None
    return [] if defined is None else [defined]


def _env_list(found: configparser.ConfigParser | None, tables: Mapping[str, object] | None) -> list[str]:
    if found is not None:
        return _names(found.get("tox", "env_list", fallback=found.get("tox", "envlist", fallback="")))
    return _names(tables.get("env_list") if tables is not None else None)


def _env_scripts(path: str, text: str, names: list[str] | None, factors: list[str]) -> Iterator[Expansion]:
    """The commands of environments `names` (default: the env list; with `factors`, its envs having them all)."""
    directory = directory_of(path)
    found = _ini(text) if path.endswith(".ini") else None
    tables = None if found is not None else _toml_tables(path, text)  # pragma: no mutate (readers prefer `found`)
    if found is None and tables is None:
        yield Unknown(origin=Origin(path=path), subject="the tox environments", reason=f"{path} does not parse")
        return
    if names is None:
        names = [name for name in _env_list(found, tables) if set(factors) <= set(name.split("-"))]
    for name in dict.fromkeys(names):
        for section, lines in _env_commands(found, tables, name):
            origin = Origin(path=path, at=(section, "commands"))
            where = _change_dir(found, tables, section, directory)
            yield from (Script(text=_substituted(line), origin=origin, directory=where) for line in lines)


def _change_dir(
    found: configparser.ConfigParser | None, tables: Mapping[str, object] | None, section: str, directory: str
) -> str:
    """Where `section`'s commands run: its or its base's `changedir`, relative to the tox file's directory
    (`{toxinidir}`). That directory if unset, outside the project, or built from substitutions (upstream #575)."""
    written = _ini_change_dir(found, section) if found is not None else _toml_change_dir(tables or {}, section)
    relative = (written or "").strip().replace("{toxinidir}", ".").replace("{tox_root}", ".")
    if not relative or relative.startswith("/") or "{" in relative:
        return directory
    return str(PurePosixPath(directory) / relative)


def _ini_change_dir(found: configparser.ConfigParser, section: str) -> str | None:
    names = (name for name in (section, "testenv") if found.has_section(name))
    return next(
        (
            value
            for name in names
            for key in ("changedir", "change_dir")
            if (value := found.get(name, key, fallback=None))
        ),
        None,
    )


def _toml_change_dir(tables: Mapping[str, object], section: str) -> str | None:
    envs = tables.get("env")
    own = envs.get(section.removeprefix("env.")) if isinstance(envs, Mapping) and section != "env_run_base" else None
    for table in (own, tables.get("env_run_base")):
        value = table.get("change_dir") if isinstance(table, Mapping) else None
        if isinstance(value, str):
            return value
    return None


def _selected(options: Mapping[str, str], command: Command) -> str | None:
    """The environments `-e` names, else TOX_ENV (tox 4 reads options from TOX_<OPTION>) or TOXENV."""
    named = options.get("-e") or options.get("--env")
    return named or command.env.get("TOX_ENV") or command.env.get("TOXENV")


def _tox(command: Command, context: Context) -> Iterator[Expansion] | None:
    """The commands of each environment `tox -e lint`, `tox run -e ...`, `tox p` or `tox` (env_list) runs."""
    argv = resolved(command)
    if program(argv) != "tox":
        return None
    # What follows `--` is the environments' {posargs}, not tox's own arguments.
    words, options = positional(before_separator(argv), _OPTIONS)
    if words and words[0] not in _RUNS:
        return iter(())  # another subcommand (`tox list`, `tox config`) runs no environment
    envs = _selected(options, command)
    named = options.get("-c") or options.get("--conf")
    path = found_at(context, command.directory, [named] if named else _FILES)
    if path is None or (
        not named and path.endswith("pyproject.toml") and "[tool.tox" not in context.project.read_text(path)
    ):
        return iter(
            (Unknown(origin=command.origin, subject="the tox environments", reason="no tox configuration is found"),)
        )
    factors = [
        factor for value in (options.get("-f"), options.get("--factors")) if value for factor in value.split(",")
    ]
    return _env_scripts(path, context.project.read_text(path), _names(envs) if envs else None, factors)


TOX = CommandExpander(name="tox environments", expand=_tox)
