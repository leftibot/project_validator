"""The file-soundness question, for the whole project: which kinds of binary and asset file does it hold, and which
tools does CI (or a pre-commit hook) run that check each kind?"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import PurePosixPath

from emptyproof.facts import Facts
from emptyproof.facts.claimed import advised, claimed, running
from emptyproof.facts.repository import RepositoryFiles
from emptyproof.facts.roles import role
from emptyproof.questions import Answer, LanguageAnswers, Question, answer_dict, unread_commands
from emptyproof.tools.file_checkers import KINDS, SOUNDNESS


@dataclass(frozen=True, slots=True, kw_only=True)
class FileSoundnessAnswer:
    """`files`: the project's own files of each kind it holds; `checked`: the tools that check each kind. Yes when
    every kind is checked; unknown when one is not and an unread command may check it; impossible when the project
    holds no such file."""

    language: str = ""
    unit: str = "."
    answer: Answer
    files: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    checked: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    unknowns: tuple[str, ...] = ()
    # Tools CI runs only where they can't fail it, with why.
    advisory: tuple[tuple[str, str], ...] = ()

    def advised(self) -> tuple[tuple[str, str], ...]:
        return self.advisory

    def unchecked(self) -> tuple[str, ...]:
        return tuple(kind for kind in self.files if not self.checked.get(kind))

    def tools(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(tool for kind in self.files for tool in self.checked.get(kind, ())))

    def as_dict(self) -> dict[str, object]:
        return answer_dict(
            self,
            self.answer,
            files={kind: list(paths) for kind, paths in self.files.items()},
            checked={kind: list(tools) for kind, tools in self.checked.items()},
        )


def _files_of_kinds(facts: Facts) -> dict[str, tuple[str, ...]]:
    """The project's own (not vendored) files of each kind, in `KINDS` order."""
    tracked = sorted(path for found in facts.of(RepositoryFiles) for path in found.paths)
    found: dict[str, list[str]] = {}
    for path in tracked:
        suffix = PurePosixPath(path).suffix.lower()
        kind = next((kind for kind, suffixes in KINDS.items() if suffix in suffixes), None)
        if kind is not None and role(path) != "vendored":
            found.setdefault(kind, []).append(path)
    return {kind: tuple(found[kind]) for kind in KINDS if kind in found}


def file_soundness_answer(facts: Facts, language: str = "") -> FileSoundnessAnswer:
    files = _files_of_kinds(facts)
    if not files:
        return FileSoundnessAnswer(language=language, answer=Answer.IMPOSSIBLE)
    runs = claimed(facts, SOUNDNESS)
    checked = {kind: running(runs, kind) for kind in files}
    unknowns = () if all(checked.values()) else unread_commands(facts)
    answer = Answer.YES if all(checked.values()) else Answer.UNKNOWN if unknowns else Answer.NO
    advisory = tuple(dict.fromkeys(found for kind in files if not checked[kind] for found in advised(runs, kind)))
    return FileSoundnessAnswer(
        language=language, answer=answer, files=files, checked=checked, unknowns=unknowns, advisory=advisory
    )


def files_checked(language: str, facts: Facts) -> LanguageAnswers[FileSoundnessAnswer]:
    return LanguageAnswers(language=language, units=(file_soundness_answer(facts, language),))


FILE_SOUNDNESS_QUESTION = Question(
    name="file-soundness",
    description="Which kinds of binary and asset file does the project hold, and which tools check each in CI?",
    answer=files_checked,
)

__all__ = ["FILE_SOUNDNESS_QUESTION", "FileSoundnessAnswer", "file_soundness_answer", "files_checked"]
