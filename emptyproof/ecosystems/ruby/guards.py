"""Ruby code behind an environment guard (`if ENV["COVERAGE"]`), and whether a CI command's environment meets it.

A setting behind a guard CI never sets doesn't exist for judging (#589, upstream #588). Guards are read line by line:
`if`/`unless`/`elsif`/`else` blocks, trailing `if`/`unless`, `ENV[...] && …`, and `return unless …` for the rest of
a block. Conditions that read no variable are not guards.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field

from emptyproof.facts.expansion import UNSETTLED

# A variable's value where a command runs: text, None when unset, or `UNSETTLED` (see `expansion.variable`).
type Lookup = Callable[[str], object]


def _code(line: str) -> str:
    """A line without its comment (a `#` outside quotes)."""
    quote = ""
    for index, char in enumerate(line):
        if quote:
            quote = "" if char == quote and line[index - 1] != "\\" else quote
        elif char in "\"'":
            quote = char
        elif char == "#":
            return line[:index]
    return line


def _not(condition: str) -> str:
    return f"!({condition})"


def all_of(conditions: Iterable[str]) -> str:
    """All of `conditions` ("" holds always)."""
    found = [condition for condition in conditions if condition]
    return " && ".join(f"({condition})" for condition in found) if len(found) > 1 else "".join(found)


def any_of(conditions: Iterable[str]) -> str:
    """Any of `conditions` ("" holds always)."""
    found = list(conditions)
    if "" in found or not found:
        return ""
    return " || ".join(f"({condition})" for condition in found) if len(found) > 1 else found[0]


@dataclass(slots=True)
class _Block:
    # The conditions that hold inside it (its own, for an `if`), and those its earlier branches tested.
    holds: list[str] = field(default_factory=list)
    tested: list[str] = field(default_factory=list)


_ENV = re.compile(r"\bENV\b")
_OPENS = re.compile(r"^(?:if|unless|while|until)\s+(.+?)(?:\s+then)?$")
_NEUTRAL = re.compile(r"^(?:case|begin|def|class|module|for)\b|=\s*(?:if|unless|case|begin)\b|\bdo(?:\s*\|[^|]*\|)?$")
_ONE_LINER = re.compile(r"\bend$")
_MODIFIER = re.compile(r"\s(if|unless)\s+(.+)$")
_AND = re.compile(r"^(.*?ENV.*?)\s*(?:&&|\band\b)\s*")
_RETURNS = re.compile(r"^(?:return|exit|next)\s+(if|unless)\s+(.+)$")


def _guard(condition: str, keyword: str) -> list[str]:
    """The condition a statement needs: `condition`, negated for `unless`; none unless it reads a variable."""
    if not _ENV.search(condition):
        return []
    return [_not(condition) if keyword == "unless" else condition]


class _Reader:
    """Walks a file's lines, keeping the conditions of the blocks around each line."""

    def __init__(self) -> None:
        self.blocks = [_Block()]

    def around(self) -> list[str]:
        return [condition for block in self.blocks for condition in block.holds]

    def line(self, code: str, pattern: re.Pattern[str]) -> list[str] | None:
        """The conditions under which `code` runs, if it matches `pattern`; follows the blocks it opens or closes."""
        if code == "end" or code.startswith(("end ", "end.", "end)")):
            if len(self.blocks) > 1:
                self.blocks.pop()
            return None
        if found := re.match(r"^(elsif\s+(.+?)(?:\s+then)?|else)$", code):
            block = self.blocks[-1]
            guard = _guard(found[2], "if") if found[2] else []
            block.holds = [*(_not(condition) for condition in block.tested), *guard]
            block.tested += guard
            return None
        if found := _RETURNS.match(code):
            self.blocks[-1].holds += _guard(found[2], "unless" if found[1] == "if" else "if")
            return None
        matched = pattern.search(code)
        own = self._own(code, matched)
        if (opens := _OPENS.match(code)) and not _ONE_LINER.search(code):
            keyword = code.split(None, 1)[0]
            guard = _guard(opens[1], keyword)
            self.blocks.append(_Block(holds=guard, tested=list(guard)))
            return None
        if _NEUTRAL.search(code) and not _ONE_LINER.search(code):
            self.blocks.append(_Block())
        return [*self.around(), *own] if matched else None

    @staticmethod
    def _own(code: str, matched: re.Match[str] | None) -> list[str]:
        """The line's own guard on what matched: a trailing `if`/`unless` after it, or `ENV[…] &&` before it."""
        if matched is None:
            return []
        if (modifier := _MODIFIER.search(code, matched.end())) and modifier[2] and not _ONE_LINER.search(code):
            return _guard(modifier[2], modifier[1])
        if code.startswith(("if ", "unless ")) and _ONE_LINER.search(code):
            condition = re.split(r"\bthen\b|;", code.split(None, 1)[1], maxsplit=1)[0].strip()
            return _guard(condition, code.split(None, 1)[0])
        if (before := _AND.match(code)) and before.end() <= matched.start():
            return _guard(before[1], "if")
        return []


def guarded(text: str, pattern: re.Pattern[str]) -> str | None:
    """The condition under which code matching `pattern` runs: "" when some match is unguarded, None when none
    matches. Several guarded matches are joined with `||`."""
    reader = _Reader()
    conditions: list[str] = []
    commented = False
    for line in text.splitlines():
        if line.startswith(("=begin", "=end")):
            commented = line.startswith("=begin")
            continue
        if commented:
            continue
        found = reader.line(_code(line).strip(), pattern)
        if found is not None:
            if not found:
                return ""
            conditions.append(all_of(found))
    return any_of(conditions) if conditions else None


# Judging a condition: Kleene logic over True, False and None (not known). A test that reads no variable
# (`RUBY_ENGINE == "ruby"`) is `EITHER`: not a guard, so it and its negation both hold.
EITHER = "either"
type Truth = bool | str | None

# A variable read: `ENV["X"]`, `ENV.fetch("X", default)`, `ENV.key?("X")`, then calls on its value.
_READ = re.compile(
    r"""ENV\s*(?:\[\s*["'](?P<index>\w+)["']\s*\]"""
    r"""|\.fetch\(\s*["'](?P<fetch>\w+)["']\s*(?:,\s*(?P<default>[^)]*))?\)"""
    r"""|\.(?:key|has_key|include|member)\?\(\s*["'](?P<key>\w+)["']\s*\))"""
    r"""(?P<calls>(?:\s*&?\.(?:to_s|downcase|upcase|strip)\b)*)"""
)
_COMPARED = re.compile(r"""^(==|!=|eql\?)\s*\(?\s*["']([^"']*)["']\s*\)?$""")
_COMPARED_FIRST = re.compile(r"""^["']([^"']*)["']\s*(==|!=)$""")
_PREDICATES: dict[str, Callable[[object], bool]] = {
    ".nil?": lambda value: value is None,
    ".empty?": lambda value: value == "",
}
_CALLS: dict[str, Callable[[str], str]] = {"strip": str.strip, "downcase": str.lower, "upcase": str.upper}
_LITERALS = {"nil": None, "false": False, "true": True}


def _value(found: re.Match[str], lookup: Lookup) -> object:
    """What the read gives: the variable's text, its default (`fetch`) or None when unset, after the calls on it; a
    `key?` read gives whether it is set."""
    value = lookup(found["index"] or found["fetch"] or found["key"])
    if found["key"] and value is not UNSETTLED:
        return value is not None
    if value is UNSETTLED:
        return value
    if value is None and found["fetch"] and found["default"] is not None:
        default = found["default"].strip()
        value = default.strip("\"'") if default[:1] in "\"'" else _LITERALS.get(default, UNSETTLED)
    for call in re.findall(r"\w+", found["calls"]):
        if call == "to_s" and value is None:
            value = ""
        elif isinstance(value, str):
            value = _CALLS[call](value) if call in _CALLS else value
    return value


def _test(atom: str, lookup: Lookup) -> Truth:
    """One test: a variable read alone (true when set), compared with text, or `EITHER` when it reads none."""
    found = _READ.search(atom)
    if found is None:
        return EITHER
    value = _value(found, lookup)
    before, after = atom[: found.start()].strip(), atom[found.end() :].strip()
    if value is UNSETTLED:
        return None
    if not before and (compared := _COMPARED.match(after)):
        return (value == compared[2]) == (compared[1] != "!=")
    if not after and (compared := _COMPARED_FIRST.match(before)):
        return (value == compared[1]) == (compared[2] != "!=")
    if not before and after in _PREDICATES:
        return _PREDICATES[after](value)
    if not before and not after:
        return value is not None and value is not False
    # A test this reader does not follow: false on a variable CI never sets (the guard expects it set).
    return False if value is None else None


_OPERATORS = ("&&", "||")
_WORDS = re.compile(r"(?<![\w.?!])(?:and|or|not)(?![\w?!])")


def _string_end(condition: str, start: int) -> int:
    """The index after the string literal starting at `start`."""
    end = start + 1
    while end < len(condition) and condition[end] != condition[start]:
        end += 2 if condition[end] == "\\" else 1
    return end + 1


def _call_end(condition: str, start: int) -> int:
    """The index after the call's parentheses opening at `start` (`fetch("X", false)`)."""
    depth, end = 0, start
    while end < len(condition):
        char = condition[end]
        if char in "\"'":
            end = _string_end(condition, end)
            continue
        depth += {"(": 1, ")": -1}.get(char, 0)
        end += 1
        if depth == 0:
            break
    return end


def _tokens(condition: str) -> Iterator[str]:
    """Tests, parentheses and operators; a call's parentheses stay in its test."""
    atom, index = "", 0
    while index < len(condition):
        char, word = condition[index], _WORDS.match(condition, index)
        if char in "\"'":
            end = _string_end(condition, index)
        elif char == "(" and re.search(r"[\w?!\]]$", atom):
            end = _call_end(condition, index)
        elif (
            char in "()"
            or condition.startswith(_OPERATORS, index)
            or word
            or (char == "!" and condition[index + 1 : index + 2] not in ("=", "~"))
        ):
            if atom.strip():
                yield atom.strip()
            atom = ""
            token = word[0] if word else condition[index : index + 2] if char in "&|" else char
            yield token
            index += len(token)
            continue
        else:
            end = index + 1
        atom += condition[index:end]
        index = end
    if atom.strip():
        yield atom.strip()


def _as_bool(value: Truth) -> bool | None:
    return value if value is None or isinstance(value, bool) else True  # `EITHER` holds


class _Parser:
    """`or`/`and` (lowest), `||`, `&&`, then `!`/`not`, over tests and parentheses."""

    def __init__(self, condition: str, lookup: Lookup) -> None:
        self.tokens, self.lookup = list(_tokens(condition)), lookup

    def _peek(self) -> str:
        return self.tokens[0] if self.tokens else ""

    def _binary(self, operators: tuple[str, ...], operand: Callable[[], Truth]) -> Truth:
        value = operand()
        while self._peek() in operators:
            operator = self.tokens.pop(0)
            right = operand()
            value = _joined(_as_bool(value), _as_bool(right), conjunction=operator in ("&&", "and"))
        return value

    def words(self) -> Truth:
        return self._binary(("and", "or"), self.disjunction)

    def disjunction(self) -> Truth:
        return self._binary(("||",), self.conjunction)

    def conjunction(self) -> Truth:
        return self._binary(("&&",), self.negated)

    def negated(self) -> Truth:
        if self._peek() in ("!", "not"):
            self.tokens.pop(0)
            value = self.negated()
            return value if value in (EITHER, None) else not value
        test = self.tokens.pop(0) if self.tokens else ""
        if test == "(":
            value = self.words()
            if self._peek() == ")":
                self.tokens.pop(0)
            return value
        return _test(test, self.lookup)


def _joined(left: bool | None, right: bool | None, *, conjunction: bool) -> bool | None:
    if conjunction:
        return False if False in (left, right) else None if None in (left, right) else True
    return True if True in (left, right) else None if None in (left, right) else False


def holds(condition: str, lookup: Lookup) -> bool | None:
    """Whether `condition` holds with the variables `lookup` gives ("" holds always); None when that is not known."""
    if not condition:
        return True
    return _as_bool(_Parser(condition, lookup).words())


__all__ = ["all_of", "any_of", "guarded", "holds"]
