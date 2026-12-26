"""Inline comments: suppression comments in the product's code for each tool CI runs (and the compilers), split by
whether the rules turned off find bugs (upstream #295), and every one with its reason, identical reasons grouped so
filler shows (docs/rules.md section 7). Non-bug lint suppressions cost no score, so they show only here."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field

from project_validator.about.detail import Detail
from project_validator.breaches import honoured
from project_validator.facts import Facts
from project_validator.facts.suppressions import Suppression, Suppressions, finding_bugs
from project_validator.facts.tools import ToolRun

# Counted without CI naming it: compilers run wherever the code is built.


def _rules(counted: Counter[str]) -> str:
    """`E501 2 times, N802, every rule`."""
    return ", ".join(
        f"{'every rule' if rule == '*' else rule}{f' {count} times' if count > 1 else ''}"
        for rule, count in counted.most_common()
    )


@dataclass
class _Tally:
    """Comments of one kind, and how often each rule is named in them."""

    comments: int = 0
    rules: Counter[str] = field(default_factory=Counter)

    def add(self, rules: tuple[str, ...]) -> None:
        self.comments += 1
        self.rules.update(rules)

    def said(self, what: str) -> list[str]:
        """`3 turn off lint rules that find no bugs (E501 2 times, N802)`, or nothing."""
        if not self.comments:
            return []
        return [f"{self.comments} {'turns' if self.comments == 1 else 'turn'} off {what} ({_rules(self.rules)})"]


def _shown(facts: Facts) -> Iterator[tuple[str, str, Suppression]]:
    """Each suppression, with the tool it silences and its file, where CI runs that tool or one obeying it, or the
    tool needs no run (a compiler's, #898)."""
    running = {run.tool for run in facts.of(ToolRun)}
    for suppressions in facts.of(Suppressions):
        for each in suppressions.found:
            if honoured(tool := suppressions.silenced(each), running):
                yield tool, suppressions.origin.path, each


def _counted(facts: Facts) -> dict[str, tuple[_Tally, _Tally]]:
    """Per tool CI runs: its non-bug lint suppressions, and its bug-finding ones."""
    found: dict[str, tuple[_Tally, _Tally]] = {}
    for tool, _path, each in _shown(facts):
        lint, bugs = found.setdefault(tool, (_Tally(), _Tally()))
        finding = finding_bugs(tool, each.rules)
        if finding:
            bugs.add(finding)
        else:
            lint.add(each.rules)
    return found


def inline_comments(facts: Facts) -> Iterator[Detail]:
    """`ruff check: 3 turn off lint rules that find no bugs (E501 2 times, N802); 1 turns off rules that find bugs
    (F401)`."""
    found = sorted(_counted(facts).items())
    if not found:
        return
    clauses = [
        f"{tool}: {'; '.join(lint.said('lint rules that find no bugs') + bugs.said('rules that find bugs'))}"
        for tool, (lint, bugs) in found
    ]
    data = {tool: {"lint": dict(lint.rules), "bugs": dict(bugs.rules)} for tool, (lint, bugs) in found}
    yield Detail(group="Tools", subject="inline comments", text="; ".join(clauses), data={"tools": data})


def _reasons(facts: Facts) -> dict[str, dict[str, list[str]]]:
    """Per tool CI runs: each reason its suppressions give ("" for none), with where, most used first."""
    found: dict[str, dict[str, list[str]]] = {}
    for tool, path, each in _shown(facts):
        found.setdefault(tool, {}).setdefault(each.reason, []).append(f"{path}:{each.line}")
    return {
        tool: dict(sorted(reasons.items(), key=lambda item: (-len(item[1]), item[0])))
        for tool, reasons in sorted(found.items())
    }


def _quoted(reason: str) -> str:
    return f'"{reason}"' if reason else "no reason"


def _places(at: list[str]) -> str:
    return f"{len(at)}: {', '.join(at)}" if len(at) > 1 else at[0]


def suppression_reasons(facts: Facts) -> Iterator[Detail]:
    """One detail per tool: every suppression by its reason, `"the C API needs it" (2: a.rs:3, b.rs:9); no reason
    (c.rs:4)`."""
    for tool, reasons in _reasons(facts).items():
        text = "; ".join(f"{_quoted(reason)} ({_places(at)})" for reason, at in reasons.items())
        yield Detail(group="Tools", subject=f"{tool} suppression reasons", text=text, data={"reasons": reasons})


__all__ = ["inline_comments", "suppression_reasons"]
