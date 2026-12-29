"""PHP's mutation testing tool: Infection, configured in `infection.json5` (or `infection.json`), whose `minMsi` and
`minCoveredMsi` fail a run below a mutation score."""

from __future__ import annotations

import re
from collections.abc import Iterable

from emptyproof.ecosystems.php import PHP_ONLY
from emptyproof.facts import Fact
from emptyproof.facts.mutation import incremental_when, mutation_tool
from emptyproof.facts.settings import SettingsReader, matched_settings
from emptyproof.facts.tools import defined_by

# JSON5 (unquoted keys, comments, trailing commas) is matched, not parsed.
_THRESHOLDS = {
    key: (re.compile(rf"[\"']?\b{key}\b[\"']?\s*:\s*([^\s,}}]+)"), None) for key in ("minMsi", "minCoveredMsi")
}


def _read_infection(path: str, text: str) -> Iterable[Fact]:
    return matched_settings("Infection", path, text, _THRESHOLDS)


INFECTION_SETTINGS = SettingsReader(
    name="Infection",
    files=("infection.json5", "infection.json", "infection.json5.dist", "infection.json.dist"),
    read=_read_infection,
)

INFECTION = mutation_tool(
    name="Infection",
    languages=PHP_ONLY,
    how="vendor/bin/infection",
    # `vendor/bin/infection` matches by basename. `--git-diff-filter` and `--git-diff-lines` mutate the changes only.
    runs=incremental_when("infection", options=("--git-diff-filter", "--git-diff-lines")),
    defined=defined_by(files=(INFECTION_SETTINGS.name,)),
    incremental_how="vendor/bin/infection --git-diff-lines",
)
