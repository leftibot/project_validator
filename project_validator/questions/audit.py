"""Dependency audit question: per language and unit, does CI check dependencies for known vulnerabilities?"""

from __future__ import annotations

import posixpath
from dataclasses import dataclass

from project_validator import policy_tables
from project_validator.facts import Facts
from project_validator.facts.audit import AUDIT, RUNS
from project_validator.facts.dependencies import known_package_managers
from project_validator.facts.paths import joined
from project_validator.facts.repository import RepositoryFiles
from project_validator.questions import EVERY_KIND, Answer, Question
from project_validator.questions.dependencies import dependency_answer
from project_validator.questions.tooling import ToolAnswer, aspect_answers, extended, with_fields


@dataclass(frozen=True, slots=True, kw_only=True)
class AuditAnswer(ToolAnswer):
    """Whether CI audits the language's dependencies in the unit. `none_declared`: a tool audits the language, its
    package managers are known and the unit declares nothing for any, so there is nothing to audit (#722). `unread`:
    the managers declaring them, when no known auditor reads any (FetchContent, #734). `unlocked`: (manager, lock file,
    command writing it, a manifest) for each manager whose auditors read only a lock file not committed (Conan's).
    """

    none_declared: bool
    unread: tuple[str, ...] = ()
    unlocked: tuple[tuple[str, str, str, str], ...] = ()

    def as_dict(self) -> dict[str, object]:
        # Only where it is so, as the tool answer's other occasional fields are.
        unread = {"unread": list(self.unread)} if self.unread else {}
        unlocked = {"unlocked": [list(found) for found in self.unlocked]} if self.unlocked else {}
        none = {"none_declared": True} if self.none_declared else {}
        return {**ToolAnswer.as_dict(self), **none, **unread, **unlocked}


# Package managers no known auditor reads (`policy/audits.toml`).
_UNREAD = frozenset(policy_tables.load("audits")["unread_managers"])
# Manager -> its lock file and the command writing it, the only file its auditors read (`policy/audits.toml`).
_READ_LOCKS: dict[str, list[str]] = policy_tables.load("audits")["read_locks"]


def _unlocked(declared: tuple[tuple[str, str], ...], facts: Facts) -> tuple[tuple[str, str, str, str], ...]:
    """The managers of `declared` whose auditors read only a lock file none of their manifests has beside it."""
    tracked = frozenset().union(*(fact.paths for fact in facts.of(RepositoryFiles)))
    read = [(manager, path, _READ_LOCKS[manager]) for manager, path in declared if manager in _READ_LOCKS]
    locked = {manager for manager, path, (lock, _) in read if joined(posixpath.dirname(path), lock) in tracked}
    first = {manager: (manager, lock, command, path) for manager, path, (lock, command) in reversed(read)}
    return tuple(found for manager, found in first.items() if manager not in locked)


def audit_answer(asked: ToolAnswer, facts: Facts) -> AuditAnswer:
    """`asked`, with whether the unit declares no dependencies: not so where no tool audits the language, no package
    manager of it is known (a Dockerfile's packages), or a manifest could not be read."""
    found = dependency_answer(asked.language, facts, known_package_managers(), asked.unit, asked.auxiliary)
    possible = Answer.IMPOSSIBLE not in (asked.answer, found.answer)
    none = possible and not found.declared and not found.unknowns
    managers = found.managers()
    unread = managers if managers and not found.unknowns and not set(managers) - _UNREAD else ()
    unlocked = _unlocked(found.declared, facts)
    return with_fields(AuditAnswer, asked, none_declared=none, unread=unread, unlocked=unlocked)


# Whether CI audits a language's dependencies in each unit that has it, with whether the unit declares any.
dependency_audit = extended(aspect_answers(AUDIT, RUNS), audit_answer)

DEPENDENCY_AUDIT_QUESTION = Question(
    name="dependency-audit",
    description="Does CI check each language's dependencies in each unit against known vulnerabilities?",
    answer=dependency_audit,
    kinds=EVERY_KIND,
)

__all__ = ["DEPENDENCY_AUDIT_QUESTION", "AuditAnswer", "audit_answer", "dependency_audit"]
