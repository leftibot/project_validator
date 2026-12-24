"""Auxiliary code: code that is not the product's, judged at half weight (its failures are failures).

Non-vendored code is the product's by default, except a language written only in auxiliary code (see `implied`): a
C++ project's `scripts/release.py` is tooling. The repository file (`project_validator.named`) names exact files and
directories; `--auxiliary` names more, for trying things, by role (`tooling`, `test`…), language or ecosystem
(`python`), or directory (`scripts/`).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from project_validator.ecosystems import formats, registered
from project_validator.facts import Fact, Facts
from project_validator.facts.roles import (
    AUXILIARY,
    AUXILIARY_UNITS,
    DEFAULT_AUXILIARY,
    ROLE_NAMES,
    fixture_data,
    loose_example,
    role,
)
from project_validator.facts.tools import within


@dataclass(frozen=True, slots=True, kw_only=True)
class AuxiliaryCode(Fact):
    """The code named auxiliary by `--auxiliary`, `--primary` or by being written only in auxiliary code."""

    named: tuple[str, ...]
    implied: tuple[str, ...] = ()
    primary: tuple[str, ...] = ()
    # The languages written only in a few stray files (upstream #182; see `STRAY`).
    stray: tuple[str, ...] = ()


# The score scope's key for the lists given on the command line (`NamedCode.scope`; `--only` and `--skip` too).
COMMAND_LINE_KEY = "command line"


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


# Label for a language written only in a few stray files (a root helper script): auxiliary unless `--primary`
# names it.
STRAY = "only in a few stray files"


def implied(role_: str) -> str:
    """The label for a language written only in code of `role_` (`only in test code`), auxiliary without
    `--auxiliary`."""
    return f"only in {role_} code"


def _role_only(name: str) -> str | None:
    """`tests only` for an `implied` test-code label; None for any other name."""
    role_ = name.removeprefix("only in ").removesuffix(" code")
    return f"{ROLE_NAMES.get(role_, role_)} only" if name == implied(role_) else None


def auxiliary_label(named: tuple[str, ...]) -> str:
    """A short label for auxiliary code beside its language (upstream #549): `tests only`, the `--primary` or stray
    label as is, and `auxiliary: docs, tooling` for `--auxiliary` names."""
    said = [only for name in named if (only := _role_only(name))]
    said += [name for name in named if not _role_only(name) and name.startswith(("only in ", "outside "))]
    if given := [name for name in named if not name.startswith(("only in ", "outside "))]:
        said.append(f"auxiliary: {', '.join(given)}")
    return ", ".join(said)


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
    # Stray-file languages (see `STRAY`) not named by `--primary`.
    stray: frozenset[str] = frozenset()

    @classmethod
    def parse(
        cls,
        named: Iterable[str],
        implied_: Iterable[str] = (),
        primary: Iterable[str] = (),
        stray: Iterable[str] = (),
        listed: Iterable[str] = (),
    ) -> Selectors:
        """Resolve the names, and the repository file's `listed` paths; `ValueError` for an unknown name or a role
        given to `--primary`."""
        roles, languages, directories = _auxiliary(named, listed)
        primary_languages: dict[str, str] = {}
        primary_directories: dict[str, str] = {}
        for name in (primary := tuple(primary)):
            _language_or_directory("--primary", name, primary_languages, primary_directories)
        label = "outside " + " ".join(f"--primary {name}" for name in primary) if primary else ""
        return cls(
            roles,
            languages,
            directories,
            frozenset(implied_),
            frozenset(primary_languages),
            tuple(primary_directories),
            label,
            frozenset(stray) - frozenset(primary_languages),
        )

    def matching(self, path: str, language: str | None, *, directory: bool = False) -> str:
        """The name that makes the code at `path` auxiliary (role, language, directory or implied); "" for product
        code."""
        purpose = role(path, directory=directory)
        if found := self.roles.get(purpose):
            return found
        if language is not None and (found := self.languages.get(language)):
            return found
        if found := next((name for parent, name in self.directories.items() if within(path, parent)), ""):
            return found
        if not self.is_primary(path, language):
            return self.primary
        if language in self.stray:  # the whole language is auxiliary, tests and tools too
            return implied(purpose) if purpose in AUXILIARY else STRAY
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
    roles: dict[str, str] = {name: name for name in DEFAULT_AUXILIARY}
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


def selectors(facts: Facts) -> Selectors:
    """The project's resolved `Selectors`, computed once."""

    def resolve() -> Selectors:
        named = facts.of(AuxiliaryCode)
        if not named:
            return Selectors.parse(())
        found, listed = named[0], (path for code in facts.of(NamedCode) for path, _ in code.auxiliary)
        return Selectors.parse(found.named, found.implied, found.primary, found.stray, listed)

    return facts.shared("auxiliary", resolve)


__all__ = ["STRAY", "AuxiliaryCode", "NamedCode", "Selectors", "auxiliary_label", "implied", "selectors"]
