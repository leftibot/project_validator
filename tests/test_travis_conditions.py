"""Travis CI's `if:` conditions (#806)."""

from __future__ import annotations

import unittest

from project_validator.ci.travis_conditions import holds

RUN = {"type": "push", "branch": "release-1", "tag": "", "fork": "false"}


class ConditionTests(unittest.TestCase):
    def test_conditions_on_what_the_run_gives(self) -> None:
        for condition, expected in (
            ("type = push", True),
            ("type == push", True),
            ("type != push", False),
            ('branch = "release-1"', True),
            ("branch =~ /^release-\\d$/", True),
            ("branch =~ ^rel", True),
            ("branch !~ /^release/", False),
            ("branch !~ /^dev/", True),
            ("branch IN (main, 'release-1')", True),
            ("branch NOT IN (main, release-1)", False),
            ("tag IS present", False),
            ("tag IS blank", True),
            ("tag IS NOT present", True),
            ("branch IS NOT blank", True),
            ("fork", False),
            ("tag", False),
            ("type", True),
            ("type = push and not branch = main", True),
            ("type = cron OR (branch = main OR tag IS present)", False),
            ("NOT NOT type = push", True),
        ):
            with self.subTest(condition=condition):
                self.assertIs(holds(condition, RUN), expected)

    def test_conditions_on_what_the_run_does_not_give(self) -> None:
        """Not known: what the run does not give, settings, and what is not read."""
        for condition, expected in (
            ("repo = a/b", None),
            ("repo = a/b OR type = cron", None),
            ("repo = a/b AND type = cron", False),
            ("repo = a/b OR type = push", True),
            ("repo = a/b AND type = push", None),
            ("env(DEPLOY) IS present OR type = push", True),
            ("repo IS present", None),
            ("repo IN (a)", None),
            ("env(DEPLOY) = true", None),
            ("NOT env(DEPLOY)", None),
            ("type = push )", None),
            ("(type = push", None),
            ("type NOT = push", None),
            ("branch IN main", None),
            ("branch IN (main", None),
            ("env(DEPLOY", None),
            ("type =", None),
            ("branch =~ /[/", None),
            ("type = push AND", None),
        ):
            with self.subTest(condition=condition):
                self.assertIs(holds(condition, RUN), expected)

    def test_quotes_and_slashes_mark_a_value_only_in_pairs(self) -> None:
        for condition, branch in (
            ('branch = "', '"'),
            ('branch = ""', ""),
            ("branch = XyX", "XyX"),
            ("branch = \"a'", "\"a'"),
            ('branch =~ "^a$"', "a"),
        ):
            with self.subTest(condition=condition):
                self.assertIs(holds(condition, {"branch": branch}), True)

    def test_a_list_s_names_are_unquoted_and_a_bracket_or_comma_is_no_value(self) -> None:
        self.assertIs(holds("branch IN ('main', \"x\")", {"branch": "main"}), True)
        for condition in ("branch = (", "branch = )", "branch = ,"):
            with self.subTest(condition=condition):
                self.assertIsNone(holds(condition, {"branch": condition[-1]}))
