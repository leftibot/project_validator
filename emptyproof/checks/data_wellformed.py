"""Every data file parses (a broken one is a bug); judged per parsed format, in each unit holding its files."""

from __future__ import annotations

from emptyproof.facts.wellformed import parsed_formats
from emptyproof.judging import answered_check
from emptyproof.policy.wellformed import judge_wellformed
from emptyproof.questions.wellformed import wellformed_files

data_wellformed = answered_check(
    name="data-wellformed",
    description="Every data file is well formed: it parses in its format (JSON, TOML, YAML and XML are built in)",
    languages=parsed_formats,
    answers=wellformed_files,
    judge=judge_wellformed,
)
