from __future__ import annotations

import json
import unittest
from collections.abc import Mapping, Sequence

from project_validator import policy_tables
from project_validator.ci.github_actions import (
    Combination,
    action_references_at,
    expand_matrix,
    substitute_matrix,
)
from project_validator.facts import ActionStep, CiJob, Command, Unknown
from project_validator.facts.jobs import Job
from tests.support import GITHUB_WORKFLOW, ci_jobs, make_context, project_facts, temp_project


class ExpandMatrixTests(unittest.TestCase):
    def test_without_matrix_runs_once(self) -> None:
        self.assertEqual(expand_matrix(None), [{}])

    def test_expression_matrix_cannot_be_expanded(self) -> None:
        self.assertIsNone(expand_matrix("${{ fromJSON(needs.setup.outputs.matrix) }}"))
        self.assertIsNone(expand_matrix({"os": "${{ fromJSON(inputs.os) }}"}))

    def test_cartesian_product(self) -> None:
        self.assertEqual(
            expand_matrix({"os": ["a", "b"], "cc": ["x", "y"]}),
            [{"os": "a", "cc": "x"}, {"os": "a", "cc": "y"}, {"os": "b", "cc": "x"}, {"os": "b", "cc": "y"}],
        )

    def test_exclude_removes_partially_matching_combinations(self) -> None:
        matrix = {"os": ["a", "b"], "cc": ["x", "y"], "exclude": [{"os": "b"}]}
        self.assertEqual(expand_matrix(matrix), [{"os": "a", "cc": "x"}, {"os": "a", "cc": "y"}])

    def test_include_extends_matching_combinations(self) -> None:
        matrix = {"cc": ["gcc", "clang"], "include": [{"cc": "gcc", "cxx": "g++"}, {"extra": "all"}]}
        self.assertEqual(
            expand_matrix(matrix),
            [{"cc": "gcc", "cxx": "g++", "extra": "all"}, {"cc": "clang", "extra": "all"}],
        )

    def test_include_that_would_overwrite_original_values_adds_a_combination(self) -> None:
        matrix = {"cc": ["gcc"], "include": [{"cc": "msvc", "os": "windows"}]}
        self.assertEqual(expand_matrix(matrix), [{"cc": "gcc"}, {"cc": "msvc", "os": "windows"}])

    def test_include_only_matrix(self) -> None:
        self.assertEqual(expand_matrix({"include": [{"os": "a"}, {"os": "b"}]}), [{"os": "a"}, {"os": "b"}])


class SubstituteMatrixTests(unittest.TestCase):
    def test_substitutes_nested_values_and_keeps_unknown_ones(self) -> None:
        combination: Combination = {"config": {"os": "windows-latest"}, "cc": "gcc"}
        self.assertEqual(
            substitute_matrix("${{ matrix.config.os }} ${{matrix.cc}} ${{ matrix.nope }}", combination),
            "windows-latest gcc ${{ matrix.nope }}",
        )


class WorkflowJobTests(unittest.TestCase):
    def _jobs(self, workflow: object) -> tuple[Job, ...]:
        return ci_jobs({GITHUB_WORKFLOW: json.dumps(workflow)})

    def test_compilers_come_from_matrix_values(self) -> None:
        workflow = {
            "jobs": {
                "build": {
                    "runs-on": "${{ matrix.config.os }}",
                    "strategy": {"matrix": {"config": [{"os": "ubuntu-latest", "cxx": "clang++"}]}},
                    "steps": [{"run": "install gcc"}, {"run": "make"}],
                }
            }
        }
        [job] = self._jobs(workflow)
        self.assertEqual((job.os, job.compilers, job.default_compiler), ("linux", frozenset({"clang"}), False))

    def test_compilers_fall_back_to_what_the_job_runs_then_runner_default(self) -> None:
        workflow = {
            "jobs": {
                "named": {"runs-on": "macos-latest", "steps": [{"run": "brew install gcc"}, {"run": "make"}]},
                "unnamed": {"runs-on": "windows-latest", "steps": [{"run": "cmake --build build"}]},
            }
        }
        named, unnamed = self._jobs(workflow)
        self.assertEqual(named.compilers, frozenset({"gcc"}))
        self.assertEqual((unnamed.compilers, unnamed.default_compiler), (frozenset({"msvc"}), True))

    def test_step_names_conditions_and_unevaluated_inputs_name_no_compiler(self) -> None:
        workflow = {
            "jobs": {
                "build": {
                    "runs-on": "ubuntu-latest",
                    "steps": [
                        {"name": "Build with clang", "if": "github.ref == 'msvc'", "run": "cmake --build build"},
                        {"uses": "aminya/setup-cpp@v1", "with": {"vcvarsall": "${{ contains(github.ref, 'x') }}"}},
                        {"uses": "ilammy/msvc-dev-cmd@v1", "if": "runner.os == 'Windows'"},
                        {"uses": "aminya/setup-cpp@v1", "with": {"vcvarsall": "${{ runner.os == 'Windows' }}"}},
                        {"if": "runner.os == 'Windows'", "run": "cl.exe /W4 main.cpp"},
                    ],
                }
            }
        }
        [job] = self._jobs(workflow)
        self.assertEqual((job.compilers, job.default_compiler), (frozenset({"gcc"}), True))

    def test_container_jobs_run_on_linux(self) -> None:
        workflow = {"jobs": {"c": {"runs-on": "self-hosted", "container": "gcc:14", "steps": []}}}
        self.assertEqual(self._jobs(workflow)[0].os, "linux")

    def test_service_containers_are_the_jobs_services(self) -> None:
        workflow = {
            "jobs": {
                "test": {
                    "runs-on": "ubuntu-latest",
                    "strategy": {"matrix": {"pg": ["16", "17"]}},
                    "services": {
                        "postgres": {"image": "postgres:${{ matrix.pg }}", "ports": ["5432:5432"]},
                        "cache": "redis:7",
                        "odd": 3,
                    },
                    "steps": [{"run": "pytest"}],
                }
            }
        }
        jobs = self._jobs(workflow)
        self.assertEqual(
            sorted(sorted(job.services) for job in jobs), [["postgres:16", "redis:7"], ["postgres:17", "redis:7"]]
        )
        self.assertEqual(
            self._jobs({"jobs": {"a": {"runs-on": "ubuntu-latest", "steps": []}}})[0].services, frozenset()
        )

    def test_reusable_workflow_calls_are_not_jobs_here(self) -> None:
        self.assertEqual(self._jobs({"jobs": {"call": {"uses": "org/repo/.github/workflows/x.yml@v1"}}}), ())

    def test_a_modelled_reusable_workflow_s_call_is_a_job_with_one_step(self) -> None:
        uses = "ansible-community/antsibull-nox/.github/workflows/reusable-nox-matrix.yml@main"
        workflow = {"on": "pull_request", "jobs": {"nox": {"name": "Nox", "uses": uses}}}
        with temp_project({GITHUB_WORKFLOW: json.dumps(workflow)}) as root:
            facts = make_context(root).facts
        [job] = facts.of(CiJob)
        identity = f"{GITHUB_WORKFLOW}:nox"
        self.assertEqual((job.id, job.name, job.origin.at), (identity, "Nox", ("jobs", "nox")))
        self.assertEqual(
            [(step.job, step.uses) for step in facts.of(ActionStep) if "antsibull" in step.uses], [(identity, uses)]
        )

    def test_an_unread_reusable_workflow_is_unknown_where_it_is_called(self) -> None:
        workflow = {"on": "pull_request", "jobs": {"b": {"uses": "octo/shared/.github/workflows/build.yml@v1"}}}
        with temp_project({GITHUB_WORKFLOW: json.dumps(workflow)}) as root:
            unknowns = make_context(root).facts.of(Unknown)
        self.assertEqual(
            [(found.origin.path, found.origin.at) for found in unknowns if found.subject == "job b"],
            [(GITHUB_WORKFLOW, ("jobs", "b"))],
        )

    def test_expression_matrix_is_reported_as_unknown(self) -> None:
        workflow = {"jobs": {"j": {"runs-on": "ubuntu-latest", "strategy": {"matrix": "${{ fromJSON(x) }}"}}}}
        [job] = self._jobs(workflow)
        self.assertEqual(job.os, "linux")
        self.assertIn("expression", job.name)

    def test_steps_conditioned_on_a_computed_matrix_still_run(self) -> None:
        """With a computed matrix, a step's `if: matrix.x` is kept as written, beside the unknown for the matrix."""
        workflow = {
            "jobs": {
                "test": {
                    "runs-on": "ubuntu-latest",
                    "strategy": {"matrix": "${{ fromJSON(needs.plan.outputs.matrix) }}"},
                    "steps": [
                        {"run": "pytest"},
                        {"if": "matrix.coverage == 'true'", "run": "coverage run --branch -m pytest"},
                        {"if": "matrix.lint", "run": "ruff check ."},
                    ],
                }
            }
        }
        with temp_project({GITHUB_WORKFLOW: json.dumps(workflow)}) as root:
            facts = make_context(root).facts
        commands = [command for command in facts.of(Command) if not command.via]  # not what they run in turn
        self.assertEqual(
            [command.argv for command in commands],
            [("pytest",), ("coverage", "run", "--branch", "-m", "pytest"), ("ruff", "check", ".")],
        )
        self.assertEqual([command.condition for command in commands][1:], ["matrix.coverage == 'true'", "matrix.lint"])
        self.assertEqual([unknown.hides for unknown in facts.of(Unknown)], ["matrix"])

    def test_a_job_whose_condition_is_false_does_not_run(self) -> None:
        workflow = {
            "jobs": {
                "windows-only": {
                    "if": "matrix.os == 'windows-latest'",
                    "strategy": {"matrix": {"os": ["ubuntu-latest", "windows-latest"]}},
                    "runs-on": "${{ matrix.os }}",
                    "steps": [],
                }
            }
        }
        self.assertEqual([job.os for job in self._jobs(workflow)], ["windows"])

    def test_documents_without_jobs_have_none(self) -> None:
        self.assertEqual(ci_jobs({GITHUB_WORKFLOW: "name: x\n"}), ())


class ActionReferencesTests(unittest.TestCase):
    def test_lists_the_actions_and_reusable_workflows_a_workflow_uses(self) -> None:
        workflow = {
            "jobs": {
                "build": {"steps": [{"uses": "actions/checkout@v4"}, {"run": "make"}, {"uses": "./.github/actions/x"}]},
                "release": {"uses": "octo/workflows/.github/workflows/release.yml@main"},
                "odd": {"steps": "not a list"},
                "broken": "not a job",
            }
        }
        self.assertEqual(
            [reference for reference, _ in action_references_at(workflow)],
            ["octo/workflows/.github/workflows/release.yml@main", "actions/checkout@v4", "./.github/actions/x"],
        )

    def test_a_document_that_is_not_a_workflow_uses_nothing(self) -> None:
        documents: tuple[object, ...] = (None, [], {"jobs": []}, {"on": "push"})
        for document in documents:
            with self.subTest(document=document):
                self.assertEqual(action_references_at(document), [])


class ConditionalExportTests(unittest.TestCase):
    def test_an_export_that_runs_only_sometimes_is_not_known(self) -> None:
        from project_validator.ci.github_actions import _exported

        always = 'echo "A=1" >> $GITHUB_ENV\nx; echo "B=2" >> "$GITHUB_ENV"'
        sometimes = (
            'if x; then\n  echo "C=1" >> $GITHUB_ENV\nfi\n'
            '[ y ] && echo "D=1" >> $GITHUB_ENV\nz || echo "E=1" >> $GITHUB_ENV'
        )
        self.assertEqual(_exported(always), {"A": "1", "B": "2"})
        self.assertEqual(_exported(sometimes), {})


class ComputedExportTests(unittest.TestCase):
    """A value the shell computes when the step runs is not known, nor is any expression substituting it (#681)."""

    def _argv(self, export: str) -> tuple[str, ...]:
        steps = [
            {"run": 'echo "NAME=old" >> $GITHUB_ENV'},
            {"run": export},
            {"run": "make ${{ env.NAME }}"},
        ]
        workflow = {"jobs": {"build": {"runs-on": "ubuntu-latest", "steps": steps}}}
        with temp_project({GITHUB_WORKFLOW: json.dumps(workflow)}) as root:
            facts = make_context(root).facts
        [make] = [command.argv for command in facts.of(Command) if command.argv[:1] == ("make",)]
        return make

    def test_a_command_substitution_is_unknown(self) -> None:
        for export in (
            'NAME=$(echo ${{ github.repository }} | sed "s/-/_/g")\necho "NAME=$NAME" >> $GITHUB_ENV',
            'echo "NAME=$(date +%s)" >> $GITHUB_ENV',
            'echo "NAME=`date`" >> $GITHUB_ENV',
        ):
            with self.subTest(export=export):
                self.assertEqual(self._argv(export), ("make", "${{ env.NAME }}"))

    def test_a_literal_value_is_known(self) -> None:
        self.assertEqual(self._argv('NAME=new\necho "NAME=$NAME" >> $GITHUB_ENV'), ("make", "new"))


class AdvisoryStepTests(unittest.TestCase):
    """A step that cannot fail the job (`continue-on-error`) runs, but only advises: its commands say why."""

    def _commands(self, job: Mapping[str, object]) -> list[Command]:
        workflow = {"jobs": {"check": {"runs-on": "ubuntu-latest", **job}}}
        with temp_project({GITHUB_WORKFLOW: json.dumps(workflow)}) as root:
            return [command for command in make_context(root).facts.of(Command) if not command.via]

    def test_a_step_that_continues_on_error_is_advisory(self) -> None:
        commands = self._commands(
            {"steps": [{"run": "make linkcheck", "continue-on-error": True}, {"run": "make html"}]}
        )
        self.assertEqual(
            [(command.argv, command.advisory) for command in commands],
            [(("make", "linkcheck"), "continue-on-error"), (("make", "html"), "")],
        )

    def test_a_job_that_continues_on_error_makes_every_step_advisory(self) -> None:
        commands = self._commands({"continue-on-error": True, "steps": [{"run": "ruff check ."}]})
        self.assertEqual([command.advisory for command in commands], ["continue-on-error"])

    def test_continue_on_error_is_evaluated_per_combination(self) -> None:
        job = {
            "strategy": {"matrix": {"python": ["3.13", "3.14-dev"], "include": [{"python": "3.14-dev", "dev": True}]}},
            "continue-on-error": "${{ matrix.dev == true }}",
            "steps": [{"run": "pytest"}],
        }
        self.assertEqual([command.advisory for command in self._commands(job)], ["", "continue-on-error"])

    def test_continue_on_error_false_is_a_gate(self) -> None:
        commands = self._commands({"steps": [{"run": "pytest", "continue-on-error": False}]})
        self.assertEqual([command.advisory for command in commands], [""])

    def _triggered(self, on: object) -> list[str]:
        workflow = {"on": on, "jobs": {"style": {"runs-on": "ubuntu-latest", "steps": [{"run": "ruff format ."}]}}}
        with temp_project({GITHUB_WORKFLOW: json.dumps(workflow)}) as root:
            return [command.advisory for command in make_context(root).facts.of(Command)]

    def test_a_workflow_that_runs_only_when_someone_comments_gates_nothing(self) -> None:
        """A workflow run only by a maintainer's comment is advisory (upstream #256): it runs by hand (#917)."""
        for on in ("issue_comment", ["issue_comment"], {"issue_comment": {"types": ["created"]}}):
            with self.subTest(on=on):
                self.assertEqual(self._triggered(on), ["it runs only by hand (on: issue_comment)"])
        self.assertEqual(
            self._triggered(["issue_comment", "pull_request_review_comment"]),
            ["it runs only by hand (on: issue_comment, pull_request_review_comment)"],
        )

    def test_pull_request_activity_that_changes_no_code_gates_nothing(self) -> None:
        every = sorted(policy_tables.load("ci_triggers")["codeless_activity"])
        labelled = "it runs only when a pull request is labelled"
        self.assertEqual(self._triggered({"pull_request": {"types": every}}), [labelled])
        self.assertEqual(
            self._triggered({"pull_request": {"types": ["assigned"]}}), ["it runs only by hand (on: pull_request)"]
        )

    def test_a_workflow_run_on_a_label_names_each_label_its_jobs_test(self) -> None:
        tested = "contains(github.event.pull_request.labels.*.name, 'ci') || github.event.label.name == 'full'"
        job = {"if": tested, "runs-on": "ubuntu-latest", "steps": [{"run": "make test"}]}
        workflow = {"on": {"pull_request": {"types": ["labeled"]}}, "jobs": {"t": job}}
        advice = [found.advisory for found in project_facts({GITHUB_WORKFLOW: json.dumps(workflow)}).of(Command)]
        self.assertEqual(advice, ["it runs only when a pull request is labelled 'ci' or 'full'"])

    def test_a_workflow_that_also_runs_on_pushes_is_a_gate(self) -> None:
        for on in (["issue_comment", "push"], {"pull_request": None, "issue_comment": None}, "push"):
            with self.subTest(on=on):
                self.assertEqual(self._triggered(on), [""])

    def test_a_workflow_run_only_after_merge_or_by_hand_gates_nothing(self) -> None:
        merged = "it runs only after merge (on: push)"
        for on, advisory in (
            ("workflow_dispatch", "it runs only by hand (on: workflow_dispatch)"),
            ({"push": {"branches": ["main"]}, "workflow_dispatch": None}, merged),
            ({"push": {"branches": "release/*"}}, merged),
            ({"push": {"branches": ["feature/*"]}}, ""),
            (
                ["workflow_dispatch", "repository_dispatch"],
                "it runs only by hand (on: workflow_dispatch, repository_dispatch)",
            ),
            (
                {"push": {"branches": ["main"]}, "schedule": [{"cron": "0 0 * * *"}]},
                "it runs only after merge (on: push, schedule)",
            ),
        ):
            with self.subTest(on=on):
                self.assertEqual(self._triggered(on), [advisory])

    def test_a_push_limited_to_named_branches_runs_after_merge(self) -> None:
        """A name written without a pattern is one branch: a change on any other never runs the workflow (upstream
        #765: OpenStudio's `[master, develop, clang-format]`). A pattern beyond the default and release branches
        takes work branches."""
        merged = "it runs only after merge (on: push)"
        for branches, advisory in (
            (["master", "develop", "clang-format"], merged),
            (["bump_deps"], merged),
            ("ci-test", merged),
            (["main", "release/**", "v1.*", "staging"], merged),
            (["main", "feature/**"], ""),
            (["**"], ""),
            (["*"], ""),
            (["fix-?"], ""),
            (["fix+"], ""),
            (["topic-[ab]"], ""),
            (["**", "!gh-pages"], ""),
            # An entry that takes branches away adds none.
            (["release/**", "!release/**-alpha"], merged),
            ([" release/* ", " !release/*-rc"], merged),
        ):
            with self.subTest(branches=branches):
                self.assertEqual(self._triggered({"push": {"branches": branches}}), [advisory])

    def test_a_push_of_tags_alone_runs_after_merge(self) -> None:
        """With branches-ignore, other branches run it too. Branches written as neither a name nor a list name none."""
        for push, advisory in (
            ({"tags": ["v*"]}, "it runs only after merge (on: push)"),
            ({"tags": ["v*"], "branches-ignore": ["x"]}, ""),
            ({"branches": {"main": None}}, ""),
        ):
            with self.subTest(push=push):
                self.assertEqual(self._triggered({"push": push}), [advisory])

    def test_a_workflow_another_runs_or_calls_is_not_late_by_its_own_events(self) -> None:
        for on in (
            {"workflow_run": {"workflows": ["CI"]}},
            ["schedule", "workflow_run"],
            ["workflow_call", "schedule"],
        ):
            with self.subTest(on=on):
                self.assertEqual(self._triggered(on), [""])

    def test_an_unknown_continue_on_error_is_advisory_and_unknown(self) -> None:
        workflow = {
            "jobs": {
                "check": {
                    "runs-on": "ubuntu-latest",
                    "steps": [{"run": "pytest", "continue-on-error": "${{ needs.plan.outputs.optional }}"}],
                }
            }
        }
        with temp_project({GITHUB_WORKFLOW: json.dumps(workflow)}) as root:
            facts = make_context(root).facts
        self.assertEqual([command.advisory for command in facts.of(Command)], ["continue-on-error"])
        self.assertEqual(
            [(unknown.subject, unknown.hides) for unknown in facts.of(Unknown)],
            [("whether a step of job check can fail it", "commands")],
        )


class CalledWorkflowInputTests(unittest.TestCase):
    """A called workflow's `inputs.*` are what the caller passes, where that is known (#211)."""

    def _commands(self, passed: str, default: str = "18") -> list[tuple[str, ...]]:
        caller = {"jobs": {"call": {"uses": "./.github/workflows/w.yml", "with": {"node-version": passed}}}}
        called = {
            "on": {"workflow_call": {"inputs": {"node-version": {"type": "string", "default": default}}}},
            "jobs": {"t": {"runs-on": "ubuntu-latest", "steps": [{"run": "echo ${{ inputs.node-version }}"}]}},
        }
        files = {GITHUB_WORKFLOW: json.dumps(caller), ".github/workflows/w.yml": json.dumps(called)}
        with temp_project(files) as root:
            return [command.argv for command in make_context(root).facts.of(Command)]

    def test_a_known_value_is_the_input(self) -> None:
        self.assertEqual(self._commands("24"), [("echo", "24")])

    def test_a_value_that_is_not_known_leaves_the_input_unknown_not_its_default(self) -> None:
        passed = "${{ github.event_name == 'workflow_dispatch' && inputs.node-version || '24' }}"
        self.assertEqual(self._commands(passed), [("echo", "${{ inputs.node-version }}")])

    def test_a_matrix_input_that_is_not_json_leaves_the_matrix_as_written(self) -> None:
        caller = {"jobs": {"call": {"uses": "./.github/workflows/w.yml", "with": {"envs": "type"}}}}
        matrix = {"env": "${{ inputs.envs }}"}
        called = {
            "on": {"workflow_call": {"inputs": {"envs": {"type": "string"}}}},
            "jobs": {
                "t": {
                    "runs-on": "ubuntu-latest",
                    "strategy": {"matrix": matrix},
                    "steps": [{"run": "tox -e ${{ matrix.env }}"}],
                }
            },
        }
        files = {GITHUB_WORKFLOW: json.dumps(caller), ".github/workflows/w.yml": json.dumps(called)}
        with temp_project(files) as root:
            argv = [command.argv for command in make_context(root).facts.of(Command)]
        self.assertEqual(argv, [("tox", "-e", "${{ matrix.env }}")])


class CalledAndOwnRunsTests(unittest.TestCase):
    """A workflow that runs on its own and is also called (release.yml calls ci.yml, e24b3490)."""

    def _jobs(
        self, own: dict[str, None] | None, call: dict[str, object], *, triggered: bool = True
    ) -> list[tuple[str, str]]:
        release = {"on": {"push": {"tags": ["v*"]}}, "jobs": {"ci": {"uses": "./.github/workflows/ci.yml", **call}}}
        ci: dict[str, object] = {"jobs": {"test": {"runs-on": "ubuntu-latest", "steps": [{"run": "pytest"}]}}}
        if triggered:
            ci["on"] = {"workflow_call": None, **(own or {})}
        files = {".github/workflows/release.yml": json.dumps(release), ".github/workflows/ci.yml": json.dumps(ci)}
        with temp_project(files) as root:
            facts = make_context(root).facts
        return [(command.job, command.advisory) for command in facts.of(Command)]

    def test_a_call_passing_nothing_of_a_workflow_run_before_merge_adds_no_copy(self) -> None:
        own = {"pull_request": None}
        self.assertEqual(self._jobs(own, {"secrets": "inherit"}), [(".github/workflows/ci.yml:test", "")])

    def test_a_call_that_passes_inputs_or_runs_it_sooner_is_read(self) -> None:
        called = ".github/workflows/release.yml:ci → .github/workflows/ci.yml:test"
        with_inputs = self._jobs({"pull_request": None}, {"with": {"full": True}})
        self.assertEqual([job for job, _ in with_inputs], [".github/workflows/ci.yml:test", called])
        for own in (None, {"workflow_dispatch": None}):
            with self.subTest(own=own):
                self.assertIn(called, [job for job, _ in self._jobs(own, {})])
        # A called workflow without `on` never runs on its own.
        self.assertIn(called, [job for job, _ in self._jobs(None, {}, triggered=False)])

    def test_a_called_workflow_gates_no_more_than_its_caller(self) -> None:
        """Called only from a workflow run after merge, its jobs run after merge."""
        called = ".github/workflows/release.yml:ci → .github/workflows/ci.yml:test"
        self.assertEqual(self._jobs(None, {}), [(called, "it runs only after merge (on: push)")])


class PullRequestTargetTests(unittest.TestCase):
    """`pull_request_target` runs the base branch's code: a job counts only where it checks out the change (#805)."""

    WITHOUT = "it runs on pull_request_target without the pull request's code"

    def _advisories(self, on: object, steps: Sequence[object], *, called: bool = False) -> list[str]:
        job = {"runs-on": "ubuntu-latest", "steps": [*steps, {"run": "make test"}]}
        if called:
            caller = {"on": on, "jobs": {"call": {"uses": "./.github/workflows/w.yml"}}}
            called_workflow = {"on": {"workflow_call": None}, "jobs": {"t": job}}
            files = {GITHUB_WORKFLOW: json.dumps(caller), ".github/workflows/w.yml": json.dumps(called_workflow)}
        else:
            files = {GITHUB_WORKFLOW: json.dumps({"on": on, "jobs": {"t": job}})}
        with temp_project(files) as root:
            facts = make_context(root).facts
        return [command.advisory for command in facts.of(Command) if command.argv == ("make", "test")]

    def test_a_job_without_the_change_cannot_gate(self) -> None:
        for steps in (
            [],
            [{"uses": "actions/checkout@v4"}],
            [{"uses": "actions/checkout@v4", "with": {"ref": "main"}}],
            # Another action's `ref`, a run naming the change without fetching it, or a run that is no text.
            [{"uses": "octo/setup@v1", "with": {"ref": "${{ github.head_ref }}"}}],
            [{"run": "echo ${{ github.head_ref }}"}],
            [{"run": ["git fetch", "${{ github.head_ref }}"]}],
        ):
            with self.subTest(steps=steps):
                self.assertEqual(self._advisories(["pull_request_target"], steps), [self.WITHOUT])
        self.assertEqual(self._advisories(["pull_request_target"], [], called=True), [self.WITHOUT])

    def test_a_job_that_checks_out_the_change_gates(self) -> None:
        refs = (
            "${{ github.event.pull_request.head.sha }}",
            "${{ github.event.pull_request.head.ref }}",
            "${{ github.head_ref }}",
            "refs/pull/${{ github.event.pull_request.number }}/merge",
        )
        for ref in refs:
            with self.subTest(ref=ref):
                checkout = {"uses": "actions/checkout@v4", "with": {"ref": ref}}
                self.assertEqual(self._advisories(["pull_request_target"], [checkout]), [""])
        fetch = {"run": "git fetch origin pull/${{ github.event.pull_request.number }}/head && git checkout FETCH_HEAD"}
        self.assertEqual(self._advisories(["pull_request_target"], [fetch]), [""])
        for run in ("gh pr checkout ${{ github.event.pull_request.number }}", 'gh pr checkout "$PR" --detach'):
            with self.subTest(run=run):
                self.assertEqual(self._advisories(["pull_request_target"], [{"run": run}]), [""])
        self.assertEqual(self._advisories(["pull_request_target"], [{"run": "gh pr checkout"}]), [self.WITHOUT])
        head = {"uses": "actions/checkout@v4", "with": {"ref": refs[0]}}
        self.assertEqual(self._advisories(["pull_request_target"], [head], called=True), [""])

    def test_another_trigger_before_merge_runs_the_change(self) -> None:
        self.assertEqual(self._advisories(["pull_request", "pull_request_target"], []), [""])


class UnreadWhereNothingGatesTests(unittest.TestCase):
    def test_what_is_not_read_of_a_workflow_that_cannot_gate_hides_no_gate(self) -> None:
        """A reusable workflow that is not read hides jobs, unless its caller runs only after merge (upstream #587):
        then it hides only steps, which ci-present counts (#973)."""
        job = {"uses": "octo/shared/.github/workflows/build.yml@v1"}
        for on, hidden in (("pull_request", ["jobs"]), ({"schedule": [{"cron": "0 3 * * 1"}]}, ["steps"])):
            with (
                self.subTest(on=on),
                temp_project({GITHUB_WORKFLOW: json.dumps({"on": on, "jobs": {"b": job}})}) as root,
            ):
                unknowns = make_context(root).facts.of(Unknown)
                self.assertEqual([unknown.hides for unknown in unknowns if unknown.subject == "job b"], hidden)


class ContainerImageInputTests(unittest.TestCase):
    def test_an_image_input_that_is_empty_off_linux_is_no_container(self) -> None:
        """A `container: image:` input passed `''` means no container: the job runs on its runner."""
        caller = {
            "jobs": {
                "cmake": {
                    "strategy": {
                        "matrix": {"config": [{"os": "ubuntu-24.04", "image": "gcc:14"}, {"os": "windows-2022"}]}
                    },
                    "uses": "./.github/workflows/w.yml",
                    "with": {"os": "${{ matrix.config.os }}", "container_image": "${{ matrix.config.image || '' }}"},
                }
            }
        }
        called = {
            "on": {"workflow_call": {"inputs": {"os": {"type": "string"}, "container_image": {"type": "string"}}}},
            "jobs": {"t": {"runs-on": "${{ inputs.os }}", "container": {"image": "${{ inputs.container_image }}"}}},
        }
        files = {GITHUB_WORKFLOW: json.dumps(caller), ".github/workflows/w.yml": json.dumps(called)}
        self.assertEqual(sorted(job.os for job in ci_jobs(files)), ["linux", "windows"])


def _workflows(**workflows: object) -> list[tuple[str, tuple[str, ...]]]:
    """The commands of a project of `workflows` (`ci` is the caller), with the jobs running them."""
    files = {f".github/workflows/{name}.yml": json.dumps(document) for name, document in workflows.items()}
    return [(found.job, found.argv) for found in project_facts(files).of(Command)]


def _reusable(inputs: str, run: str, on: object = None) -> dict[str, object]:
    """A reusable workflow declaring `inputs` (each defaulting to `def`), or run on `on`, whose one job runs `run`."""
    declared = {"workflow_call": {"inputs": {name: {"type": "string", "default": "def"} for name in inputs}}}
    steps = [{"run": run}]
    return {"on": declared if on is None else on, "jobs": {"c": {"runs-on": "ubuntu-latest", "steps": steps}}}


class ReusableCallTests(unittest.TestCase):
    def test_each_matrix_combination_calls_with_its_evaluated_inputs_over_the_defaults(self) -> None:
        """An expression that cannot be evaluated is passed as written; a nested call passes its inputs on."""
        passed = {
            "a": "${{ inputs.v }}",
            "b": "${{ env.E }}",
            "c": "${{ runner.os }}",
            "d": "${{ matrix.m == 'x' && 'yes' || 'no' }}",
        }
        one = {"uses": "./.github/workflows/called.yml", "with": passed, "strategy": {"matrix": {"m": ["x", "y"]}}}
        top = {"uses": "./.github/workflows/mid.yml", "with": {"v": "vee"}}
        mid = _reusable("v", "echo")
        mid["jobs"] = {"m": {"uses": "./.github/workflows/called.yml", "with": {"a": "${{ inputs.v }}"}}}
        caller = {"on": "push", "jobs": {"one": one, "top": top, "listed": {"uses": "./.github/workflows/listed.yml"}}}
        called = _reusable("abcd", "echo ${{ inputs.a }} ${{ inputs.b }} ${{ inputs.c }} ${{ inputs.d }}")
        here, there = ".github/workflows/ci.yml", ".github/workflows/called.yml:c"
        unread = ("echo", "${{ inputs.a }}", "${{ inputs.c }}")
        self.assertEqual(
            _workflows(ci=caller, mid=mid, called=called, listed=["not a workflow"]),
            [
                (f"{here}:one[0] → {there}", (*unread, "yes")),
                (f"{here}:one[1] → {there}", (*unread, "no")),
                (f"{here}:top → .github/workflows/mid.yml:m → {there}", ("echo", "vee", "def", "def", "def")),
            ],
        )

    def test_a_call_without_inputs_of_a_workflow_run_on_its_own_too_adds_no_jobs(self) -> None:
        ons = {"both": ["push", "workflow_call"], "list": ["workflow_call"], "word": "workflow_call"}
        caller = {"on": "push", "jobs": {name: {"uses": f"./.github/workflows/{name}.yml"} for name in ons}}
        called = {name: _reusable("", f"echo {name}", on) for name, on in ons.items()}
        self.assertEqual(
            _workflows(ci=caller, **called),
            [
                (".github/workflows/both.yml:c", ("echo", "both")),
                (".github/workflows/ci.yml:list → .github/workflows/list.yml:c", ("echo", "list")),
                (".github/workflows/ci.yml:word → .github/workflows/word.yml:c", ("echo", "word")),
            ],
        )
