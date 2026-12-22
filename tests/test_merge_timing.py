"""When other providers' jobs run, by the filters that narrow their triggers (rules §5, #806)."""

from __future__ import annotations

import unittest

from project_validator.ci.merge_timing import NAMED, WORK, for_some_name, regex_takes_work_branch, requirement
from project_validator.facts import CiJob, Command
from tests.support import config_facts, make_context, temp_project

PUSH = "it runs only after merge (on: push)"
TAG = "it runs only after merge (on: tag)"
SCHEDULE = "it runs only after merge (on: schedule)"
BY_HAND = "it runs only by hand"


def _advisories(path: str, config: object) -> set[str]:
    return {command.advisory for command in config_facts(path, config).of(Command)}


class RequirementTests(unittest.TestCase):
    def test_what_is_required_only_when_no_run_before_merge_is_sure(self) -> None:
        for before, expected in (
            ((None, False), "$X"),
            ((None,), "$X"),
            ((None, True), ""),  # a run that surely runs it
            ((False,), ""),  # it never runs before merge: after merge, not required
            ((), ""),
        ):
            with self.subTest(before=before):
                self.assertEqual(requirement(before, "$X"), expected)


class NamedBranchTests(unittest.TestCase):
    def test_a_regex_takes_a_work_branch_unless_it_names_one_branch(self) -> None:
        for pattern, whole, expected in (
            ("^main$", False, False),
            ("^feature$", False, False),  # one branch, by name
            ("main", False, False),  # inside another name: a default branch's
            ("release-", False, False),
            ("feature", True, False),  # the whole name
            ("^feature", False, True),
            ("fix", False, True),
            ("^feature$|^x$", False, True),
            ("feature/.*", True, True),
            ("^release-.*", False, False),  # release branches
            ("", False, True),
        ):
            with self.subTest(pattern=pattern, whole=whole):
                self.assertEqual(regex_takes_work_branch(pattern, whole=whole), expected)

    def test_a_named_branch_is_main_or_any_name_the_conditions_give(self) -> None:
        seen: list[str] = []

        def holds(run: dict[str, str]) -> bool | None:
            seen.append(run["branch"])
            return {"master": True, "x": None}.get(run["branch"], False)

        self.assertIs(for_some_name("branch = master", {"branch": NAMED, "type": "push"}, holds), True)
        self.assertEqual(seen, ["main", "branch", "master"])
        self.assertIsNone(for_some_name("x", {"branch": NAMED}, holds))
        self.assertIs(for_some_name("y", {"branch": NAMED}, holds), False)
        seen.clear()
        self.assertIs(for_some_name("master", {"branch": "a-change"}, holds), False)  # no named branch: as it is
        self.assertEqual(seen, ["a-change"])


class WorkBranchTests(unittest.TestCase):
    def test_the_change_s_branch_is_a_change_or_any_name_that_is_no_named_branch_s(self) -> None:
        seen: list[tuple[str, ...]] = []

        def holds(run: dict[str, str]) -> bool | None:
            seen.append(tuple(run.values()))
            return False

        self.assertIs(for_some_name("branch =~ ^feature or main", {"branch": WORK}, holds), False)
        self.assertEqual(seen, [("a-change",), ("branch",), ("feature",), ("or",)])
        seen.clear()
        for_some_name("x y", {"target": NAMED, "branch": WORK}, holds)
        # Every pair of names, but never one for both: the change's branch is no named branch.
        pairs = [("main", "a-change"), ("main", "x"), ("main", "y"), ("x", "a-change"), ("x", "y")]
        self.assertEqual(seen, [*pairs, ("y", "a-change"), ("y", "x")])


class AzureTests(unittest.TestCase):
    def test_triggers(self) -> None:
        main = {"branches": {"include": ["main"]}}
        for triggers, expected in (
            ({"trigger": main, "pr": "none"}, PUSH),
            ({"trigger": ["main", "release/*"], "pr": "none"}, PUSH),
            (
                {
                    "trigger": "none",
                    "pr": "none",
                    "schedules": [{"cron": "0 0 * * *", "branches": main["branches"]}],
                },
                SCHEDULE,
            ),
            ({"trigger": "none", "pr": "none"}, BY_HAND),
            ({"trigger": False, "pr": "none"}, BY_HAND),
            ({"trigger": ["refs/heads/release/*"], "pr": "none"}, PUSH),
            ({"trigger": main, "pr": False}, PUSH),
            # A pull request runs it unless `pr: none`; a push to any branch, unless the trigger names branches.
            ({"trigger": main}, ""),
            ({"pr": "none"}, ""),
            ({"trigger": {"branches": {"include": ["feature/*"]}}, "pr": "none"}, ""),
            ({"trigger": {"branches": {"exclude": ["main"]}}, "pr": "none"}, ""),
            ({"trigger": ["feature/*"], "pr": "none"}, ""),
            ({"trigger": True, "pr": "none"}, ""),
            ({"trigger": {"branches": "main"}, "pr": "none"}, ""),  # no list: not read as branches
        ):
            with self.subTest(triggers=triggers):
                pipeline = {**triggers, "steps": [{"script": "make test"}]}
                self.assertEqual(_advisories("azure-pipelines.yml", pipeline), {expected})


class CircleCiTests(unittest.TestCase):
    def test_filters(self) -> None:
        for filters, triggers, expected in (
            ({"branches": {"only": ["main"]}}, None, PUSH),
            ({"branches": {"only": "master"}}, None, PUSH),
            ({"branches": {"ignore": "/.*/"}, "tags": {"only": "/^v.*/"}}, None, TAG),
            ({"branches": {"only": ["/^main$/", "/release/"]}}, None, PUSH),  # a regex matching one name
            ({"branches": {"ignore": "/[a-z-]+/"}}, None, BY_HAND),  # a work branch's name matches
            ({}, [{"schedule": {"cron": "0 0 * * *", "filters": {"branches": {"only": ["main"]}}}}], SCHEDULE),
            # A push to the change's branch runs it.
            ({}, None, ""),
            ({"branches": {"only": "/feature-.*/"}}, None, ""),
            ({"branches": {"ignore": ["main"]}}, None, ""),
            ({"branches": {"ignore": ["/a-change-"]}}, None, ""),  # a name: no closing slash
            ({"branches": {"only": ["/feature/"]}}, None, PUSH),  # the whole name: one branch
            ({"branches": {"only": ["main", "/ma.n/"]}}, None, ""),
            ({"branches": {"ignore": ["/(/", "/a-chang/"]}}, None, ""),  # unreadable, or not the whole name
        ):
            with self.subTest(filters=filters, triggers=triggers):
                workflow: dict[str, object] = {"jobs": [{"test": {"filters": filters}}]}
                if triggers:
                    workflow["triggers"] = triggers
                config = {
                    "version": 2.1,
                    "jobs": {"test": {"docker": [{"image": "x"}], "steps": [{"run": "make test"}]}},
                    "workflows": {"w": workflow},
                }
                self.assertEqual(_advisories(".circleci/config.yml", config), {expected})


class CirrusTests(unittest.TestCase):
    def test_only_if(self) -> None:
        for condition, expected in (
            ("$CIRRUS_BRANCH == 'main'", PUSH),
            ("$CIRRUS_BRANCH == $CIRRUS_DEFAULT_BRANCH", PUSH),
            ("$CIRRUS_BRANCH =~ 'release/.*'", PUSH),
            ("$CIRRUS_TAG != ''", TAG),
            ("$CIRRUS_CRON != ''", SCHEDULE),
            # A pull request runs it.
            ("$CIRRUS_PR != '' || $CIRRUS_BRANCH == 'main'", ""),
            ("$CIRRUS_BRANCH =~ 'pull/.*'", ""),
            ("$CIRRUS_BASE_BRANCH == 'master'", ""),  # a pull request into master
            ("$CIRRUS_PR == '' && $CIRRUS_BRANCH =~ 'feature/.*'", ""),  # a push of a work branch
            ("$CIRRUS_BRANCH == 'master'", PUSH),
            ("$CIRRUS_DEFAULT_BRANCH == 'trunk' && $CIRRUS_BRANCH == $CIRRUS_DEFAULT_BRANCH", PUSH),
            ("changesInclude('**.c')", ""),
        ):
            with self.subTest(condition=condition):
                text = f'task:\n  only_if: "{condition}"\n  container:\n    image: x\n  script: make test\n'
                with temp_project({".cirrus.yml": text}) as root:
                    found = {command.advisory for command in make_context(root).facts.of(Command)}
                self.assertEqual(found, {expected})

    def test_a_condition_on_what_the_checkout_does_not_show_is_required_before_merge(self) -> None:
        text = "task:\n  only_if: \"$CIRRUS_USER_PERMISSION == 'admin'\"\n  container:\n    image: x\n  script: make\n"
        with temp_project({".cirrus.yml": text}) as root:
            found = {(c.advisory, c.requires) for c in make_context(root).facts.of(Command)}
        self.assertEqual(found, {("", "$CIRRUS_USER_PERMISSION == 'admin'")})

    def test_a_manual_task_runs_by_hand(self) -> None:
        text = "task:\n  trigger_type: manual\n  container:\n    image: x\n  script: make test\n"
        with temp_project({".cirrus.yml": text}) as root:
            facts = make_context(root).facts
        self.assertEqual({(command.advisory, command.requires) for command in facts.of(Command)}, {(BY_HAND, "")})
        [job] = facts.of(CiJob)
        self.assertEqual((job.provider, job.origin.path, job.origin.at), ("Cirrus CI", ".cirrus.yml", ("task",)))


class TravisTests(unittest.TestCase):
    def test_conditions(self) -> None:
        for condition, expected in (
            ("branch = main AND type = push", PUSH),
            ("type = push AND branch IN (master, release)", PUSH),
            ("tag IS present", TAG),
            ("type = cron", SCHEDULE),
            ("type IN (api)", BY_HAND),
            # A pull request or a push to the change's branch runs it.
            ("type = push", ""),
            ("NOT (type = cron)", ""),
            ("branch = main", ""),  # a pull request into main
            ("branch = master", ""),  # a pull request into master: the default branch may be called so
            ("branch IN (master, develop)", ""),
            ("type = push AND branch =~ ^feature", ""),  # a push of a feature… work branch
            ("type = push AND branch = fix-x", ""),
            ("type = pull_request OR tag IS present", ""),
        ):
            with self.subTest(condition=condition):
                self.assertEqual(_advisories(".travis.yml", {"if": condition, "script": "make test"}), {expected})

    def test_a_condition_on_what_the_checkout_does_not_show_is_required_before_merge(self) -> None:
        """Rules §5: a condition that cannot be settled makes only "before merge" UNKNOWN."""
        for condition, requires in (("env(DEPLOY) = true", "env(DEPLOY) = true"), ("type = cron OR type = push", "")):
            with self.subTest(condition=condition):
                travis = {"if": condition, "script": "make test"}
                found = {(c.advisory, c.requires) for c in config_facts(".travis.yml", travis).of(Command)}
                self.assertEqual(found, {("", requires)})

    def test_a_job_s_condition_narrows_that_job(self) -> None:
        travis = {
            "script": "make test",
            "jobs": {"include": [{"name": "deploy", "if": "branch = main AND type = push", "script": "make deploy"}]},
        }
        found = {command.argv[1]: command.advisory for command in config_facts(".travis.yml", travis).of(Command)}
        self.assertEqual(found, {"deploy": PUSH})

    def test_the_build_s_and_the_default_stage_s_conditions_narrow_every_job(self) -> None:
        for travis in (
            {"if": "type = cron", "script": "make check"},
            {"stages": [{"if": "type = push"}, {"name": "Test", "if": "type = cron"}], "script": "make check"},
        ):
            with self.subTest(travis=travis):
                self.assertEqual(_advisories(".travis.yml", travis), {SCHEDULE})

    def test_conditions_not_known_before_merge_are_required_together(self) -> None:
        travis = {"if": "repo = a/b", "jobs": {"include": [{"if": "env(DEPLOY)", "script": "make it"}]}}
        found = {(c.advisory, c.requires) for c in config_facts(".travis.yml", travis).of(Command)}
        self.assertEqual(found, {("", "repo = a/b and env(DEPLOY)")})

    def test_a_stage_s_condition_narrows_its_jobs(self) -> None:
        travis = {
            "stages": ["test", {"name": "Deploy", "if": "type = cron"}],
            "jobs": {"include": [{"stage": "test", "script": "make check"}, {"stage": "deploy", "script": "make it"}]},
        }
        found = {command.argv[1]: command.advisory for command in config_facts(".travis.yml", travis).of(Command)}
        self.assertEqual(found, {"check": "", "it": SCHEDULE})

    def test_branches_limit_pull_requests_by_their_target(self) -> None:
        """`branches: only:` keeps pull requests into the branches it names: they run before merge."""
        travis = {"branches": {"only": ["main"]}, "script": "make test"}
        self.assertEqual(_advisories(".travis.yml", travis), {""})


class AppVeyorTests(unittest.TestCase):
    def test_tags_alone_run_after_merge(self) -> None:
        config = {"skip_non_tags": True, "build": "off", "test_script": ["make test"]}
        self.assertEqual(_advisories(".appveyor.yml", config), {TAG})

    def test_branches_limit_pull_requests_by_their_target(self) -> None:
        config = {"branches": {"only": ["main"]}, "build": "off", "test_script": ["make test"]}
        self.assertEqual(_advisories(".appveyor.yml", config), {""})
