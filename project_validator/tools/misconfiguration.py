"""Misconfiguration scanners (checkov, trivy, KICS) of infrastructure files such as Terraform and Dockerfiles.

They count as both static analysis and security scanning. Profiles add them via `misconfiguration_scanners`, with their
own commands that run them. trivy's action is `project_validator.tools.audits.TRIVY_ACTION`.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import replace

from project_validator.facts import Command, Facts, resolved
from project_validator.facts.analysis import analysed, analyzer
from project_validator.facts.arguments import option_values, starts_with
from project_validator.facts.expansion import Action
from project_validator.facts.security import scanned, scanner
from project_validator.facts.shell import split_words
from project_validator.facts.tools import Condition, Run, Tool, combined, starts, when
from project_validator.tools.scanners import reported

_TRIVY_FILESYSTEM = (("trivy", "fs"), ("trivy", "filesystem"), ("trivy", "repo"), ("trivy", "repository"))


def trivy_misconfiguration(command: Command, *also: tuple[str, ...]) -> bool:
    """`trivy config`, an `also` command, or a filesystem scan whose `--scanners` include misconfigurations."""
    argv = resolved(command)
    if starts_with(argv, ("trivy", "config"), *also) is not None:
        return True
    if starts_with(argv, *_TRIVY_FILESYSTEM) is None:
        return False
    return any("misconfig" in value for value in option_values(argv, "--scanners"))


def _fails_on_findings(command: Command) -> bool:
    """Whether trivy exits non-zero on findings: its `--exit-code` is not 0, the default. A profile's hook that runs
    it (`terraform_trivy`) passes `--exit-code=1` itself."""
    argv = resolved(command)
    return starts_with(argv, ("trivy",)) is None or any(value != "0" for value in option_values(argv, "--exit-code"))


def misconfiguration_scanner(
    name: str, languages: frozenset[str], how: str, runs: Condition, gates: Condition = lambda _command: True
) -> Tool:
    """A tool that both analyses and security-scans `languages` in the commands `runs` matches; a run that `gates`
    rejects exits 0 on findings, judged by where its SARIF goes."""
    tool = combined(
        analyzer(name=name, languages=languages, how=how, analyses=when(runs, analysed)),
        scanner(name=name, languages=languages, how=how, scans=when(runs, scanned)),
    )

    def claims(command: Command, facts: Facts) -> Run | None:
        run = tool.claims(command, facts)
        return run if run is None or gates(command) else replace(run, advisory=reported(command, facts))

    return replace(tool, claims=claims)


def misconfiguration_scanners(
    languages: frozenset[str], *, checkov: Iterable[tuple[str, ...]] = (), trivy: Iterable[tuple[str, ...]] = ()
) -> tuple[Tool, ...]:
    """checkov, trivy and KICS for `languages`; `checkov` and `trivy` add the profile's own commands that run each."""
    trivy_also = tuple(trivy)
    return (
        misconfiguration_scanner("checkov", languages, "checkov -d .", starts(("checkov",), *checkov)),
        misconfiguration_scanner(
            "trivy",
            languages,
            "trivy config --exit-code 1 .",
            lambda command: trivy_misconfiguration(command, *trivy_also),
            _fails_on_findings,
        ),
        misconfiguration_scanner("KICS", languages, "kics scan -p .", starts(("kics", "scan"))),
    )


CHECKOV_ACTION = Action(
    name="bridgecrewio/checkov-action",
    runs=lambda inputs: (
        (
            "checkov",
            "-d",
            inputs.get("directory", "."),
            *(("--soft-fail",) if inputs.get("soft_fail") == "true" else ()),
        ),
    ),
)
KICS_ACTION = Action(
    name="checkmarx/kics-github-action",
    runs=lambda inputs: (
        (
            "kics",
            "scan",
            "-p",
            *split_words(inputs.get("path", ".")),
            *((f"--ignore-on-exit={inputs['ignore_on_exit']}",) if inputs.get("ignore_on_exit") else ()),
        ),
    ),
)
