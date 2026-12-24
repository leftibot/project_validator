"""Ruby's practices: the settings it asks for, and their wording (see `project_validator.facts.practices`)."""

from __future__ import annotations

import re

from project_validator.ecosystems.ruby import RUBOCOP_CORRECTS, RUBY_ONLY, STANDARD_CORRECTS, TEST_HELPERS
from project_validator.facts.practices import Practice, PracticeName, Wording, always, required, requirement_reader
from project_validator.text import Pattern, pattern


def _without(options: frozenset[str]) -> str:
    """A lookahead refusing a line that gives one of `options`."""
    return rf"(?![^\n]*\s(?:{'|'.join(map(re.escape, sorted(options)))})(?![\w-]))"


# rubocop -a corrects what it can and passes; it enforces nothing.
RUNS_RUBOCOP = rf"(?<![\w-])rubocop\b(?!\.yml|-){_without(RUBOCOP_CORRECTS)}|\bRuboCop::RakeTask\b"


RUNS_STANDARD = (
    rf"\bstandardrb\b{_without(STANDARD_CORRECTS)}|\brake\s+standard\b|\bStandard::RakeTask\b|\bstandard/rake\b"
)


RUBY_WARNINGS = Pattern(
    "Ruby warnings",
    re.compile(
        r"\bruby\s+(?:-\w+\s+)*-w\b|\bRUBYOPT\W+-[wW]\b|\$VERBOSE\s*=\s*true\b"
        r"|\.warnings\s*=\s*true\b|\.warning\s*=\s*true\b|^\s*--warnings\b",
        re.MULTILINE,
    ),
)


RUBY_LINTER = pattern("RuboCop or Standard", rf"{RUNS_RUBOCOP}|{RUNS_STANDARD}")


# Ruby warns only when asked; a linter stands in for compiler warnings.
# A Rakefile's `Rake::TestTask` with `t.warning = true` runs the tests with warnings on.
RUBY_WARNING_SETTINGS = requirement_reader(
    "Ruby warning settings", (".rspec", "Rakefile", "*.rake", *TEST_HELPERS), (required(RUBY_WARNINGS),)
)


WARNINGS = Practice(
    name=PracticeName.WARNINGS,
    languages=RUBY_ONLY,
    requirements=always(required(RUBY_WARNINGS), required(RUBY_LINTER, in_files=False, tools=("RuboCop", "Standard"))),
    reads=(RUBY_WARNING_SETTINGS.name,),
    words=Wording(
        kind="Ruby warning settings",
        hint="run Ruby with -w (RUBYOPT=-w, or --warnings in .rspec) and run RuboCop or Standard",
    ),
)
