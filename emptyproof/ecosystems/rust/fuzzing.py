"""Rust fuzzing: cargo-fuzz (libFuzzer) and AFL.rs fuzz targets, and proptest and quickcheck property tests."""

from __future__ import annotations

import re

from emptyproof.ecosystems.rust import RUST_LANGUAGE, cargo_subcommand
from emptyproof.facts import Command, Facts
from emptyproof.facts.fuzzing import FuzzTargets, PropertyTests, fuzzed, fuzzer
from emptyproof.facts.tools import Run

RUST_FUZZ_TARGETS = FuzzTargets(
    name="cargo-fuzz or AFL.rs fuzz targets (fuzz_target! or afl::fuzz!)",
    languages=RUST_LANGUAGE,
    path=re.compile(r"\.rs$"),
    contains=re.compile(r"\bfuzz_target!\s*\(|\bafl::fuzz!\s*\("),
)
RUST_PROPERTY_TESTS = PropertyTests(
    name="proptest and quickcheck tests",
    languages=RUST_LANGUAGE,
    path=re.compile(r"\.rs$"),
    contains=re.compile(r"\bproptest!|#\[quickcheck\]"),
)


def _cargo_fuzz(command: Command, _facts: Facts) -> Run | None:
    """`cargo fuzz run <target>` and `cargo afl fuzz`, whatever toolchain and global options precede them."""
    fuzz = cargo_subcommand(command, "fuzz") or ()
    afl = cargo_subcommand(command, "afl") or ()
    return fuzzed() if fuzz[1:2] == ("run",) or afl[1:2] == ("fuzz",) else None


CARGO_FUZZ = fuzzer(
    name="cargo-fuzz",
    languages=RUST_LANGUAGE,
    how="cargo fuzz run <target> -- -max_total_time=60",
    runs=_cargo_fuzz,
    targets=(RUST_FUZZ_TARGETS,),
)
