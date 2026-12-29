"""The secret-scanning question, for the whole project: does CI or a pre-commit hook scan for committed secrets, and
which scanners are configured?"""

from __future__ import annotations

from dataclasses import dataclass

from emptyproof.facts import ConfigurationFile, Facts
from emptyproof.facts.claimed import advised, claimed, running
from emptyproof.questions import Answer, LanguageAnswers, Question, answer_dict, unread_commands
from emptyproof.tools.secret_scanners import CONFIGURED_SCANNERS, SECRETS


@dataclass(frozen=True, slots=True, kw_only=True)
class SecretScanningAnswer:
    """`scanners`: those CI or a hook runs; `configured`: those a configuration file shows are meant to run. Unknown
    when none runs and an unread command may run one."""

    language: str = ""
    unit: str = "."
    answer: Answer
    scanners: tuple[str, ...] = ()
    configured: tuple[str, ...] = ()
    unknowns: tuple[str, ...] = ()
    # Scanners CI runs only where they can't fail it, each with why (upstream #479).
    advisory: tuple[tuple[str, str], ...] = ()

    def advised(self) -> tuple[tuple[str, str], ...]:
        return self.advisory

    def as_dict(self) -> dict[str, object]:
        return answer_dict(self, self.answer, scanners=list(self.scanners), configured=list(self.configured))


def secret_scanning_answer(facts: Facts, language: str = "") -> SecretScanningAnswer:
    runs = claimed(facts, SECRETS)
    scanners = running(runs)
    read = {fact.reader for fact in facts.of(ConfigurationFile)}
    configured = tuple(name for name in CONFIGURED_SCANNERS if name in read)
    unknowns = () if scanners else unread_commands(facts)
    return SecretScanningAnswer(
        language=language,
        answer=Answer.YES if scanners else Answer.UNKNOWN if unknowns else Answer.NO,
        unknowns=unknowns,
        scanners=scanners,
        configured=configured,
        advisory=advised(runs),
    )


def secrets_scanned(language: str, facts: Facts) -> LanguageAnswers[SecretScanningAnswer]:
    return LanguageAnswers(language=language, units=(secret_scanning_answer(facts, language),))


SECRET_SCANNING_QUESTION = Question(
    name="secret-scanning",
    description="Does CI or a pre-commit hook scan for committed secrets, and which scanners are configured?",
    answer=secrets_scanned,
)

__all__ = ["SECRET_SCANNING_QUESTION", "SecretScanningAnswer", "secret_scanning_answer", "secrets_scanned"]
