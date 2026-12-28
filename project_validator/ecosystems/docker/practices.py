"""Docker's practices: a Dockerfile linter stands in for compiler warnings. hadolint fails on any finding unless told
a higher `--failure-threshold`; `docker build --check` fails on any finding, as checkov, KICS and `trivy config
--exit-code 1` do unless told not to (docs/rules.md section 8, #906)."""

from __future__ import annotations

from project_validator.ecosystems.docker import DOCKERFILE_ONLY
from project_validator.facts.practices import Practice, PracticeName, Requirement, Wording, always

DOCKER_LINT_FAILS = Requirement(
    name="hadolint, docker build --check, checkov, trivy or KICS, failing on any finding",
    tools=("hadolint", "Docker build checks", "checkov", "trivy", "KICS"),
    every_finding=True,
)

DOCKER_WARNINGS_AS_ERRORS = Practice(
    name=PracticeName.WARNINGS_AS_ERRORS,
    languages=DOCKERFILE_ONLY,
    requirements=always(DOCKER_LINT_FAILS),
    words=Wording(
        kind="warnings as errors",
        searched="CI configuration",
        hint="run hadolint (it fails on any finding) or docker build --check on the Dockerfiles in CI",
    ),
)
