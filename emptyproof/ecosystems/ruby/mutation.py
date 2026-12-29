"""Ruby's mutation testing tool: mutant, configured in `.mutant.yml`."""

from __future__ import annotations

from emptyproof.ecosystems.ruby import RUBY_ONLY
from emptyproof.facts.mutation import incremental_when, mutation_tool
from emptyproof.facts.settings import file_reader
from emptyproof.facts.tools import defined_by

MUTANT_SETTINGS = file_reader("mutant", (".mutant.yml", "mutant.yml", "config/mutant.yml"))

MUTANT = mutation_tool(
    name="mutant",
    languages=RUBY_ONLY,
    how="mutant run",
    # The launcher turns `bundle exec mutant run` into `mutant run`.
    runs=incremental_when("mutant", "run", options=("--since",)),
    defined=defined_by(files=(MUTANT_SETTINGS.name,)),
    incremental_how="mutant run --since <branch>",
)
