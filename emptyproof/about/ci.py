"""Tools and CI: the tools CI runs, by aspect and pinned version, and the CI's events, fork runs, jobs, OSes and
architectures (upstream #412)."""

from __future__ import annotations

from collections.abc import Iterator

from emptyproof.about.detail import Detail
from emptyproof.facts import CiJob, CiTriggers, Facts
from emptyproof.facts.jobs import Job
from emptyproof.facts.local import LOCAL
from emptyproof.facts.pins import normal, pins
from emptyproof.facts.tools import ToolRun
from emptyproof.words import counted

# Aspects in display order; others follow by name.
ASPECTS = (
    "format",
    "analysis",
    "type-check",
    "test",
    "coverage",
    "mutation",
    "fuzz",
    "security",
    "audit",
    "function-length",
)
# Events that run a GitHub workflow for a pull request from a fork.
_PULL_REQUESTS = frozenset({"pull_request", "pull_request_target"})


def _order(aspect: str) -> tuple[int, str]:
    return (ASPECTS.index(aspect) if aspect in ASPECTS else len(ASPECTS), aspect)


def _versioned(tool: str, pinned: dict[str, set[str]]) -> str:
    """The tool with its pinned versions (`ruff check 0.6.9`), looked up by tool or program name. A tool run by a bundle
    (`eslint's max-lines-per-function`) gets none: the pin is the bundle's."""
    if "'s " in tool:
        return tool
    versions = pinned.get(normal(tool)) or pinned.get(normal(tool.split()[0])) or set()
    ordered = sorted(versions, key=lambda version: [int(part) if part.isdigit() else -1 for part in version.split(".")])
    return f"{tool} {' or '.join(ordered)}" if ordered else tool


def tools(facts: Facts) -> Iterator[Detail]:
    """The tools CI runs, by aspect: `format: ruff format; analysis: ruff check; test: pytest`. What only local
    automation runs (a Make target no CI command makes) is no tool of CI's (upstream #737)."""
    by_aspect: dict[str, set[str]] = {}
    pinned = pins(facts)
    for run in facts.of(ToolRun):
        for aspect in run.provides if run.job != LOCAL else ():
            by_aspect.setdefault(aspect, set()).add(_versioned(run.tool, pinned))
    if not by_aspect:
        return
    ordered = sorted(by_aspect, key=_order)
    text = "; ".join(f"{aspect}: {', '.join(sorted(by_aspect[aspect]))}" for aspect in ordered)
    data = {aspect: sorted(by_aspect[aspect]) for aspect in ordered}
    yield Detail(group="Tools", subject="CI", text=text, data=data)


def _counted(names: list[str], noun: str, plural: str = "") -> str:
    """`2 architectures (arm64, x64)`."""
    return f"{len(names)} {noun if len(names) == 1 else plural or noun + 's'} ({', '.join(names)})"


def _jobs_words(count: int, systems: list[str], architectures: list[str]) -> str:
    """`9 jobs on 3 OSes (linux, macos, windows) and 2 architectures (arm64, x64)`."""
    words = counted(count, "job")
    if systems:
        words += f" on {_counted(systems, 'OS', 'OSes')}"
    if architectures:
        words += f" and {_counted(architectures, 'architecture')}"
    return words


def ci_shape(facts: Facts) -> Iterator[Detail]:
    """The events CI runs on, whether pull requests from forks run it, and its jobs, OSes and architectures."""
    events = sorted({event for triggers in facts.of(CiTriggers) for event in triggers.events})
    forks = bool(_PULL_REQUESTS & set(events))
    jobs = facts.of(Job)
    systems = sorted({job.os for job in jobs if job.os and job.os != "unknown"})
    architectures = sorted({job.arch for job in facts.of(CiJob) if job.arch}) if systems else []
    words = []
    if events:
        words.append(f"runs on {', '.join(events)}")
        words.append(f"pull requests from forks {'run' if forks else 'do not run'} it")
    if jobs:
        words.append(_jobs_words(len(jobs), systems, architectures))
    if not words:
        return
    data = {
        "events": events,
        "forks": forks if events else None,
        "jobs": len(jobs),
        "oses": systems,
        "architectures": architectures,
    }
    yield Detail(group="CI", subject="the CI", text="; ".join(words), data=data)


__all__ = ["ASPECTS", "ci_shape", "tools"]
