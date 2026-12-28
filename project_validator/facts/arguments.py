"""Reading a command's program, options, option values and positional arguments."""

from __future__ import annotations

import functools
import posixpath
import re
from collections.abc import Iterator, Mapping
from itertools import pairwise

from project_validator import policy_tables

# C and C++ compiler programs.
COMPILERS = re.compile(
    r"^(?:.*/)?(?:gcc|g\+\+|cc|c\+\+|clang|clang\+\+|clang-cl|cl|icc|icpc|icx|icpx|nvcc|emcc|em\+\+)"
    r"(?:-\d+(?:\.\d+)*)?(?:\.exe)?$",
    re.IGNORECASE,
)


@functools.lru_cache(maxsize=4096)  # pragma: no mutate (any size caches; the answer is immutable)
def program(argv: tuple[str, ...]) -> str:
    """The program `argv` runs, without directory or Windows suffix. A scoped npm package (`@redocly/cli`) stays
    whole. Cached: every tool asks it of every command (#977)."""
    return _program(argv)


def _program(argv: tuple[str, ...]) -> str:
    word = argv[0] if argv else ""
    if word.startswith("@") and word.count("/") == 1:
        return word
    name = posixpath.basename(word.replace("\\", "/"))
    for suffix in (".exe", ".cmd", ".bat"):
        name = name.removesuffix(suffix)
    return name


def program_names(argv: tuple[str, ...]) -> tuple[str, ...]:
    """The names `argv`'s program goes by: a scoped npm package's full and short name (`@biomejs/biome`, `biome`)."""
    name = program(argv)
    return (name, posixpath.basename(name)) if name.startswith("@") else (name,)


@functools.lru_cache(maxsize=8192)  # pragma: no mutate (any size caches; the answer is immutable)
def starts_with(argv: tuple[str, ...], *prefixes: tuple[str, ...]) -> tuple[str, ...] | None:
    """The first of `prefixes` (program name, then subcommands: `("cargo", "test")`) that `argv` starts with, or None.

    A scoped npm package matches by full or short name: `@biomejs/biome` is `biome` too. Cached (#977).
    """
    return _starts_with(argv, prefixes)


def _starts_with(argv: tuple[str, ...], prefixes: tuple[tuple[str, ...], ...]) -> tuple[str, ...] | None:
    names = program_names(argv)
    return next(
        (prefix for prefix in prefixes if prefix and prefix[0] in names and argv[1 : len(prefix)] == prefix[1:]), None
    )


def has_option(argv: tuple[str, ...], *names: str) -> bool:
    """Whether `argv` gives one of the options `names`, alone or with a value (`--name=value`)."""
    return any(word in names or word.partition("=")[0] in names for word in argv[1:])


def given_options(argv: tuple[str, ...]) -> Iterator[str]:
    """A command's options up to `--`; a separate value is also yielded joined (`--exit-code 0` as
    `--exit-code=0`)."""
    words = before_separator(argv)
    for word, after in pairwise((*words, "")):
        if word.startswith("-"):
            yield word
            if "=" not in word and after and not after.startswith("-"):
                yield f"{word}={after}"


def short_flags(argv: tuple[str, ...]) -> frozenset[str]:
    """The one-letter flags given in `argv`, together or apart (`-bc`, `-b -c`)."""
    return frozenset(
        letter for word in argv[1:] if word.startswith("-") and not word.startswith("--") for letter in word[1:]
    )


def before_separator(words: tuple[str, ...]) -> tuple[str, ...]:
    """The words before `--`, which ends a program's own options (the rest are a wrapped command's or files)."""
    return words[: words.index("--")] if "--" in words else words


def option_reason(words: tuple[str, ...], reasons: Mapping[str, str]) -> str:
    """Why the first option in `reasons` that `words` give before `--` is given; "" when none is (#833). After `--`
    an option is the program's own argument (`"$CC" -- --version`)."""
    return next((reasons[word] for word in before_separator(words) if word in reasons), "")


def after_separator(words: tuple[str, ...]) -> tuple[str, ...]:
    """The words after `--` (a wrapped command's or files); none without one (#857)."""
    return words[words.index("--") + 1 :] if "--" in words else ()


def _value(word: str, following: str | None, name: str) -> str | None:
    if word == name:
        return following
    if word.startswith(f"{name}="):
        return word[len(name) + 1 :]
    if len(name) == 2 and word.startswith(name) and len(word) > 2:
        return word[2:]  # -Cvalue
    return None


def option_values(argv: tuple[str, ...], *names: str) -> list[str]:
    """The values of options `names`: `--name value`, `--name=value` or (one letter) `-Cvalue`."""
    following = [*argv[1:], None][: len(argv)]
    return [
        value
        for word, after in zip(argv, following, strict=True)
        for name in names
        if (value := _value(word, after, name)) is not None
    ]


def positional(argv: tuple[str, ...], with_values: frozenset[str] = frozenset()) -> tuple[list[str], dict[str, str]]:
    """The positional arguments after the program, and the values of the options in `with_values`.

    `--opt=value` and `--opt value` are both read; other options are skipped.
    """
    words: list[str] = []
    options: dict[str, str] = {}
    arguments = iter(argv[1:])
    for word in arguments:
        name, equals, value = word.partition("=")
        if name in with_values:
            options[name] = value if equals else next(arguments, "")
        elif not word.startswith("-"):
            words.append(word)
    return words, options


@functools.cache
def _valued_options() -> Mapping[str, frozenset[str]]:
    """The options of each program that take a value (policy/inert_commands.toml's `valued_options`)."""
    table = policy_tables.load("inert_commands")["valued_options"]
    return {name: frozenset(options) for name, options in table.items()}


def _listed(argv: tuple[str, ...]) -> frozenset[str] | None:
    """The program's valued options (`_valued_options`): its subcommand's (`cargo test`) if listed, else its own."""
    # The subcommand is the first word after the program's own flags and `+toolchain` (`cargo +nightly clippy`).
    command = next((word for word in argv[1:] if not word.startswith(("-", "+"))), None)
    table = _valued_options()
    keys = [f"{name} {command}" for name in program_names(argv) if command is not None] + list(program_names(argv))
    return next((table[key] for key in keys if key in table), None)


def lists_options(argv: tuple[str, ...]) -> bool:
    """Whether the program's valued options are listed (`_listed`): which words follow its options as values is then
    known (#757)."""
    return _listed(argv) is not None


def takes_value(argv: tuple[str, ...], before: str) -> bool:
    """Whether the word after option `before` is its value (upstream #574).

    True for the program's valued options (or their prefixes, where it accepts them), or, for an unlisted program,
    any option written without `=`.
    """
    if not before.startswith("-") or "=" in before:
        return False
    options = _listed(argv)
    if options is None or before in options:
        return True
    table = policy_tables.load("inert_commands")
    names = program_names(argv)
    single_dash = any(name in table["single_dash_long_options"]["programs"] for name in names)
    if single_dash and f"-{before}" in options:  # `-style` is `--style`
        return True
    # An unambiguous prefix of a long option is that option, where the program's parser says so.
    abbreviates = any(name in table["abbreviated_options"]["programs"] for name in names)
    return abbreviates and before.startswith("--") and any(found.startswith(before) for found in options)


__all__ = [
    "COMPILERS",
    "after_separator",
    "before_separator",
    "given_options",
    "has_option",
    "lists_options",
    "option_values",
    "positional",
    "program",
    "program_names",
    "short_flags",
    "starts_with",
    "takes_value",
]
