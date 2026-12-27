"""One analysis of a project: what was detected, each check's result and the score.

Every view renders an `Analysis`, so they all agree. `analyse` reports its progress to the context's observers.
"""

from __future__ import annotations

import contextlib
import re
import subprocess
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath

from project_validator import __version__
from project_validator.about import Detail, about
from project_validator.about.discovery import discovery
from project_validator.core import Check, Context, ExtractionError, Observer, Progress
from project_validator.ecosystems import formats
from project_validator.facts import Facts
from project_validator.facts.auxiliary import NamedCode, Selectors, selectors
from project_validator.facts.roles import AUXILIARY, AUXILIARY_UNITS
from project_validator.facts.structure import SourceFile
from project_validator.named import FILE_NAME
from project_validator.notes import Note, notes_of
from project_validator.project_map import ProjectStructure
from project_validator.runner import Report, run_checks
from project_validator.score import Score, score, sizes, turned_down, unit_sizes
from project_validator.strength import causes, strengths, turned_off

# How many directories a role summary names.
ROLE_DIRECTORIES = 5


@dataclass(frozen=True, slots=True, kw_only=True)
class Stage:
    """An extraction stage: how long it took and how many facts it found."""

    name: str
    seconds: float
    found: int

    def as_dict(self) -> dict[str, object]:
        return {"name": self.name, "seconds": round(self.seconds, 4), "found": self.found}


@dataclass(frozen=True, slots=True, kw_only=True)
class RoleSummary:
    """The project's sources in one role: top directories, file count, languages, whether it is all auxiliary, and
    what makes it or a part of it so (`named`: tests are; the repository file or `--auxiliary` names it). `part`: the
    names of a named part; `unnamed`: the top directories no name reaches; `kept`: named code the failsafe keeps
    product."""

    role: str
    directories: tuple[str, ...]
    files: int
    languages: tuple[str, ...]
    auxiliary: bool = False
    named: str = ""
    part: tuple[str, ...] = ()
    unnamed: tuple[str, ...] | None = None  # None: all of `directories`
    kept: bool = False

    @property
    def suggestion(self) -> str | None:
        """The repository file's entry that would judge this code as auxiliary, when it could be and is not yet
        (docs/rules.md section 3)."""
        unnamed = self.directories if self.unnamed is None else self.unnamed
        if self.role not in AUXILIARY or self.auxiliary or not unnamed:
            return None
        named = ", ".join(f'"{directory}"' for directory in unnamed)
        return f"naming {named} under [auxiliary] in {FILE_NAME}"

    def as_dict(self) -> dict[str, object]:
        return {
            "role": self.role,
            "directories": list(self.directories),
            "files": self.files,
            "languages": list(self.languages),
            "auxiliary": self.auxiliary,
            "named": self.named,
            "part": list(self.part),
            "kept": self.kept,
            "suggestion": self.suggestion,
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class Git:
    """The checkout the project is in, if any: its commit, and where its files can be seen on the web."""

    commit: str | None = None
    branch: str | None = None
    web: str | None = None

    @property
    def repository(self) -> str | None:
        """The repository's name on its host (`DaveGamble/cJSON`), when its web address is known."""
        return self.web.split("/", 3)[3] if self.web else None

    def as_dict(self) -> dict[str, object]:
        return {"commit": self.commit, "branch": self.branch, "web": self.web}


@dataclass(frozen=True, slots=True, kw_only=True)
class Analysis:
    project: Path
    validator: str
    options: dict[str, object]
    structure: ProjectStructure | None
    facts: Facts
    reports: tuple[Report, ...]
    score: Score | None
    stages: tuple[Stage, ...]
    roles: tuple[RoleSummary, ...]
    seconds: float
    git: Git = field(default_factory=Git)
    error: ExtractionError | None = None
    # The paths git ignores, left out of the project (see `Project.ignored`).
    ignored: tuple[str, ...] = ()
    # What is shown of the project without being judged (upstream #412).
    about: tuple[Detail, ...] = ()

    @property
    def name(self) -> str:
        return self.project.name

    @property
    def notes(self) -> tuple[Note, ...]:
        """What changes no status and no score (#686): the checks' notes, then what the project could also use."""
        return notes_of(self.reports, discovery(self.facts) if self.error is None else ())

    @property
    def display_name(self) -> str:
        """The project's title: its repository name (`DaveGamble/cJSON`) when known, else its directory name."""
        return self.git.repository or self.name

    def as_dict(self) -> dict[str, object]:
        from project_validator.cli import report_dicts  # the results as --format json prints them

        return {
            "project": {"name": self.name, "path": str(self.project)},
            "validator": self.validator,
            "options": self.options,
            "seconds": round(self.seconds, 3),
            "git": self.git.as_dict(),
            "stages": [stage.as_dict() for stage in self.stages],
            "structure": self.structure.as_dict() if self.structure is not None else None,
            "roles": [role.as_dict() for role in self.roles],
            "results": report_dicts(list(self.reports)),
            "score": self.score.as_dict() if self.score is not None else None,
            "about": [detail.as_dict() for detail in self.about],
        }


def _top(path: str) -> str:
    parts = PurePosixPath(path).parts
    return parts[0] if len(parts) > 1 else "."


def roles(facts: Facts, chosen: Selectors, listed: Iterable[str] = ()) -> tuple[RoleSummary, ...]:
    """The project's code (not data files) by role, product first; a role is auxiliary when every file of it is, by
    the names `chosen` resolves, among them the repository file's `listed` paths (#714)."""
    by_role: dict[str, list[SourceFile]] = {}
    known = formats()
    for source in facts.of(SourceFile):
        if (source.language is not None and source.language not in known) or source.vendored:
            by_role.setdefault(source.role, []).append(source)
    # Product first, then by name, which puts vendored last (tests/test_analysis.py pins the order).
    order = sorted(by_role, key=lambda role: (role != "product", role))
    return tuple(_summary(role, by_role[role], chosen, frozenset(listed)) for role in order)


def _summary(role: str, sources: list[SourceFile], chosen: Selectors, listed: frozenset[str]) -> RoleSummary:
    """One role's summary; tests are auxiliary, other code by the names matching each file (#714)."""
    found = RoleSummary(
        role=role,
        directories=tuple(dict.fromkeys(_top(source.path) for source in sources))[:ROLE_DIRECTORIES],
        files=len(sources),
        languages=tuple(sorted({source.language for source in sources if source.language})),
    )
    if role in AUXILIARY_UNITS:
        return replace(found, auxiliary=True, named="tests are, automatically")
    given, product, unnamed = _parts(sources, chosen)
    return replace(
        found,
        auxiliary=bool(given) and not product,
        named=_why(given, listed) if given else "",
        part=tuple(sorted(given)) if product else (),
        unnamed=tuple(dict.fromkeys(_top(source.path) for source in unnamed))[:ROLE_DIRECTORIES],
        kept=len(unnamed) < len(product),
    )


def _parts(sources: list[SourceFile], chosen: Selectors) -> tuple[set[str], list[SourceFile], list[SourceFile]]:
    """The names making some of `sources` auxiliary, the product's sources, and those of them no name reaches (the
    rest are named, but the failsafe keeps them product: `matching` gives no name where `named` does)."""
    names = {source.path: chosen.matching(source.path, source.language) for source in sources}
    product = [source for source in sources if not names[source.path]]
    unnamed = [source for source in product if not chosen.named(source.path, source.language)]
    return {name for name in names.values() if name}, product, unnamed


def _why(names: set[str], listed: frozenset[str]) -> str:
    """What names code auxiliary: the repository file, `--primary` (code outside it) or `--auxiliary`."""
    if names <= listed:
        return f"{FILE_NAME} names it"
    return next((name for name in sorted(names) if name.startswith("outside ")), "--auxiliary names it")


def _git(directory: Path, *arguments: str) -> str | None:
    try:
        found = subprocess.run(  # noqa: S603 - git, with the validator's own arguments
            ["git", "-C", str(directory), *arguments],  # noqa: S607 - git from PATH, as the user runs it
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return found.stdout.strip() or None if found.returncode == 0 else None


_SSH = re.compile(r"^(?:ssh://)?git@(?P<host>[^:/]+)[:/](?P<path>.+?)(?:\.git)?/?$")
_HTTPS = re.compile(r"^https?://(?:[^@/]+@)?(?P<host>[^/]+)/(?P<path>.+?)(?:\.git)?/?$")


def web_url(remote: str) -> str | None:
    """Where a git remote's files can be seen in a browser (`git@github.com:o/r.git` is https://github.com/o/r)."""
    found = _SSH.match(remote) or _HTTPS.match(remote)
    return f"https://{found['host'].lower()}/{found['path']}" if found else None


def git_of(directory: Path) -> Git:
    """The checkout `directory` is the top of, if it is one."""
    top = _git(directory, "rev-parse", "--show-toplevel")
    if top is None or Path(top).resolve() != directory.resolve():
        return Git()
    remote = _git(directory, "remote", "get-url", "origin")
    return Git(
        commit=_git(directory, "rev-parse", "HEAD"),
        branch=_git(directory, "rev-parse", "--abbrev-ref", "HEAD"),
        web=web_url(remote) if remote else None,
    )


_LINE = re.compile(r"^(?P<path>[^:]+):(?P<line>\d+)$")


def file_url(git: Git, origin: str) -> str | None:
    """Where a fact's origin (`src/a.py`, `src/a.py:3`) can be seen on the web, at the commit analysed."""
    if git.web is None or git.commit is None or not origin or origin == ".":
        return None
    path, line = origin, None
    if found := _LINE.match(origin):
        path, line = found["path"], found["line"]
    path = path.split(":", 1)[0]
    return f"{git.web}/blob/{git.commit}/{path}{f'#L{line}' if line else ''}"


def folder_url(git: Git, directory: str) -> str | None:
    """Where a folder of the project ("." for the root) can be seen on the web, at the commit analysed."""
    if git.web is None or git.commit is None:
        return None
    tree = f"{git.web}/tree/{git.commit}"
    return tree if directory == "." else f"{tree}/{directory}"


def _options(context: Context) -> dict[str, object]:
    options = context.options
    return {
        "allow_unknown": options.allow_unknown,
        "allow_official_tags": options.allow_official_tags,
        "max_file_size": options.max_file_size,
        "exclude": sorted(map(str, context.project.excluded)),
        "auxiliary": list(context.project.auxiliary),
    }


def analyse(
    context: Context,
    checks: Sequence[Check],
    *,
    scored: bool = True,
    progress: Observer | None = None,
) -> Analysis:
    """Extract the facts, run `checks` and score unless `scored` is false, reporting to `progress` and the observers."""
    stages: list[Stage] = []
    context.observe(lambda event: _record(event, stages))
    if progress is not None:
        context.observe(progress)
    started = time.perf_counter()
    with contextlib.suppress(ExtractionError):
        _ = context.facts  # first, so stages report before checks; a failure is kept for the checks
    reports = tuple(run_checks(checks, context))
    return _finished(context, reports, tuple(stages), scored=scored, started=started)


def _finished(
    context: Context,
    reports: tuple[Report, ...],
    stages: tuple[Stage, ...],
    *,
    scored: bool,
    started: float,
) -> Analysis:
    """The analysis of a run, scored unless `scored` is false."""
    error = context.extraction_error
    facts = Facts(()) if error is not None else context.facts
    if error is None:
        reports = turned_down(reports, strengths(facts))
    return Analysis(
        project=context.project.root,
        validator=__version__,
        options=_options(context),
        structure=None if error is not None else context.structure,
        facts=facts,
        reports=reports,
        score=_score(reports, facts) if scored and error is None else None,
        stages=stages,
        # No facts after an extraction error: no roles.
        roles=roles(facts, selectors(facts), context.project.named.auxiliary),
        seconds=time.perf_counter() - started,
        git=git_of(context.project.root),
        error=error,
        ignored=context.project.ignored(),
        about=about(context) if error is None else (),
    )


def _score(reports: Sequence[Report], facts: Facts) -> Score:
    found = score(reports, sizes(facts), strengths(facts), turned_off(facts), causes(facts), units=unit_sizes(facts))
    return replace(found, scope={key: value for code in facts.of(NamedCode) for key, value in code.scope().items()})


def from_reports(context: Context, reports: Sequence[Report]) -> Analysis:
    """The analysis of reports already run on `context`, without stages."""
    return _finished(context, tuple(reports), (), scored=True, started=time.perf_counter())


def _record(event: Progress, stages: list[Stage]) -> None:
    if event.kind == "stage" and event.done:
        stages.append(Stage(name=event.name, seconds=event.seconds, found=event.found))


__all__ = [
    "Analysis",
    "Git",
    "Progress",
    "RoleSummary",
    "Stage",
    "analyse",
    "file_url",
    "from_reports",
    "git_of",
    "roles",
    "web_url",
]
