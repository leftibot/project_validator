"""Shell strict mode in a Dockerfile's `RUN`s (docs/rules.md, Dockerfiles): a `RUN` runs `/bin/sh -c` (or the `SHELL`
set before it), which goes on after a failing command. Each `RUN` must stop on the first failure (`set -e`, the shell's
`-e`, or one command or an `&&` chain). A pipe without pipefail is left to the linter CI runs (hadolint's DL4006)."""

from __future__ import annotations

import re
from collections.abc import Iterator

from emptyproof.core import Context
from emptyproof.ecosystems.docker import DOCKERFILE
from emptyproof.ecosystems.docker.dockerfile import Instruction, instructions
from emptyproof.ecosystems.docker.files import dockerfiles
from emptyproof.ecosystems.shell.strict import StrictMode
from emptyproof.facts import Fact, Origin
from emptyproof.facts.exit_status import POSIX, Shell, masked, shell_of
from emptyproof.facts.manifests import read_json
from emptyproof.facts.settings import SettingsReader
from emptyproof.facts.shell import ShellCommand, split_script

_HEREDOC_ALONE = re.compile(r"<<-?(?P<quote>['\"]?)(?P<delimiter>\w+)(?P=quote)")
# How `masked` says a command's failure is lost for want of each part of strict mode.
_GOES_ON = "followed by other commands without set -e"


def _shell(instruction: Instruction) -> Shell | None:
    """The shell a `SHELL ["/bin/bash", "-o", "pipefail", "-c"]` sets; None for one not POSIX (PowerShell)."""
    words = read_json(instruction.arguments)
    return shell_of(" ".join(map(str, words))) if isinstance(words, list) and words else None


def _script(instruction: Instruction) -> str:
    """What a `RUN` runs: its line, or its here-document when the line is only that (`RUN <<EOF`). An exec-form
    `RUN ["…"]` reads as one command, which stops on its failure."""
    alone = _HEREDOC_ALONE.fullmatch(instruction.arguments.strip())
    if alone and instruction.heredocs and alone["delimiter"] == instruction.heredocs[0].delimiter:
        return instruction.heredocs[0].body
    return instruction.arguments


def _goes_on(script: str, shell: Shell) -> bool:
    """Whether `script`, run by `shell`, goes on after a failing command."""
    commands = [found for found in split_script(script) if isinstance(found, ShellCommand)]
    return _GOES_ON in masked(commands, shell)


def lacking(text: str) -> list[int]:
    """The lines of the Dockerfile's `RUN`s that go on after a failing command."""
    shell: Shell | None = None  # each FROM sets it; a Dockerfile starts with one
    found: list[int] = []
    for instruction in instructions(text):
        if instruction.keyword == "FROM":
            shell = POSIX
        elif instruction.keyword == "SHELL":
            shell = _shell(instruction)
        elif instruction.keyword == "RUN" and shell is not None and _goes_on(_script(instruction), shell):
            found.append(instruction.line)
    return found


def _runs(lines: list[int]) -> str:
    return f"RUN on line{'s' * (len(lines) > 1)} {', '.join(map(str, lines))}"


def _read(context: Context) -> Iterator[Fact]:
    """Each Dockerfile, in configuration folders too (`.devcontainer/Dockerfile`), as the shells' scripts are read."""
    for path in dockerfiles(context):
        found = lacking(context.project.read_text(path))
        lacks = f"set -e ({_runs(found)})" if found else ""
        yield StrictMode(origin=Origin(path=path), language=DOCKERFILE, lacks=lacks)


DOCKERFILE_STRICT_MODE_READER = SettingsReader(name="Dockerfile strict mode", files=(), read_project=_read)


__all__ = ["DOCKERFILE_STRICT_MODE_READER", "lacking"]
