"""One program serving several aspects (`facts.tools.combined`): hadolint lints and scans."""

from __future__ import annotations

import unittest

from emptyproof.ecosystems.docker.tools import HADOLINT_ACTION
from emptyproof.facts import Command, Facts, Origin
from emptyproof.facts.tools import Run, Tool, combined, defined_by

_COMMAND = Command(origin=Origin(path="ci.yml"), job="lint", argv=("lint", "."), line="lint .")
_FACTS = Facts()
_QUALIFIED = Run(provides={}, advisory="weaker", inert="nothing", ungated="zero", unsettled="guarded")


def _tool(name: str, run: Run | None, *, reads: tuple[str, ...] = (), required: frozenset[str] = frozenset()) -> Tool:
    """A tool claiming `_COMMAND` with `run`, given `_FACTS`, and defined by the file it is named after."""
    return Tool(
        name=name,
        languages=frozenset({name}),
        can={name: {}},
        claims=lambda command, facts: run if (command, facts) == (_COMMAND, _FACTS) else None,
        reads=reads,
        definitions={name: defined_by(files=(f"{name}.toml",))},
        required=required,
    )


def _claimed(*tools: Tool) -> Run | None:
    return combined(*tools).claims(_COMMAND, _FACTS)


class CombinedTests(unittest.TestCase):
    def test_one_tool_with_every_aspect_reading_and_requiring_all(self) -> None:
        a = _tool("a", Run(provides={"a": frozenset({"x"})}, read=("one",)), reads=("r1",), required=frozenset({"q"}))
        b = _tool("b", Run(provides={"b": frozenset({"y"})}, read=("one", "two"), heuristic=True), reads=("r2",))
        tool = combined(a, b)
        self.assertEqual((tool.name, tool.languages, tool.reads, tool.required), ("a", {"a", "b"}, ("r1", "r2"), {"q"}))
        self.assertEqual(set(tool.can), {"a", "b"})
        self.assertEqual(set(tool.definitions), {"a", "b"})
        self.assertEqual(
            _claimed(a, b),
            Run(provides={"a": frozenset({"x"}), "b": frozenset({"y"})}, read=("one", "two"), heuristic=True),
        )
        self.assertIsNone(_claimed(_tool("a", None), _tool("b", None)))

    def test_a_qualifier_holds_when_every_aspect_gives_it(self) -> None:
        self.assertEqual(_claimed(_tool("a", _QUALIFIED), _tool("b", _QUALIFIED)), _QUALIFIED)
        self.assertEqual(_claimed(_tool("a", _QUALIFIED), _tool("b", Run(provides={}))), Run(provides={}))

    def test_why_fixes_do_not_land_is_the_formatting_aspect_s_alone(self) -> None:
        # Only a formatter's fixes land, so the aspect that lints says nothing of them (upstream #728).
        unlanded = Run(provides={}, unlanded="no branch to push to")
        for tools in (
            (_tool("a", unlanded), _tool("b", Run(provides={}))),
            (_tool("a", Run(provides={})), _tool("b", unlanded)),
        ):
            with self.subTest(tools=[tool.name for tool in tools]):
                self.assertEqual(_claimed(*tools), unlanded)


class HadolintActionTests(unittest.TestCase):
    def test_the_inputs_become_hadolint_s_options(self) -> None:
        self.assertEqual(HADOLINT_ACTION.runs({}), (("hadolint", "Dockerfile"),))
        inputs = {"dockerfile": "app.Dockerfile", "config": "h.yaml", "failure-threshold": "error", "no-fail": "true"}
        self.assertEqual(
            HADOLINT_ACTION.runs(inputs),
            (("hadolint", "--config", "h.yaml", "--failure-threshold", "error", "--no-fail", "app.Dockerfile"),),
        )
        self.assertEqual(HADOLINT_ACTION.runs({"no-fail": "false"}), (("hadolint", "Dockerfile"),))
