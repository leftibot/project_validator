"""Runners of other commands: `docker run` and `podman run`, and Earthly targets (upstream #264).

A container's command is marked `CONTAINER`: absolute directories it moves to are the container's (upstream #482).
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator

from emptyproof.core import Context
from emptyproof.facts import Command, Origin, Unknown, resolved
from emptyproof.facts.expansion import (
    CONTAINER,
    CommandExpander,
    Expansion,
    Invocation,
    Launched,
    Script,
    joined,
)
from emptyproof.facts.shell import command_line, split_words

# `docker run` options that take a value, as the next word unless written `--name=value`.
_WITH_VALUE = frozenset(
    {
        *("-v", "--volume", "-e", "--env", "--env-file", "-w", "--workdir", "--name", "-p", "--publish"),
        *("--entrypoint", "--network", "--net", "-u", "--user", "--platform", "--mount", "-l", "--label"),
        *("--cpus", "-m", "--memory", "--add-host", "--device", "--gpus", "-h", "--hostname", "--ulimit"),
        *("--cap-add", "--cap-drop", "--security-opt", "--tmpfs", "--shm-size", "--pull", "--ipc", "--pid"),
        *("--runtime", "--restart", "--log-driver", "--log-opt", "--cidfile", "--group-add", "--expose"),
    }
)
_ENGINES = frozenset({"docker", "podman"})
# Short options whose value may follow them in a group (`-itv "$PWD":/code`).
_SHORT_WITH_VALUE = frozenset(option[1] for option in _WITH_VALUE if len(option) == 2)
# A mount whose source is the project: the checkout's path however written.
_PROJECT_SOURCE = re.compile(
    r"^(?:\.|\./?|\$\{?(?:GITHUB_WORKSPACE|PWD|CI_PROJECT_DIR|BUILD_SOURCESDIRECTORY)\}?|\$\{\{\s*github\.workspace\s*\}\}"
    r"|\$\(pwd\)|`pwd`)(?:/[^:,]*)?$"
)


def _takes_value(option: str) -> bool:
    if option in _WITH_VALUE:
        return True
    return not option.startswith("--") and "=" not in option and option[-1] in _SHORT_WITH_VALUE


def _mounts_project(option: str, value: str) -> bool:
    """Whether `-v SOURCE:TARGET` or `--mount type=bind,source=SOURCE,...` mounts the project."""
    if option in ("-v", "--volume"):
        return bool(_PROJECT_SOURCE.match(value.split(":", 1)[0]))
    if option == "--mount":
        fields = dict(field.partition("=")[::2] for field in value.split(","))
        return bool(_PROJECT_SOURCE.match(fields.get("source", fields.get("src", ""))))
    return False


def _options(words: tuple[str, ...]) -> tuple[int, str | None, dict[str, str], bool]:
    """Where a `docker run`'s options end (at its image), its `--entrypoint`, the variables `-e NAME=VALUE` sets, and
    whether it mounts the project."""
    index, entrypoint, env, mounted = 0, None, {}, False
    while index < len(words) and words[index].startswith("-"):
        option, value = words[index].partition("=")[0], words[index + 1] if index + 1 < len(words) else ""
        if "=" in words[index] and option.startswith("--"):
            value = words[index].partition("=")[2]
        if option == "--entrypoint":
            entrypoint = value
        elif option in ("-e", "--env") and "=" in value:
            name, _, setting = value.partition("=")
            env[name] = setting
        mounted = mounted or _mounts_project(option, value)
        index += 2 if _takes_value(words[index]) else 1
    return index, entrypoint, env, mounted


def _docker_run(command: Command, _context: Context) -> list[Expansion] | None:
    """The command `docker run` runs: `--entrypoint` plus the words after the image, or those words alone.

    No words, or only options for the image's program, run the image's own command: on the project mounted, that is
    outside code (docs/rules.md section 1), unknown; otherwise nothing to read.
    """
    argv = resolved(command)
    if len(argv) < 2 or argv[0] not in _ENGINES or argv[1] != "run":
        return None
    words = argv[2:]
    index, entrypoint, env, mounted = _options(words)
    end = index + 1
    while end < len(words) and words[index].startswith("${{") and "}}" not in words[end - 1]:
        end += 1  # an image an expression names, split at its spaces
    rest = words[end:]
    inner = (entrypoint, *rest) if entrypoint is not None else rest if rest[:1] and not rest[0].startswith("-") else ()
    contained = {**env, CONTAINER: argv[0]}
    if index >= len(words):
        return None
    if inner:
        return [Launched(argv=inner, env=contained)]
    if mounted:
        image = " ".join(words[index:end])
        reason = "it runs the image's own command on the project, outside code that is not read"
        return [Unknown(origin=command.origin, subject=f"the container image {image}", reason=reason)]
    return None


# An Earthfile target: its name at the start of a line, then indented commands.
_TARGET = re.compile(r"^(?P<name>[A-Za-z][\w.-]*):\s*$")
_RUN_OPTIONS = re.compile(r"^(?:--[\w-]+(?:=\S+)?\s+)*")


def _target_lines(text: str, target: str) -> list[str] | None:
    """The commands of `target` in an Earthfile, continuations joined; None without the target."""
    lines = text.replace("\\\n", " ").splitlines()
    for index, line in enumerate(lines):
        if (match := _TARGET.match(line)) is not None and match["name"] == target:
            body = []
            for following in lines[index + 1 :]:
                if following.strip() and not following[:1].isspace():
                    break
                body.append(following.strip())
            return [found for found in body if found and not found.startswith("#")]
    return None


def _run_text(arguments: str) -> str:
    """The shell text of a RUN, without its options, from shell or exec form."""
    arguments = _RUN_OPTIONS.sub("", arguments)
    if arguments.startswith("["):
        try:
            words = json.loads(arguments)
        except json.JSONDecodeError:
            return arguments
        return command_line(map(str, words)) if isinstance(words, list) else arguments
    return arguments


def _earthfile_expansions(path: str, target: str, lines: list[str]) -> Iterator[Expansion]:
    for number, line in enumerate(lines):
        keyword, _, arguments = line.partition(" ")
        origin = Origin(path=path, at=(target, number))
        if keyword == "RUN":
            yield Script(text=_run_text(arguments.strip()), origin=origin)
        elif keyword == "BUILD" and arguments.strip():
            reference = split_words(arguments)[-1]
            yield Invocation(argv=("earthly", reference), line=line, origin=origin)


def _earthly(command: Command, context: Context) -> list[Expansion] | None:
    """`earthly +target`: the target's RUN commands and the targets it BUILDs; remote or undefined ones are unknown."""
    argv = resolved(command)
    if argv[:1] != ("earthly",):
        return None
    targets = [word for word in argv[1:] if "+" in word and not word.startswith("-")]
    if not targets:
        return [Unknown(origin=command.origin, subject=f"the command {command.line!r}", reason="it names no target")]
    directory, _, target = targets[0].rpartition("+")
    subject = f"the Earthly target {targets[0]}"
    if directory and not directory.startswith((".", "/")):
        return [Unknown(origin=command.origin, subject=subject, reason="Earthfiles of other repositories are not read")]
    path = joined(joined(command.directory, directory) if directory else command.directory, "Earthfile")
    if not context.project.exists(path):
        return [Unknown(origin=command.origin, subject=subject, reason="there is no Earthfile")]
    lines = _target_lines(context.project.read_text(path), target)
    if lines is None:
        return [Unknown(origin=command.origin, subject=subject, reason=f"the Earthfile defines no target {target}")]
    return list(_earthfile_expansions(path, target, lines))


DOCKER_RUN = CommandExpander(name="docker run", expand=_docker_run, anywhere=True)
EARTHLY = CommandExpander(name="earthly", expand=_earthly)
