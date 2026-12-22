"""Generator expression evaluation: each value an argument takes, with its builds (`$<$<CONFIG:Debug>:-O0>` is `-O0`
in Debug builds only)."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping

from project_validator.build_systems.cmake.conditions import COMPILER, CONFIGURATION, LANGUAGE, PLATFORM, constant
from project_validator.build_systems.cmake.generator_syntax import START, Expression, Template, parse, split, written
from project_validator.build_systems.cmake.values import MOST_VALUES, Value, referenced
from project_validator.facts.conditions import (
    ALWAYS,
    NEVER,
    OTHER,
    Condition,
    both,
    either,
    negated,
    only,
    requiring,
)


def _listed(evaluate: Callable[[list[str]], Condition]) -> Callable[[list[str]], Condition]:
    return lambda arguments: evaluate([name for argument in arguments for name in argument.split(",") if name])


def _lang_and_id(arguments: list[str]) -> Condition:
    language, *compilers = arguments
    return both(LANGUAGE.equal_to(language), COMPILER.listed(compilers))


def _bool(arguments: list[str]) -> Condition:
    text = ",".join(arguments)
    if (name := referenced(text)) is not None:
        return requiring(name)
    return NEVER if constant(text) is False else ALWAYS


def _streq(arguments: list[str]) -> Condition | None:
    if len(arguments) != 2 or any("${" in argument or START in argument for argument in arguments):
        return None
    return ALWAYS if arguments[0] == arguments[1] else NEVER


_COMPILER_ID = re.compile(r"(?:C|CXX|CUDA|OBJC|OBJCXX|Fortran|HIP|ASM\w*)_COMPILER_ID")
_TESTS: Mapping[str, Callable[[list[str]], Condition | None]] = {
    "CONFIG": _listed(CONFIGURATION.listed),
    "PLATFORM_ID": _listed(PLATFORM.listed),
    "COMPILE_LANGUAGE": _listed(LANGUAGE.listed),
    "LINK_LANGUAGE": _listed(LANGUAGE.listed),
    "COMPILE_LANG_AND_ID": _lang_and_id,
    "LINK_LANG_AND_ID": _lang_and_id,
    "BOOL": _bool,
    "STREQUAL": _streq,
}


def test(text: str) -> Condition:
    """The builds in which `text`, a boolean expression or a constant, is 1."""
    return _holds(parse(text))


def _holds(template: Template) -> Condition:
    """The builds in which a parsed boolean expression or constant is 1; one not understood becomes a requirement."""
    text = written(template)
    if (known := constant(text)) is not None:
        return ALWAYS if known else NEVER
    if len(template) != 1 or not isinstance(expression := template[0], Expression):
        return requiring(text)
    found = _test(written(expression.name), expression.rest or ())
    return requiring(text) if found is None else found


def _compiler_id(template: Template) -> bool:
    """Whether `template` is a bare `$<CXX_COMPILER_ID>`, the compiler's ID as text."""
    return (
        len(template) == 1
        and isinstance(expression := template[0], Expression)
        and expression.rest is None
        and _COMPILER_ID.fullmatch(written(expression.name)) is not None
    )


def _compared_id(parts: list[Template]) -> Condition | None:
    """`$<STREQUAL:$<CXX_COMPILER_ID>,MSVC>`, either way round: the builds of the compiler so named (#819)."""
    for symbol, other in (parts, parts[::-1]):
        if _compiler_id(symbol) and START not in (text := written(other)) and "${" not in text:
            return COMPILER.equal_to(text)
    return None


def _test(name: str, rest: Template) -> Condition | None:
    found: Condition | None
    parts = split(rest, ",")
    arguments = [written(argument) for argument in parts]
    if name == "STREQUAL" and len(parts) == 2 and (compared := _compared_id(parts)) is not None:
        return compared
    if name == "NOT":
        found = negated(_holds(rest))
    elif name in ("AND", "OR"):
        found = (both if name == "AND" else either)(*map(_holds, split(rest, ",")))
    elif _COMPILER_ID.fullmatch(name):
        found = _listed(COMPILER.listed)(arguments)
    else:
        found = _TESTS[name](arguments) if name in _TESTS else None
    return found


_PASSED = frozenset({"BUILD_INTERFACE", "BUILD_LOCAL_INTERFACE", "HOST_LINK", "DEVICE_LINK", "LINK_ONLY"})
_CHARACTERS = {"SEMICOLON": ";", "COMMA": ",", "ANGLE-R": ">", "INSTALL_INTERFACE": ""}


def _in(when: Condition, value: Template) -> list[Value]:
    """The values `value` takes in the builds `when` names."""
    return [Value(part.text, held) for part in _generated(value) if (held := both(when, part.when))]


def _conditional(when: Condition, value: Template) -> list[Value]:
    """`$<condition:value>`: the value where the condition holds, nothing elsewhere."""
    found = _in(when, value)
    return [*found, Value("", rest)] if (rest := negated(when)) else found


def _expression(expression: Expression) -> list[Value]:
    """The values one expression takes."""
    name, rest = written(expression.name), expression.rest or ()
    if name in ("0", "1") or (expression.name and isinstance(expression.name[0], Expression)):
        return _conditional(_holds(expression.name), rest)
    if name == "IF" and len(arguments := split(rest, ",")) == 3:
        when = _holds(arguments[0])
        return [*_in(when, arguments[1]), *_in(negated(when), arguments[2])]
    if name in _PASSED:
        return _generated(rest)
    if name in _CHARACTERS:
        return [Value(_CHARACTERS[name])]
    if _compiler_id((expression,)):
        return _identified(expression)
    tested = (expression.rest is not None and name in _TESTS) or name in ("NOT", "AND", "OR")
    if tested or _COMPILER_ID.fullmatch(name):
        when = _holds((expression,))
        return [Value("1", when), Value("0", negated(when))]
    return [Value(expression.written)]


def _identified(expression: Expression) -> list[Value]:
    """A bare `$<CXX_COMPILER_ID>`: each known compiler's ID where it compiles, kept as written for the others."""
    known = [Value(identifier, COMPILER.equal_to(identifier)) for identifier in COMPILER.identifiers]
    return [*known, Value(expression.written, only(COMPILER.name, [OTHER]))]


def _generated(template: Template) -> list[Value]:
    values = [Value("")]
    for part in template:
        found = _expression(part) if isinstance(part, Expression) else [Value(part)]
        values = [
            Value(value.text + more.text, when)
            for value in values
            for more in found
            if (when := both(value.when, more.when))
        ][:MOST_VALUES]
    return [value for value in values if value.when]


def generated(text: str) -> list[Value]:
    """The values `text` takes, each with its builds; expressions not understood (or nested too deeply) are kept."""
    try:
        return _generated(parse(text))
    except RecursionError:
        return [Value(text)]


__all__ = ["generated", "test"]
