"""LaTeX documents: CI compiles them (`tests-run`), lints them (chktex, lacheck), formats them (`latexindent --check`)
and ignores compiler leftovers (`*.aux`, `*.log`). A stray `.tex` file without a `\\documentclass` is no project."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import replace
from pathlib import PurePosixPath

from emptyproof.core import Project
from emptyproof.ecosystems.model import Ecosystem, toolchain_patterns
from emptyproof.facts import Command, Facts, resolved
from emptyproof.facts.analysis import analysed, analyzer
from emptyproof.facts.arguments import program
from emptyproof.facts.expansion import Action
from emptyproof.facts.formatting import Enforcement, flagged, format_tool
from emptyproof.facts.outputs import BuildOutput
from emptyproof.facts.practices import Practice, PracticeName, Requirement, Wording, always
from emptyproof.facts.settings import file_reader
from emptyproof.facts.shell import ShellCommand, split_script
from emptyproof.facts.testing import TestFiles, of_the_compiled_code, test_runner, tested, tests_of
from emptyproof.facts.tools import Run, defined_by, starts, when

LATEX = "LaTeX"
LATEX_ONLY = frozenset({LATEX})

_DOCUMENT = re.compile(r"^\s*\\documentclass\b", re.MULTILINE)
_LATEXMKRC = frozenset({".latexmkrc", "latexmkrc"})
# l3build's configuration: a `build.lua` that names the `module` it builds (every LaTeX3 package).
_L3BUILD_MODULE = re.compile(r"^\s*module\s*=", re.MULTILINE)


def latex_project(project: Project) -> frozenset[str]:
    """Whether the project has a `.tex` with a document class, a latexmk configuration or an l3build package."""
    for path in project.files():
        name = PurePosixPath(path).name
        if name in _LATEXMKRC or (name.endswith(".tex") and _DOCUMENT.search(project.read_head(path))):
            return LATEX_ONLY
        if name == "build.lua" and _L3BUILD_MODULE.search(project.read_head(path)):
            return LATEX_ONLY
    return frozenset()


LATEX_ECOSYSTEM = Ecosystem(
    label="LaTeX",
    links={"LaTeX": "https://www.latex-project.org/"},
    languages=LATEX_ONLY,
    # These count only once a document is found: a lone `.tex` may be a fragment.
    # l3build's tests are `.lvt` (`.pvt` for PDF) files, checked against the `.tlg` logs beside them.
    ambiguous_suffixes={
        ".tex": LATEX,
        ".sty": LATEX,
        ".cls": LATEX,
        ".dtx": LATEX,
        ".ltx": LATEX,
        ".lvt": LATEX,
        ".pvt": LATEX,
        ".bib": None,
        ".tlg": None,
    },
    detect=latex_project,
    toolchain=toolchain_patterns(
        LATEX,
        inputs=("texlive_version",),
        programs=(
            "latexmk",
            "pdflatex",
            "xelatex",
            "lualatex",
            "tectonic",
            "chktex",
            "lacheck",
            "latexindent",
            "bibtex",
            "biber",
            "l3build",
        ),
        actions=("latex-action", "setup-texlive-action"),
    ),
)


# --- The documents compile -------------------------------------------------------------------------------------------

DOCUMENTS = TestFiles(
    name="documents (*.tex with a \\documentclass)",
    languages=LATEX_ONLY,
    path=re.compile(r"\.tex$"),
    contains=_DOCUMENT,
)
COMPILE = test_runner(
    name="latexmk",
    languages=LATEX_ONLY,
    how="latexmk -pdf <your .tex document> (or pdflatex, xelatex, lualatex, tectonic; xu-cheng/latex-action)",
    runs=when(starts(("latexmk",), ("pdflatex",), ("xelatex",), ("lualatex",), ("tectonic",)), tested),
    tests=tests_of(DOCUMENTS.name),
)

L3BUILD_TESTS = TestFiles(
    name="l3build tests (*.lvt, *.pvt)",
    languages=LATEX_ONLY,
    path=re.compile(r"\.[lp]vt$"),
)


def _l3build_check(command: Command, _facts: Facts) -> Run | None:
    """`l3build check` (or `texlua l3build.lua check`): runs the `.lvt` tests and diffs their logs with `.tlg` files."""
    argv = resolved(command)
    if program(argv) == "texlua" and argv[1:2] and argv[1].endswith("l3build.lua"):
        argv = argv[1:]
    elif program(argv) != "l3build":
        return None
    return tested() if argv[1:2] == ("check",) else None


L3BUILD = test_runner(
    name="l3build",
    languages=LATEX_ONLY,
    how="l3build check",
    runs=_l3build_check,
    tests=tests_of(L3BUILD_TESTS.name),
)
# l3build's tests run in LuaTeX, so they also test the Lua the package loads (upstream #276).
L3BUILD_LUA = of_the_compiled_code(L3BUILD, frozenset({"Lua"}))


def _latex_action(inputs: Mapping[str, str]) -> tuple[tuple[str, ...], ...]:
    """Runs `pre_compile`, compiles each `root_file` with latexmk, then runs `post_compile`."""
    before = split_script(inputs.get("pre_compile", ""))
    after = split_script(inputs.get("post_compile", ""))
    compiles = (("latexmk", root) for root in inputs.get("root_file", "main.tex").split())
    return (
        *(found.argv for found in before if isinstance(found, ShellCommand)),
        *compiles,
        *(found.argv for found in after if isinstance(found, ShellCommand)),
    )


LATEX_ACTION = Action(name="xu-cheng/latex-action", runs=_latex_action)


# --- Lints: the warnings LaTeX does not have ------------------------------------------------------------------------

CHKTEX_SETTINGS = file_reader("chktex", (".chktexrc", "chktexrc"))
CHKTEX = analyzer(
    name="chktex",
    languages=LATEX_ONLY,
    how="chktex -q <your .tex document>",
    analyses=when(starts(("chktex",)), analysed),
    rules=defined_by(files=(CHKTEX_SETTINGS.name,)),
)
LACHECK = analyzer(
    name="lacheck",
    languages=LATEX_ONLY,
    how="lacheck <your .tex document>",
    analyses=when(starts(("lacheck",)), analysed),
)
WARNINGS = Practice(
    name=PracticeName.WARNINGS,
    languages=LATEX_ONLY,
    requirements=always(Requirement(name="chktex", tools=("chktex", "lacheck"))),
    words=Wording(
        kind="LaTeX lints",
        searched="CI configuration",
        hint="run chktex (or lacheck) over the documents in CI; .chktexrc holds its settings",
    ),
)


# --- Formatting -----------------------------------------------------------------------------------------------------

LATEXINDENT_SETTINGS = file_reader("latexindent", ("latexindent.yaml", ".latexindent.yaml", "localSettings.yaml"))
LATEXINDENT = format_tool(
    name="latexindent",
    languages=LATEX_ONLY,
    can={
        Enforcement.CHECK: "latexindent --check <your .tex document>",
        Enforcement.APPLY: "latexindent -w <your .tex document>",
    },
    formats=flagged(("latexindent",), checks=("--check", "-k", "--checkv", "-K"), applies=("-w", "--overwrite")),
    style=defined_by(files=(LATEXINDENT_SETTINGS.name,)),
)


# --- What compiling leaves ------------------------------------------------------------------------------------------


def _leftovers(name: str, *suffixes: str) -> BuildOutput:
    globs = "|".join(rf"\*\.{re.escape(suffix)}" for suffix in suffixes)
    return BuildOutput(
        languages=LATEX_ONLY,
        name=name,
        globs=re.compile(rf"(?:\*\*/)?(?:{globs})"),
        paths=tuple(f"main.{suffix}" for suffix in suffixes),
        hint=f"consider ignoring {', '.join(f'*.{suffix}' for suffix in suffixes)}",
        artifacts=tuple(f"*.{suffix}" for suffix in suffixes if suffix != "log"),
    )


# What a compiler is run on. It names what it leaves after it (`main.aux`): a file with such a suffix and no such
# document is something else (a program's `sample.out`; upstream #785).
_COMPILED = (".tex", ".dtx", ".ltx")
AUXILIARY = replace(_leftovers("the compiler's auxiliary files", "aux", "log", "out", "toc"), named_after=_COMPILED)
LATEXMK_RECORDS = replace(_leftovers("latexmk's records", "fls", "fdb_latexmk"), named_after=_COMPILED)
SYNCTEX = replace(_leftovers("SyncTeX data", "synctex.gz"), named_after=_COMPILED)
