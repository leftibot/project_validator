"""Auxiliary code: code that is not the product's, judged at half weight (its failures are failures).

Non-vendored code is the product's by default, tooling, docs and examples too (docs/rules.md section 3), except a
language written only in tests (see `implied`): a Rust crate's Python test helpers. The repository file
(`project_validator.named`) names exact files and directories; `--auxiliary` names more, for trying things, by role
(`tooling`, `test`…), language or ecosystem (`python`), or directory (`scripts/`).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace

from project_validator import policy_tables
from project_validator.ecosystems import formats, registered
from project_validator.facts import Fact, Facts, Origin
from project_validator.facts.roles import (
    AUXILIARY,
    AUXILIARY_UNITS,
    ROLE_NAMES,
    fixture_data,
    loose_example,
    role,
)
from project_validator.facts.tools import owner, within
from project_validator.facts.wellformed import parsed_formats
from project_validator.words import folder


@dataclass(frozen=True, slots=True, kw_only=True)
class AuxiliaryCode(Fact):
    """The code named auxiliary by `--auxiliary`, `--primary` or by being written only in auxiliary code."""

    named: tuple[str, ...]
    implied: tuple[str, ...] = ()
    primary: tuple[str, ...] = ()
    # Ecosystems' own code (a documentation site's hooks): (path, the ecosystem's label).
    own: tuple[tuple[str, str], ...] = ()


# The score scope's key for the lists given on the command line (`NamedCode.scope`; `--only` and `--skip` too).
COMMAND_LINE_KEY = "command line"


@dataclass(frozen=True, slots=True, kw_only=True)
class UnreadOwnCode(Fact):
    """A configuration naming an ecosystem's own code that does not parse (the origin; Sphinx's conf.py): the code it
    names stays product (#714)."""

    ecosystem: str
    reason: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Failsafe(Fact):
    """Auxiliary code or data the failsafe made product (docs/rules.md section 3): what named it in the unit (the
    origin), and its share of the unit's code lines or data files, or of the repository's for a unit with none of the
    product's."""

    names: tuple[str, ...]
    percent: int
    kind: str = "code"
    of_repository: bool = False


_FAILSAFE = policy_tables.load("score")["tiers"]["auxiliary"]
CODE_FORMATS = frozenset(_FAILSAFE["code_formats"])
TOOL_WRITTEN = frozenset(_FAILSAFE["tool_written"])


def measured_as(language: str | None) -> str:
    """How the failsafe counts a file of `language`: "code" (lines), "data" (files), or "" (not counted)."""
    if language is None:
        return ""
    if language in CODE_FORMATS or language not in formats():
        return "code"
    return "data" if language in parsed_formats() else ""


@dataclass(frozen=True, slots=True, kw_only=True)
class NamedCode(Fact):
    """What decides which code is judged, for the report and the score: the repository file's entries (path, reason)
    and the lists given on the command line. There is none when nothing is named."""

    auxiliary: tuple[tuple[str, str], ...] = ()
    test_data: tuple[tuple[str, str], ...] = ()
    vendored: tuple[tuple[str, str], ...] = ()
    # `--auxiliary`, `--primary` and `--exclude` as given.
    given: tuple[tuple[str, tuple[str, ...]], ...] = ()

    def scope(self) -> dict[str, object]:
        """The lists as the score records them; empty when nothing is named."""
        found: dict[str, object] = {}
        if self.auxiliary:
            found["auxiliary"] = dict(self.auxiliary)
        if self.test_data:
            found["test-data"] = dict(self.test_data)
        if self.vendored:
            found["vendored"] = dict(self.vendored)
        if given := {option: list(names) for option, names in self.given if names}:
            found[COMMAND_LINE_KEY] = given
        return found


def implied(role_: str) -> str:
    """The label for a language written only in code of `role_` (`only in test code`), auxiliary without
    `--auxiliary`."""
    return f"only in {role_} code"


# The label of test code, a unit of tests or test files beside product code (docs/rules.md section 3, #714).
TEST_CODE = implied("test")


def code_label(named: Selectors, path: str, language: str | None, role_: str) -> str:
    """What makes the code at `path` auxiliary: a name (`Selectors.matching`), or being test code; "" for product."""
    return named.matching(path, language) or (TEST_CODE if role_ == "test" else "")


def _role_only(name: str) -> str | None:
    """`tests only` for an `implied` test-code label; None for any other name."""
    role_ = name.removeprefix("only in ").removesuffix(" code")
    return f"{ROLE_NAMES.get(role_, role_)} only" if name == implied(role_) else None


def by_role(named: tuple[str, ...]) -> bool:
    """Whether every name of `named` is an `implied` role's (`only in test code`): auxiliary by its role, not by
    `--auxiliary` (#714)."""
    return all(_role_only(name) for name in named)


def auxiliary_label(named: tuple[str, ...]) -> str:
    """A short label for auxiliary code beside its language (upstream #549): `tests only`, the `--primary` label as
    is, and `auxiliary: docs, tooling` for `--auxiliary` names."""
    said = [only for name in named if (only := _role_only(name))]
    said += [name for name in named if not _role_only(name) and name.startswith(("only in ", "outside "))]
    if given := [name for name in named if not name.startswith(("only in ", "outside "))]:
        said.append(f"auxiliary: {', '.join(given)}")
    return ", ".join(said)


def place_name(name: str, unit: str = "", auxiliary: tuple[str, ...] | None = ()) -> str:
    """`C++`, `C++ in lib`, `C++ in the root`, `lib`, `Python (tests only)`: a language (or "") in `unit` (none for
    ""), with its auxiliary label; each caller passes the unit as it shows it (#914)."""
    where = folder(unit, slash=False)  # pragma: no mutate (None for False reads the same)
    shown = " in ".join(part for part in (name, where) if part)
    return f"{shown} ({auxiliary_label(auxiliary)})" if auxiliary else shown


def _languages_named(name: str) -> frozenset[str]:
    """The languages a lower-case name means: one language, or every language of an ecosystem."""
    return frozenset(
        language
        for ecosystem in registered()
        for language in ecosystem.languages
        if name in (language.lower(), ecosystem.label.lower())
    )


@dataclass(frozen=True, slots=True)
class Selectors:
    """The resolved `--auxiliary` and `--primary` names, used to tell auxiliary code from the product's.

    Each role, language and directory (without trailing slash) maps to the name given. A name is a role or language
    before a directory (`c++` is a language); a directory is anything else with a slash.
    """

    roles: Mapping[str, str]
    languages: Mapping[str, str]
    directories: Mapping[str, str]
    implied: frozenset[str] = frozenset()
    # `--primary` languages and directories (upstream #386); other code is auxiliary (`outside --primary ...`).
    # Formats are unaffected.
    primary_languages: frozenset[str] = frozenset()
    primary_directories: tuple[str, ...] = ()
    primary: str = ""
    # Ecosystems' own code: each label's languages, for which that code is the ecosystem's own, not auxiliary.
    owners: Mapping[str, frozenset[str]] = field(default_factory=dict)
    # The failsafe's units and kinds, where no name makes code or data auxiliary (see `failsafe`), and every unit.
    product_units: Mapping[tuple[str, str], Failsafe] = field(default_factory=dict)
    units: tuple[str, ...] = ()

    @classmethod
    def parse(
        cls,
        named: Iterable[str],
        implied_: Iterable[str] = (),
        primary: Iterable[str] = (),
        listed: Iterable[str] = (),
        own: Iterable[tuple[str, str]] = (),
    ) -> Selectors:
        """Resolve the names, the repository file's `listed` paths and ecosystems' `own` code (path, label);
        `ValueError` for an unknown name or a role given to `--primary`."""
        roles, languages, directories = _auxiliary(named, listed)
        owners = _owners(own, directories)
        primary_languages: dict[str, str] = {}
        primary_directories: dict[str, str] = {}
        for name in (primary := tuple(primary)):
            _language_or_directory("--primary", name, primary_languages, primary_directories)
        # Read only where `--primary` was given (`matching`).
        label = "outside " + " ".join(f"--primary {name}" for name in primary)
        return cls(
            roles,
            languages,
            directories,
            frozenset(implied_),
            frozenset(primary_languages),
            tuple(primary_directories),
            label,
            owners,
        )

    def failsafe(self, sources: Iterable[tuple[str, str | None, int]], units: Sequence[str]) -> Selectors:
        """These selectors, with no name making code (data) auxiliary in a unit where such code (data) is together
        `product_at` or more of the unit's code lines (data files), or of the repository's for a unit with none of the
        product's (2026-12-25). `sources`: each counted file's path, language and size (lines; 1 for data)."""
        units = tuple(units)
        sizes, names = self._counted(sources, units)
        everything = {kind: sum(total for (_, of), (total, _) in sizes.items() if of == kind) for _, kind in sizes}
        share = float(_FAILSAFE["product_at"])
        product = {}
        for (unit, kind), (total, named) in sizes.items():
            whole = named == total
            against = everything[kind] if whole else total
            if named and named >= share * against:
                found = Failsafe(
                    origin=Origin(path=unit),
                    names=tuple(sorted(names[unit, kind])),
                    percent=round(100 * named / against),
                    kind=kind,
                    of_repository=whole,
                )
                product[unit, kind] = found
        return self.with_failsafe(product.values(), units)

    def _counted(
        self, sources: Iterable[tuple[str, str | None, int]], units: tuple[str, ...]
    ) -> tuple[dict[tuple[str, str], list[int]], dict[tuple[str, str], set[str]]]:
        """By unit and kind: the size counted and the size named auxiliary, and what named it."""
        sizes: dict[tuple[str, str], list[int]] = {}
        names: dict[tuple[str, str], set[str]] = {}
        for path, language, size in sources:
            if not (kind := measured_as(language)):
                continue
            place = (owner(path, units), kind)
            counted = sizes.setdefault(place, [0, 0])
            counted[0] += size
            if (name := self._matching(path, language)) and name not in self.implied_labels:
                counted[1] += size
                names.setdefault(place, set()).add(name)
        return sizes, names

    def with_failsafe(self, found: Iterable[Failsafe], units: Sequence[str]) -> Selectors:
        """These selectors with the failsafe's `found` units applied."""
        product = {(fact.origin.path, fact.kind): fact for fact in found}
        return replace(self, product_units=product, units=tuple(units)) if product else self

    def matching(self, path: str, language: str | None, *, directory: bool = False) -> str:
        """The name that makes the code at `path` auxiliary (role, language, directory or implied); "" for product
        code, and for named code in a unit the failsafe makes product."""
        found = self._matching(path, language, directory=directory)
        if found and self.product_units and found not in self.implied_labels:
            kind = measured_as(language) or "code"
            return "" if (owner(path, self.units), kind) in self.product_units else found
        return found

    def named(self, path: str, language: str | None) -> str:
        """The name that would make the code at `path` auxiliary, the failsafe aside; "" for none, or tests only."""
        found = self._matching(path, language)
        return "" if found in self.implied_labels else found

    @property
    def implied_labels(self) -> frozenset[str]:
        """The labels `implied` gives (tests only), which the failsafe leaves as they are."""
        return frozenset(implied(role_) for role_ in AUXILIARY_UNITS)

    def _matching(self, path: str, language: str | None, *, directory: bool = False) -> str:
        purpose = role(path, directory=directory)
        if found := self.roles.get(purpose):
            return found
        if language is not None and (found := self.languages.get(language)):
            return found
        for parent, name in self.directories.items():
            # An ecosystem's own code is its own in its languages (a site's configuration, its build's "tests"), and
            # sets no definition file (no language) apart.
            owned = name in self.owners and (language is None or language in self.owners[name])
            if within(path, parent) and not owned:
                return name
        if not self.is_primary(path, language):
            return self.primary
        return implied(purpose) if language in self.implied and purpose in AUXILIARY_UNITS else ""

    def is_primary(self, path: str, language: str | None) -> bool:
        """Whether code is in `--primary`'s languages and directories (each when given). Formats and files of no
        language always are."""
        if language is None or language in formats():
            return True
        in_language = not self.primary_languages or language in self.primary_languages
        in_directory = not self.primary_directories or any(within(path, found) for found in self.primary_directories)
        return in_language and in_directory

    def apart(self, path: str, unit: str | None = None) -> str:
        """What sets a file apart from the code around it: a `matching` name, test fixture data, or an example's
        configuration in a unit that is not the example (upstream #188); "" when nothing does."""
        if found := self.matching(path, None):
            return found
        if fixture_data(path):
            return implied("test")
        return implied("example") if unit is not None and loose_example(path, unit) else ""


def _auxiliary(named: Iterable[str], listed: Iterable[str]) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    """The `--auxiliary` roles, languages and directories (with the `listed` paths), each mapped to the name given."""
    roles: dict[str, str] = {}
    languages: dict[str, str] = {}
    directories: dict[str, str] = {path: path for path in listed}
    for name in named:
        if name.lower() in AUXILIARY:
            roles.setdefault(name.lower(), name)
        else:
            _language_or_directory("--auxiliary", name, languages, directories)
    return roles, languages, directories


def _language_or_directory(option: str, name: str, languages: dict[str, str], directories: dict[str, str]) -> None:
    """Resolve a name given to `option` as a language, ecosystem or directory, else `ValueError`."""
    if found := _languages_named(name.lower()):
        for language in found:
            languages.setdefault(language, name)
    elif "/" in name and name.strip("/"):
        directories.setdefault(name.strip("/"), name)
    elif option == "--primary":
        raise ValueError(f"--primary {name}: not a language or ecosystem, or a directory (with a /)")
    else:
        roles_ = ", ".join(sorted(AUXILIARY))
        raise ValueError(f"{option} {name}: not a role ({roles_}), a language or ecosystem, or a directory (with a /)")


def _owners(own: Iterable[tuple[str, str]], directories: dict[str, str]) -> dict[str, frozenset[str]]:
    """Ecosystems' `own` code (path, label) added to `directories`; the languages of each such ecosystem."""
    wanted = set()
    for path, label in own:
        directories.setdefault(path, label)
        wanted.add(label)
    return {found.label: found.languages for found in registered() if found.label in wanted}


def _resolved(facts: Facts) -> Selectors:
    # The structure module reads these selectors when it makes the units.
    from project_validator.facts.structure import Unit

    named = facts.of(AuxiliaryCode)
    if not named:
        return Selectors.parse(())
    found, listed = named[0], (path for code in facts.of(NamedCode) for path, _ in code.auxiliary)
    parsed = Selectors.parse(found.named, found.implied, found.primary, listed, found.own)
    return parsed.with_failsafe(facts.of(Failsafe), [unit.directory for unit in facts.of(Unit)])


def selectors(facts: Facts) -> Selectors:
    """The project's resolved `Selectors`, computed once."""
    return facts.once(_resolved)


__all__ = [
    "TEST_CODE",
    "AuxiliaryCode",
    "Failsafe",
    "NamedCode",
    "Selectors",
    "UnreadOwnCode",
    "auxiliary_label",
    "by_role",
    "code_label",
    "implied",
    "place_name",
    "selectors",
]
