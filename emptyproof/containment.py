"""Containing unknowns (upstream #587): an unknown stays with its job and hides only the gates that job could run.

- An unknown in a workflow that cannot gate a change hides nothing (dropped where workflows are read).
- An unknown in a job hides only the languages of the ecosystems the job uses (`Job.ecosystems`, from its setup
  actions, toolchains and commands); a job that shows none may run anything, so its unknown hides every language.
- An unknown found following a job's commands (in a script it runs) is that job's (`Unknown.job`).
- An unknown that names no job (a whole unreadable workflow, a script outside CI) hides every language, as before.
"""

from __future__ import annotations

from dataclasses import replace

from emptyproof.ecosystems import registered
from emptyproof.facts import CiJob, Fact, Facts, Unknown
from emptyproof.facts.jobs import Job


def _job_key(origin: object) -> tuple[str, str] | None:
    """(workflow path, job key) of a place inside a GitHub Actions job (`jobs.<key>...`), else None."""
    path: str = getattr(origin, "path", "")
    at: tuple[object, ...] = tuple(getattr(origin, "at", ()))
    if len(at) >= 2 and at[0] == "jobs":
        return path, str(at[1])
    return None


def contain(facts: Facts) -> Facts:
    """`facts` with each job's unknowns limited to the languages it builds."""
    unknowns = facts.of(Unknown)
    if not unknowns:
        return facts
    languages_of = {ecosystem.label: ecosystem.languages for ecosystem in registered()}
    by_id, by_key = _job_ecosystems(facts)
    kept: list[Fact] = []
    for fact in facts:
        if isinstance(fact, Unknown) and fact.hides in ("jobs", "commands"):
            used = _ecosystems_of(fact, by_id, by_key)
            languages = frozenset().union(*(languages_of.get(label, frozenset()) for label in used))
            if languages and not fact.languages:
                kept.append(replace(fact, languages=languages))
                continue
        kept.append(fact)
    return Facts(tuple(kept))


def _job_ecosystems(facts: Facts) -> tuple[dict[str, frozenset[str]], dict[tuple[str, str], set[str]]]:
    """The ecosystems each job uses, by job id and by (workflow path, job key)."""
    # A job that names a compiler builds C or C++.
    by_id = {
        job.job: job.ecosystems | ({"C", "C++"} if job.compilers and not job.default_compiler else set())
        for job in facts.of(Job)
    }
    by_key: dict[tuple[str, str], set[str]] = {}
    for job in facts.of(CiJob):
        if (key := _job_key(job.origin)) is not None:
            by_key.setdefault(key, set()).update(by_id.get(job.id, ()))
    return by_id, by_key


def _ecosystems_of(
    fact: Unknown, by_id: dict[str, frozenset[str]], by_key: dict[tuple[str, str], set[str]]
) -> set[str]:
    """The ecosystems of the job an unknown is in; none when it names no job."""
    if fact.job:
        return set(by_id.get(fact.job, ()))
    key = _job_key(fact.origin)
    return by_key.get(key, set()) if key is not None else set()


__all__ = ["contain"]
