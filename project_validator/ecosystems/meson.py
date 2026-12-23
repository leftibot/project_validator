"""Meson build files, judged as a format: formatted, analysed, and Meson's own warnings fail CI.

The build system itself is read by `build_systems.meson`.
"""

from __future__ import annotations

from project_validator.ecosystems.model import Ecosystem
from project_validator.facts.analysis import analysed, analyzer
from project_validator.facts.formatting import Enforcement, flagged, format_tool
from project_validator.facts.practices import Practice, PracticeName, Wording, always, required
from project_validator.facts.settings import file_reader
from project_validator.facts.tools import combined, defined_by, starts, when
from project_validator.text import pattern

MESON = "Meson"
MESON_ONLY = frozenset({MESON})

MESON_ECOSYSTEM = Ecosystem(
    label="Meson",
    links={"Meson": "https://mesonbuild.com/"},
    kind="format",
    languages=MESON_ONLY,
    source_names={"meson.build": MESON, "meson.options": MESON, "meson_options.txt": MESON},
    # meson format's settings (`meson.format`), not Meson code.
    ambiguous_suffixes={".format": None},
    ci_programs=(("meson",), ("muon",)),
)

# --- formatting -----------------------------------------------------------------------------------------------------

# meson format (Meson 1.5; `fmt` is its alias): `-q`/`--check-only` and `-d`/`--check-diff` check, `-i` rewrites, no
# option prints (https://mesonbuild.com/Commands.html#format). It reads a `meson.format` beside the build file.
MESON_FORMAT_SETTINGS = file_reader("meson format", ("meson.format",))
MESON_FORMAT = format_tool(
    name="meson format",
    languages=MESON_ONLY,
    can={Enforcement.CHECK: "meson format -q -r", Enforcement.APPLY: "meson format -i -r"},
    formats=flagged(
        ("meson", "format"),
        ("meson", "fmt"),
        checks=("-q", "--check-only", "-d", "--check-diff"),
        applies=("-i", "--inplace"),
    ),
    style=defined_by(files=(MESON_FORMAT_SETTINGS.name,)),
)

# muon analyzes and formats Meson files: `muon fmt -q` (or `-l`) checks, `-i` rewrites, no option prints; it reads
# settings only from `-c`. `muon analyze` fails on errors, and with `-Werror` on its warnings too.
MUON = combined(
    format_tool(
        name="muon",
        languages=MESON_ONLY,
        can={Enforcement.CHECK: "muon fmt -q meson.build", Enforcement.APPLY: "muon fmt -i meson.build"},
        formats=flagged(("muon", "fmt"), checks=("-q", "-l"), applies=("-i",)),
        style=defined_by(),
    ),
    analyzer(
        name="muon",
        languages=MESON_ONLY,
        how="muon analyze -Werror",
        analyses=when(starts(("muon", "analyze")), analysed),
        rules=defined_by(),
    ),
)

# --- warnings as errors ---------------------------------------------------------------------------------------------

WARNINGS_AS_ERRORS = Practice(
    name=PracticeName.WARNINGS_AS_ERRORS,
    languages=MESON_ONLY,
    requirements=always(
        required(
            pattern("meson --fatal-meson-warnings", r"(?<![\w-])meson\b[^\n]*\s--fatal-meson-warnings\b"),
            in_files=False,
        ),
        # getopt takes `-Werror` and `-W error` alike.
        required(pattern("muon analyze -Werror", r"(?<![\w-])muon\s+analyze\b[^\n]*\s-W\s*error\b"), in_files=False),
    ),
    any_one=True,
    words=Wording(
        kind="warnings as errors",
        hint="configure with meson setup --fatal-meson-warnings (or run muon analyze -Werror), so Meson's warnings "
        "fail CI",
    ),
)
