"""The build output questions, per language: do all the project's ignore files ignore its build outputs, and is none
committed?

Both are answered for the whole project (unit "."): ignore files live at the root, and an output committed anywhere
counts. Build outputs come from the project's build systems and the language itself (see `outputs_of`).
"""

from __future__ import annotations

import posixpath
from dataclasses import dataclass

from project_validator.facts import ConfigurationFile, Facts
from project_validator.facts.outputs import (
    BuildOutput,
    CommittedOutput,
    EmptyIgnoreFile,
    IgnoreEntry,
    known_build_outputs,
    outputs_of,
)
from project_validator.facts.paths import directory_of
from project_validator.facts.repository import RepositoryFiles
from project_validator.facts.structure import BuildFile, SourceFile, Unit
from project_validator.facts.testing import TestFile
from project_validator.facts.tools import owner, within
from project_validator.questions import EVERY_KIND, Answer, LanguageAnswers, Question, answer_dict
from project_validator.tools.version_control import IGNORE_FILES


@dataclass(frozen=True, slots=True, kw_only=True)
class OutputIgnored:
    """For build output `name`: each ignore file's entry that ignores it, or None."""

    name: str
    hint: str
    entries: tuple[tuple[str, str | None], ...]

    def unignored(self) -> tuple[str, ...]:
        return tuple(path for path, entry in self.entries if entry is None)


@dataclass(frozen=True, slots=True, kw_only=True)
class IgnoreAnswer:
    """Whether every ignore file ignores every build output of `language`; impossible when it has none."""

    language: str
    unit: str = "."
    answer: Answer
    outputs: tuple[OutputIgnored, ...] = ()

    def as_dict(self) -> dict[str, object]:
        return answer_dict(self, self.answer, outputs={output.name: dict(output.entries) for output in self.outputs})


@dataclass(frozen=True, slots=True, kw_only=True)
class CommittedAnswer:
    """Whether no build output of `language` is committed (`committed` lists those that are; `inside` of the `tracked`
    files lie in them)."""

    language: str
    unit: str = "."
    answer: Answer
    committed: tuple[str, ...] = ()
    tracked: int = 0
    inside: int = 0

    def as_dict(self) -> dict[str, object]:
        return answer_dict(self, self.answer, committed=list(self.committed), tracked=self.tracked, inside=self.inside)


def ignore_files(facts: Facts) -> tuple[str, ...]:
    """The project's root ignore files, except those with no patterns."""
    read = {fact.path for fact in facts.of(ConfigurationFile)} - set(empty_ignore_files(facts))
    return tuple(path for path in IGNORE_FILES if path in read)


def empty_ignore_files(facts: Facts) -> tuple[str, ...]:
    """The root ignore files that hold only comments and blank lines (upstream #480)."""
    empty = {fact.origin.path for fact in facts.of(EmptyIgnoreFile)}
    return tuple(path for path in IGNORE_FILES if path in empty)


def _outputs(language: str, facts: Facts) -> tuple[BuildOutput, ...]:
    build_systems = frozenset(fact.build_system for fact in facts.of(BuildFile))
    return outputs_of(language, build_systems, known_build_outputs())


def _units_writing(output: BuildOutput, language: str, facts: Facts) -> tuple[str, ...]:
    """The units that write `output`: those built with one of its build systems (Gradle's build/ is not beside a Maven
    project), else those with `language`."""
    units = facts.of(Unit)
    if output.build_systems:
        built = [unit.directory for unit in units if output.build_systems & set(unit.build_systems)]
    else:
        built = [unit.directory for unit in units if language in unit.languages or language in unit.formats]
    return tuple(built) or (".",)


def _own_directories(language: str, facts: Facts) -> tuple[str, ...]:
    """The directories of `language`'s files (for a format, the files its tools are recognised by: a site's conf.py)."""
    files = (
        *(source.path for source in facts.of(SourceFile) if source.language == language),
        *(test.origin.path for test in facts.of(TestFile) if test.language == language),
    )
    return tuple(sorted({directory_of(path) for path in files}))


def _written_at(language: str, facts: Facts, output: BuildOutput) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Where `output` is written: in the units that write it and, for a format, beside its own files (Sphinx's _build
    next to conf.py)."""
    units, own = _units_writing(output, language, facts), _own_directories(language, facts)
    if any(language in unit.formats for unit in facts.of(Unit)):
        units = tuple(dict.fromkeys((*units, *own)))
    return units, own


def _below(paths: tuple[str, ...], directory: str) -> tuple[str, ...]:
    """`paths` that are `directory` or below it, relative to it."""
    if directory == ".":
        return paths
    return tuple(posixpath.relpath(path, directory) for path in paths if within(path, directory))


def _ignored(output: BuildOutput, facts: Facts, files: tuple[str, ...], language: str = "") -> OutputIgnored:
    """For each root ignore file, the entry that ignores `output`: its own, or one from a same-named file in a
    directory the output is written below (a unit's .gitignore)."""
    units, sources = _written_at(language, facts, output)

    def ignores(fact: IgnoreEntry, name: str) -> bool:
        # The root file applies at the root wherever it lives (`.fossil-settings/ignore-glob`); a nested one with a
        # root file's name (`docs/.gitignore`) applies in its directory.
        if fact.origin.path == name:
            directory = "."
        elif "/" not in name and posixpath.basename(fact.origin.path) == name:
            directory = posixpath.dirname(fact.origin.path)
        else:
            return False
        return output.ignored_by(fact, _below(units, directory), _below(sources, directory)) and (
            directory == "." or bool(_below(units, directory) or _below(sources, directory))
        )

    def entry(path: str) -> str | None:
        found = next((fact for fact in facts.of(IgnoreEntry) if ignores(fact, path)), None)
        if found is None:
            return None
        return found.written if found.origin.path == path else f"{found.written} ({found.origin.path})"

    return OutputIgnored(name=output.name, hint=output.hint, entries=tuple((path, entry(path)) for path in files))


def ignored_outputs(language: str, facts: Facts) -> LanguageAnswers[IgnoreAnswer]:
    """Whether the project's ignore files ignore `language`'s build outputs."""
    outputs = _outputs(language, facts)
    if not outputs:
        answer = IgnoreAnswer(language=language, answer=Answer.IMPOSSIBLE)
    else:
        files = ignore_files(facts)
        found = tuple(_ignored(output, facts, files, language) for output in outputs)
        ignored = all(not output.unignored() for output in found)
        answer = IgnoreAnswer(language=language, answer=Answer.YES if ignored else Answer.NO, outputs=found)
    return LanguageAnswers(language=language, units=(answer,))


def committed_outputs(language: str, facts: Facts) -> LanguageAnswers[CommittedAnswer]:
    """Whether any of `language`'s build outputs is committed."""
    outputs = _outputs(language, facts)
    if not outputs:
        answer = CommittedAnswer(language=language, answer=Answer.IMPOSSIBLE)
    else:
        names = {output.name for output in outputs}
        units = _formats_by_unit(facts)
        committed = tuple(
            dict.fromkeys(
                fact.origin.path
                for fact in facts.of(CommittedOutput)
                if fact.output in names and language in fact.languages and _held(fact.origin.path, language, units)
            )
        )
        tracked = {path for found in facts.of(RepositoryFiles) for path in found.paths}
        answer = CommittedAnswer(
            language=language,
            answer=Answer.NO if committed else Answer.YES,
            committed=committed,
            tracked=len(tracked),
            inside=len({path for path in tracked if _inside(path, committed)}),
        )
    return LanguageAnswers(language=language, units=(answer,))


def _inside(path: str, committed: tuple[str, ...]) -> bool:
    """Whether `path` is, or lies in, a committed output (a directory ends in "/")."""
    return any(path == output or (output.endswith("/") and path.startswith(output)) for output in committed)


def _formats_by_unit(facts: Facts) -> dict[str, frozenset[str]]:
    return {unit.directory: unit.formats for unit in facts.of(Unit)}


def _held(path: str, language: str, units: dict[str, frozenset[str]]) -> bool:
    """Whether a committed directory output is `language`'s.

    A format's output counts only in a unit that has the format (a .NET project's build/ is not a Docusaurus site's
    build/ when the site is in website/). A language's output, and any file output, counts anywhere.
    """
    if not path.endswith("/") or not any(language in formats for formats in units.values()):
        return True
    return language in units.get(owner(path.rstrip("/"), list(units)), frozenset())


VCS_IGNORE_QUESTION = Question(
    name="vcs-ignore",
    description="Do the project's ignore files keep each language's build outputs out of version control?",
    answer=ignored_outputs,
    kinds=EVERY_KIND,
)
COMMITTED_ARTIFACTS_QUESTION = Question(
    name="committed-artifacts",
    description="Is no build output of each language committed?",
    answer=committed_outputs,
    kinds=EVERY_KIND,
)

__all__ = [
    "COMMITTED_ARTIFACTS_QUESTION",
    "VCS_IGNORE_QUESTION",
    "CommittedAnswer",
    "IgnoreAnswer",
    "OutputIgnored",
    "committed_outputs",
    "empty_ignore_files",
    "ignore_files",
    "ignored_outputs",
]
