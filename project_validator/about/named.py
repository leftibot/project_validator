"""What the project names auxiliary, test data or vendored, and the lists given on the command line (docs/rules.md,
section 3): every entry is shown, so naming code is never silent."""

from __future__ import annotations

from collections.abc import Iterator

from project_validator.about.detail import Detail
from project_validator.facts import Facts
from project_validator.facts.auxiliary import NamedCode
from project_validator.named import COMMAND_LINE, FILE_NAME

_GROUP = "Named code"


def named_code(facts: Facts) -> Iterator[Detail]:
    """One detail per repository file entry, then one per option given."""
    for code in facts.of(NamedCode):
        named = (("auxiliary", code.auxiliary), ("test data", code.test_data), ("vendored", code.vendored))
        for subject, entries in named:
            for path, reason in entries:
                text = f"{path}: {reason} ({FILE_NAME})"
                yield Detail(group=_GROUP, subject=subject, text=text, data={"path": path, "reason": reason})
        for option, names in code.given:
            if names:
                text = f"{option} {' '.join(names)}: {COMMAND_LINE}"
                yield Detail(group=_GROUP, subject=option, text=text, data={"names": list(names)})
