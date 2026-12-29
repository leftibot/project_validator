"""Secret scanning policy: CI or a pre-commit hook runs a secret scanner."""

from __future__ import annotations

from emptyproof.core import Result
from emptyproof.policy import unknown
from emptyproof.questions import Answer
from emptyproof.questions.secrets import SecretScanningAnswer

HINT = (
    "consider running gitleaks, TruffleHog (trufflesecurity/trufflehog) or detect-secrets in CI or as a pre-commit "
    "hook; GitHub's secret scanning and push protection are repository settings, which cannot be seen from here"
)


def judge_secret_scanning(answer: SecretScanningAnswer, *, allow_unknown: bool) -> Result:
    """Pass when a scanner runs; otherwise fail. Unknown when an unread command may run one."""
    if answer.answer is Answer.UNKNOWN and not allow_unknown:
        return unknown("whether CI scans for secrets", answer.unknowns, HINT)
    if answer.answer is Answer.YES:
        return Result.passed(f"secrets are scanned for with {', '.join(answer.scanners)}")
    if configured := answer.configured:
        verb, runs = ("is", "runs it") if len(configured) == 1 else ("are", "runs them")
        return Result.failed(
            f"{', '.join(configured)} {verb} configured, but neither CI nor a pre-commit hook {runs}", HINT
        )
    return Result.failed("no secret scanning found in what CI runs", HINT)


__all__ = ["HINT", "judge_secret_scanning"]
