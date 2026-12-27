"""What the project names auxiliary, test data or vendored, and the lists given on the command line (docs/rules.md,
section 3): every entry is shown, so naming code is never silent."""

from __future__ import annotations

from collections.abc import Iterator

from project_validator.about.detail import Detail
from project_validator.facts import Facts
from project_validator.facts.auxiliary import Failsafe, NamedCode, UnreadOwnCode
from project_validator.named import FILE_NAME, named_entry, named_option

_GROUP = "Named code"


def named_code(facts: Facts) -> Iterator[Detail]:
    """One detail per repository file entry, then one per option given, one per configuration of an ecosystem's own
    code that does not parse, and one per unit the failsafe made product."""
    for code in facts.of(NamedCode):
        named = (("auxiliary", code.auxiliary), ("test data", code.test_data), ("vendored", code.vendored))
        for subject, entries in named:
            for path, reason in entries:
                text = f"{named_entry(path, reason)}: {FILE_NAME}"
                yield Detail(group=_GROUP, subject=subject, text=text, data={"path": path, "reason": reason})
        for option, names in code.given:
            if names:
                text = named_option(option, names)
                yield Detail(group=_GROUP, subject=option, text=text, data={"names": list(names)})
    for unread in facts.of(UnreadOwnCode):
        text = f"{unread.origin.path} does not parse ({unread.reason}): the code it loads is product"
        where = {"path": unread.origin.path, "reason": unread.reason}
        yield Detail(group=_GROUP, subject=f"{unread.ecosystem}'s code", text=text, data=where)
    for found in facts.of(Failsafe):
        whose = "the repository's" if found.of_repository else "the unit's"
        unit, measure = found.origin.path, "code lines" if found.kind == "code" else "data files"
        text = f"{', '.join(found.names)} in {unit}: {found.percent}% of {whose} {measure}, so it is product"
        data: dict[str, object] = {
            "unit": unit,
            "names": list(found.names),
            "percent": found.percent,
            "kind": found.kind,
            "of_repository": found.of_repository,
        }
        yield Detail(group=_GROUP, subject="failsafe", text=text, data=data)
