"""The .NET mutation testing tool: Stryker.NET (`dotnet stryker`), configured in `stryker-config.json` (its
`stryker-config` object). `// Stryker disable` is a suppression (docs/rules.md section 7)."""

from __future__ import annotations

from emptyproof.ecosystems.dotnet import DOTNET_LANGUAGES
from emptyproof.facts.mutation import STRYKER_DISABLE, incremental_when, mutation_tool
from emptyproof.facts.settings import SettingsReader, json_settings
from emptyproof.facts.suppressions import Marker
from emptyproof.facts.tools import defined_by

STRYKER_NET_SETTINGS = SettingsReader(
    name="Stryker.NET",
    files=("stryker-config.json",),
    read=lambda path, text: json_settings("Stryker.NET", path, text, "stryker-config", comments=True),
)

STRYKER_NET = mutation_tool(
    name="Stryker.NET",
    languages=DOTNET_LANGUAGES,
    how="dotnet stryker",
    runs=incremental_when("dotnet", "stryker", options=("--since",)),
    defined=defined_by(files=(STRYKER_NET_SETTINGS.name,)),
    incremental_how="dotnet stryker --since",
)
STRYKER_NET_DISABLE = Marker(tool="Stryker.NET", languages=DOTNET_LANGUAGES, pattern=STRYKER_DISABLE)
