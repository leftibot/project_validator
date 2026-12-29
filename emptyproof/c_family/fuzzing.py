"""C and C++ fuzzing: libFuzzer and AFL++ fuzz targets (run as binaries or by CTest), and RapidCheck property tests."""

from __future__ import annotations

import re

from emptyproof.ecosystems.model import C_FAMILY
from emptyproof.facts import Command, Facts, resolved
from emptyproof.facts.fuzzing import LIBFUZZER_OPTION, FuzzTargets, PropertyTests, dotnet_target, fuzzed, fuzzer
from emptyproof.facts.tools import Run, all_of, known_tools, starts, when

C_FUZZ_TARGETS = FuzzTargets(
    name="libFuzzer or AFL++ fuzz targets (LLVMFuzzerTestOneInput, __AFL_LOOP)",
    languages=C_FAMILY,
    path=re.compile(r"\.(?:c|cc|cpp|cxx|C)$"),
    # Only where no `//` comment precedes it on the line.
    contains=re.compile(r"^[^/\n]*(?:\bLLVMFuzzerTestOneInput\b|__AFL_LOOP|__AFL_FUZZ_TESTCASE_BUF)", re.MULTILINE),
)
C_PROPERTY_TESTS = PropertyTests(
    name="RapidCheck tests",
    languages=C_FAMILY,
    path=re.compile(r"\.(?:c|cc|cpp|cxx|C|h|hpp)$"),
    contains=re.compile(r"\brc::check\b|\bRC_GTEST_PROP\b|\bRC_BOOST_PROP\b"),
)


def _libfuzzer_binary(command: Command, facts: Facts) -> Run | None:
    """Heuristic: a program given as a path or variable, run with a libFuzzer option (`./fuzz -max_total_time=30`).

    Bare names are launchers (`npx jazzer`); Swift products (under `.build/`) and known tools' commands are excluded.
    """
    argv = resolved(command)
    if not argv or not ("/" in argv[0] or argv[0].startswith("$")) or argv[0].removeprefix("./").startswith(".build/"):
        return None
    if not any(LIBFUZZER_OPTION.fullmatch(word) for word in argv[1:]):
        return None
    if any(tool.name != "libFuzzer" and tool.claims(command, facts) for tool in known_tools()):
        return None
    return fuzzed(heuristic=True)


LIBFUZZER = fuzzer(
    name="libFuzzer",
    languages=C_FAMILY,
    how="a fuzz target binary with -max_total_time= (or ClusterFuzzLite or CIFuzz)",
    runs=_libfuzzer_binary,
    targets=(C_FUZZ_TARGETS,),
)

AFL = fuzzer(
    name="AFL++",
    languages=C_FAMILY,
    how="afl-fuzz -i <corpus> -o <findings> -- <target>",
    runs=when(all_of(starts(("afl-fuzz",)), lambda command: not dotnet_target(command)), fuzzed),
    targets=(C_FUZZ_TARGETS,),
)
