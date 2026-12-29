"""CI lint question: for each CI provider used, does CI or a pre-commit hook lint its configuration? Project-wide.

Linters are tools claimed by argv (`ci.ci_linter`), each providing the providers it lints. A configuration read only
heuristically hides nothing, but an unread command (such as another repository's reusable workflow) may run one, making
"none found" unknown.
"""

from __future__ import annotations

from dataclasses import dataclass

from emptyproof.ci import CI_LINT, CiProvider
from emptyproof.components import known
from emptyproof.facts import CiConfiguration, Facts
from emptyproof.facts.claimed import Claimed, advised, claimed, running
from emptyproof.facts.tools import tools_for
from emptyproof.questions import Answer, LanguageAnswers, Question, answer_dict, unread_commands


@dataclass(frozen=True, slots=True, kw_only=True)
class ProviderLinting:
    """A CI provider used: its `linters` that run, whether any is known (`lintable`), and `hint`, how to add one."""

    provider: str
    linters: tuple[str, ...]
    lintable: bool
    hint: str = ""


@dataclass(frozen=True, slots=True, kw_only=True)
class CiLintAnswer:
    """Impossible when no CI provider used has a known linter; yes when each that has one is linted."""

    language: str = ""
    unit: str = "."
    answer: Answer
    providers: tuple[ProviderLinting, ...] = ()
    unknowns: tuple[str, ...] = ()
    # Linters CI runs only where they can't fail it, with why (upstream #479).
    advisory: tuple[tuple[str, str], ...] = ()

    def advised(self) -> tuple[tuple[str, str], ...]:
        return self.advisory

    def lintable(self) -> tuple[ProviderLinting, ...]:
        return tuple(found for found in self.providers if found.lintable)

    def as_dict(self) -> dict[str, object]:
        return answer_dict(
            self,
            self.answer,
            providers={
                found.provider: {"linters": list(found.linters), "lintable": found.lintable} for found in self.providers
            },
        )


def ci_lint_answer(facts: Facts, language: str = "") -> CiLintAnswer:
    """Which CI configuration is linted, per the facts and the known linters of each provider."""
    providers = {provider.name: provider for provider in known(CiProvider)}
    linted = {provider for tool in tools_for(CI_LINT) for provider in tool.can[CI_LINT]}
    used = dict.fromkeys(configuration.provider for configuration in facts.of(CiConfiguration))
    runs = claimed(facts, CI_LINT)
    found = tuple(
        ProviderLinting(
            provider=name,
            linters=running(runs, name),
            lintable=name in linted,
            hint=provider.lint_hint if provider is not None else "",
        )
        for name in used
        for provider in (providers.get(name),)
    )
    lintable = [provider for provider in found if provider.lintable]
    if not lintable:
        return CiLintAnswer(language=language, answer=Answer.IMPOSSIBLE, providers=found)
    if all(provider.linters for provider in lintable):
        return CiLintAnswer(language=language, answer=Answer.YES, providers=found)
    unknowns = unread_commands(facts)
    answer = Answer.UNKNOWN if unknowns else Answer.NO
    advisory = _advised(lintable, runs)
    return CiLintAnswer(language=language, answer=answer, providers=found, unknowns=unknowns, advisory=advisory)


def _advised(lintable: list[ProviderLinting], runs: tuple[Claimed, ...]) -> tuple[tuple[str, str], ...]:
    """Linters of unlinted providers that CI runs only where they can't fail it, with why (#479)."""
    return tuple(
        dict.fromkeys(
            found for provider in lintable if not provider.linters for found in advised(runs, provider.provider)
        )
    )


def ci_linting(language: str, facts: Facts) -> LanguageAnswers[CiLintAnswer]:
    return LanguageAnswers(language=language, units=(ci_lint_answer(facts, language),))


CI_LINT_QUESTION = Question(
    name="ci-lint", description="Does CI lint its own configuration, for each provider it uses?", answer=ci_linting
)

__all__ = ["CI_LINT_QUESTION", "CiLintAnswer", "ProviderLinting", "ci_lint_answer", "ci_linting"]
