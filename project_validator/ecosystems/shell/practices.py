"""The shells' warnings-as-errors: shellcheck fails on any finding, so it treats warnings as errors; PSScriptAnalyzer
does with `-EnableExit`. Their `compiler-warnings` is strict mode (`shell/strict.py`)."""

from __future__ import annotations

import re

from project_validator.ecosystems.shell import POWERSHELL_ONLY, SHELL_ONLY
from project_validator.facts.practices import Practice, PracticeName, Requirement, Wording, always

SHELLCHECK_FAILS = Requirement(name="shellcheck, which fails on any finding", tools=("shellcheck",), every_finding=True)
PSSCRIPTANALYZER_FAILS = Requirement(
    name="Invoke-ScriptAnalyzer -EnableExit",
    runs=re.compile(r"(?i)\bInvoke-ScriptAnalyzer\b.*\s-EnableExit\b"),
    hints=("-EnableExit", "-enableexit"),
)

SHELL_WARNINGS_AS_ERRORS = Practice(
    name=PracticeName.WARNINGS_AS_ERRORS,
    languages=SHELL_ONLY,
    requirements=always(SHELLCHECK_FAILS),
    words=Wording(
        kind="warnings as errors",
        searched="CI configuration",
        hint="run shellcheck in CI: it fails on any finding",
    ),
)
POWERSHELL_WARNINGS_AS_ERRORS = Practice(
    name=PracticeName.WARNINGS_AS_ERRORS,
    languages=POWERSHELL_ONLY,
    requirements=always(PSSCRIPTANALYZER_FAILS),
    words=Wording(
        kind="warnings as errors",
        searched="CI configuration",
        hint="give Invoke-ScriptAnalyzer -EnableExit, so that a finding fails the job",
    ),
)
