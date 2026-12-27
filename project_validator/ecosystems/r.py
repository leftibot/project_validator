"""R packages (`DESCRIPTION`): the R versions CI runs, and the R code it runs (`R CMD check`, testthat, covr, lintr,
styler, air).

`r_code` reads R code from `Rscript -e` (or `R -e`) and from `shell: Rscript {0}` steps; r-lib/actions'
`check-r-package` runs rcmdcheck with its inputs."""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from pathlib import Path

from project_validator.ecosystems.model import BuildSystem, Ecosystem, toolchain_patterns
from project_validator.facts import Command, Fact, Facts, Origin, resolved
from project_validator.facts.analysis import analysed, analyzer
from project_validator.facts.arguments import option_values, program, starts_with
from project_validator.facts.axes import versions_axis
from project_validator.facts.coverage import Granularity, coverage_tool, reported
from project_validator.facts.dependencies import Application, Lock, PackageManager, lockfile_reader, manifest_reader
from project_validator.facts.expansion import Action
from project_validator.facts.formatting import Enforcement, flagged, format_tool, formatted
from project_validator.facts.licenses import declared_license_reader
from project_validator.facts.outputs import BuildOutput, directories, directory_output, ignored_at_top_level
from project_validator.facts.practices import Practice, PracticeName, Wording, always, required
from project_validator.facts.settings import SettingsReader, file_reader
from project_validator.facts.testing import TestFiles, of_the_compiled_code, test_runner, tested, tests_of
from project_validator.facts.tools import Run, defined_by, when
from project_validator.text import pattern
from project_validator.tools.limits import function_length_limiters

R = frozenset({"R"})
DESCRIPTION = "DESCRIPTION"
_PACKAGE_FIELD = re.compile(r"^Package:\s*\S", re.MULTILINE)


def _package_languages(_path: str, text: str) -> frozenset[str]:
    """A `DESCRIPTION` describes an R package only if it has a `Package:` field."""
    return R if _PACKAGE_FIELD.search(text) else frozenset()


def _is_check_directory(directory: Path) -> bool:
    """`R CMD check` writes `<package>.Rcheck` beside the package."""
    return directory.name.endswith(".Rcheck")


R_PACKAGE = BuildSystem(
    name="R package", files=(DESCRIPTION,), declared_languages=_package_languages, is_build_tree=_is_check_directory
)


def r_code(command: Command) -> str:
    """The R code a command runs (`Rscript -e`/`R -e` expressions, or an `Rscript {0}` step's script); else ""."""
    argv = resolved(command)
    name = program(argv)
    if name not in ("Rscript", "R"):
        return ""
    expressions = option_values(argv, "-e")
    if expressions or name == "R":
        return "\n".join(expressions)
    return "\n".join(word for word in argv[1:] if not word.startswith("-"))


def _calls(regex: str) -> re.Pattern[str]:
    return re.compile(rf"\b(?:{regex})\s*\(")


# --- Tests and coverage ---------------------------------------------------------------------------------------------

# testthat's tests, and tinytest's.
R_TEST_FILES = TestFiles(
    name="testthat (tests/testthat/test-*.R) or tinytest (inst/tinytest/test_*.R) files",
    languages=R,
    path=re.compile(r"(?:^|/)(?:tests/testthat/test[-_][^/]+|inst/tinytest/test_[^/]+)\.[Rr]$"),
    contains=re.compile(r"\b(?:test_that|describe|it|expect_\w+)\s*\("),
)

# What runs the tests: `R CMD check`, or rcmdcheck, devtools, testthat or tinytest called from R.
_TEST_CALLS = _calls(
    r"rcmdcheck::rcmdcheck|devtools::(?:test|check)|testthat::test_(?:dir|local|package|check|file)"
    r"|tinytest::(?:test_package|run_test_dir)|test_check"
)


def _runs_tests(command: Command) -> bool:
    argv = resolved(command)
    return starts_with(argv, ("R", "CMD", "check")) is not None or _TEST_CALLS.search(r_code(command)) is not None


# R CMD check runs every script in tests/ (base-R tests that stop on a failed check).
R_TEST_SCRIPTS = TestFiles(
    name="test scripts (tests/*.R)",
    languages=R,
    path=re.compile(r"(?:^|/)tests/[^/]+\.[Rr]$"),
)
R_TESTS = test_runner(
    name="R CMD check",
    languages=R,
    how="R CMD check (or rcmdcheck::rcmdcheck(), r-lib/actions/check-r-package, devtools::test())",
    runs=lambda command, _facts: tested() if _runs_tests(command) else None,
    tests=tests_of(R_TEST_FILES.name, R_TEST_SCRIPTS.name),
)
# R CMD check compiles src/ into the package, so the tests also test its C, C++ or Fortran (upstream #276).
R_COMPILED_CODE_TESTS = of_the_compiled_code(R_TESTS, frozenset({"C", "C++", "Fortran"}))


def _rcmdcheck(inputs: Mapping[str, str]) -> tuple[tuple[str, ...], ...]:
    """r-lib/actions/check-r-package runs rcmdcheck with its inputs (`error-on` defaults to `"warning"`)."""
    args = inputs.get("args", 'c("--no-manual", "--as-cran")')
    error_on = inputs.get("error-on", '"warning"')
    return (("Rscript", "-e", f"rcmdcheck::rcmdcheck(args = ({args}), error_on = ({error_on}))"),)


CHECK_R_PACKAGE = Action(name="r-lib/actions/check-r-package", runs=_rcmdcheck)

# covr counts lines (the finest R has): package coverage, or report uploads.
_COVR = _calls(r"covr::(?:package_coverage|codecov|coveralls|report|to_cobertura|file_coverage|azure|gitlab)")

COVR = coverage_tool(
    name="covr",
    languages=R,
    can={Granularity.LINE: "covr::package_coverage() (or covr::codecov())"},
    measures=lambda command, _facts: reported(Granularity.LINE) if _COVR.search(r_code(command)) else None,
)


# --- Formatting -----------------------------------------------------------------------------------------------------

_STYLER = _calls(r"styler::style_(?:pkg|dir|file)")


def _styler(command: Command, facts: Facts) -> Run | None:
    """styler rewrites files (from R, or via the `style-files` hook); it enforces when the job fails on the diff."""
    argv = resolved(command)
    if _STYLER.search(r_code(command)) or starts_with(argv, ("style-files",)) is not None:
        return formatted(command, facts, checks=False)
    return None


STYLER = format_tool(
    name="styler",
    languages=R,
    can={Enforcement.APPLY: "styler::style_pkg(), with the job failing on git diff --exit-code"},
    formats=_styler,
    style=defined_by(),
)
# air's `air.toml` is optional.
AIR = format_tool(
    name="air",
    languages=R,
    can={Enforcement.CHECK: "air format --check .", Enforcement.APPLY: "air format ."},
    formats=flagged(("air", "format"), checks=("--check",)),
    style=defined_by(),
)


# --- Warnings and analysis ------------------------------------------------------------------------------------------

# R has no compiler warnings; lintr stands in. `lintr::lint_package()` only prints unless `LINTR_ERROR_ON_LINT` (or
# `error_on_lint`) is set; the pre-commit hook fails on its own.
LINTR = pattern("lintr", r"\blintr::lint(?:_package|_dir)?\s*\(|\Alintr(?:\s|\Z)")
LINTR_FAILS = pattern(
    "failing on lints (LINTR_ERROR_ON_LINT)",
    r"\bLINTR_ERROR_ON_LINT=(?i:true|1|yes)\b|\berror_on_lint\s*=\s*TRUE\b|\Alintr(?:\s|\Z)",
)

WARNINGS = Practice(
    name=PracticeName.WARNINGS,
    languages=R,
    requirements=always(required(LINTR, in_files=False), required(LINTR_FAILS, in_files=False)),
    words=Wording(
        kind="R lints",
        hint="run lintr::lint_package() in CI with LINTR_ERROR_ON_LINT=true (or the lintr pre-commit hook)",
    ),
)

# With this, rcmdcheck (and check-r-package by default) fails on a WARNING or NOTE.
ERROR_ON_WARNING = pattern('rcmdcheck error_on = "warning"', r"""\berror_on\s*=\s*\(?\s*["'](?:warning|note)["']""")
WARNINGS_AS_ERRORS = Practice(
    name=PracticeName.WARNINGS_AS_ERRORS,
    languages=R,
    requirements=always(required(ERROR_ON_WARNING, in_files=False)),
    any_one=True,
    words=Wording(
        kind="warnings as errors",
        hint='check the package with rcmdcheck::rcmdcheck(error_on = "warning") (r-lib/actions/check-r-package does '
        "by default) rather than R CMD check alone, which fails only on an ERROR",
    ),
)

LINTR_SETTINGS = file_reader("lintr", (".lintr",))
LINTR_ANALYZER = analyzer(
    name="lintr",
    languages=R,
    how="lintr::lint_package()",
    analyses=when(lambda command: LINTR.regex.search(" ".join(resolved(command))) is not None, analysed),
    rules=defined_by(files=(LINTR_SETTINGS.name,)),
)

FUNCTION_LENGTH_LIMITERS = function_length_limiters(R)


# --- Outputs --------------------------------------------------------------------------------------------------------


def _session_file(name: str) -> BuildOutput:
    return BuildOutput(
        languages=R,
        name=f"the {name} session file",
        globs=ignored_at_top_level(re.escape(name)),
        paths=(name,),
        hint=f"consider ignoring {name}",
        artifacts=(name,),
    )


R_HISTORY = _session_file(".Rhistory")
R_DATA = _session_file(".RData")
RSTUDIO_STATE = directory_output(".Rproj.user", languages=R, name="RStudio's project state")
CHECK_DIRECTORY = BuildOutput(
    languages=R,
    name="R CMD check's directory",
    globs=ignored_at_top_level(r"\*\.Rcheck|[\w.-]+\.Rcheck"),
    paths=directories("shop.Rcheck"),
    hint="consider ignoring *.Rcheck/",
    artifacts=("*.Rcheck/",),
)


# --- Recognition and toolchains -------------------------------------------------------------------------------------

# setup-r's `r-version` (a version, `release`, `devel`, `next`, `oldrel-1`), and the rocker images.
_R_VERSION = r"(\d+\.\d+(?:\.\d+)?|release|devel|next|oldrel(?:-\d+)?)"

R_ECOSYSTEM = Ecosystem(
    label="R",
    links={"R": "https://www.r-project.org/"},
    languages=R,
    build_systems=(R_PACKAGE,),
    source_suffixes={".R": "R"},
    # `.r` is also REBOL; R Markdown, Quarto, Sweave, Rd, RStudio projects, `.Rraw` test scripts and `.Rout.save`
    # expected outputs add no language.
    ambiguous_suffixes={
        ".r": "R",
        **dict.fromkeys((".Rmd", ".qmd", ".Rnw", ".Rd", ".Rproj", ".Rraw", ".save")),
    },
    toolchain=toolchain_patterns(
        "R",
        version=_R_VERSION,
        inputs=("r-version",),
        images=("rocker/r-ver", "rocker/tidyverse", "rocker/verse", "rocker/rstudio", "r-base"),
        programs=("Rscript", ("R", "CMD"), ("R", "-e"), ("R", "-q"), ("R", "--vanilla")),
        actions=("r-lib/actions",),
        setup=("r",),
    ),
)

R_VERSIONS = versions_axis("R version", "R", R)


# --- Dependencies: a DESCRIPTION's Imports, Depends (beyond R) and LinkingTo; renv.lock pins an analysis project's,
# while a package's users resolve them.
_DEPENDENCY_FIELDS = re.compile(r"^(?:Imports|Depends|LinkingTo):(?P<packages>(?:.*\n?)(?:[ \t].*\n?)*)", re.MULTILINE)


def _declares(_path: str, text: str) -> bool:
    packages = (
        name.strip().split("(")[0].strip()
        for match in _DEPENDENCY_FIELDS.finditer(text)
        for name in match["packages"].split(",")
    )
    return any(name and name != "R" for name in packages)


R_DEPENDENCIES = manifest_reader(
    name="R package dependencies",
    manager="R packages",
    files=("DESCRIPTION",),
    declares=_declares,
    library=lambda _path, text: re.search(r"^Package:", text, re.MULTILINE) is not None,
)
RENV_LOCK = lockfile_reader(manager="R packages", files=("renv.lock",))


# --- License: a DESCRIPTION's `License:` in R's names (`GPL-3`, `MIT + file LICENSE`), as SPDX; R packages often
# have no license file (upstream #487).
_LICENSE_FIELD = re.compile(r"^License:(?P<value>.*(?:\n[ \t].*)*)", re.MULTILINE)
_R_LICENSES = {
    "GPL-2": "GPL-2.0-only",
    "GPL-3": "GPL-3.0-only",
    "GPL (>= 2)": "GPL-2.0-or-later",
    "GPL (>= 3)": "GPL-3.0-or-later",
    "LGPL-2.1": "LGPL-2.1-only",
    "LGPL-3": "LGPL-3.0-only",
    "LGPL (>= 2.1)": "LGPL-2.1-or-later",
    "LGPL (>= 3)": "LGPL-3.0-or-later",
    "AGPL-3": "AGPL-3.0-only",
    "BSD_2_clause": "BSD-2-Clause",
    "BSD_3_clause": "BSD-3-Clause",
    "Apache License 2.0": "Apache-2.0",
    "Apache License (== 2.0)": "Apache-2.0",
    "Apache License (>= 2)": "Apache-2.0",
    "CC0": "CC0-1.0",
}


def _r_license(text: str) -> str | None:
    """The SPDX expression of a DESCRIPTION's `License:` (`|` alternatives, without `+ file LICENSE`); None when a
    name does not map (`file LICENSE` alone)."""
    field = _LICENSE_FIELD.search(text)
    if field is None:
        return None
    names = (" ".join(re.sub(r"\+?\s*file\s+LICEN[CS]E", "", part).split()) for part in field["value"].split("|"))
    found = [_R_LICENSES.get(name, name) for name in names if name]
    return " OR ".join(found) if found and all(re.fullmatch(r"[\w.+-]+", name) for name in found) else None


DESCRIPTION_LICENSE = declared_license_reader(
    name="DESCRIPTION license", files=(DESCRIPTION,), languages=R, declared=_r_license
)


def _renv_project(path: str, text: str) -> Iterator[Fact]:
    """A project whose .Rprofile activates renv is an analysis restoring its packages from renv.lock."""
    if "renv/activate.R" in text:
        yield Application(origin=Origin(path=path), manager="R packages")


RENV_PROJECT = SettingsReader(name="renv projects", files=(".Rprofile",), read=_renv_project)
R_PACKAGES = PackageManager(
    name="R packages",
    languages=R,
    lock=Lock.APPLICATIONS,
    applications_by_default=False,
    lock_hint="commit renv.lock (renv::snapshot()), so the analysis runs with the package versions it was tested with",
)
