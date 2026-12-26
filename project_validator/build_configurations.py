"""Build configurations a CI job builds: the build type, and the sanitizers it runs."""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from project_validator import policy_tables

# The kinds of build type: unoptimized and optimized.
BUILD_TYPES = ("debug", "release")
BUILD_TYPE_KINDS = {"debug": "debug", "release": "release", "relwithdebinfo": "release", "minsizerel": "release"}

# The sanitizers by the names `-fsanitize=` gives them, with how a report shows each.
SANITIZER_NAMES = {"address": "ASan", "undefined": "UBSan", "thread": "TSan", "memory": "MSan", "leak": "LSan"}
# A sanitizer switched on without saying which (`-DENABLE_SANITIZERS=ON`).
UNNAMED = "sanitizers"
_SUPPORT: Mapping[str, Mapping[str, list[str]]] = policy_tables.load("sanitizer_support")


def supported_sanitizers(compiler: str, os: str) -> frozenset[str]:
    """The sanitizers `compiler` can run on `os`, by their `-fsanitize=` names (`policy/sanitizer_support.toml`)."""
    return frozenset(_SUPPORT.get(compiler, {}).get(os, ()))


def supported_anywhere(compiler: str) -> frozenset[str]:
    """The sanitizers `compiler` can run on some OS: Emscripten's builds are a platform of their own (#725)."""
    return frozenset(name for names in _SUPPORT.get(compiler, {}).values() for name in names)


_NAMES = "|".join(SANITIZER_NAMES)
_OFF = {"off", "false", "no", "none", "0", ""}
_FLAGS = re.compile(
    r"[-/]fsanitize=(?P<list>[\w,-]+)"
    rf"|\s--sanitize[=\s](?P<swift>{_NAMES})\b"
    r"|-enable(?P<xcode>Address|Thread|UndefinedBehavior)Sanitizer\s+YES\b"
    rf"|-Zsanitizer=(?P<rust>{_NAMES})\b"
    r"|b_sanitize=(?P<meson>[\w,]+)"
    r"|\s-fsanitize-(?P<zig>thread|c)\b",
)
_XCODE = {"Address": "address", "Thread": "thread", "UndefinedBehavior": "undefined"}
# Zig's: `-fsanitize-c` checks C code for undefined behaviour.
_ZIG = {"thread": "thread", "c": "undefined"}
# A setting naming sanitizers (`sanitizer: address`, `-DX_ENABLE_SANITIZER_ADDRESS:BOOL=ON`, `ENABLE_SANITIZERS=ON`).
_SETTING = re.compile(r"(?P<key>\w*sanitiz\w*)(?::bool)?[\"']?\s*[=:]\s*[\"']?(?P<value>[\w,-]*)", re.IGNORECASE)
_FLAG_KEYS = frozenset({"sanitize", "fsanitize", "zsanitizer"})
_KEYED = re.compile(r"SANITIZER_(ADDRESS|UNDEFINED|THREAD|MEMORY|LEAK)", re.IGNORECASE)


@dataclass(frozen=True, slots=True, order=True, kw_only=True)
class BuildConfiguration:
    """A build type (`debug` or `release`) and the sanitizers it runs, by their `-fsanitize=` names."""

    build_type: str
    sanitizers: tuple[str, ...] = ()

    def __str__(self) -> str:
        build_type = self.build_type.capitalize()
        shown = ", ".join(SANITIZER_NAMES.get(name, name) for name in self.sanitizers)
        return f"{build_type} + {shown}" if shown else build_type


def build_type_kinds(*values: str) -> frozenset[str]:
    """The kinds (`debug`, `release`) of the build types named by `values`; other build types count as neither."""
    return frozenset(BUILD_TYPE_KINDS[value.lower()] for value in values if value.lower() in BUILD_TYPE_KINDS)


def _flagged(found: re.Match[str]) -> Iterable[str]:
    if listed := found["list"] or found["meson"]:
        return listed.split(",")
    if found["xcode"]:
        return (_XCODE[found["xcode"]],)
    if found["zig"]:
        return (_ZIG[found["zig"]],)
    return (found["swift"] or found["rust"],)


def _set(found: re.Match[str]) -> Iterable[str]:
    """The sanitizers a setting switches on: the ones its value names, the one its key names, or, on, unnamed ones."""
    value = found["value"].lower()
    # A compiler flag (`-fsanitize=fuzzer`, `-fno-sanitize=address`) is read as a flag, not a setting.
    if value in _OFF or found["key"].lower() in _FLAG_KEYS:
        return ()
    if named := [name for name in value.split(",") if name in SANITIZER_NAMES]:
        return named
    if keyed := _KEYED.search(found["key"]):
        return (keyed.group(1).lower(),)
    return (UNNAMED,)


def named_sanitizers(texts: Iterable[str]) -> frozenset[str]:
    """The sanitizers the texts switch on, by name: a flag (`-fsanitize=address,undefined`, MSVC's
    `/fsanitize=address`, SwiftPM's `--sanitize=thread`, Xcode's `-enableAddressSanitizer YES`, Rust's
    `-Zsanitizer=address`, Meson's `b_sanitize=`, Zig's `-fsanitize-thread`) or a setting naming them; a setting
    that names none is `UNNAMED`."""
    found: set[str] = set()
    for text in texts:
        found.update(name for match in _FLAGS.finditer(text) for name in _flagged(match))
        found.update(name for match in _SETTING.finditer(text) for name in _set(match))
    return frozenset(name for name in found if name in SANITIZER_NAMES or name == UNNAMED)


__all__ = [
    "BUILD_TYPE_KINDS",
    "SANITIZER_NAMES",
    "UNNAMED",
    "BuildConfiguration",
    "build_type_kinds",
    "named_sanitizers",
    "supported_anywhere",
    "supported_sanitizers",
]
