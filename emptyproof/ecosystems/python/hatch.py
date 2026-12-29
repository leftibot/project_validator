"""Hatch: the scripts `hatch run [<env>:]<script>` runs, from pyproject.toml or hatch.toml. A script is a command or
a list of them; a script that names another script is not followed."""

from __future__ import annotations

from collections.abc import Iterator, Mapping

from emptyproof.core import Context
from emptyproof.facts import Command, Origin, Unknown, resolved
from emptyproof.facts.arguments import starts_with
from emptyproof.facts.expansion import CommandExpander, Expansion, Script, found_at
from emptyproof.facts.manifests import Unreadable, nested, read_toml, table_at

_FILES = ("hatch.toml", "pyproject.toml")


def _environments(path: str, text: str) -> Mapping[str, object] | Unreadable:
    """hatch.toml's `envs` or pyproject.toml's `tool.hatch.envs`."""
    document = read_toml(text)
    if isinstance(document, Unreadable):
        return document
    return table_at(document, *(("tool", "hatch") if path.endswith("pyproject.toml") else ()), "envs")


def _script(envs: Mapping[str, object], env: str, name: str) -> list[str] | None:
    found = nested(envs, env, "scripts", name)
    if isinstance(found, str):
        return [found]
    return [line for line in found if isinstance(line, str)] if isinstance(found, list) else None


def _hatch_run(command: Command, context: Context) -> Iterator[Expansion] | None:
    """The commands of the script `hatch run` names (`hatch run +py=3.12 test:cov`)."""
    argv = resolved(command)
    if not starts_with(argv, ("hatch", "run")):
        return None
    words = [word for word in argv[2:] if not word.startswith(("-", "+"))]
    if not words:
        return None
    env, _, name = words[0].rpartition(":")
    path = next((found for name_ in _FILES if (found := found_at(context, command.directory, [name_]))), None)
    envs = _environments(path, context.project.read_text(path)) if path else {}
    if isinstance(envs, Unreadable):
        return iter((envs.unknown(str(path), f"the hatch script {words[0]}"),))
    lines = _script(envs, env or "default", name)
    if lines is None:
        if not env:
            return None  # `hatch run pytest`: a program, which the runner launcher reads
        return iter(
            (
                Unknown(
                    origin=command.origin,
                    subject=f"the hatch script {words[0]}",
                    reason="no hatch configuration defines it",
                ),
            )
        )
    origin = Origin(path=str(path), at=("envs", env or "default", "scripts", name))
    return (Script(text=line, origin=origin) for line in lines)


HATCH_SCRIPTS = CommandExpander(name="hatch scripts", expand=_hatch_run)
