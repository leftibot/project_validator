"""Typst documents: CI compiles them (`typst compile`) and formats them (typstyle, typstfmt). Typst has no linter and
compiling leaves only the PDF, so nothing else is asked."""

from __future__ import annotations

import re

from emptyproof.ecosystems.model import Ecosystem, toolchain_patterns
from emptyproof.facts.expansion import Action
from emptyproof.facts.formatting import Enforcement, flagged, format_tool
from emptyproof.facts.testing import TestFiles, test_runner, tested, tests_of
from emptyproof.facts.tools import defined_by, starts, when

TYPST = "Typst"
TYPST_ONLY = frozenset({TYPST})

TYPST_ECOSYSTEM = Ecosystem(
    label="Typst",
    links={"Typst": "https://typst.app/"},
    languages=TYPST_ONLY,
    source_suffixes={".typ": TYPST},
    toolchain=toolchain_patterns(
        TYPST,
        inputs=("typst-version",),
        programs=("typst", "typstyle", "typstfmt"),
        actions=("setup-typst",),
    ),
)

DOCUMENTS = TestFiles(name="documents (*.typ)", languages=TYPST_ONLY, path=re.compile(r"\.typ$"))
COMPILE = test_runner(
    name="typst compile",
    languages=TYPST_ONLY,
    how="typst compile <your .typ document>",
    runs=when(starts(("typst", "compile"), ("typst", "c")), tested),
    tests=tests_of(DOCUMENTS.name),
)
# tytanic (`tt run`) compiles each `tests/**/test.typ` and compares it with its reference.
TYTANIC = test_runner(
    name="tytanic",
    languages=TYPST_ONLY,
    how="tt run (tytanic)",
    runs=when(starts(("tt", "run"), ("tytanic", "run")), tested),
    tests=tests_of(DOCUMENTS.name),
)
TYPSTYLE = format_tool(
    name="typstyle",
    languages=TYPST_ONLY,
    can={
        Enforcement.CHECK: "typstyle --check <your .typ document>",
        Enforcement.APPLY: "typstyle -i <your .typ document>",
    },
    formats=flagged(("typstyle",), checks=("--check", "--diff"), applies=("-i", "--inplace")),
    style=defined_by(),
)
TYPSTFMT = format_tool(
    name="typstfmt",
    languages=TYPST_ONLY,
    can={
        Enforcement.CHECK: "typstfmt --check <your .typ document>",
        Enforcement.APPLY: "typstfmt <your .typ document>",
    },
    formats=flagged(("typstfmt",), checks=("--check",)),
    style=defined_by(),
)
# typstyle's action formats in place; a later `git diff --exit-code` fails on changes.
TYPSTYLE_ACTION = Action(name="typstyle-rs/typstyle-action", runs=lambda _inputs: (("typstyle", "-i", "."),))
