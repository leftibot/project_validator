"""Secret scanners for committed credentials, claimed by argv (pre-commit hooks run as their ids), the actions that
run them, and the configuration files that show one is meant to run."""

from __future__ import annotations

from emptyproof.facts.expansion import Action
from emptyproof.facts.settings import file_reader
from emptyproof.facts.tools import Run, Tool, provided, starts, when

SECRETS = "secrets"
SCANNED = "scanned"


def scanned() -> Run:
    return provided(SECRETS, SCANNED)


def _scanner(name: str, how: str, *programs: tuple[str, ...]) -> Tool:
    return Tool(
        name=name, languages=frozenset(), can={SECRETS: {SCANNED: how}}, claims=when(starts(*programs), scanned)
    )


GITLEAKS = _scanner("gitleaks", "gitleaks", ("gitleaks",), ("gitleaks-docker",), ("gitleaks-system",))
TRUFFLEHOG = _scanner("TruffleHog", "TruffleHog (trufflesecurity/trufflehog)", ("trufflehog",))
DETECT_SECRETS = _scanner("detect-secrets", "detect-secrets", ("detect-secrets",), ("detect-secrets-hook",))
GGSHIELD = _scanner("ggshield", "ggshield secret scan ci", ("ggshield",))
NOSEY_PARKER = _scanner("Nosey Parker", "noseyparker scan", ("noseyparker",), ("nosey-parker",))

SCANNER_ACTIONS = (
    *(
        Action(name=name, runs=lambda _inputs: (("gitleaks", "git"),))
        for name in ("gitleaks/gitleaks-action", "zricethezav/gitleaks-action")
    ),
    Action(name="trufflesecurity/trufflehog", runs=lambda _inputs: (("trufflehog", "git"),)),
    Action(name="gitguardian/ggshield-action", runs=lambda _inputs: (("ggshield", "secret", "scan", "ci"),)),
    Action(name="praetorian-inc/noseyparker-action", runs=lambda _inputs: (("noseyparker", "scan"),)),
)

# Configuration files showing a scanner is meant to run, read by a reader named after it.
GITLEAKS_FILES = file_reader("gitleaks", (".gitleaks.toml", ".gitleaksignore"))
DETECT_SECRETS_FILES = file_reader("detect-secrets", (".secrets.baseline",))
GGSHIELD_FILES = file_reader("ggshield", (".gitguardian.yaml", ".gitguardian.yml"))
CONFIGURED_SCANNERS = tuple(reader.name for reader in (GITLEAKS_FILES, DETECT_SECRETS_FILES, GGSHIELD_FILES))

__all__ = [
    "CONFIGURED_SCANNERS",
    "DETECT_SECRETS",
    "DETECT_SECRETS_FILES",
    "GGSHIELD",
    "GGSHIELD_FILES",
    "GITLEAKS",
    "GITLEAKS_FILES",
    "NOSEY_PARKER",
    "SCANNED",
    "SCANNER_ACTIONS",
    "SECRETS",
    "TRUFFLEHOG",
    "scanned",
]
