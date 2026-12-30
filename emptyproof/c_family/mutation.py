"""C-family mutation testing: Mull (`mull-runner`, `mull-cxx`), which mutates the LLVM code Clang makes of any of
them, and dextool mutate and mutant_strain, C and C++ only.

Mull's compiler plugin only embeds mutants; a build with it is not a run."""

from __future__ import annotations

from emptyproof.ecosystems.model import C_AND_CXX, C_FAMILY
from emptyproof.facts.mutation import incremental_when, mutated, mutation_tool
from emptyproof.facts.settings import file_reader
from emptyproof.facts.tools import defined_by, starts, when

MULL_SETTINGS = file_reader("Mull", ("mull.yml",))
DEXTOOL_SETTINGS = file_reader("dextool mutate", (".dextool_mutate.toml",))
MUTANT_STRAIN_SETTINGS = file_reader("mutant_strain", ("mutant_strain.toml",))

MULL = mutation_tool(
    name="Mull",
    languages=C_FAMILY,
    how="mull-runner",
    runs=when(starts(("mull-runner",), ("mull-cxx",)), mutated),
    defined=defined_by(files=(MULL_SETTINGS.name,)),
)
DEXTOOL = mutation_tool(
    name="dextool mutate",
    languages=C_AND_CXX,
    how="dextool mutate",
    runs=when(starts(("dextool", "mutate")), mutated),
    defined=defined_by(files=(DEXTOOL_SETTINGS.name,)),
)
MUTANT_STRAIN = mutation_tool(
    name="mutant_strain",
    languages=C_AND_CXX,
    how="mutant_strain run",
    # `--since <ref>` mutates only the lines changed since the ref.
    runs=incremental_when("mutant_strain", "run", options=("--since",)),
    defined=defined_by(files=(MUTANT_STRAIN_SETTINGS.name,)),
    incremental_how="mutant_strain run --since <ref>",
)
