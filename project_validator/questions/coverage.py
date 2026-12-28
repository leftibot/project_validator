"""Coverage question: per language and unit, what coverage does CI report at each granularity?"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace

from project_validator.facts import ActionStep, Command, Facts, resolved
from project_validator.facts.arguments import program
from project_validator.facts.coverage import COVERAGE, Granularity, Rung, level, rung_of
from project_validator.facts.tools import AFTER_MERGE, Tool, ToolRun, known_tools
from project_validator.questions import (
    Answer,
    LanguageAnswers,
    Question,
    answer_dict,
    inert_runs,
    per_unit,
    runs_of,
    unknowns_for,
    unsettled_by,
)
from project_validator.questions.reach import Reach, reach
from project_validator.tools.coverage_services import CODECOV, CODECOV_TARGET, UPLOAD_ACTIONS, UPLOADERS


@dataclass(frozen=True, slots=True, kw_only=True)
class GranularityAnswer:
    """One granularity's answer: tools that measure, report and gate it, the highest `rung`, the `known` ways to
    measure it and the ways to gate it (`gates`: tool, how)."""

    answer: Answer
    rung: Rung | None = None
    tools: tuple[str, ...] = ()
    reported: tuple[str, ...] = ()
    gated: tuple[str, ...] = ()
    known: tuple[str, ...] = ()
    gates: tuple[tuple[str, str], ...] = ()

    def at(self, rung: Rung) -> tuple[str, ...]:
        """The tools that take the granularity to `rung`."""
        return {Rung.MEASURED: self.tools, Rung.REPORTED: self.reported, Rung.GATED: self.gated}[rung]


@dataclass(frozen=True, slots=True, kw_only=True)
class CoverageAnswer:
    """The coverage of one language in one unit ("." is the root)."""

    language: str
    unit: str = "."
    granularities: Mapping[Granularity, GranularityAnswer]
    # What was not read, for unknown answers: `subject: reason (origin)`.
    unknowns: tuple[str, ...] = ()
    # Runs with a threshold that gates nothing (`--fail-under=0`): (tool, why); see `ToolRun.ungated`.
    ungated: tuple[tuple[str, str], ...] = ()
    # Coverage tools named only in commands that check no code, with why (`InertTools`, upstream #575).
    inert: tuple[tuple[str, str], ...] = ()
    # What the runs with a threshold measure of the unit's product code, when not all of it (`--source=pkg`; rules
    # section 4).
    reach: Reach | None = None
    # Tools whose threshold is only in runs after merge, with why (`AdvisedTools`, upstream #739).
    advisory: tuple[tuple[str, str], ...] = ()
    # What the runs measure with those thresholds after merge added (as `ToolAnswer.late_reach`).
    late_reach: Reach | None = None
    # Unread settings of the tools whose runs gate coverage, when each has some (`UnreadSettings`).
    unsettled: tuple[str, ...] = ()

    def unread_settings(self) -> tuple[str, ...]:
        return self.unsettled

    def __getitem__(self, granularity: Granularity) -> GranularityAnswer:
        return self.granularities[granularity]

    def inert_tools(self) -> tuple[tuple[str, str], ...]:
        return self.inert

    def advised(self) -> tuple[tuple[str, str], ...]:
        return self.advisory

    def possible(self) -> tuple[Granularity, ...]:
        """The granularities a known tool can measure for the language, coarsest first."""
        return tuple(found for found, answer in self.granularities.items() if answer.answer is not Answer.IMPOSSIBLE)

    def tools_ran(self) -> tuple[str, ...]:
        """Every tool CI ran that reports some granularity, each once, in order."""
        return tuple(dict.fromkeys(tool for found in self.granularities.values() for tool in found.tools))

    def as_dict(self) -> dict[str, object]:
        return answer_dict(
            self,
            **{
                str(granularity): {
                    "answer": str(found.answer),
                    "rung": str(found.rung) if found.rung else None,
                    "tools": list(found.tools),
                    "reported": list(found.reported),
                    "gated": list(found.gated),
                    "known": list(found.known),
                    "gates": dict(found.gates),
                }
                for granularity, found in self.granularities.items()
            },
            unknowns=list(self.unknowns),
            **({"ungated": [list(found) for found in self.ungated]} if self.ungated else {}),
            **({"inert": [list(found) for found in self.inert]} if self.inert else {}),
            **({"advisory": dict(self.advisory)} if self.advisory else {}),
        )


type LanguageCoverage = LanguageAnswers[CoverageAnswer]


def measures_coverage(tool: Tool) -> bool:
    return COVERAGE in tool.can


def _answer(
    granularity: Granularity, runs: tuple[ToolRun, ...], known: tuple[Tool, ...], unread: bool
) -> GranularityAnswer:
    name = str(granularity)
    able = tuple(dict.fromkeys(tool.can[COVERAGE][name] for tool in known if name in tool.can[COVERAGE]))
    if not able:
        return GranularityAnswer(answer=Answer.IMPOSSIBLE)
    gated = level(granularity, Rung.GATED)
    gates = tuple((tool.name, tool.can[COVERAGE][gated]) for tool in known if gated in tool.can[COVERAGE])
    at = {
        rung: tuple(dict.fromkeys(run.tool for run in runs if level(granularity, rung) in run.provides[COVERAGE]))
        for rung in Rung
    }
    if at[Rung.MEASURED]:
        reached = max(
            (rung_of(run.provides[COVERAGE], granularity) or Rung.MEASURED for run in runs), key=lambda rung: rung.rank
        )
        return GranularityAnswer(
            answer=Answer.YES,
            rung=reached,
            tools=at[Rung.MEASURED],
            reported=at[Rung.REPORTED],
            gated=at[Rung.GATED],
            known=able,
            gates=gates,
        )
    return GranularityAnswer(answer=Answer.UNKNOWN if unread else Answer.NO, known=able, gates=gates)


def _uploading_jobs(facts: Facts) -> frozenset[str]:
    """The jobs that upload a coverage report to a coverage service."""
    actions = (step.job for step in facts.of(ActionStep) if step.uses.partition("@")[0] in UPLOAD_ACTIONS)
    programs = (command.job for command in facts.of(Command) if program(resolved(command)) in UPLOADERS)
    return frozenset((*actions, *programs))


def _uploaded(run: ToolRun, rung: Rung) -> ToolRun:
    """`run` with its measured granularities raised to `rung`, as a coverage service shows (or gates) them."""
    levels = run.provides.get(COVERAGE, frozenset())
    measured = [found for found in Granularity if str(found) in levels]
    raised = {level(found, step) for found in measured for step in Rung if step.rank <= rung.rank}
    return replace(run, provides={**run.provides, COVERAGE: frozenset(levels) | raised})


def _with_uploads(runs: tuple[ToolRun, ...], facts: Facts) -> tuple[ToolRun, ...]:
    """The runs, raised to reported for jobs uploading to Codecov or Coveralls (gated if codecov.yml sets a target)."""
    jobs = _uploading_jobs(facts)
    if not jobs:
        return runs
    rung = Rung.GATED if facts.setting(CODECOV, CODECOV_TARGET) is not None else Rung.REPORTED
    return tuple(_uploaded(run, rung) if run.job in jobs else run for run in runs)


def _after_merge(language: str, unit: str, facts: Facts, auxiliary: tuple[str, ...]) -> tuple[ToolRun, ...]:
    """The runs made only after merge, as `_with_uploads` reads them."""
    advised = runs_of(COVERAGE, language, unit, facts, auxiliary=auxiliary, advisory=True)
    return _with_uploads(tuple(run for run in advised if run.advisory.startswith(AFTER_MERGE)), facts)


def _with_late(
    runs: tuple[ToolRun, ...], language: str, unit: str, facts: Facts, auxiliary: tuple[str, ...]
) -> tuple[tuple[ToolRun, ...], tuple[ToolRun, ...]]:
    """`runs` with the runs only after merge that hold no threshold, and those that do: a threshold only after merge is
    late (rules section 5). A run after merge with no threshold would not count before merge either: it is a run like
    any other (upstream #730)."""
    after = _after_merge(language, unit, facts, auxiliary)
    late = tuple(run for run in after if _gates(run))
    return (*runs, *(run for run in after if run not in late)), late


def _gates(run: ToolRun) -> bool:
    """Whether a threshold of the run gates some granularity."""
    return any(level(granularity, Rung.GATED) in run.provides[COVERAGE] for granularity in Granularity)


def _measured(run: ToolRun) -> ToolRun:
    """`run` as what it measures: the paths a command names are the tests it runs, not the code it measures; only
    its settings and options (`--source`, `omit`) narrow that."""
    return replace(run, paths=(), stops=(), unread=type(run.unread)())


def coverage_answer(
    language: str, facts: Facts, tools: Iterable[Tool], unit: str = ".", auxiliary: tuple[str, ...] = ()
) -> CoverageAnswer:
    """What coverage CI reports for `language` in `unit` (or its `auxiliary` code), and what known `tools` could."""
    known = tuple(tool for tool in tools if measures_coverage(tool) and language in tool.languages)
    measured = _with_uploads(runs_of(COVERAGE, language, unit, facts, auxiliary=auxiliary), facts)
    runs, late = _with_late(measured, language, unit, facts, auxiliary)
    # Only a run with a threshold gates the code it measures (upstream #740).
    gating = tuple(run for run in runs if _gates(run))
    unknowns = unknowns_for(known, facts, language=language)
    return CoverageAnswer(
        language=language,
        unit=unit,
        granularities={granularity: _answer(granularity, runs, known, bool(unknowns)) for granularity in Granularity},
        unknowns=unknowns,
        ungated=tuple(dict.fromkeys((run.tool, run.ungated) for run in runs if run.ungated)),
        inert=inert_runs(known, language, facts, (run.tool for run in (*runs, *late))),
        reach=reach(language, unit, facts, map(_measured, gating), COVERAGE),
        advisory=tuple(dict.fromkeys((run.tool, run.advisory) for run in late)),
        late_reach=reach(language, unit, facts, map(_measured, (*gating, *late)), COVERAGE),
        unsettled=unsettled_by({run.tool for run in gating}, known, facts),
    )


def language_coverage(language: str, facts: Facts) -> LanguageCoverage:
    tools = known_tools()
    return per_unit(
        language,
        facts,
        # Coverage is not asked of named code: its answers only show the site's code as SKIP, unread.
        lambda unit, roles: coverage_answer(language, facts, tools, unit, roles),  # pragma: no mutate (above)
        apart=True,
    )


COVERAGE_QUESTION = Question(
    name="coverage",
    description="What coverage does CI report for each language in each unit, at each granularity (line to path)?",
    answer=language_coverage,
)

__all__ = [
    "COVERAGE_QUESTION",
    "CoverageAnswer",
    "GranularityAnswer",
    "LanguageCoverage",
    "coverage_answer",
    "language_coverage",
    "measures_coverage",
]
