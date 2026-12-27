"""Coverage services (Codecov, Coveralls): an upload counts as reported.

A Codecov status target (`coverage.status.project.<name>.target`) gates coverage.
"""

from __future__ import annotations

import re

from project_validator.facts import ActionStep, Command, Facts, resolved
from project_validator.facts.arguments import program
from project_validator.facts.settings import SettingsReader, matched_settings

CODECOV = "Codecov"
# Each service's upload actions and programs.
_UPLOADS = {
    CODECOV: (("codecov/codecov-action",), ("codecov", "codecovcli")),
    "Coveralls": (("coverallsapp/github-action",), ("coveralls", "coveralls-lcov")),
}
UPLOADED_SERVICES = frozenset(_UPLOADS)
CODECOV_TARGET = "status target"
_TARGET = re.compile(r"^\s*target\s*:\s*['\"]?(?:auto|\d)", re.MULTILINE)

CODECOV_SETTINGS = SettingsReader(
    name=CODECOV,
    files=("codecov.yml", ".codecov.yml", ".github/codecov.yml", ".github/.codecov.yml"),
    read=lambda path, text: matched_settings(CODECOV, path, text, {CODECOV_TARGET: (_TARGET, True)}),
)


def uploads(facts: Facts) -> dict[str, frozenset[str]]:
    """The jobs uploading a coverage report to each service (`Codecov`) some job uploads to."""
    used = [(step.uses.partition("@")[0], step.job) for step in facts.of(ActionStep)]
    run = [(program(resolved(command)), command.job) for command in facts.of(Command)]
    found = {
        service: frozenset(job for name, job in (*used, *run) if name in (*actions, *programs))
        for service, (actions, programs) in _UPLOADS.items()
    }
    return {service: jobs for service, jobs in found.items() if jobs}


__all__ = ["CODECOV", "CODECOV_SETTINGS", "CODECOV_TARGET", "UPLOADED_SERVICES", "uploads"]
