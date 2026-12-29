"""pre-commit.ci: runs a repository's pre-commit hooks on every pull request.

It is configured by a `ci:` section in `.pre-commit-config.yaml`. Its one job runs `pre-commit run --all-files`,
skipping the hooks in `ci.skip` (as the SKIP variable).
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping

from emptyproof import yaml_support
from emptyproof.ci import CiProvider, Load
from emptyproof.evidence import PRE_COMMIT_CONFIGURATION
from emptyproof.facts import CiJob, Command, Fact, Origin
from emptyproof.text import pattern

_JOB = "pre-commit.ci"


def _configured(text: str) -> bool:
    """Whether a pre-commit configuration has a `ci:` section."""
    try:
        document = yaml_support.load(text)
    except yaml_support.YamlError:
        return False
    return isinstance(document, Mapping) and "ci" in document


def _facts(path: str, document: object, _load: Load) -> Iterator[Fact]:
    section = document.get("ci") if isinstance(document, Mapping) else None
    settings = section if isinstance(section, Mapping) else {}
    skip = settings.get("skip")
    skipped = ",".join(map(str, skip)) if isinstance(skip, list) else ""
    origin = Origin(path=path, at=("ci",))
    yield CiJob(origin=origin, id=_JOB, provider=PRE_COMMIT_CI.name, name=_JOB, os="linux", builds=False)
    yield Command(
        origin=origin,
        job=_JOB,
        argv=("pre-commit", "run", "--all-files"),
        line="pre-commit run --all-files",
        env={"SKIP": skipped} if skipped else {},
    )


PRE_COMMIT_CI = CiProvider(
    name="pre-commit.ci",
    files=PRE_COMMIT_CONFIGURATION,
    badges=(pattern("pre-commit.ci", r"results\.pre-commit\.ci/badge/"),),
    facts=_facts,
    recognises=_configured,
)
