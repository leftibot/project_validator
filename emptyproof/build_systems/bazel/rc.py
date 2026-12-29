"""`.bazelrc`: the options a bazel command picks up from its workspace's rc files, written out (upstream #207).

Bazel reads the workspace's `.bazelrc` and any `--bazelrc=` file. Lines give options per command (`build --copt=-Wall`)
or per config (`build:linux --copt=-Werror`); a trailing `\\` continues a line. A command takes `common`/`always`
options, then inherited commands' (`test` inherits `build`), then its own. `--config=name` inserts `:name` options in
place, each config once. `--enable_platform_specific_config` adds the host OS's config, per OS. `import`/`try-import`
of workspace files are followed; `startup` options are ignored.

A command is rewritten with these options inline plus `--ignore_all_rc_files`, so its options are read as its own.
A command the rc files give nothing is left alone.
"""

from __future__ import annotations

import posixpath
from collections.abc import Iterator, Mapping, Sequence
from pathlib import PurePosixPath

from emptyproof.build_systems.bazel.build import WORKSPACE_FILES, bazel_command
from emptyproof.core import Context
from emptyproof.facts import Command, Origin, PartlyRead, resolved
from emptyproof.facts.arguments import option_values
from emptyproof.facts.conditions import only
from emptyproof.facts.expansion import CommandExpander, Expansion, Invocation, Only
from emptyproof.facts.settings import SettingsReader
from emptyproof.facts.shell import ShellSyntaxError, command_line, split_words
from emptyproof.includes import Chain, Refused, follow
from emptyproof.limits import BAZELRC_IMPORTS
from emptyproof.parsing import Span

IGNORE_RC_FILES = "--ignore_all_rc_files"
_PARENTS = {"test": "build", "run": "build", "coverage": "test", "cquery": "build", "aquery": "build"}
# Platform -> the config `--enable_platform_specific_config` brings.
_PLATFORM_CONFIGS = {"linux": "linux", "macos": "macos", "windows": "windows"}
_PLATFORM_SPECIFIC = "--enable_platform_specific_config"
_NO_PLATFORM_SPECIFIC = "--noenable_platform_specific_config"

type _Sections = dict[str, list[str]]


def _workspace(context: Context, directory: str | None) -> str:
    """The nearest directory up from `directory` with a MODULE.bazel or WORKSPACE file, else `directory`."""
    current = PurePosixPath((directory or ".").strip("/") or ".")
    for candidate in (current, *current.parents):
        if any(context.project.exists(str(candidate / name)) for name in WORKSPACE_FILES):
            return str(candidate)
    return str(current)


def _lines(text: str) -> Iterator[tuple[int, str]]:
    """The logical lines of an rc file, each with the number of its first line: a line ending in `\\` goes on to the
    next."""
    pending = ""
    for number, line in enumerate(text.splitlines(), 1):
        if not pending:
            first = number
        if line.endswith("\\"):
            pending += line[:-1] + " "
            continue
        yield first, pending + line
        pending = ""
    if pending:
        yield first, pending


def _skipped(path: str, text: str) -> Iterator[PartlyRead]:
    """Each line of an rc file that does not split into words: bazel's options there are not read (#853)."""
    for number, line in _lines(text):
        try:
            split_words(line, comments=True)
        except ShellSyntaxError as error:
            reason = f"a line that does not split into words is skipped: {error}"
            yield PartlyRead(origin=Origin(path=path, span=Span(number)), subject=f"the file {path}", reason=reason)


BAZELRC_FILES = SettingsReader(name=".bazelrc", files=(".bazelrc", "*.bazelrc"), read=_skipped)


def _read(context: Context, path: str, workspace: str, sections: _Sections, chain: Chain) -> None:
    """The sections of the rc file `path`, and of those it imports, added to `sections` as bazel reads them."""
    for _number, line in _lines(context.project.read_text(path)):
        try:
            words = split_words(line, comments=True)
        except ShellSyntaxError:  # noted by `BAZELRC_FILES`
            continue
        if not words:
            continue
        if words[0] in ("import", "try-import") and len(words) == 2:
            imported = posixpath.normpath(words[1].replace("%workspace%", workspace))
            reached = follow(chain, imported, BAZELRC_IMPORTS, context.project.exists)
            if not isinstance(reached, Refused):
                _read(context, imported, workspace, sections, reached)
        else:
            sections.setdefault(words[0], []).extend(words[1:])


def _sections(context: Context, workspace: str, named: list[str]) -> tuple[_Sections, str] | None:
    """The sections of the workspace's (and named) rc files, and the first file read; None without one."""
    paths = [
        path
        for path in (posixpath.join(workspace, ".bazelrc").removeprefix("./"), *named)
        if context.project.exists(path)
    ]
    if not paths:
        return None
    sections: _Sections = {}
    for path in paths:
        _read(context, path, workspace, sections, Chain.start(path))
    return sections, paths[0]


def _commands(subcommand: str) -> list[str]:
    """The commands whose options a command takes, in the order it takes them."""
    inherited = [subcommand]
    while inherited[-1] in _PARENTS:
        inherited.append(_PARENTS[inherited[-1]])
    return ["always", "common", *reversed(inherited)]


def _expanded(
    words: list[str], commands: list[str], sections: Mapping[str, list[str]], brought: frozenset[str]
) -> list[str]:
    """`words` with each `--config=name` replaced by the options it brings (those of each of `commands`' `:name`)."""
    found: list[str] = []
    following = iter(words)
    for given in following:
        word = f"--config={next(following, '')}" if given == "--config" else given
        if not word.startswith("--config="):
            found.append(word)
            continue
        name = word.removeprefix("--config=")
        if name not in brought:
            options = [option for command in commands for option in sections.get(f"{command}:{name}", [])]
            found += _expanded(options, commands, sections, brought | {name})
    return found


def _platform_specific(options: list[str]) -> bool:
    """Whether `--enable_platform_specific_config` is left on (the last occurrence decides)."""
    enabled = False
    for word in options:
        name, _, value = word.partition("=")
        if name == _PLATFORM_SPECIFIC:
            enabled = value.lower() not in ("false", "0", "no")
        elif name == _NO_PLATFORM_SPECIFIC:
            enabled = False
    return enabled


def _rc_files(command: Command, context: Context, startup: list[str]) -> tuple[_Sections, str] | None:
    """The sections of the rc files a command reads: its workspace's, and those its `--bazelrc=` names."""
    named = option_values(("bazel", *startup), "--bazelrc")
    paths = [posixpath.join(command.directory or ".", path).removeprefix("./") for path in named]
    return _sections(context, _workspace(context, command.directory), paths)


def _written(start: list[str], rest: tuple[str, ...], sections: _Sections, origin: Origin) -> list[Expansion] | None:
    """The command with its rc options written out, once or per platform; None when the rc files give it nothing."""
    commands = _commands(start[-1])
    options = _expanded(
        [option for name in commands for option in sections.get(name, [])], commands, sections, frozenset()
    )
    # What follows `--` is the program's arguments, never Bazel's options (#927).
    ends = rest.index("--") if "--" in rest else len(rest)
    given = _expanded(list(rest[:ends]), commands, sections, frozenset())

    def invocation(brought: Sequence[str] = ()) -> Invocation:
        words = (*start, *options, *given)
        if brought:
            words = _in_place(words, brought)
        words = (*words, *rest[ends:])
        return Invocation(argv=words, line=command_line(words), origin=origin)

    # The command line comes after the rc files: the last occurrence decides (#916), and the host's config is expanded
    # where it is (#927).
    if _platform_specific([*options, *given]):
        return [
            Only(
                invocation(_expanded([f"--config={config}"], commands, sections, frozenset())),
                only("platforms", [platform]),
            )
            for platform, config in _PLATFORM_CONFIGS.items()
        ]
    if not options and given == list(rest[:ends]):
        return None
    return [invocation()]


def _in_place(words: tuple[str, ...], brought: Sequence[str]) -> tuple[str, ...]:
    """`words` with the host's config `brought` after the `--enable_platform_specific_config` that decides it: Bazel
    expands the config there, as `--config=` would be, so a later option still wins (#927)."""
    at = max(index for index, word in enumerate(words) if word.partition("=")[0] == _PLATFORM_SPECIFIC)
    return (*words[: at + 1], *brought, *words[at + 1 :])


def _bazelrc(command: Command, context: Context) -> list[Expansion] | None:
    """A bazel command with the options of its rc files written out (see the module)."""
    argv = resolved(command)
    found = bazel_command(argv)
    if found is None:
        return None
    subcommand, rest = found
    startup = list(argv[1 : len(argv) - len(rest) - 1])
    read = None if IGNORE_RC_FILES in startup else _rc_files(command, context, startup)
    if read is None:
        return None
    sections, path = read
    return _written([argv[0], *startup, IGNORE_RC_FILES, subcommand], rest, sections, Origin(path=path))


BAZELRC = CommandExpander(name=".bazelrc options", expand=_bazelrc)


__all__ = ["BAZELRC", "BAZELRC_FILES", "IGNORE_RC_FILES"]
