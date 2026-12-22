"""What just, mise and pixi share (#863)."""

from __future__ import annotations

import unittest

from project_validator.build_systems.task_runners import (
    JUST_INTERPOLATION,
    PIXI_INTERPOLATION,
    dependencies_first,
    interpolated,
    nearest_up,
    runner_words,
)
from tests.support import make_context, temp_project


class RunnerWordsTests(unittest.TestCase):
    def test_the_task_and_its_arguments_after_the_options(self) -> None:
        valued = frozenset({"-C", "--cd"})
        self.assertEqual(
            runner_words(["-C", "dir", "-q", "test", "-x", "a"], valued), (["test", "-x", "a"], {"-C": "dir"})
        )
        self.assertEqual(runner_words(["--cd=d", "--", "-t"], valued), (["-t"], {"--cd": "d"}))
        self.assertEqual(runner_words(["-C"], valued), ([], {"-C": ""}))


class NearestUpTests(unittest.TestCase):
    def test_the_first_accepted_name_in_the_folder_or_the_nearest_above(self) -> None:
        files = {"a.toml": "", "sub/b.toml": "", "sub/deep/x": ""}
        with temp_project(files) as root:
            context = make_context(root)
            self.assertEqual(nearest_up(context, "sub/deep", ("b.toml", "a.toml")), "sub/b.toml")
            accepted = nearest_up(context, "sub/deep", ("b.toml", "a.toml"), lambda found: found == "a.toml")
            self.assertEqual(accepted, "a.toml")
            self.assertEqual(nearest_up(context, None, ("a.toml",)), "a.toml")
            self.assertIsNone(nearest_up(context, "sub", ("c.toml",)))


class InterpolatedTests(unittest.TestCase):
    def test_each_name_is_replaced_and_an_unknown_one_is_none(self) -> None:
        for pattern in (JUST_INTERPOLATION, PIXI_INTERPOLATION):
            with self.subTest(pattern=pattern.pattern):
                found = interpolated("make {{ target }} {{x}}", {"target": "all", "x": ""}, pattern)
                self.assertEqual(found, "make all ")
                self.assertIsNone(interpolated("make {{ target }}", {"target": None}, pattern))
                self.assertEqual(interpolated("plain", {}, pattern), "plain")

    def test_just_computes_any_expression_and_pixi_reads_only_names(self) -> None:
        self.assertIsNone(interpolated('echo {{ env_var("HOME") }}', {}, JUST_INTERPOLATION))
        self.assertEqual(interpolated("echo {{ a.b }}", {}, PIXI_INTERPOLATION), "echo {{ a.b }}")


class DependenciesFirstTests(unittest.TestCase):
    def test_each_task_once_after_its_known_dependencies(self) -> None:
        graph = {"test": ["build", "lint", "gone"], "build": ["gen"], "lint": ["gen"], "gen": []}
        ran = dependencies_first(
            "test",
            ["-v"],
            known=graph,
            dependencies=graph.__getitem__,
            run=lambda name, given: [(name, tuple(given))],
            visited=set(),
        )
        self.assertEqual(list(ran), [("gen", ()), ("build", ()), ("lint", ()), ("test", ("-v",))])
        self.assertEqual(
            list(
                dependencies_first(
                    "gone", [], known=graph, dependencies=graph.__getitem__, run=lambda n, g: [n], visited=set()
                )
            ),
            [],
        )
