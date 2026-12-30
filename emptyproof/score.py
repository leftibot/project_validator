"""The tooling score (upstream #295), version 1: how many of the quality gates that apply to a project are in place.

**100% means every applicable gate is in place for every part of the project.** A *slot* is one check's result for
a language in a unit; whole-project gates (a licence, CI) are one slot each.

- **Fill.** Each slot fills the mean of its lines' worth (`Result.histogram`, by cause: `policy/causes.toml`, #930). A
  skip is no slot; a failure fills the lines its gates reach (`Result.floor`), and an unknown what the facts read earn,
  so hiding files never helps. Tools reaching only part of the code fill by that share of lines (`Result.share`,
  upstream #333).
- **Weight.** A check's priority (`PRIORITY`, upstream #492) multiplies its slots. A language's core slots weigh its
  share of its unit's product lines (`sizes`, upstream #331), and each unit's slots its share of the project's
  (`unit_sizes`, upstream #483), both at least `FLOOR`. Auxiliary code (`--auxiliary`) weighs half, never more than
  core, and skips product-only gates (`NOT_FOR_AUXILIARY`). `PENALTY` checks (defects the validator finds itself)
  only take points away.
- **Pooled.** `percent = 100 * filled / slots`.
- **Extra credit**, only where more tools find more (`EXTRA_CREDIT`): a second distinct tool family earns a quarter
  slot, a third a tenth. It is **held** until every slot is filled, so 100% always means every gate is in place.

Next steps are the unfilled slots, most points first. An unknown slot's unread items are next steps of their own
instead, each worth its share of every slot it hides (upstream #586).
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from emptyproof import policy_tables
from emptyproof.addresses import place_id, step_id, unread_step_id
from emptyproof.core import Detail, Histogram, Placed, Result, Status, filled, histogram_of, reworded, worth
from emptyproof.facts import Facts
from emptyproof.facts.auxiliary import place_name
from emptyproof.facts.paths import directory_of
from emptyproof.hints import hint
from emptyproof.judging import FLOOR, NOT_FOR_AUXILIARY
from emptyproof.policy import UNREAD, unread_action
from emptyproof.runner import Report, product_only
from emptyproof.strength import COVERED, TurnedOff
from emptyproof.words import every, share

if TYPE_CHECKING:
    from emptyproof.losses import Losses

# Versions: 2 language share of unit (upstream #331); 3 findings earn nothing; 4 tool strength; 5 formatting-rule
# disables are free; 6 ruff and flake8 one family (upstream #440); 7 disabling non-bug lint rules is free, slots fill
# by strongest tool (upstream #295); 8 priorities replace levels (upstream #492); 9 defect-finding gates outweigh
# formatting; 10 unknowns fill their floor (upstream #478); 11 mutation testing reweighed; 12 unit share of project
# (upstream #483); 13 jscpd without a threshold only warns (upstream #477); 14 rules wrong for test code are free
# there (#558); 15 UNKNOWN replaces ERROR and ranks below FAIL (#929); 16 lines by cause: an after-merge warning
# keeps its pre-merge lines, strength has no cliff, folded languages keep their lines (#930); 17 auxiliary code's FAIL
# is a FAIL, and a unit of tests or templates is auxiliary (#934); 18 causes from one table, local checks by hand fail,
# a gate turned down warns (#931); 19 a breaching suppression zeroes its file's lines and costs no strength (#932);
# 20 every check full or penalty, a penalty fills its items without a defect, badges unscored (#933);
# 21 the tool-reach checks give each file the causes of the strongest tool reaching it (#937); 22 a setting on some
# targets counts for their files, the others' lines are absent (#938); 23 the content checks give each script, file or
# manifest its own cause, so a core-only script beside a failing one is no longer whole (#939); 24 each language folded
# into one result weighs at least the floor, as sizes do (#959); 25 committed third-party code warns in a place of
# its own, and dependency-management's units keep theirs (#911); 26 zsh is a language of its own, not asked
# static-analysis or warnings-as-errors (#881); 27 coverage skips declarations (.d.ts, .pyi), and type tests count
# as their tests (#879); 28 sanitizers skips Rust build-time code (#878); 29 fuzz-testing fails without a fuzz target,
# a fuzzer CI runs or property-based tests notwithstanding (#886); 30 a build tool credits only the build files it
# reads (#866); 31 Go's sanitizers: -race is the rest, plus -asan in a unit with cgo code (#873); 32 a linter fixing
# what nothing keeps warns (ruff, ESLint, Standard, oxlint, Biome, Deno, xo, RuboCop) (#880); 33 a rule
# switched off for some paths in configuration, with no reason, breaches its check as an inline one does (#876); 34
# every rule switched off for some paths in configuration puts them out of the tool's reach (#962); 35 a formatter's
# `off` never turned back on, or a whole-file skip, needs a reason (#883); 36 compiler warnings without the
# language's core (`policy/warning_cores.toml`) fail (#868); 37 Rust's are rustc's defaults not lowered and an
# allow-by-default group, clippy no longer among them, and `-D clippy::all` denies warnings (#869); 38 C# and F#'s
# are a CI build keeping the defaults, and EnforceCodeStyleInBuild is code-formatting (#870); 39 Java's core is
# -Xlint, Scala's gains -unchecked, and Kotlin's is a CI build keeping kotlinc's defaults (#871); 40 Python's core is a
# test run keeping the default warnings and -X dev the rest; one category as errors warns (#872); 41 an unprefixed
# #[allow] weakens rustc, not clippy, and its lints all find bugs (#898); 42 undocumented_unsafe_blocks denied counts
# only in its own package and run (#900); 43 cargo's global options hide no test, coverage, fuzz or Miri run (#901);
# 45 a Rust sanitizer alone is the core, Miri the rest, each counting where its test run or Cargo configuration
# reaches (#902); 49 an outside CI service nothing shows running, as the only CI, makes ci-present UNKNOWN (#887);
# 50 pre-commit.ci and the Scala Steward action, which cannot wait, warn as updaters without a cooldown (#888); 51 a
# test filter not read is unknown, and a test file no run naming paths selects fails tests-run (#889); 52 a suppression
# marker inside a string literal is none (#969); 53 each role is judged as the table of section 3 says: tests and named
# code beside the product and the site's code in places of their own, and the failsafe (#714); 54 inline suppressions in
# examples, tooling and tests are judged, test data's are not (#712); 55 cppcheck without a non-zero --error-exitcode
# cannot fail CI (#781); 56 a word an unlisted program's option may take leaves its reach unknown, and a bare word
# naming nothing is no path of a tool given only paths (#757); 57 words a command prints name no compiler (#923); 58 a
# job is a platform only when it builds or tests (#773); 59 Emscripten is its own compiler and platform (#725); 60 a
# `--preset` configure builds the build type its preset gives, one not read is unknown (#767); 61 a job's own clone of
# the change is the project (#771); 62 a BSD text with a further condition is no BSD-3-Clause (#789); 63 Bazel's
# platform configs follow the command line too (#916); 64 Automake's standard targets run their -local and -hook targets
# (#924); 65 dependency-audit is asked of C and C++ dependencies Conan declares, read from a committed conan.lock
# (#734); 66 sanitizers judges code only some platforms build by the CI jobs on those platforms (#694); 67 decent_ci's
# builds are jobs, its tolerated tests warn, and a share not read leaves them unknown (#779); 68 CI that runs only after
# merge makes ci-present WARN, only by hand FAIL (#917); 69 Cython is recognised, judged by cython-lint (#925); 70 a
# ClusterFuzzLite or CIFuzz step counts only for its `language` and where it can fail CI (#890); 71 which checks skip
# for C/C++ another ecosystem builds, and which a run after merge passes, move to policy/score.toml, no score changing
# (#899); 72 a tsc or vitest type check is strict as the nearest tsconfig.json it reads is, not only the one where it
# runs (#903); 73 noqa in any case, a whole file's `# ruff: noqa` or `# flake8: noqa`, pylint's `disable-next` and
# spaced `disable = a, b`, and `no mutate` after other pragmas are suppressions (#904); 74 checkov, KICS and `trivy
# config` failing on findings make a Dockerfile's warnings errors, not only hadolint (#906); 75 mypy's `ignore_errors =
# 1` is a suppression, `coverage run --debug` takes a value, a crate is found by Cargo's packages, and `docker compose
# build` reads its services' Dockerfiles (#913); 76 a bare `./gradlew` runs its defaultTasks (#966); 77 .NET analyzer
# packages and EnforceCodeStyleInBuild count only where the build fails on their findings (#964); 78 a
# `.cargo/config.toml` below the root is read (#968); 79 `cargo -C sub` runs in sub (#967); 80 a command not read
# where CI runs only late may be a step, so ci-present's placeholder is unknown (#973); 81 Meson's `files()` names a
# target's sources (#976); 82 Bazel's host config is expanded where `--enable_platform_specific_config` is, so a
# later option wins (#927); 83 a go.mod with no Go code below it is no Go project (#980); 84 a shell function's
# commands are judged where it is called, a sourced script's too, and one never called runs nothing (#804); 85 what
# a documentation site's build copies or loads is the site's code (#979); 86 a boolean CMake cache variable is the
# switch an `option()` is (#996); 87 mutant_strain is a mutation tool for C and C++ (#981).
SCORE_VERSION = "87"
# Digest of the scored policy files (`policy_tables.SCORED`): a test fails if they change without a new SCORE_VERSION
# and prints the new digest.
POLICY_DIGEST = "79fac74ffe180881"

# The policy tables, with their reasons: policy/score.toml (upstream #440).
_TABLE = policy_tables.load("score")
# Check -> its priority group's weight; other checks weigh `DEFAULT_PRIORITY`.
PRIORITY: Mapping[str, float] = {
    check: group["weight"] for group in _TABLE["priority"]["groups"].values() for check in group["checks"]
}
DEFAULT_PRIORITY: float = _TABLE["priority"]["default"]

# Defects the validator finds itself (`scored = "penalty"`): they can take points away but never add them.
PENALTY = frozenset(check for check, scored in _TABLE["scored"].items() if scored == "penalty")
# Gates where more tools find more, and the credit for the 2nd, 3rd, ... distinct tool family in a slot.
EXTRA_CREDIT = frozenset(_TABLE["extra_credit"]["checks"])
EXTRA: tuple[float, ...] = tuple(_TABLE["extra_credit"]["steps"])
# Tools counted as one for extra credit: reimplementations of each other's rules.
FAMILIES: Mapping[str, str] = dict(_TABLE["families"])

CORE, AUXILIARY, PROJECT = "core", "auxiliary", "project"
_WEIGHT: Mapping[str, float] = {tier: found["weight"] for tier, found in _TABLE["tiers"].items()}

# (ecosystem label, unit) -> share of the unit's product lines.
type Sizes = Mapping[tuple[str, str], float]
# unit -> share of the project's product lines.
type UnitSizes = Mapping[str, float]


def weight_of(tier: str) -> float:
    """A slot's weight for `tier` (`CORE`, `AUXILIARY`, `PROJECT`), before language share."""
    return _WEIGHT[tier]


def priority_of(check: str) -> float:
    """`check`'s slot multiplier (see `PRIORITY`)."""
    return PRIORITY.get(check, DEFAULT_PRIORITY)


def family(tool: str) -> str:
    """A tool's extra-credit family: its bundle (`golangci-lint's gosec`), its original, or itself."""
    bundle, separator, _ = tool.partition("'s ")
    return bundle if separator else FAMILIES.get(tool, tool)


def _booked(causes: tuple[str, ...], *, reached: bool) -> str:
    """The ledger's row for lines short of the bar (#931): code no run reaches beside code one does is `reach`; other
    lines book by their first cause (when it runs, then core and rest, then the tool)."""
    return "reach" if causes == ("absent",) and reached else causes[0]


@dataclass(frozen=True, slots=True, kw_only=True)
class Cell:
    """One slot: a check's result for a language in a unit (or for the whole project)."""

    check: str
    ecosystem: str  # "" for the whole project
    unit: str  # "" for the whole project
    tier: str
    status: Status
    tools: tuple[str, ...]
    message: str = ""
    hint: str = ""
    # See `Result.share`.
    share: float = 1.0
    # See `Result.floor`.
    floor: float = 0.0
    # The language's share of its unit's product lines (see `sizes`).
    size: float = 1.0
    # The unit's share of the project's product lines (see `unit_sizes`).
    unit_size: float = 1.0
    # Each tool's strength (see `emptyproof.strength`), in `tools` order; empty when none is weakened.
    strengths: tuple[float, ...] = ()
    # See `Result.causes`.
    causes: tuple[str, ...] = ()
    # See `Result.lines`.
    lines: Histogram = ()
    # For an UNKNOWN, the details of what was not read (`policy.UNREAD`), each a next step of its own.
    unread: tuple[str, ...] = ()

    @property
    def place(self) -> str:
        return place_id(self.check, self.ecosystem, self.unit, auxiliary=self.tier == AUXILIARY)

    @property
    def lost(self) -> float:
        """The slots it lacks: weight minus filled."""
        return self.weight - self.filled

    @property
    def strength(self) -> float:
        """The strongest tool's strength; below `COVERED` the gate warns, turned down (`turned_down`)."""
        return max(self.strengths, default=1.0)

    @property
    def passes(self) -> bool:
        """Whether it passes (a tool below `COVERED` warns: `turned_down`)."""
        return self.status is Status.PASS

    @property
    def power(self) -> float:
        """The tools' mean strength, which scales extra credit."""
        return sum(self.strengths) / len(self.strengths) if self.strengths else 1.0

    @property
    def weight(self) -> float:
        """Tier weight times priority, and for core slots language and unit size. An auxiliary slot never weighs more
        than a core one, so naming code auxiliary never makes gaps cost more."""
        size = max(FLOOR, self.size)
        if self.tier == CORE:
            tier = weight_of(CORE) * size
        elif self.tier == AUXILIARY:
            tier = min(weight_of(AUXILIARY), weight_of(CORE) * size)
        else:
            return weight_of(self.tier) * priority_of(self.check)
        return tier * max(FLOOR, self.unit_size) * priority_of(self.check)

    @property
    def histogram(self) -> Histogram:
        """Its lines by cause (see `core.histogram_of`)."""
        return self.lines or histogram_of(self.status, self.share, self.floor, self.causes)

    @property
    def reach(self) -> float:
        """How far the gate is in place, before tool strength (no cliff: strength multiplies it, #930); for `PENALTY`,
        the share of its items without a defect (#933)."""
        return filled(self.histogram)

    @property
    def fill(self) -> float:
        """Reach times strength, so turning a tool off shows in the score."""
        return self.reach * self.strength

    @property
    def filled(self) -> float:
        return self.weight * self.fill

    def lacks(self) -> Iterator[tuple[str, float]]:
        """What the slot lacks, in slots, by cause (see `emptyproof.losses`); sums to weight minus filled. Each
        line lacks what its causes are short of, and what its tool's strength leaves of the rest."""
        if self.check in PENALTY:
            yield (self.causes or ("found",))[0], self.weight - self.filled
            return
        lines = self.histogram
        reached = any(causes != ("absent",) for causes, _ in lines)
        by_cause: defaultdict[str, float] = defaultdict(float)
        for causes, part in lines:
            value, slots = worth(causes), self.weight * part
            # Each line's own cause is no other line's (passing, short of the bar, absent, not known).
            if causes:  # lines that pass lose nothing but what is turned off
                by_cause[_booked(causes, reached=reached)] = slots * (1.0 - value)
            by_cause["turned-off"] += slots * value * (1.0 - self.strength)
        yield from ((cause, slots) for cause, slots in by_cause.items() if slots)

    @property
    def families(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(family(tool) for tool in self.tools))

    @property
    def extra(self) -> float:
        """Extra credit in slots, for each tool family past the first in an `EXTRA_CREDIT` gate whose strongest tool is
        at least `COVERED` strong."""
        if self.check not in EXTRA_CREDIT or not self.reach or self.strength < COVERED:
            return 0.0
        return sum(EXTRA[: max(0, len(self.families) - 1)]) * self.weight * self.reach * self.power

    @property
    def credit(self) -> float:
        """Slots filled and extra credit."""
        return self.filled + self.extra

    def as_dict(self) -> dict[str, object]:
        return {
            **slot_dict(self.check, self.ecosystem, self.unit, self.tier),
            "tier": self.tier,
            "status": str(self.status),
            "tools": list(self.tools),
            "weight": self.weight,
            "filled": self.filled,
            "extra": _number(self.extra),
            "strength": _number(self.strength),
        }


def slot_dict(check: str, ecosystem: str, unit: str, tier: str) -> dict[str, object]:
    """A slot's JSON identity, with its place id."""
    place = place_id(check, ecosystem, unit, auxiliary=tier == AUXILIARY)
    return {"check": check, "ecosystem": ecosystem, "unit": unit, "place": place}


def where(ecosystem: str, unit: str) -> str:
    """`C++ in lib`; the root and whole-project units are left out."""
    return place_name(ecosystem, "" if unit == "." else unit)


# How a step for an unread item is named where a step names its check.
UNREAD_GATE = "not read"


@dataclass(frozen=True, slots=True, kw_only=True)
class NextStep:
    """A slot not filled, or an unread item hiding slots (`unread`), and what filling them is worth."""

    check: str  # "" for an unread item
    ecosystem: str
    unit: str
    tier: str
    status: Status
    points: float  # how much the percent rises
    message: str = ""
    hint: str = ""
    # The detail of the unread item (see `Cell.unread`); "" for a slot's own step.
    unread: str = ""
    # The places of the slots it fills, the heaviest first.
    hides: tuple[str, ...] = ()

    @property
    def gate(self) -> str:
        """The check, or `UNREAD_GATE`."""
        return self.check or UNREAD_GATE

    @property
    def where(self) -> str:
        """`C++ in lib`, or an unread item's file and line."""
        return Detail.of(self.unread).where if self.unread else where(self.ecosystem, self.unit)

    @property
    def todo(self) -> str:
        """What to do: the hint, else the message; for an unread item, what was not read and the action."""
        if self.unread:
            return "; ".join(part for part in (self.message, self.hint) if part)
        return self.hint or self.message

    def describe(self, *, worth: bool = True) -> str:
        """`coverage (C++ in lib): +4.2 points; consider running gcovr in CI`; the points only when `worth`."""
        where = f"{self.gate} ({self.where})" if self.where else self.gate
        said: list[str] = []
        if worth:
            said.append(f"+{_points(self.points)} points")
        if todo := self.todo if self.unread else self.hint:
            said.append(todo)
        return f"{where}: {'; '.join(said)}" if said else where

    @property
    def id(self) -> str:
        """Where the step is listed (see `emptyproof.addresses`)."""
        if self.unread:
            return unread_step_id(self.unread)
        return step_id(self.check, self.ecosystem, self.unit, auxiliary=self.tier == AUXILIARY)

    def as_dict(self) -> dict[str, object]:
        slot = slot_dict(self.check, self.ecosystem, self.unit, self.tier)
        return {
            "id": self.id,
            **slot,
            # Every other step hides its own place first, so `or True` here would change nothing.
            "place": self.hides[0] if self.unread else slot["place"],  # pragma: no mutate
            "tier": self.tier,
            "status": str(self.status),
            "points": round(self.points, 2),
            "message": self.message,
            "hint": self.hint,
            "unread": Detail.of(self.unread).as_dict() if self.unread else None,
            "hides": list(self.hides),
        }


@dataclass(frozen=True, slots=True, kw_only=True)
class Score:
    filled: float
    slots: float
    extra_slots: float
    cells: tuple[Cell, ...]
    next_steps: tuple[NextStep, ...] = field(default=())
    # Tool -> (config turn-off, suppression-comment turn-off), from `emptyproof.strength.causes`.
    weakened: Mapping[str, tuple[float, float]] = field(default_factory=dict)
    # What decided which code was judged (`NamedCode.scope`); empty when nothing did.
    scope: Mapping[str, object] = field(default_factory=dict)

    @property
    def base(self) -> float:
        """The share of the slots filled, in percent."""
        return 100.0 * self.filled / self.slots if self.slots else 100.0

    @property
    def complete(self) -> bool:
        return math.isclose(self.filled, self.slots)

    @property
    def extra(self) -> float:
        """Extra credit in percent, counted once every slot is filled."""
        return 100.0 * self.extra_slots / self.slots if self.slots and self.complete else 0.0

    @property
    def held(self) -> float:
        """Extra credit in percent, held until every slot is filled."""
        return 100.0 * self.extra_slots / self.slots if self.slots and not self.complete else 0.0

    @property
    def percent(self) -> float:
        return 100.0 + self.extra if self.complete else self.base

    @property
    def gates(self) -> int:
        """The slots in place: passing, as `--require` counts them (#935)."""
        return sum(1 for cell in self.cells if cell.passes)

    def in_place(self) -> str:
        """`41 of 47 gates in place`; `all 47 gates in place` once every slot is filled."""
        cells = len(self.cells)
        return f"{every(cells, 'gate') if self.complete else share(self.gates, cells, 'gate')} in place"

    def summary(self) -> str:
        """`87% · 41 of 47 gates in place`."""
        said = f"{floor_percent(self.percent)}% · {self.in_place()}"
        if self.complete:
            return f"{said}, +{credit(self.extra)} extra credit" if self.extra else said
        return f"{said} (+{credit(self.held)} extra credit held until every gate is in place)" if self.held else said

    def _tally(self, key: Callable[[Cell], str]) -> dict[str, tuple[float, float]]:
        """`key` of each slot -> (filled, slots)."""
        found: dict[str, tuple[float, float]] = {}
        for cell in self.cells:
            filled, slots = found.get(key(cell), (0.0, 0.0))
            found[key(cell)] = (filled + cell.filled, slots + cell.weight)
        return found

    def breakdown(self) -> dict[str, tuple[float, float]]:
        """Language -> (filled, slots); the whole project's own gates are under ""."""
        return self._tally(lambda cell: cell.ecosystem)

    def units(self) -> dict[str, tuple[float, float]]:
        """Unit -> (filled, slots) (upstream #295); whole-project gates are under ""."""
        return self._tally(lambda cell: cell.unit)

    def steps_for(self, check: str) -> tuple[NextStep, ...]:
        """The next steps that fill a slot of `check`: its own, and the unread items hiding one."""
        places = {cell.place for cell in self.cells if cell.check == check}
        return tuple(
            step
            for step in self.next_steps
            if step.check == check or (step.unread and not places.isdisjoint(step.hides))
        )

    def worth(self, check: str) -> float:
        """What `check`'s next steps are worth to it: its own, and its slots' share of the unread items'."""
        own = sum(step.points for step in self.next_steps if step.check == check)
        hidden = sum(cell.lost for cell in self.cells if cell.check == check and cell.unread)
        return own + 100.0 * hidden / self.slots if self.slots else own

    def check_of(self, place: str) -> str:
        """The check whose slot `place` is."""
        return next(cell.check for cell in self.cells if cell.place == place)

    @property
    def several_units(self) -> bool:
        return len({cell.unit for cell in self.cells} - {""}) > 1

    def losses(self) -> tuple[Losses, ...]:
        """Lost points by cause, heaviest first (see `emptyproof.losses`)."""
        from emptyproof.losses import losses  # imports this module

        return losses(self)

    def as_dict(self) -> dict[str, object]:
        scope = {"scope": dict(self.scope)} if self.scope else {}
        return {
            "version": SCORE_VERSION,
            "percent": round(self.percent, 2),
            "base": round(self.base, 2),
            "extra": round(self.extra, 2),
            "held": round(self.held, 2),
            "filled": _number(self.filled),
            "slots": _number(self.slots),
            "summary": self.summary(),
            "breakdown": {name: [_number(a), _number(b)] for name, (a, b) in self.breakdown().items()},
            "units": {name: [_number(a), _number(b)] for name, (a, b) in self.units().items()},
            "cells": [cell.as_dict() for cell in self.cells],
            "next_steps": [step.as_dict() for step in self.next_steps],
            "losses": [lost.as_dict() for lost in self.losses()],
            **scope,
        }


def _number(value: float) -> float | int:
    return int(value) if float(value).is_integer() else round(value, 2)


def floor_percent(value: float) -> int:
    """Whole points, rounded down (99.9999999 is 100)."""
    return math.floor(round(value, 6))


def credit(value: float) -> str:
    """Extra credit, in percent, as the score and the views show it: tenths below one point, whole points above."""
    return f"{value:.1f}" if value < 1 else str(floor_percent(value))


def _points(value: float) -> str:
    return str(_number(round(value, 1)))


def _product_lines(facts: Facts) -> tuple[dict[tuple[str, str], int], dict[str, int]]:
    """Product lines per (label, unit) and per unit; test, tooling, example and vendored code count as 0."""
    from emptyproof.ecosystems import registered
    from emptyproof.facts.roles import role
    from emptyproof.facts.structure import ContentLanguages, SourceFile, Unit
    from emptyproof.facts.tools import owner

    units = tuple(found.directory for found in facts.of(Unit)) or (".",)
    labels = {language: ecosystem.label for ecosystem in registered() for language in ecosystem.languages}
    lines: dict[tuple[str, str], int] = {}
    totals = dict.fromkeys(units, 0)
    for source in facts.of(SourceFile):
        if source.language not in labels:
            continue
        unit = owner(directory_of(source.path), units)
        key = (labels[source.language], unit)
        counted = source.lines if source.role == "product" else 0
        lines[key] = lines.get(key, 0) + counted
        totals[unit] = totals.get(unit, 0) + counted
    # Content found outside product folders (XSLT test data) adds no product lines.
    for content in facts.of(ContentLanguages):
        if role(content.origin.path, directory=True) != "product":
            lines.setdefault((content.ecosystem, owner(content.origin.path, units)), 0)
    return lines, totals


def sizes(facts: Facts) -> dict[tuple[str, str], float]:
    """Each ecosystem's share of its units' product lines; a language with only non-product code gets 0 (the floor).
    A unit with no product lines has no shares."""
    lines, totals = _product_lines(facts)
    return {key: count / totals[key[1]] for key, count in lines.items() if totals.get(key[1])}


def unit_sizes(facts: Facts) -> dict[str, float]:
    """Each unit's share of the project's product lines, counted as in `sizes`; none if there are no product lines."""
    _, totals = _product_lines(facts)
    whole = sum(totals.values())
    return {unit: count / whole for unit, count in totals.items()} if whole else {}


def _report_cells(report: Report, sizes_: Sizes, units: UnitSizes) -> Iterator[Cell]:
    """The report's slots: one per non-skipped place, or one for a whole-project check; excludes unscored checks and
    auxiliary places of product-only gates."""
    name = report.check.name
    if name in PENALTY and report.result.status is Status.PASS:
        return
    result = report.result
    if not result.places:
        if result.status is not Status.SKIP:
            yield _cell(name, "", "", PROJECT, result, ())
        return
    for place in result.places:
        tier = AUXILIARY if place.auxiliary else CORE
        if place.result.status is Status.SKIP or (tier == AUXILIARY and name in NOT_FOR_AUXILIARY):
            continue
        if name in PENALTY and place.result.status is Status.PASS:
            continue  # no defect found here: nothing to take away
        cell = _cell(name, place.ecosystem, place.unit, tier, place.result, place.tools)
        size = sizes_.get((place.ecosystem, place.unit), 1.0) * place.part
        yield replace(cell, size=size, unit_size=units.get(place.unit, 1.0))


def _cell(check: str, ecosystem: str, unit: str, tier: str, result: Result, tools: tuple[str, ...]) -> Cell:
    return Cell(
        check=check,
        ecosystem=ecosystem,
        unit=unit,
        tier=tier,
        status=result.status,
        tools=tools,
        message=result.message,
        hint=hint(result.details),
        share=result.share,
        floor=result.floor,
        causes=result.causes,
        lines=result.lines,
        unread=_unread(result),
    )


# A detail of what was not read, perhaps labelled by the language or format it is said of (`TOML: not read: ...`).
_UNREAD_DETAIL = re.compile(rf"^(?:[^:\n]+: )?({re.escape(UNREAD)}.*)$", re.DOTALL)


def _unread(result: Result) -> tuple[str, ...]:
    """An error's details of what was not read, each once, without the label of what it is said of."""
    if result.status is not Status.UNKNOWN:
        return ()
    found = ((detail, _UNREAD_DETAIL.match(detail)) for detail in result.details)
    return tuple(dict.fromkeys(reworded(match.group(1), detail) for detail, match in found if match))


def _rank(step: NextStep) -> tuple[float, str, str, str, str]:
    """Most points first, then by check, language, unit and unread item."""
    return (-round(step.points, 6), step.check, step.ecosystem, step.unit, step.unread)


_WEAKENED = "its tools are turned off more than half (strength {strength:.2f})"
# The cause of a gate whose tools are turned off more than half (`policy/causes.toml`).
TURNED_DOWN = "turned-down"
_WEAKENED_HINT = "turn back on what their configuration and the code's suppressions turn off, and fix what they find"


def _next_steps(cells: Sequence[Cell], slots: float) -> Iterator[NextStep]:
    """A step per slot not filled, except that a slot with unread items is filled by theirs (`_unread_steps`)."""
    yield from (
        NextStep(
            check=cell.check,
            ecosystem=cell.ecosystem,
            unit=cell.unit,
            tier=cell.tier,
            status=cell.status,
            points=100.0 * cell.lost / slots,
            message=cell.message,
            hint=cell.hint,
            hides=(cell.place,),
        )
        for cell in cells
        if not cell.passes and not cell.unread
    )
    yield from _unread_steps(cells, slots)


def _unread_steps(cells: Sequence[Cell], slots: float) -> Iterator[NextStep]:
    """A step per unread item, worth its share of each slot it hides: a slot's points split evenly over its items."""
    hidden: dict[str, list[Cell]] = {}
    for cell in cells:
        for found in cell.unread:
            hidden.setdefault(found, []).append(cell)
    for found, hiding in hidden.items():
        heaviest = sorted(hiding, key=lambda cell: -cell.weight)
        yield NextStep(
            check="",
            ecosystem="",
            unit="",
            tier=heaviest[0].tier,
            status=Status.UNKNOWN,
            points=sum(100.0 * cell.lost / slots / len(cell.unread) for cell in hiding),
            message=found.removeprefix(UNREAD),
            hint=unread_action(found),
            unread=found,
            hides=tuple(cell.place for cell in heaviest),
        )


def _weighed(cells: Iterable[Cell], strengths: Mapping[str, float]) -> tuple[Cell, ...]:
    """The cells with their tools' `strengths` (missing tools at full strength)."""
    return tuple(
        replace(cell, strengths=tuple(strengths.get(tool, 1.0) for tool in cell.tools))
        if any(tool in strengths for tool in cell.tools)
        else cell
        for cell in cells
    )


# The fewest points a re-enabling step must be worth to be shown.
SMALLEST_STEP: float = _TABLE["next_steps"]["smallest_step"]


def _restored(cell: Cell, off: TurnedOff) -> Cell:
    """`cell` with `off` turned back on."""
    found = cell.strengths or (1.0,) * len(cell.tools)
    strengths = (
        min(1.0, strength + off.weight) if tool == off.tool else strength
        for tool, strength in zip(cell.tools, found, strict=True)
    )
    return replace(cell, strengths=tuple(strengths))


def _reenabled(cells: Sequence[Cell], slots: float, turned: Iterable[TurnedOff]) -> Iterator[NextStep]:
    """A next step for each disabled bug-finding diagnostic whose re-enabling restores points or extra credit."""
    for off in turned:
        # A gate in place, or one only its tools' strength holds back (`turned_down`).
        found = [cell for cell in cells if off.tool in cell.tools and (cell.passes or cell.causes == (TURNED_DOWN,))]
        points = 100.0 * sum(_restored(cell, off).credit - cell.credit for cell in found) / slots
        if points >= SMALLEST_STEP:
            yield NextStep(
                check=found[0].check,
                ecosystem=found[0].ecosystem,
                unit=found[0].unit,
                tier=found[0].tier,
                status=found[0].status,
                points=points,
                message=f"re-enable {off.diagnostic} in {off.path} ({off.tool})",
                hint=f"re-enable {off.diagnostic} in {off.path} and fix what {off.tool} finds"
                + (f"; {off.why}" if off.why else ""),
                hides=tuple(cell.place for cell in found),
            )


def score(
    reports: Iterable[Report],
    sizes: Sizes | None = None,
    strengths: Mapping[str, float] | None = None,
    turned_off: Iterable[TurnedOff] = (),
    weakened: Mapping[str, tuple[float, float]] | None = None,
    units: UnitSizes | None = None,
) -> Score:
    """The score of a run's reports, weighed by priority, `sizes`, `units` and tool `strengths`.

    Missing sizes, unit shares and strengths count in full; given shares count at least `FLOOR`.
    """
    weakened_reports = turned_down(reports, strengths or {})
    found = (cell for report in weakened_reports for cell in _report_cells(report, sizes or {}, units or {}))
    cells = _weighed(found, strengths or {})
    slots = sum(cell.weight for cell in cells)
    steps = (*_next_steps(cells, slots), *_reenabled(cells, slots, turned_off))
    return Score(
        filled=sum(cell.filled for cell in cells),
        slots=slots,
        extra_slots=sum(cell.extra for cell in cells),
        cells=cells,
        next_steps=tuple(sorted(steps, key=_rank)),
        weakened=dict(weakened or {}),
    )


def _statuses(result: Result) -> list[Status]:
    """Each slot's status: its places', or the result's own for a check of the whole project."""
    return [place.result.status for place in result.places] or [result.status]


def turned_down(reports: Iterable[Report], strengths: Mapping[str, float]) -> tuple[Report, ...]:
    """The `reports` with each passing place whose strongest tool is below `COVERED` warned, turned down (#931); at
    no strength it is absent. A report warned so takes its worst place's status and causes."""
    return tuple(_turned_down(report, strengths) for report in reports)


def _turned_down(report: Report, strengths: Mapping[str, float]) -> Report:
    places = tuple(_weak_place(place, strengths) for place in report.result.places)
    if places == report.result.places:
        return report
    # A place changed, so there is at least one: `max` needs no default.
    worst = max(places, key=lambda place: place.result.status.severity).result
    if worst.status.severity <= report.result.status.severity:
        return replace(report, result=replace(report.result, places=places))
    result = replace(report.result, status=worst.status, causes=worst.causes, places=places)
    return replace(report, result=result)


def _weak_place(place: Placed, strengths: Mapping[str, float]) -> Placed:
    strength = max((strengths.get(tool, COVERED) for tool in place.tools), default=COVERED)
    if place.result.status is not Status.PASS or strength >= COVERED:
        return place
    message = "; ".join(filter(None, (place.result.message, _WEAKENED.format(strength=strength))))
    status, causes = (Status.WARN, (TURNED_DOWN,)) if strength else (Status.FAIL, ())
    weak = replace(place.result, status=status, message=message, causes=causes).with_details(_WEAKENED_HINT)
    return replace(place, result=weak)


def _not_in_place(reports: Sequence[Report], check: str) -> str | None:
    """`tests-run: 2 of 5 slots not in place`, or None when every slot passes or does not apply.

    In place goes by status (#935), so a check the score leaves out counts too; a turned-down tool warns (#931)."""
    statuses = [status for report in reports if report.check.name == check for status in _statuses(report.result)]
    slots = [status for status in statuses if status is not Status.SKIP]
    if missing := sum(1 for status in slots if status is not Status.PASS):
        return f"{check}: {share(missing, len(slots), 'slot')} not in place"
    return None


def shortfalls(
    found: Score,
    reports: Sequence[Report],
    *,
    require: Iterable[str] = (),
    min_completeness: float | None = None,
    product: bool = False,
) -> list[str]:
    """How the run misses `--require` and `--min-completeness`; empty when met.

    A required check needs every slot of its `reports` to pass or not apply; one that applies nowhere is met.
    Completeness excludes extra credit. With `product`, auxiliary code is left out (`--require-tier core`, #934).
    """
    judged = product_only(reports) if product else reports
    short = [reason for check in require if (reason := _not_in_place(judged, check)) is not None]
    if min_completeness is not None and found.base < min_completeness:
        short.append(
            f"the score, {_number(found.base)}% without extra credit, is below --min-completeness "
            f"{_number(min_completeness)}"
        )
    return short


__all__ = [
    "DEFAULT_PRIORITY",
    "EXTRA",
    "EXTRA_CREDIT",
    "FAMILIES",
    "FLOOR",
    "NOT_FOR_AUXILIARY",
    "PENALTY",
    "POLICY_DIGEST",
    "PRIORITY",
    "SCORE_VERSION",
    "SMALLEST_STEP",
    "UNREAD_GATE",
    "Cell",
    "NextStep",
    "Score",
    "credit",
    "family",
    "floor_percent",
    "priority_of",
    "score",
    "shortfalls",
    "sizes",
    "turned_down",
    "unit_sizes",
    "weight_of",
]
