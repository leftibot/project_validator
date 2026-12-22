"""Multi-language code security scanners: CodeQL, GitLab SAST, semgrep and DevSkim, each with the languages it reads."""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from fnmatch import fnmatchcase
from functools import cache
from pathlib import PurePosixPath
from typing import Any

from project_validator import policy_tables
from project_validator.core import Context
from project_validator.facts import ActionStep, CiTriggers, Command, Facts, Origin, Unknown, resolved
from project_validator.facts.arguments import starts_with
from project_validator.facts.expansion import Action, CommandExpander, Expansion, Script, action_repository, fixed_runs
from project_validator.facts.security import scanned, scanner
from project_validator.facts.shell import split_words
from project_validator.facts.tools import CODE_SCANNING, Claim, Condition, Only, Run, Tool, any_of, starts, with_option

# The marker command a GitLab template include runs as (see `project_validator.ci.gitlab`).
GITLAB_TEMPLATE = "gitlab-template"


_SAST_TEMPLATE = re.compile(r"(?:^|/)SAST(?:\.latest)?\.gitlab-ci\.yml")


# Why a scanner's run cannot fail CI (docs/rules.md section 1): it only reports.
_GITLAB_REPORTS = "it only reports: blocking a merge on its findings needs GitLab's approval policies"
_EXITS_ZERO = "it exits 0 whatever it finds"
_UNCHECKED_UPLOAD = "it only uploads SARIF, from no pull request run, so nothing checks its alerts"


def _gitlab_sast(command: Command, _facts: Facts) -> Run | None:
    """GitLab's SAST template, e.g. `Security/SAST.gitlab-ci.yml`: report-only."""
    argv = resolved(command)
    if argv[:1] == (GITLAB_TEMPLATE,) and any(map(_SAST_TEMPLATE.search, argv)):
        return scanned(advisory=_GITLAB_REPORTS)
    return None


def _analyze_uploads(step: ActionStep, table: Mapping[str, Any]) -> bool:
    return step.uses.partition("@")[0].lower() == table["analyze"] and (
        str(step.inputs.get("upload", "always")).strip().lower() not in table["analyze_keeps"]
    )


def _uploads(job: str, facts: Facts) -> bool:
    """Whether `job` uploads SARIF to GitHub code scanning (policy/code_scanning.toml)."""
    table = policy_tables.load("code_scanning")
    steps = facts.where(ActionStep, job=job)
    commands = tuple(tuple(command) for command in table["commands"])
    return any(
        step.uses.partition("@")[0].lower() in table["actions"] or _analyze_uploads(step, table) for step in steps
    ) or any(starts_with(resolved(command), *commands) is not None for command in facts.where(Command, job=job))


def _checked(job: str, facts: Facts) -> bool:
    """Whether `job`'s workflow runs on the events GitHub's code-scanning check reports on."""
    events = frozenset(policy_tables.load("code_scanning")["checked_events"])
    workflow = job.partition(":")[0]
    return any(found.origin.path == workflow and events & set(found.events) for found in facts.of(CiTriggers))


def reported(command: Command, facts: Facts) -> str:
    """Why a scanner run exiting 0 on findings cannot gate: weaker where a pull request's code-scanning check reads
    its SARIF, report-only otherwise (docs/rules.md section 1)."""
    if not _uploads(command.job, facts):
        return _EXITS_ZERO
    return CODE_SCANNING if _checked(command.job, facts) else _UNCHECKED_UPLOAD


def scans_reported(matches: Condition, *, gates: Condition = lambda _command: False) -> Claim:
    """A scanner claim: a full gate where `gates`, else judged by where its SARIF goes."""

    def claim(command: Command, facts: Facts) -> Run | None:
        if not matches(command):
            return None
        return scanned(advisory="" if gates(command) else reported(command, facts))

    return claim


# The languages each scanner reads, among those with a profile here. GitLab SAST adds sobelow's Elixir.
CODEQL_LANGUAGES = frozenset(
    {"C", "C++", "C#", "Go", "Java", "Kotlin", "JavaScript", "TypeScript", "Python", "Ruby", "Rust", "Swift"}
)
GITLAB_SAST_LANGUAGES = CODEQL_LANGUAGES | {"PHP", "Scala", "Elixir", "Objective-C"}
SEMGREP_LANGUAGES = GITLAB_SAST_LANGUAGES | {"Lua", "Julia", "OCaml", "Clojure", "Dart"}
DEVSKIM_LANGUAGES = frozenset(
    {
        "C",
        "C++",
        "C#",
        "Go",
        "Java",
        "JavaScript",
        "TypeScript",
        "Objective-C",
        "PHP",
        "Python",
        "Ruby",
        "Rust",
        "Swift",
    }
)


# CodeQL's `init` action, whose `languages` input names what its job analyses.
_INIT: str = policy_tables.load("codeql_languages")["init"]


def _names(languages: str) -> list[str]:
    """The names a `languages` input gives, split as the action splits them."""
    return [name for word in languages.split(",") if (name := word.strip())]


def _named_languages(job: str, facts: Facts) -> list[str]:
    """The names the `languages` input of `job`'s CodeQL `init` step gives."""
    steps = (step for step in facts.where(ActionStep, job=job) if action_repository(step.uses) == _INIT)
    return [name for step in steps for name in _names(step.inputs.get("languages", ""))]


def _analysed(names: Iterable[str]) -> frozenset[str]:
    """The languages the `names` of a `languages` input stand for (policy/codeql_languages.toml)."""
    known: Mapping[str, list[str]] = policy_tables.load("codeql_languages")["names"]
    return frozenset(language for name in names for language in known.get(name.lower(), ()))


def _codeql_scans(command: Command, facts: Facts) -> Run | None:
    """A CodeQL analysis, of the languages its job's `init` step names (policy/codeql_languages.toml; upstream
    #733); with none named the action detects them. A name the files do not settle leaves the others unknown."""
    run = scans_reported(starts(("codeql", "database", "analyze")))(command, facts)
    if run is None or not (names := _named_languages(command.job, facts)):
        return run
    read = _analysed(names)
    listed = f"`languages: {', '.join(names)}`"
    if any("${{" in name for name in names):
        why = f"which languages it analyses is not known: its init step names {listed}"
        return replace(run, only=Only(read, why, unknown=True))
    return replace(run, only=Only(read, f"its init step names only {listed}"))


def _codeql(read: frozenset[str]) -> Tool:
    return scanner(name="CodeQL", languages=read, how="", scans=_codeql_scans)


def _gitlab(read: frozenset[str]) -> Tool:
    return scanner(name="GitLab SAST", languages=read, how="", scans=_gitlab_sast)


def _semgrep(read: frozenset[str]) -> Tool:
    return scanner(
        name="semgrep",
        languages=read,
        how="semgrep ci",
        scans=scans_reported(
            starts(("semgrep", "ci"), ("semgrep", "scan"), ("semgrep", "--config")),
            gates=any_of(starts(("semgrep", "ci")), with_option("--error")),
        ),
    )


def _devskim(read: frozenset[str]) -> Tool:
    """DevSkim: exits 0 on findings, so it is judged by where its SARIF goes; recognised, never suggested."""
    return scanner(name="DevSkim", languages=read, how="", scans=scans_reported(starts(("devskim", "analyze"))))


_SCANNERS: tuple[tuple[frozenset[str], Callable[[frozenset[str]], Tool]], ...] = (
    (CODEQL_LANGUAGES, _codeql),
    (GITLAB_SAST_LANGUAGES, _gitlab),
    (SEMGREP_LANGUAGES, _semgrep),
    (DEVSKIM_LANGUAGES, _devskim),
)


def multi_language_scanners(languages: frozenset[str]) -> tuple[Tool, ...]:
    """The scanners that read any of `languages`, each limited to those it reads."""
    return tuple(make(read) for reads, make in _SCANNERS if (read := languages & reads))


DEVSKIM_ACTION = Action(name="microsoft/DevSkim-Action", runs=fixed_runs(("devskim", "analyze")))
CODEQL_ACTION = Action(name="github/codeql-action/analyze", runs=fixed_runs(("codeql", "database", "analyze")))
# CodeQL's autobuild: a placeholder command, followed by the names its job's `init` step gives `languages`, that the
# expander below reads as the builds it would pick (docs/rules.md).
_AUTOBUILD = "codeql-autobuild"
CODEQL_AUTOBUILD_ACTION = Action(
    name="github/codeql-action/autobuild",
    runs=lambda inputs: ((_AUTOBUILD, *_names(inputs.get(f"languages@{_INIT}", ""))),),
    after=_INIT,
)


@cache
def _autobuild_families() -> tuple[tuple[frozenset[str], tuple[tuple[str, str, str], ...]], ...]:
    """Each language family's languages, and its builds in order: (file or "", glob or "", command)."""
    return tuple(
        (
            frozenset(family["language"].split("/")),
            tuple((build.get("file", ""), build.get("glob", ""), build["run"]) for build in family["builds"]),
        )
        for family in policy_tables.load("codeql_autobuild")["families"]
    )


def _project_languages(context: Context) -> frozenset[str]:
    """The languages of the project's files, which CodeQL analyses when its `init` step names none."""
    from project_validator.facts.structure import source_languages  # structure reads the profiles

    language = source_languages()
    return frozenset(found for path in context.project.files() if (found := language(path)) is not None)


def _built(
    languages: frozenset[str], builds: Iterable[tuple[str, str, str]], command: Command, context: Context
) -> Script | Unknown:
    """The first of a language family's `builds` that is where the step runs (the root, or its `working-directory`),
    as the command that runs it; with none there, an unknown in `languages`, those of the family the job analyses
    (upstream #754)."""
    origin = Origin(path=command.origin.path, at=command.origin.at)
    folder = PurePosixPath(command.directory or ".")
    here = [path.name for path in map(PurePosixPath, context.project.files()) if path.parent == folder]
    for file, glob, run in builds:
        if any(fnmatchcase(name, file or glob) for name in here):
            return Script(text=run, origin=origin, inline=True)  # it runs where the step does
    where = f"in {folder}/" if command.directory else "at the root"
    looked_for = ", ".join(file or glob for file, glob, _ in builds)
    why = f"what it builds is not known: none of the builds CodeQL looks for is {where} ({looked_for})"
    return Unknown(origin=origin, subject="CodeQL's autobuild", reason=why, languages=languages)


def _autobuild(command: Command, context: Context) -> Iterable[Expansion] | None:
    """The build CodeQL's autobuild picks for each compiled language family its job analyses (`_built`): the
    languages its `init` step names (the words after the placeholder), else the project's (upstream #747). None for
    interpreted languages."""
    if command.argv[:1] != (_AUTOBUILD,):
        return None
    names = command.argv[1:]
    if any("${{" in name for name in names):
        origin = Origin(path=command.origin.path, at=command.origin.at)
        why = f"which languages it builds is not known: its init step names `languages: {', '.join(names)}`"
        return (Unknown(origin=origin, subject="CodeQL's autobuild", reason=why),)
    analysed = _analysed(names) if names else _project_languages(context)
    families = ((languages & analysed, builds) for languages, builds in _autobuild_families())
    return tuple(
        dict.fromkeys(_built(languages, builds, command, context) for languages, builds in families if languages)
    )


CODEQL_AUTOBUILD = CommandExpander(name="CodeQL autobuild", expand=_autobuild)
SEMGREP_ACTIONS = tuple(
    Action(name=name, runs=lambda inputs: (("semgrep", "ci", *split_words(inputs.get("config", ""))),))
    for name in ("returntocorp/semgrep-action", "semgrep/semgrep-action")
)
