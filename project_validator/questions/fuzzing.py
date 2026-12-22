"""Fuzz-testing question: per language and unit, are there fuzz targets, and does CI run them?"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass, field

from project_validator import policy_tables
from project_validator.build_systems.cmake.conditions import LANGUAGE_NAMES
from project_validator.build_systems.cmake.ctest import CTEST
from project_validator.build_systems.cmake.settled import Build, job_definitions, settled_text
from project_validator.facts import ActionStep, Command, Facts, Setting, resolved
from project_validator.facts.arguments import option_values, starts_with
from project_validator.facts.conditions import OTHER
from project_validator.facts.expansion import Action, fixed_runs
from project_validator.facts.fuzzing import FUZZ, LIBFUZZER_OPTION, RUNS, property_kinds
from project_validator.facts.jobs import Job
from project_validator.facts.testing import TestFile
from project_validator.facts.tools import known_tools, within
from project_validator.questions import Answer, LanguageAnswers, Question, answer_dict, per_unit
from project_validator.questions.fuzz_corpus import Corpus, OtherRun, corpus, fuzz_time, step_time
from project_validator.questions.tooling import ToolAnswer, tool_answer

CMAKE_LANGUAGES = frozenset(LANGUAGE_NAMES.values())
# Actions that run a project's fuzzers in CI, for any language: ClusterFuzzLite and OSS-Fuzz's CIFuzz.
FUZZING_RUNNERS = {
    "google/clusterfuzzlite/actions/run_fuzzers": "ClusterFuzzLite",
    "google/oss-fuzz/infra/cifuzz/actions/run_fuzzers": "CIFuzz",
}
# Their actions are known (upstream #478) and run no command another check reads: they build or run fuzzers in their
# own image. Each run_fuzzers step counts as a fuzzing run.
FUZZING_ACTIONS = tuple(
    Action(name=f"{actions}/{step}", runs=fixed_runs())
    for actions in ("google/clusterfuzzlite/actions", "google/oss-fuzz/infra/cifuzz/actions")
    for step in ("build_fuzzers", "run_fuzzers")
)


@dataclass(frozen=True, slots=True, kw_only=True)
class FuzzAnswer:
    """Whether fuzz targets exist for one language in one unit and CI runs them.

    `tools`: what known fuzzers run and define. `property_files`: property-based test files (not fuzz targets).
    `other_runs`: fuzzer runs that are not tools (such as a ClusterFuzzLite action), as written. `corpus`: what keeps
    their corpus between runs or fuzzes continuously, and how long each run fuzzes."""

    tools: ToolAnswer
    property_files: tuple[str, ...]
    other_runs: tuple[str, ...]
    corpus: Corpus = field(default_factory=Corpus)

    @property
    def language(self) -> str:
        return self.tools.language

    @property
    def unit(self) -> str:
        return self.tools.unit

    @property
    def answer(self) -> Answer:
        if self.tools.answer is Answer.YES or (self.other_runs and self.tools.definitions()):
            return Answer.YES
        return self.tools.answer

    def tools_ran(self) -> tuple[str, ...]:
        """The fuzzer tools CI ran (other runs are not named)."""
        return self.tools.tools_ran()

    def as_dict(self) -> dict[str, object]:
        return answer_dict(
            self,
            self.answer,
            tools=self.tools.as_dict(),
            property_files=list(self.property_files),
            other_runs=list(self.other_runs),
            corpus=list(self.corpus.kept),
            corpus_unknowns=list(self.corpus.unknowns),
            fuzzing_times=list(self.corpus.times),
        )


_LIBFUZZER_EXPRESSION = re.compile(
    r"\$.*(?:max_total_time|runs|max_len|jobs)|(?:max_total_time|runs|max_len|jobs)=.*\$"
)
_CTEST = policy_tables.load("fuzzing")["ctest"]
_INCLUDING = tuple(_CTEST["including"])
_EXCLUDING = tuple(_CTEST["excluding"])


def _fuzzes(words: tuple[str, ...]) -> bool:
    """Whether a registered test's arguments pass a libFuzzer option (`-max_total_time=10`), or an expression
    naming one (`${max_total_time}`, not `${FUZZ_ARGS}`)."""
    return any(LIBFUZZER_OPTION.fullmatch(word) or _LIBFUZZER_EXPRESSION.search(word) for word in words)


def _matches(regex: str, name: str) -> bool:
    """Whether ctest's regex finds `name`; an invalid regex or one naming a variable is taken to match."""
    if "$" in regex:
        return True
    try:
        return re.search(regex, name) is not None
    except re.error:
        return True


def _runs_test(command: Command, name: str) -> bool:
    """Whether a ctest command runs test `name`: every `-R`/`-L` regex must find it and no `-E`/`-LE` regex may.

    Labels are not read, so `-L` regexes are matched against the name too.
    """
    argv = resolved(command)
    if not starts_with(argv, ("ctest",)):
        return True  # cmake --build --target test, or a workflow: no filter is read
    including = option_values(argv, *_INCLUDING)
    excluding = option_values(argv, *_EXCLUDING)
    return all(_matches(regex, name) for regex in including) and not any(
        "$" not in regex and _matches(regex, name) for regex in excluding
    )


def _ctest_commands(facts: Facts) -> tuple[Command, ...]:
    """The commands CI runs that run ctest."""
    return tuple(command for command in facts.of(Command) if CTEST.claims(command, facts) is not None)


def _ctest_fuzz_tests(facts: Facts, unit: str) -> Iterator[OtherRun]:
    """CTest tests of `unit` passing a libFuzzer option, when a CI ctest command's filters keep them, each with how
    long it fuzzes and the paths it is given (`${CMAKE_CURRENT_SOURCE_DIR}/corpus` reads as a project path).

    A heuristic: the `add_test` may sit behind a CMake option CI does not turn on.
    """
    commands = _ctest_commands(facts)
    if not commands:
        return
    for setting in facts.where(Setting, tool="CTest", key="test"):
        # Not mutated: a string's characters are never a libFuzzer option.
        words = tuple(map(str, setting.value)) if isinstance(setting.value, tuple) else ()  # pragma: no mutate
        if not words or not within(setting.origin.path, unit) or not _fuzzes(words[2:]):
            continue
        if running := [command for command in commands if _runs_test(command, words[0])]:
            arguments = tuple(_filled(word, running, facts) for word in words[2:])
            yield OtherRun(
                name=f"CTest ({setting.origin.path}): {words[0]}",
                time=fuzz_time(arguments),
                given=tuple(word for word in arguments if not word.startswith("-") and "$" not in word),
            )


# A CMake variable in a test's command (`-max_total_time=${FUZZ_RUNTIME}`).
_VARIABLE = re.compile(r"\$\{(\w+)\}")


def _filled(word: str, commands: list[Command], facts: Facts) -> str:
    """`word` with each CMake variable filled in where the jobs running the test settle it alike (`${FUZZ_RUNTIME}`
    is a cache variable's default, unless a job's configure sets it with `-D`). A job settling it to nothing is taken
    not to build the test (its option is off there), as the test's own conditions are not read."""

    def value(found: re.Match[str]) -> str:
        settled = (
            settled_text(found[1], build, job_definitions(command.job, facts), facts)
            for command in commands
            for build in _builds(command.job, facts)
        )
        values = {text for text in settled if text is not None}
        return values.pop() if len(values) == 1 else found[0]

    return _VARIABLE.sub(value, word)


def _builds(job: str, facts: Facts) -> Iterator[Build]:
    """The builds of CI job `job`: one per compiler (another, when none is known), on its OS; its build type is not
    known."""
    for found in facts.where(Job, job=job):
        for compiler in found.compilers or (OTHER,):
            yield Build(compiler=compiler, platform=found.os)


def _other(facts: Facts, unit: str, language: str) -> tuple[OtherRun, ...]:
    """Fuzzer runs that are not tools, as written, each with how long it fuzzes: every ClusterFuzzLite or CIFuzz step
    (any language), and, for a language CMake builds, `unit`'s CTest fuzz tests."""
    found = (
        OtherRun(name=f"{name} ({step.origin.path})", time=step_time(step))
        for step in facts.of(ActionStep)
        for action, name in FUZZING_RUNNERS.items()
        if step.uses.startswith(action)
    )
    ctest = _ctest_fuzz_tests(facts, unit) if language in CMAKE_LANGUAGES else ()
    return tuple({run.name: run for run in (*found, *ctest)}.values())


def _property_files(language: str, facts: Facts, unit: str) -> tuple[str, ...]:
    kinds = property_kinds()
    found = (
        test.origin.path
        for test in facts.of(TestFile)
        if test.language == language and test.kind in kinds and within(test.origin.path, unit)
    )
    return tuple(dict.fromkeys(found))


def _answer(language: str, facts: Facts, unit: str, named: tuple[str, ...]) -> FuzzAnswer:
    tools = tool_answer(FUZZ, RUNS, language, facts, known_tools(), unit, auxiliary=named)
    other = _other(facts, unit, language)
    return FuzzAnswer(
        tools=tools,
        property_files=_property_files(language, facts, unit),
        other_runs=tuple(run.name for run in other),
        corpus=corpus(language, unit, facts, targets=tools.definitions(), other=other, auxiliary=named),
    )


def fuzzing(language: str, facts: Facts) -> LanguageAnswers[FuzzAnswer]:
    return per_unit(language, facts, lambda unit, named: _answer(language, facts, unit, named))


FUZZ_QUESTION = Question(
    name="fuzz-testing",
    description="Are there fuzz targets for each language in each unit, and does CI run them?",
    answer=fuzzing,
)

__all__ = ["FUZZING_ACTIONS", "FUZZ_QUESTION", "FuzzAnswer", "fuzzing"]
