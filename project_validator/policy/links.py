"""Link-check policy: CI checks the documentation's links (a scheduled job counts).

None only warns: a broken link misleads a reader but breaks no build.
"""

from __future__ import annotations

from project_validator.facts.links import CHECKED
from project_validator.policy.tooling import required

judge_link_check = required(
    level=CHECKED,
    impossible="no known tool checks the links of {language} documentation",
    passed="CI checks the documentation's links with {tools}",
    asks="whether CI checks the documentation's links",
    missing="no link check found in what CI runs",
)

__all__ = ["judge_link_check"]
