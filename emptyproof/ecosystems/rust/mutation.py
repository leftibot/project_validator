"""Rust's mutation testing tool: cargo-mutants, configured in `.cargo/mutants.toml`. Its skips are suppressions
(docs/rules.md section 7): `#[mutants::skip]` on a function, and the functions (`exclude_re`) and files
(`exclude_globs`) the configuration leaves out."""

from __future__ import annotations

import re
from collections.abc import Iterator

from emptyproof.ecosystems.rust import RUST_LANGUAGE
from emptyproof.facts import Setting
from emptyproof.facts.mutation import incremental_when, mutation_tool
from emptyproof.facts.settings import SettingsReader, toml_settings
from emptyproof.facts.suppressions import FILE, Disabler, Marker, listed
from emptyproof.facts.tools import defined_by

CARGO_MUTANTS_SETTINGS = SettingsReader(
    name="cargo-mutants",
    files=(".cargo/mutants.toml",),
    read=lambda path, text: toml_settings("cargo-mutants", path, text),
)


# `--in-diff` mutates only a diff's changes.
_CARGO_MUTANTS = incremental_when("cargo", "mutants", options=("--in-diff",))


CARGO_MUTANTS = mutation_tool(
    name="cargo-mutants",
    languages=RUST_LANGUAGE,
    how="cargo mutants",
    runs=_CARGO_MUTANTS,
    defined=defined_by(files=(CARGO_MUTANTS_SETTINGS.name,)),
    incremental_how="cargo mutants --in-diff <changes.diff>",
)


def _excluded(setting: Setting) -> Iterator[tuple[str, ...]]:
    """Each function regex and file glob the configuration keeps from mutation."""
    if setting.key == "exclude_re":
        yield from ((pattern, FILE) for pattern in listed(setting.value))
    elif setting.key == "exclude_globs":
        yield from ((glob, FILE, glob) for glob in listed(setting.value))


CARGO_MUTANTS_EXCLUDED = Disabler(tool="cargo-mutants", settings="cargo-mutants", disabled=_excluded)
# `#[mutants::skip]`, or `#[cfg_attr(test, mutants::skip)]`; a reason is a comment after it or on the line above.
CARGO_MUTANTS_SKIP = Marker(
    tool="cargo-mutants",
    languages=RUST_LANGUAGE,
    pattern=re.compile(r"\bmutants::skip\b(?P<codes>)(?:[^\n/]*//(?P<reason>[^\n]*))?"),
)
