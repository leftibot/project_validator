"""GitLab's `rules:` and `only:`/`except:` (upstream #361): whether a job runs always, in some runs, or on a variable.

A variable the pipeline does not set may come from GitLab's settings.
"""

from __future__ import annotations

import unittest
from collections.abc import Mapping
from typing import ClassVar

from project_validator.ci.gitlab_rules import RUNS, after_merge, job_requirement

VARIABLES = {"COVERAGE": "true", "EMPTY": ""}


def _rules(*rules: Mapping[str, object]) -> str | bool:
    return job_requirement({"rules": list(rules)}, VARIABLES)


class RulesTests(unittest.TestCase):
    def test_a_job_with_no_rules_runs(self) -> None:
        self.assertIs(job_requirement({}, VARIABLES), RUNS)

    def test_the_first_rule_that_matches_decides(self) -> None:
        for rules, expected in (
            (({"if": '$COVERAGE == "true"'},), RUNS),
            (({"if": '$COVERAGE == "false"'},), False),  # no rule matches
            (({"if": "$COVERAGE", "when": "never"}, {"when": "always"}), False),
            (({"if": "$EMPTY", "when": "never"}, {"when": "on_success"}), RUNS),
            (({"if": '$COVERAGE != "true" || $EMPTY'}, {"when": "never"}), False),
            (({"if": "$COVERAGE =~ /^t/"},), RUNS),
            (({"if": "$COVERAGE !~ /^t/i"},), False),
            (({"if": "($COVERAGE == 'true') && $EMPTY == \"\""},), RUNS),
            (({"if": "$COVERAGE != null"},), RUNS),
        ):
            with self.subTest(rules=rules):
                self.assertEqual(_rules(*rules), expected)

    def test_a_rule_on_the_run_holds_in_some_runs(self) -> None:
        for rule in (
            {"if": '$CI_PIPELINE_SOURCE == "merge_request_event"'},
            {"if": "$CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH"},
            {"changes": ["src/**/*"]},
            {"if": "$CI_COMMIT_TAG", "when": "never"},  # and then the next
        ):
            with self.subTest(rule=rule):
                self.assertIs(_rules(rule, {"when": "on_success"}), RUNS)

    def test_a_rule_on_a_variable_the_pipeline_does_not_set_is_required(self) -> None:
        self.assertEqual(_rules({"if": '$RUN_LINT == "true"'}), '$RUN_LINT == "true"')
        self.assertEqual(_rules({"if": "$SKIP", "when": "never"}, {"when": "always"}), "not ($SKIP)")
        self.assertEqual(_rules({"if": "$X == ("}), "$X == (")  # not read

    def test_a_manual_job_is_required_of_a_person(self) -> None:
        self.assertEqual(_rules({"when": "manual"}), "someone starts it")
        self.assertEqual(job_requirement({"when": "manual"}, VARIABLES), "someone starts it")
        self.assertIs(job_requirement({"when": "never"}, VARIABLES), False)


class ExpressionTests(unittest.TestCase):
    def test_what_is_not_known_combines_by_what_it_rests_on(self) -> None:
        for condition, expected in (
            ("$CI_COMMIT_TAG || $RUN_LINT", RUNS),  # the run may hold it, whatever the settings say
            ("$CI_COMMIT_TAG && $CI_COMMIT_BRANCH", RUNS),
            ("$CI_COMMIT_TAG && $RUN_LINT", "$CI_COMMIT_TAG && $RUN_LINT"),
            ("$RUN_A || $RUN_B", "$RUN_A || $RUN_B"),
            ("$RUN_LINT || $EMPTY", "$RUN_LINT || $EMPTY"),
            ("$RUN_LINT && $COVERAGE", "$RUN_LINT && $COVERAGE"),
            ("$COVERAGE =~ /^T/i", RUNS),
            ("$COVERAGE =~ /^T/", False),
        ):
            with self.subTest(condition=condition):
                self.assertEqual(_rules({"if": condition}), expected)

    def test_what_does_not_read_is_required(self) -> None:
        for condition in ('$COVERAGE =~ "t"', "$COVERAGE =~ /(/", '$COVERAGE == "a" "b"', "($COVERAGE", "$X ="):
            with self.subTest(condition=condition):
                self.assertEqual(_rules({"if": condition}), condition)


class RuleOrderTests(unittest.TestCase):
    def test_a_rule_never_required_lets_the_rest_decide(self) -> None:
        self.assertIs(_rules({"if": "$SKIP", "when": "never"}), False)
        self.assertEqual(_rules({"if": "$SKIP", "when": "never"}, {"if": "$RUN"}), "not ($SKIP) and $RUN")

    def test_files_that_exist_or_change_say_which_runs(self) -> None:
        self.assertIs(_rules({"exists": ["Dockerfile"], "when": "never"}, {"when": "always"}), RUNS)

    def test_a_rule_that_is_no_mapping_is_passed_over(self) -> None:
        # The test gives a rule that is no mapping.
        self.assertIs(_rules("junk", {"when": "always"}), RUNS)  # type: ignore[arg-type]


class PipelineSourceTests(unittest.TestCase):
    """glib's `.only-schedules-or-manual`: never for merge requests, manual and allowed to fail on pushes, always on
    schedules: after merge only."""

    _GLIB: ClassVar[list[dict[str, object]]] = [
        {"if": '$CI_PIPELINE_SOURCE == "merge_request_event"', "when": "never"},
        {"if": '$CI_PIPELINE_SOURCE == "schedule"', "when": "always"},
        {"if": '$CI_PIPELINE_SOURCE != "schedule"', "when": "manual", "allow_failure": True},
    ]

    def test_scheduled_only_runs_after_merge(self) -> None:
        self.assertEqual(after_merge({"rules": self._GLIB}, {}), "it runs only after merge (on: schedule)")

    def test_a_merge_request_or_push_rule_runs_before_merge(self) -> None:
        rules = [{"if": '$CI_PIPELINE_SOURCE == "merge_request_event"'}, {"if": '$CI_PIPELINE_SOURCE == "schedule"'}]
        self.assertEqual(after_merge({"rules": rules}, {}), "")

    def test_a_job_limited_to_the_default_branch_tags_or_a_schedule_runs_after_merge(self) -> None:
        """Rules on the branch, named refs, and `workflow:` rules narrow it as rules on the source do (#807)."""
        default = {"if": "$CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH"}
        scheduled = [{"if": '$CI_PIPELINE_SOURCE == "schedule"'}]
        for job, workflow, expected in (
            ({"rules": [default]}, None, "it runs only after merge (on: push)"),
            ({"only": ["main"]}, None, "it runs only after merge (on: push)"),
            ({"only": {"refs": ["/^release-/"]}}, None, "it runs only after merge (on: push)"),
            ({"only": ["schedules"]}, None, "it runs only after merge (on: schedule)"),
            ({"rules": [{"if": "$CI_COMMIT_TAG"}]}, None, "it runs only after merge (on: tag)"),
            ({}, scheduled, "it runs only after merge (on: schedule)"),
            ({"only": ["web"]}, None, "it runs only by hand"),
            # Before merge: a merge request, or a push to the change's branch.
            ({}, None, ""),
            ({"only": ["merge_requests"]}, None, ""),
            ({"only": ["branches"]}, None, ""),
            ({"only": ["/^feature/"]}, None, ""),  # every feature… work branch
            ({"rules": [{"if": "$CI_COMMIT_BRANCH =~ /^feature/"}]}, None, ""),
            ({"only": ["/^release-.*/"]}, None, "it runs only after merge (on: push)"),
            ({"only": ["/-fix$/"]}, None, ""),
            ({"except": ["main"]}, None, ""),
            ({"rules": [{"if": "$CI_COMMIT_BRANCH"}]}, None, ""),
            ({"rules": [{"if": "$RUN_TESTS"}]}, None, ""),
            ({}, [{"if": "$CI_MERGE_REQUEST_IID"}, default], ""),
        ):
            with self.subTest(job=job, workflow=workflow):
                self.assertEqual(after_merge(job, {}, workflow), expected)

    def test_the_default_branch_may_have_any_name_the_job_gives(self) -> None:
        """Its name is not known: a rule or ref naming one branch runs after merge, on a push to it."""
        for job in (
            {"rules": [{"if": '$CI_COMMIT_BRANCH == "master"'}]},
            {"rules": [{"if": '$CI_DEFAULT_BRANCH == "trunk" && $CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH'}]},
            {"only": ["/^main$/", "/^stable$/"]},
            {"only": {"variables": ['$CI_COMMIT_BRANCH == "master"']}},
            {"except": {"variables": ['$CI_COMMIT_BRANCH != "master"']}},
        ):
            with self.subTest(job=job):
                self.assertEqual(after_merge(job, {}), "it runs only after merge (on: push)")

    def test_refs_by_keyword_name_or_regex(self) -> None:
        """`only:`/`except:` refs: keywords, names, `/regex/` with flags, and what only looks like one (#807)."""
        push, tag, schedule = (f"it runs only after merge (on: {run})" for run in ("push", "tag", "schedule"))
        for job, expected in (
            ({"only": ["/^feature-/i"]}, ""),  # work branches, `i` ignored
            ({"only": ["/a-change/imsx"]}, ""),  # every flag
            ({"only": ["/a-change/q"]}, push),  # no flag: a name
            ({"only": ["//"]}, ""),  # an empty pattern matches every branch
            ({"only": ["/(/"]}, ""),  # a pattern Python cannot read is taken to match
            ({"only": ["/x/"]}, ""),  # any name with an x
            ({"only": ["/main/"]}, push),  # the default branch's name in another: a default or release branch
            ({"only": ["/"]}, push),  # a name: the change's branch is not called that
            ({"only": ["/x"]}, push),
            ({"only": "merge_requests"}, ""),
            ({"only": {"refs": "tags"}}, tag),
            ({"only": {"variables": ["$X"]}}, ""),  # no refs: branches and tags
            ({"except": ["branches"]}, tag),
            ({"except": ["/./"]}, push),  # some named branch may not match
            ({"except": ["/^feature/"]}, ""),  # the change's branch may have another name
            ({"except": ["/[a]-change/"]}, push),
            ({"except": ["/(/"]}, push),  # a pattern Python cannot read is taken to match
            ({"only": ["branches", "schedules"], "except": ["pushes"]}, schedule),
        ):
            with self.subTest(job=job):
                self.assertEqual(after_merge(job, {}), expected)

    def test_rules_allowed_to_fail_or_never_and_workflow_rules(self) -> None:
        scheduled = {"if": '$CI_PIPELINE_SOURCE == "schedule"'}
        for job, workflow, expected in (
            ({"rules": [scheduled, {"allow_failure": True}]}, None, "it runs only after merge (on: schedule)"),
            ({"rules": [scheduled, {"allow_failure": False}]}, None, ""),
            ({"rules": [{"when": "never"}]}, None, "it runs only by hand"),
            ({}, [scheduled, {"when": "manual"}], "it runs only after merge (on: schedule)"),
            ({"rules": "not a list", "only": ["schedules"]}, None, "it runs only after merge (on: schedule)"),
        ):
            with self.subTest(job=job, workflow=workflow):
                self.assertEqual(after_merge(job, {}, workflow), expected)

    def test_a_job_only_started_by_hand_or_the_web_runs_by_hand(self) -> None:
        rules = [{"if": '$CI_PIPELINE_SOURCE == "web"'}]
        self.assertEqual(after_merge({"rules": rules}, {}), "it runs only by hand")


class OnlyExceptTests(unittest.TestCase):
    def test_only_and_except_variables(self) -> None:
        for job, expected in (
            ({"only": {"variables": ['$COVERAGE == "true"']}}, RUNS),
            ({"only": {"variables": ['$COVERAGE == "false"']}}, False),
            ({"except": {"variables": ["$COVERAGE"]}}, False),
            ({"only": {"variables": ["$RUN_LINT"]}}, "$RUN_LINT"),
            ({"except": {"variables": ["$SKIP"]}}, "not ($SKIP)"),
            ({"only": ["main", "merge_requests"]}, RUNS),  # refs: some runs
            ({"only": {"refs": ["tags"], "variables": ["$COVERAGE"]}}, RUNS),
            ({"only": {"refs": ["main"]}}, RUNS),
            ({"only": {"variables": ["$A"]}, "except": {"variables": ["$B"]}}, "$A and not ($B)"),
        ):
            with self.subTest(job=job):
                self.assertEqual(job_requirement(job, VARIABLES), expected)
