"""Command expansion: the commands CI's commands run in turn, through Make targets and pre-commit hooks."""

from __future__ import annotations

import json
import unittest
from dataclasses import replace
from typing import ClassVar

from emptyproof.build_systems.make import Makefile, make_goals, parse_makefile
from emptyproof.facts import HIDES_NO_GATE, ActionStep, Command, Facts, Origin, Unknown, as_dict, resolved
from emptyproof.facts.arguments import given_options, option_reason, positional
from emptyproof.facts.conditions import ALWAYS
from emptyproof.facts.exit_status import AFTER_MERGE, BY_HAND, ON_LABEL
from emptyproof.facts.expansion import (
    UNSET,
    UNSETTLED,
    CommandExpander,
    Script,
    advised,
    called,
    expand_command,
    expanded,
    fixed_runs,
    joined,
    known_actions,
    known_expanders,
    script_facts,
    variable,
)
from emptyproof.facts.paths import outermost_first
from emptyproof.facts.shell import ShellSyntaxError
from emptyproof.facts.tools import REGEX, ToolRun
from emptyproof.parsing import Span
from emptyproof.text import braces
from tests.support import GITHUB_WORKFLOW, github_job, github_steps, make_context, project_facts, temp_project
from tests.support import command as shell_command


def _expanded(facts: Facts) -> list[tuple[str, ...]]:
    return [command.argv for command in facts.of(Command) if command.via]


def _recipe(makefile: Makefile, target: str) -> list[tuple[int, str]]:
    return [(step.span.line, step.text) for step in makefile.rules[target].recipe]


def _value(makefile: Makefile, name: str) -> str:
    """The value of a variable set once, in every build."""
    ((setting, when),) = makefile.variables[name]
    if when != ALWAYS:
        raise AssertionError(f"{name} is set in only some builds")
    return setting.text


class FixedRunsTests(unittest.TestCase):
    def test_an_action_s_fixed_runs_ignore_its_inputs(self) -> None:
        runs = fixed_runs(("clang-tidy",), ("cppcheck", "."))
        self.assertEqual(runs({}), (("clang-tidy",), ("cppcheck", ".")))
        self.assertEqual(runs({"args": "x"}), runs({}))
        self.assertEqual(fixed_runs()({}), ())


class JoinedTests(unittest.TestCase):
    def test_a_path_in_a_folder_is_normalised(self) -> None:
        """`sub` and `../src` give `src`, which a project path can match (#858)."""
        for directory, path, found in (
            ("sub", "../src", "src"),
            ("a/b/.devcontainer", "../Dockerfile", "a/b/Dockerfile"),
            (".devcontainer", "..", "."),
            ("./a", "./b/./c", "a/b/c"),
            ("a", "b/", "a/b"),
            (None, "./x", "x"),
            (".", ".", "."),
            ("", "", ""),
            (".", "", ""),
            # Outside the project: an absolute folder or path stays absolute, and so unjudged.
            ("/a/", "x", "/a/x"),
            ("/srv/work", "tests/x.py", "/srv/work/tests/x.py"),
            ("a", "/etc/x", "/etc/x"),
            ("Xa", "b", "Xa/b"),
        ):
            with self.subTest(directory=directory, path=path):
                self.assertEqual(joined(directory, path), found)

    def test_outermost_paths_sort_first(self) -> None:
        """#863: CMake and Meson read the top build file first."""
        paths = ["b/x/CMakeLists.txt", "b/CMakeLists.txt", "CMakeLists.txt", "a/CMakeLists.txt"]
        self.assertEqual(
            sorted(paths, key=outermost_first),
            ["CMakeLists.txt", "a/CMakeLists.txt", "b/CMakeLists.txt", "b/x/CMakeLists.txt"],
        )


class EngineTests(unittest.TestCase):
    def test_expanders_are_found_in_profiles_and_shared_modules(self) -> None:
        names = {expander.name for expander in known_expanders()}
        self.assertLessEqual({"Make targets", "pre-commit hooks", "package.json scripts", "Composer scripts"}, names)
        self.assertTrue(all(isinstance(expander, CommandExpander) for expander in known_expanders()))

    def test_an_expanded_command_records_the_chain_that_ran_it(self) -> None:
        files = {
            "Makefile": "check: lint\n\tctest\nlint:\n\t$(MAKE) format\nformat:\n"
            "\tclang-format --dry-run -Werror a.cpp\n",
            **github_job("ubuntu-latest", "make check"),
        }
        commands = {command.argv: command for command in project_facts(files).of(Command)}
        formatting = commands[("clang-format", "--dry-run", "-Werror", "a.cpp")]
        self.assertEqual(
            [str(origin) for origin in formatting.via],
            [f"{GITHUB_WORKFLOW}:1:60 (jobs.build.steps[0].run)", "Makefile:4:1 (lint)"],
        )
        self.assertEqual(str(formatting.origin), "Makefile:6:1 (format)")
        self.assertEqual(formatting.job, f"{GITHUB_WORKFLOW}:build")

    def test_an_advisory_script_hides_no_jobs_or_commands(self) -> None:
        """What could not be read under a command that cannot gate hides no gate, only steps (#973); other unknowns
        stay."""
        origin = Origin(path="ci.yml")
        hidden = [Unknown(origin=origin, subject="s", reason="r", hides=hides) for hides in ("jobs", "commands")]
        matrix = Unknown(origin=origin, subject="s", reason="r", hides="matrix")
        command = Command(origin=origin, job="ci.yml:build", argv=("make",), line="make")
        found = list(advised([*hidden, matrix, command], "scheduled"))
        steps = [replace(unknown, hides=HIDES_NO_GATE) for unknown in hidden]
        self.assertEqual(found, [*steps, matrix, replace(command, advisory="scheduled")])
        self.assertEqual(list(advised([*hidden, command], "")), [*hidden, command])

    def test_a_masked_command_run_late_keeps_its_reason(self) -> None:
        """It fails nothing, late or not, and says when it runs after its reason (#917); a command whose status the
        script tests runs late instead."""
        origin = Origin(path="ci.yml")
        masked = Command(origin=origin, job="ci.yml:build", argv=("make",), line="make", advisory="masked by || true")
        tested = replace(masked, advisory="an if condition")
        for advisory, command, kept in (
            (AFTER_MERGE, masked, True),
            (AFTER_MERGE, tested, False),
            (ON_LABEL, masked, True),
            (BY_HAND, masked, False),
        ):
            with self.subTest(advisory=advisory, command=command.advisory):
                kept_reason = replace(command, advisory=f"{command.advisory}; {advisory}")
                expected = kept_reason if kept else replace(command, advisory=advisory)
                self.assertEqual(list(advised([command], advisory)), [expected])

    def test_a_command_or_step_of_no_known_job_is_expanded_as_on_any_runner(self) -> None:
        """Nothing is known of its platform or of what its runner sets (upstream #766)."""
        origin = Origin(path="ci.yml")
        command = Command(origin=origin, job="ci.yml:build", argv=("make", "lint"), line="make lint")
        script = "await exec.exec('make', ['lint'])"
        step = ActionStep(origin=origin, job="ci.yml:build", uses="actions/github-script@v7", inputs={"script": script})
        with temp_project({"Makefile": "lint:\n\truff check .\n"}) as root:
            context = make_context(root)
            for fact in (command, step):
                with self.subTest(fact=type(fact).__name__):
                    found = expanded([fact], context, known_expanders(), known_actions())
                    self.assertEqual(
                        [made.argv for made in found if isinstance(made, Command)][-2:],
                        [("make", "lint"), ("ruff", "check", ".")],
                    )

    def test_an_unread_action_s_command_line_inputs_run_if_it_fails_on_them(self) -> None:
        """lerna: parallel-bash-commands' `cmd1: npx nx format:check` (upstream #587)."""
        inputs = {"cmd1": "npx nx format:check", "cmd2": "npm test\nnpm run lint", "cmd3": "npm 'open", "cmd4": "hello"}
        step = {"uses": "o/parallel-bash-commands@v1", "with": inputs}
        workflow = {"jobs": {"build": {"runs-on": "ubuntu-latest", "steps": [step]}}}
        facts = project_facts({GITHUB_WORKFLOW: json.dumps(workflow)})
        (command,) = (found for found in facts.of(Command) if not found.via)
        self.assertEqual(command.argv, ("npx", "nx", "format:check"))
        self.assertIn("o/parallel-bash-commands fails the step when it fails", command.requires)
        self.assertFalse([found for found in facts.of(Unknown) if found.subject.startswith("the action")])

    def test_eval_runs_its_text_unless_it_only_sets_arguments_or_a_variable(self) -> None:
        facts = project_facts(github_job("ubuntu-latest", 'eval "ruff check ."', 'eval "set -- a b"', 'eval "skip=1"'))
        self.assertEqual(_expanded(facts), [("ruff", "check", ".")])

    def test_launchers_and_wrappers_run_the_command_that_follows(self) -> None:
        files = github_job(
            "ubuntu-latest", "sudo -u ci env CC=clang CXX=clang++ emcmake cmake -S .", "npx --yes", "nice -n 5"
        )
        launched = {command.argv: command.env for command in project_facts(files).of(Command) if command.via}
        self.assertEqual(
            list(launched),
            [
                ("env", "CC=clang", "CXX=clang++", "emcmake", "cmake", "-S", "."),
                ("emcmake", "cmake", "-S", "."),
                ("cmake", "-S", "."),
            ],
        )
        self.assertEqual(launched[("cmake", "-S", ".")], {"CC": "clang", "CXX": "clang++"})

    def test_a_launcher_runs_its_command_when_variables_expand_to_more_words(self) -> None:
        """libgit2: a composite action exports its `cmake-global-options` input, and ci/build.sh runs
        `env PATH=... "${CMAKE}" ${CMAKE_GLOBAL_OPTIONS} ...`."""
        action = {
            "inputs": {"options": {"type": "string"}},
            "runs": {"using": "composite", "steps": [{"run": 'export OPTS="${{ inputs.options }}"\nci/build.sh'}]},
        }
        step = {"uses": "./.github/actions/build", "with": {"options": "-DA=ON -DB=ON -DENABLE_WERROR=ON"}}
        files = {
            ".github/actions/build/action.yml": json.dumps(action),
            "ci/build.sh": 'env PATH="${BUILD_PATH}" cmake ${OPTS} -S .\n',
            GITHUB_WORKFLOW: json.dumps({"jobs": {"build": {"runs-on": "ubuntu-latest", "steps": [step]}}}),
        }
        launched = [resolved(found) for found in project_facts(files).of(Command) if found.argv[:1] != ("env",)]
        self.assertIn(("cmake", "-DA=ON", "-DB=ON", "-DENABLE_WERROR=ON", "-S", "."), launched)

    def test_xargs_runs_its_command_with_the_arguments_it_reads(self) -> None:
        files = github_job("ubuntu-latest", "git ls-files '*.cpp' | xargs -n 1 -P4 clang-format --dry-run -Werror")
        launched = [command.argv for command in project_facts(files).of(Command) if command.via]
        self.assertEqual(launched, [("clang-format", "--dry-run", "-Werror")])

    def test_timeout_runs_the_command_after_its_duration(self) -> None:
        files = github_job(
            "ubuntu-latest",
            "timeout 5m mutmut run",
            "timeout --signal=INT --kill-after=2m 30m mutmut run 'pkg.x_f*'",
            "timeout -s INT -k 2m -v 30m make check",
            "timeout 30m",
        )
        launched = [command.argv for command in project_facts(files).of(Command) if command.via]
        self.assertEqual(launched, [("mutmut", "run"), ("mutmut", "run", "pkg.x_f*"), ("make", "check")])

    def test_the_command_builtin_runs_the_program_it_names(self) -> None:
        """`command pytest` runs pytest past a function of that name; `command -v` only looks it up."""
        files = github_job(
            "ubuntu-latest", "command pytest -q", "command -v pytest", "command -V ls", "command", "command id"
        )
        launched = [command.argv for command in project_facts(files).of(Command) if command.via]
        self.assertEqual(launched, [("pytest", "-q"), ("id",)])

    def test_cd_changes_where_the_rest_of_the_script_runs(self) -> None:
        files = {
            "web/ui/package.json": '{"scripts": {"lint": "eslint ."}}',
            **github_job("ubuntu-latest", "cd web/ui && npm run lint\ncd ../.. && pwd\ncd $GITHUB_WORKSPACE/web && ls"),
        }
        commands = [(command.argv, command.directory) for command in project_facts(files).of(Command)]
        self.assertIn((("eslint", "."), "web/ui"), commands)
        self.assertIn((("pwd",), "."), commands)
        self.assertIn((("ls",), "web"), commands)

    def test_where_each_cd_goes(self) -> None:
        for script, where in (
            ("pushd sub", "sub"),
            ("cd $OUT/", "$OUT"),
            ("cd sub && cd $OUT", "$OUT"),
            ("cd /srv/x/", "/srv/x"),
            ("cd $GITHUB_WORKSPACE", "."),
            ("cd $GITHUB_WORKSPACE/web/ui", "web/ui"),
            # A default is taken where the variable is not set.
            ("cd ${D:-build/}", "build"),
            ("cd ${D:-out/X}", "out/X"),
            ("cd ${D:-/opt}", "/opt"),
            ("cd ${D:-}", "."),
            # The root is no folder of the project.
            ("cd /", "/"),
            ("cd //", "/"),
            ("cd ${D:-/}", "/"),
            ("D=x\ncd ${D:-build}", "${D:-build}"),
            # Home is outside the project.
            *((f"cd {home}", "/") for home in ("$HOME/x", "${HOME}", "~")),
        ):
            with self.subTest(script=script):
                found = project_facts(github_job("ubuntu-latest", f"{script}\npwd")).of(Command)
                self.assertEqual([command.directory for command in found if command.argv == ("pwd",)], [where])

    def test_cd_back_and_popd_return_where_the_script_was(self) -> None:
        """`cd -` goes back to the folder before, `popd` to the one before its `pushd` (back where the script started:
        None); options come before the folder (#827)."""
        for script, where in (
            ("cd build && make && cd -", None),
            ("cd a\ncd b\ncd -", "a"),
            ("cd a\ncd -\ncd -", "a"),
            ("cd -", None),
            ("pushd build\nmake\npopd", None),
            ("pushd a\npushd b\npopd", "a"),
            ("cd a\npushd b\ncd -", "a"),
            ("popd", None),
            ("cd -- dir", "dir"),
            ("cd -P dir", "dir"),
            ("cd -L -P -e dir", "dir"),
            ("cd -- -", "-"),
            # Each popd takes one folder off the stack, and `cd -` after it goes back.
            ("pushd a\npushd b\npushd c\npopd\npopd", "a"),
            ("pushd a\npushd b\npopd\npopd", None),
            ("pushd a\npopd\ncd -", "a"),
            ("pushd a\ncd b\ncd -\npopd", None),
            # `cd` pushes nothing; a cd with two folders, or another command, moves nothing.
            ("cd a\npopd", "a"),
            ("cd a b", None),
            ("cd a\nls x\ncd -", None),
        ):
            with self.subTest(script=script):
                found = project_facts(github_job("ubuntu-latest", f"{script}\npwd")).of(Command)
                self.assertEqual([command.directory for command in found if command.argv == ("pwd",)], [where])

    def test_an_absolute_folder_in_a_container_is_the_container_s(self) -> None:
        contained = {
            "jobs": {"b": {"runs-on": "ubuntu-latest", "container": "gcc", "steps": [{"run": "cd /opt\npwd"}]}}
        }
        found = project_facts({GITHUB_WORKFLOW: json.dumps(contained)}).of(Command)
        self.assertEqual([command.directory for command in found if command.argv == ("pwd",)], ["$(container)/opt"])

    def test_a_directory_a_variable_names_is_unknown_not_elsewhere(self) -> None:
        files = {"CMakeLists.txt": "enable_testing()\n", **github_job("x", "cd $BUILD_DIR && ctest && make")}
        with temp_project(files) as root:
            facts = make_context(root).facts
        commands = {command.argv[0]: command.directory for command in facts.of(Command)}
        # Nothing is expanded there (its makefile is unreadable), but a tool run there covers the whole project.
        self.assertEqual(commands, {"cd": "$BUILD_DIR", "ctest": "$BUILD_DIR", "make": "$BUILD_DIR"})
        [run] = facts.of(ToolRun)
        self.assertEqual((run.tool, run.scope, run.heuristic), ("ctest", (".",), True))

    def test_what_runs_outside_the_project_is_not_expanded(self) -> None:
        for script in (
            "cd /tmp/other && make",
            "cd $HOME && make",
            "cd ../sibling && make",
            "cd build && make",
            "make -C build",
        ):
            with self.subTest(script=script):
                found = project_facts({"Makefile": "all:\n\techo hi\n", **github_job("ubuntu-latest", script)})
                self.assertEqual((_expanded(found), found.of(Unknown)), ([], ()))

    def test_a_definition_that_runs_itself_is_followed_once(self) -> None:
        files = {"Makefile": "all:\n\t$(MAKE) all\n\techo done\n", **github_job("ubuntu-latest", "make")}
        self.assertEqual(_expanded(project_facts(files)), [("make", "all"), ("echo", "done")])

    def test_positional_arguments_and_option_values(self) -> None:
        self.assertEqual(
            positional(
                ("npm", "--prefix", "web", "run", "--silent", "lint", "--dir=x"), frozenset({"--prefix", "--dir"})
            ),
            (["run", "lint"], {"--prefix": "web", "--dir": "x"}),
        )

    def test_given_options_join_a_separate_value_only(self) -> None:
        cases = {
            ("x", "--a", "v", "--", "--b"): ["--a", "--a=v"],
            ("x", "--a"): ["--a"],
            ("x", "--a=b", "c"): ["--a=b"],
            ("x", "--a", "-b"): ["--a", "-b"],
        }
        for argv, expected in cases.items():
            with self.subTest(argv=argv):
                self.assertEqual(list(given_options(argv)), expected)

    def test_the_reason_for_an_option_is_the_first_given_before_the_separator(self) -> None:
        """#833: after `--` an option is the program's own argument; with none given the reason is ""."""
        reasons = {"--version": "prints its version", "--help": "prints help"}
        cases = {("cc", "--help", "--version"): "prints help", ("cc", "--", "--version"): "", ("cc", "x"): ""}
        for words, expected in cases.items():
            with self.subTest(words=words):
                self.assertEqual(option_reason(words, reasons), expected)


# A GitLab job running make: the project's settings may set variables its environment does not show.
GITLAB_MAKE = {".gitlab-ci.yml": "build:\n  script:\n    - make\n"}


class CustomShellTests(unittest.TestCase):
    def test_a_custom_shell_step_keeps_its_condition_folder_and_caller(self) -> None:
        """`shell: Rscript {0}` runs the script as one command, as a step of the workflow or of a local action."""
        step = {
            "if": "github.event_name == 'push'",
            "shell": "Rscript {0}",
            "working-directory": "sub",
            "run": "lintr::lint_dir()",
        }
        steps = [{"uses": "actions/checkout@v4"}, step, {"uses": "./.github/actions/lint"}]
        workflow = {"on": "pull_request", "jobs": {"r": {"runs-on": "ubuntu-latest", "steps": steps}}}
        action = json.dumps({"runs": {"using": "composite", "steps": [step]}})
        facts = project_facts({GITHUB_WORKFLOW: json.dumps(workflow), ".github/actions/lint/action.yml": action})
        found = [(command.condition, command.directory, len(command.via)) for command in facts.of(Command)]
        self.assertEqual(found, [("github.event_name == 'push'", "sub", 0), ("github.event_name == 'push'", "sub", 1)])


class StepTests(unittest.TestCase):
    def test_an_action_s_cd_moves_its_later_commands(self) -> None:
        """`cd /opt` in an action's commands, in no container, goes to /opt (#827); each keeps the step's `if:`."""
        pushed = "github.event_name == 'push'"
        steps = [{"if": pushed, "uses": "coactions/setup-xvfb@v1", "with": {"run": "cd /opt\nmake"}}]
        workflow = {"on": "push", "jobs": {"t": {"runs-on": "ubuntu-latest", "steps": steps}}}
        facts = project_facts({GITHUB_WORKFLOW: json.dumps(workflow)})
        found = [(command.directory, command.condition) for command in facts.of(Command)]
        self.assertEqual(found, [(None, pushed), ("/opt", pushed)])

    def test_a_step_keeps_its_condition_expressions_and_advisory(self) -> None:
        """An action step's `if:`, a `${{ }}` expression as written, and a custom shell's `continue-on-error`."""
        steps = [
            {"if": "github.event_name == 'push'", "uses": "actions/setup-python@v5"},
            {"run": "ruff check ${{ inputs.dir || 'src' }}"},
            {"shell": "Rscript {0}", "continue-on-error": True, "run": "lintr::lint_dir()"},
        ]
        workflow = {"on": "pull_request", "jobs": {"r": {"runs-on": "ubuntu-latest", "steps": steps}}}
        facts = project_facts({GITHUB_WORKFLOW: json.dumps(workflow)})
        self.assertEqual([step.condition for step in facts.of(ActionStep)], ["github.event_name == 'push'"])
        found = [(command.argv, command.advisory) for command in facts.of(Command)]
        expected = [
            (("ruff", "check", "${{ inputs.dir || 'src' }}"), ""),
            (("Rscript", "lintr::lint_dir()"), "continue-on-error"),
        ]
        self.assertEqual(found, expected)


class ConditionTests(unittest.TestCase):
    def test_what_a_command_runs_keeps_its_condition(self) -> None:
        """A make target, a script, a package script and a launched tool, all under a step's `if:`."""
        step = {"if": "github.event_name == 'push'", "run": "make lint\n./ci/lint.sh\nnpm run lint\nuv run mypy ."}
        workflow = {"on": "pull_request", "jobs": {"r": {"runs-on": "ubuntu-latest", "steps": [step]}}}
        files = {
            GITHUB_WORKFLOW: json.dumps(workflow),
            "Makefile": "lint:\n\truff check .\n",
            "ci/lint.sh": "#!/bin/sh\nruff format --check .\n",
            "package.json": json.dumps({"name": "a", "scripts": {"lint": "eslint ."}}),
        }
        found = [(command.argv[0], command.condition, command.requires) for command in project_facts(files).of(Command)]
        expected = ["make", "ruff", "./ci/lint.sh", "ruff", "npm", "eslint", "uv", "mypy"]
        self.assertEqual(found, [(argv, "github.event_name == 'push'", "") for argv in expected])


class ScriptValuesTests(unittest.TestCase):
    """What a script's variables hold is read in POSIX shells only, and outside a container unless told so."""

    def test_a_powershell_script_s_variables_are_not_read_as_a_posix_shell_s(self) -> None:
        workflow = {
            "on": "push",
            "jobs": {"a": {"runs-on": "ubuntu-latest", "steps": [{"run": "FOO=ctest\n$FOO -V", "shell": "pwsh"}]}},
        }
        facts = project_facts({GITHUB_WORKFLOW: json.dumps(workflow)})
        self.assertEqual([resolved(command) for command in facts.of(Command)], [("$FOO", "-V")])

    def test_a_command_in_a_substitution_takes_the_values_where_it_runs(self) -> None:
        facts = project_facts(github_job("ubuntu-latest", 'X=ctest\nif true; then\n  echo "$($X -N)"\nfi'))
        found = [resolved(command) for command in facts.of(Command) if command.argv[0] != "actions/checkout"]
        self.assertIn(("ctest", "-N"), found)
        # An assignment in the substitution holds there.
        facts = project_facts(github_job("ubuntu-latest", 'echo "$(Y=ctest; $Y -L x)"'))
        self.assertIn(("ctest", "-L", "x"), [resolved(command) for command in facts.of(Command)])

    def test_commands_in_a_clone_the_job_checks_the_change_out_in_run_in_the_project(self) -> None:
        """OpenStudio's own clone (#771): below it is the project; beside it, or below a folder in the project, not."""
        fetch = "git fetch origin pull/$PR/head"
        steps = (f"cd /x/OpenStudio && {fetch}", "cd /x/OpenStudio/build && ctest", "cd /x/OpenStudio2 && ctest")
        found = [
            (command.argv[0], command.directory)
            for command in project_facts(github_job("ubuntu-latest", *steps)).of(Command)
        ]
        self.assertIn(("git", "."), found)
        self.assertIn(("ctest", "build"), found)
        self.assertIn(("ctest", "/x/OpenStudio2"), found)
        nested = project_facts(github_job("ubuntu-latest", f"cd deps/lib && {fetch}", "cd deps/lib/tests && ctest"))
        self.assertIn(
            ("ctest", "deps/lib/tests"), [(command.argv[0], command.directory) for command in nested.of(Command)]
        )

    def test_a_clone_is_its_own_job_s(self) -> None:
        """#771: a job running in a folder another job checks the change out in runs outside the project."""
        jobs = {
            name: {"runs-on": "ubuntu-latest", "steps": [{"run": run}]}
            for name, run in (("a", "cd /x/app && git fetch origin pull/$PR/head"), ("b", "cd /x/app/build && ctest"))
        }
        files = {GITHUB_WORKFLOW: json.dumps({"on": "push", "jobs": jobs})}
        found = [(command.argv[0], command.directory) for command in project_facts(files).of(Command)]
        self.assertIn(("git", "."), found)
        self.assertIn(("ctest", "/x/app/build"), found)

    def test_what_a_command_in_the_clone_runs_is_placed_there_too(self) -> None:
        steps = ("cd /x/app && git fetch origin $GITHUB_SHA", "cd /x/app && make test")
        files = {"Makefile": "test:\n\tcd /x/app/build && ctest\n", **github_job("ubuntu-latest", *steps)}
        found = {(command.argv[0], command.directory) for command in project_facts(files).of(Command)}
        self.assertLessEqual({("make", "."), ("ctest", "build")}, found)

    def test_a_folder_not_known_is_no_clone(self) -> None:
        """`cd ~/proj` goes to a folder not known: checking the change out there places no other folder (#771)."""
        steps = ("cd ~/proj && git fetch origin $GITHUB_SHA", "cd ~/deps/gtest && ctest")
        found = [
            (command.argv[0], command.directory)
            for command in project_facts(github_job("ubuntu-latest", *steps)).of(Command)
        ]
        self.assertIn(("ctest", "/"), found)

    def test_a_script_runs_outside_a_container_unless_told_so(self) -> None:
        facts = script_facts("cd /opt/x && ctest", job="j", origin=Origin(path="ci.sh"))
        # An absolute folder is kept as written, outside the project (upstream #770).
        self.assertEqual([command.directory for command in facts if isinstance(command, Command)], ["/opt/x", "/opt/x"])


class MakeTests(unittest.TestCase):
    MAKEFILE = """\
CC := gcc
.PHONY: all check
all: build

build: src/a.c
\t@$(CC) -o app src/a.c
check: build ; ./app --selftest
\t-$(MAKE) -C docs lint
lint:
\tclang-format --dry-run -Werror \\
\t  src/a.c
"""

    def test_rules_their_prerequisites_and_the_default_goal(self) -> None:
        makefile = parse_makefile(self.MAKEFILE)
        self.assertEqual(makefile.default, "all")
        self.assertEqual(list(makefile.rules), [".PHONY", "all", "build", "check", "lint"])
        self.assertEqual(_recipe(makefile, "check"), [(7, "./app --selftest"), (8, "-make -C docs lint")])
        self.assertEqual(_recipe(makefile, "lint")[0][0], 10)

    def test_make_runs_the_named_targets_after_their_prerequisites(self) -> None:
        files = {"Makefile": self.MAKEFILE, **github_job("ubuntu-latest", "make check")}
        self.assertEqual(
            _expanded(project_facts(files)),
            [("gcc", "-o", "app", "src/a.c"), ("./app", "--selftest"), ("make", "-C", "docs", "lint")],
        )

    def test_make_named_by_its_path_or_with_a_bare_jobs_flag_runs_the_target(self) -> None:
        """`-j` takes the next word only when it is a number (#848)."""
        expected = [("gcc", "-o", "app", "src/a.c"), ("./app", "--selftest"), ("make", "-C", "docs", "lint")]
        for line in ("/usr/bin/make check", "make -j check", "make -j 4 check", "make --jobs check"):
            with self.subTest(line=line):
                files = {"Makefile": self.MAKEFILE, **github_job("ubuntu-latest", line)}
                self.assertEqual(_expanded(project_facts(files)), expected)

    def test_make_s_goals_and_where_it_runs(self) -> None:
        """Assignments are no goals, `-C` may be joined to its folder, options with a value take it, `-j` and `-l` take
        only a number (#848)."""
        goals = {
            "make CC=gcc check": (".", ["check"]),
            "/usr/bin/make check": (".", ["check"]),
            "make -j 4 check": (".", ["check"]),
            "make -j check": (".", ["check"]),
            "make -j": (".", []),
            "make --jobs 4 check": (".", ["check"]),
            "make --jobs check": (".", ["check"]),
            "make -l 2 check": (".", ["check"]),
            "make --load-average 2.5 check": (".", ["check"]),
            "make -o gen.h check": (".", ["check"]),
            "make -W src/a.c -I include --eval x check": (".", ["check"]),
            "make --old-file gen.h --what-if a.c --include-dir inc -E x check": (".", ["check"]),
            "make -Cb check": ("b", ["check"]),
            "make -C b check": ("b", ["check"]),
            "cmake --build build": None,
        }
        for line, expected in goals.items():
            with self.subTest(line=line):
                self.assertEqual(make_goals(shell_command(line)), expected)

    def test_an_automake_recipe_below_reads_the_goals_assignments_and_environment(self) -> None:
        """`make -C sub` reads sub/Makefile.am, with the command line's MAKECMDGOALS, assignments and variables."""
        files = {"sub/Makefile.am": "lint:\n\t$(TOOL) --mode $(MODE) $(MAKECMDGOALS)\n"}
        found = project_facts({**files, **github_job("ubuntu-latest", "TOOL=ruff make -C sub lint check MODE=fast")})
        self.assertEqual(_expanded(found), [("ruff", "--mode", "fast", "lint", "check")])

    def test_an_automake_target_runs_the_hooks_makefile_am_defines_after_it(self) -> None:
        """#924: `install-exec-hook`, `install-data-hook`, `uninstall-hook` and `dist-hook` run too."""
        hooks = "install-exec-hook:\n\tldconfig\ninstall-data-hook:\n\tgen-index\nuninstall-hook:\n\trm -f idx\n"
        hooks += "dist-hook:\n\tgen-version\n"
        for line, expected in (
            ("make install", [("ldconfig",), ("gen-index",)]),
            ("make uninstall", [("rm", "-f", "idx")]),
            ("make dist", [("gen-version",)]),
        ):
            with self.subTest(line=line):
                found = project_facts({"Makefile.am": hooks, **github_job("ubuntu-latest", line)})
                self.assertEqual(_expanded(found), expected)

    def test_an_automake_target_runs_the_local_hooks_makefile_am_defines(self) -> None:
        """#924: Automake's `check` runs `all-local`, then `check-local`; a hook not defined runs nothing."""
        hooks = "all-local:\n\tgen-docs\ncheck-local:\n\tctest -L unit\nclean-local:\n\trm -rf out\n"
        for line, expected in (
            ("make check", [("gen-docs",), ("ctest", "-L", "unit")]),
            ("make distclean", [("rm", "-rf", "out")]),
            ("make install", [("gen-docs",)]),
            ("make dist", []),
            # The default goal is `all`.
            ("make", [("gen-docs",)]),
        ):
            with self.subTest(line=line):
                found = project_facts({"Makefile.am": hooks, **github_job("ubuntu-latest", line)})
                self.assertEqual(_expanded(found), expected)

    def test_each_goal_runs_where_make_runs_it(self) -> None:
        """#924: under `-C`, every goal's hooks or `.DEFAULT` recipe runs in that folder, from that makefile; `$*`
        is empty for `.DEFAULT`."""
        hooks = "all-local:\n\tgen-docs\ncheck-local:\n\tctest\nclean-local:\n\trm -rf out\n"
        for files, line, expected in (
            (
                {"sub/Makefile.am": hooks},
                "make -C sub check distclean",
                [("gen-docs",), ("ctest",), ("rm", "-rf", "out")],
            ),
            ({"sub/Makefile": ".DEFAULT:\n\techo $@ $*\n"}, "make -C sub a b", [("echo", "a"), ("echo", "b")]),
        ):
            with self.subTest(line=line):
                found = project_facts({**files, **github_job("ubuntu-latest", line)}).of(Command)
                ran = [fact for fact in found if fact.argv[0] != "make"]
                self.assertEqual([(fact.argv, fact.directory) for fact in ran], [(argv, "sub") for argv in expected])
                self.assertEqual({fact.origin.path for fact in ran}, {next(iter(files))})

    def test_a_makefile_s_include_problem_is_unknown_for_its_includes(self) -> None:
        """An include that includes the makefile again is refused."""
        files = {"Makefile": "include a.mk\nlint:\n\tvale\n", "a.mk": "include Makefile\n"}
        found = project_facts({**files, **github_job("ubuntu-latest", "make lint")})
        self.assertIn("the includes of Makefile", [fact.subject for fact in found.of(Unknown)])

    def test_a_makefile_named_joined_to_f_is_read(self) -> None:
        named = {"build.mk": "test:\n\tctest\n", **github_job("ubuntu-latest", "make -fbuild.mk test")}
        self.assertEqual(_expanded(project_facts(named)), [("ctest",)])

    def test_without_a_target_make_runs_the_default_goal(self) -> None:
        files = {"Makefile": self.MAKEFILE, **github_job("ubuntu-latest", "make -j4 CC=clang")}
        self.assertEqual(_expanded(project_facts(files)), [("clang", "-o", "app", "src/a.c")])

    def test_the_makefile_is_found_where_make_runs(self) -> None:
        files = {"docs/GNUmakefile": "lint:\n\tvale .\n", **github_job("ubuntu-latest", "make -C docs lint")}
        self.assertEqual(_expanded(project_facts(files)), [("vale", ".")])
        for line in ("make -f build.mk test", "make --file build.mk test"):
            named = {"build.mk": "test:\n\tctest\n", **github_job("ubuntu-latest", line)}
            self.assertEqual(_expanded(project_facts(named)), [("ctest",)], line)

    def test_comments_and_blank_lines_keep_a_recipe_open_and_other_lines_close_it(self) -> None:
        makefile = parse_makefile("a:\n\techo 1\n# note\n\n\techo 2\nvpath %.c src\n\techo 3\n")
        self.assertEqual(_recipe(makefile, "a"), [(2, "echo 1"), (5, "echo 2")])

    def test_assignments_append_default_and_drop_comments(self) -> None:
        makefile = parse_makefile("A = x\nA += y\nB ?= 1\nB ?= 2\nC += z\nD = a b # note # more\nE := e\n")
        self.assertEqual([_value(makefile, name) for name in "ABCDE"], ["x y", "1", "z", "a b", "e"])

    def test_includes_and_prerequisites_accumulate(self) -> None:
        makefile = parse_makefile("include a.mk\ninclude b.mk c.mk\nx: a\nx: b c\n")
        self.assertEqual(makefile.includes, ["a.mk", "b.mk", "c.mk"])
        self.assertEqual(makefile.rules["x"].prerequisites, [("a", ALWAYS), ("b", ALWAYS), ("c", ALWAYS)])

    def test_continued_lines_are_numbered_by_their_first_line(self) -> None:
        makefile = parse_makefile("a: \\\n  b \\\n  c\n\techo \\\n\t  done\n")
        self.assertEqual(makefile.rules["a"].prerequisites, [("b", ALWAYS), ("c", ALWAYS)])
        self.assertEqual([number for number, _ in _recipe(makefile, "a")], [4])

    def test_recipe_prefixes_are_not_part_of_the_command(self) -> None:
        files = {"Makefile": "all:\n\t@echo a\n\t-echo b\n\t+echo c\n\t@-echo d\n", **github_job("x", "make")}
        self.assertEqual(_expanded(project_facts(files)), [("echo", "a"), ("echo", "b"), ("echo", "c"), ("echo", "d")])

    def test_a_doubled_dollar_is_a_dollar_the_shell_sees(self) -> None:
        """`$$(…)` reaches the shell as `$(…)` (#267, Documenter); `$$(CC)` is no reference to CC."""
        makefile = "CC = gcc\nall:\n\techo $$HOME $$(CC) $(CC)\n"
        files = {"Makefile": makefile, **github_job("x", "make")}
        self.assertEqual(_expanded(project_facts(files)), [("echo", "$HOME", "$(CC)", "gcc")])

    def test_a_conditional_the_makefile_decides_takes_its_branch(self) -> None:
        makefile = "V = 1\nall:\nifeq ($(V),1)\n\techo verbose\nelse\n\t@echo quiet\nendif\n"
        files = {"Makefile": makefile, **github_job("x", "make")}
        self.assertEqual(_expanded(project_facts(files)), [("echo", "verbose")])

    def test_the_command_line_decides_a_conditional(self) -> None:
        makefile = "all:\nifdef DEBUG\n\tcc -g a.c\nelse\n\tcc -O2 a.c\nendif\n"
        files = {"Makefile": makefile, **github_job("x", "make DEBUG=1")}
        self.assertEqual(_expanded(project_facts(files)), [("cc", "-g", "a.c")])

    def test_a_conditional_on_the_os_is_read_for_the_os_the_job_runs_on(self) -> None:
        """A job runs the `$(OS)` or `uname -s` branches that hold on its runner; on an unknown OS, every branch."""
        windows = "all:\nifeq ($(OS),Windows_NT)\n\tbuild.bat\nelse\n\t./build.sh\nendif\n"
        uname = (
            "UNAME_S := $(shell uname -s)\n"
            "all:\nifeq ($(UNAME_S),Darwin)\n\tbrew bundle\nelse\n\tapt-get check\nendif\n"
        )
        for makefile, runner, expected in (
            (windows, "ubuntu-latest", [("./build.sh",)]),
            (windows, "windows-latest", [("build.bat",)]),
            (windows, "self-hosted", [("build.bat",), ("./build.sh",)]),
            (uname, "macos-latest", [("brew", "bundle")]),
            (uname, "ubuntu-latest", [("apt-get", "check")]),
        ):
            with self.subTest(makefile=makefile.splitlines()[0], runner=runner):
                files = {"Makefile": makefile, **github_job(runner, "make")}
                self.assertEqual(_expanded(project_facts(files)), expected)

    def test_a_variable_set_in_branches_takes_each_value_where_its_branch_holds(self) -> None:
        makefile = "ifeq ($(OS),Windows_NT)\nRM = del /q\nelse\nRM = rm -f\nendif\nclean:\n\t$(RM) out\n"
        for runner, expected in (
            ("ubuntu-latest", [("rm", "-f", "out")]),
            ("windows-latest", [("del", "/q", "out")]),
            ("self-hosted", [("del", "/q", "out"), ("rm", "-f", "out")]),
        ):
            with self.subTest(runner=runner):
                files = {"Makefile": makefile, **github_job(runner, "make clean")}
                self.assertEqual(sorted(_expanded(project_facts(files))), expected)

    def test_a_conditional_on_a_variable_set_in_branches_holds_where_its_values_do(self) -> None:
        makefile = (
            "ifeq ($(OS),Windows_NT)\nEXE = .exe\nelse\nEXE =\nendif\n"
            "all:\nifeq ($(EXE),.exe)\n\twin-test\nelse\n\tposix-test\nendif\n"
        )
        for runner, expected in (("ubuntu-latest", [("posix-test",)]), ("windows-latest", [("win-test",)])):
            with self.subTest(runner=runner):
                files = {"Makefile": makefile, **github_job(runner, "make")}
                self.assertEqual(_expanded(project_facts(files)), expected)

    def test_appending_or_defaulting_in_a_branch_changes_only_its_builds(self) -> None:
        makefile = (
            "FLAGS = -O2\nifeq ($(OS),Windows_NT)\nFLAGS += /W4\nNAME ?= app.exe\nendif\nNAME ?= app\n"
            "all:\n\tcc $(FLAGS) -o $(NAME)\n"
        )
        for runner, expected in (
            ("ubuntu-latest", [("cc", "-O2", "-o", "app")]),
            ("windows-latest", [("cc", "-O2", "/W4", "-o", "app.exe")]),
        ):
            with self.subTest(runner=runner):
                files = {"Makefile": makefile, **github_job(runner, "make")}
                self.assertEqual(_expanded(project_facts(files)), expected)

    def test_ifdef_on_a_variable_set_in_some_builds_is_decided_only_there(self) -> None:
        """DEBUG unset by the makefile is empty in a GitHub job; a service that may set it runs both (#361)."""
        makefile = "ifeq ($(OS),Windows_NT)\nDEBUG = 1\nendif\nall:\nifdef DEBUG\n\tcc -g\nelse\n\tcc -O2\nendif\n"
        for runner, expected in (
            ("windows-latest", [("cc", "-g")]),
            ("ubuntu-latest", [("cc", "-O2")]),
        ):
            with self.subTest(runner=runner):
                files = {"Makefile": makefile, **github_job(runner, "make")}
                self.assertEqual(_expanded(project_facts(files)), expected)
        self.assertEqual(_expanded(project_facts({"Makefile": makefile, **GITLAB_MAKE})), [("cc", "-g"), ("cc", "-O2")])

    def test_other_ways_of_naming_the_platform(self) -> None:
        """`$(OS)` is empty off Windows; MSYS2's, MinGW's and Cygwin's `uname -s` name Windows."""
        makefile = "all:\nifeq ($(OS),)\n\tposix\nendif\nifeq ($(shell uname),MINGW64_NT-10.0)\n\tmingw\nendif\n"
        for runner, expected in (("ubuntu-latest", [("posix",)]), ("windows-latest", [("mingw",)])):
            with self.subTest(runner=runner):
                files = {"Makefile": makefile, **github_job(runner, "make")}
                self.assertEqual(_expanded(project_facts(files)), expected)

    def test_a_recipe_unknown_only_in_a_branch_that_does_not_hold_is_not_unknown(self) -> None:
        makefile = "all:\nifeq ($(OS),Windows_NT)\n\t$(MSBUILD) app.sln\nelse\n\tninja\nendif\n"
        for runner, unknown in (("ubuntu-latest", []), ("windows-latest", ["the recipe '$(MSBUILD) app.sln'"])):
            with self.subTest(runner=runner):
                facts = project_facts({"Makefile": makefile, **github_job(runner, "make")})
                self.assertEqual(
                    [fact.subject for fact in facts.of(Unknown) if fact.subject.startswith("the recipe")], unknown
                )

    def test_a_value_or_prerequisite_from_the_other_branch_is_not_followed_inside_this_one(self) -> None:
        """Inside the Windows branch, values and prerequisites from the other branch do not apply."""
        makefile = (
            "ifeq ($(OS),Windows_NT)\nX = a\nall: tool\nelse\nX = b\ntool: gen\nendif\n"
            "tool:\nifeq ($(OS),Windows_NT)\n\techo $(X)\nendif\ngen:\n\tgenerate\n"
        )
        files = {"Makefile": makefile, **github_job("windows-latest", "make")}
        self.assertEqual(_expanded(project_facts(files)), [("echo", "a")])

    def test_conditionals_written_other_ways(self) -> None:
        """`ifeq "a" "b"` compares as `ifeq (a,b)`; an unreadable conditional lets both branches run."""
        quoted = 'all:\nifeq "$(OS)" "Windows_NT"\n\tbuild.bat\nelse\n\t./build.sh\nendif\n'
        unread = "all:\nifeq $(OS)\n\tbuild.bat\nelse\n\t./build.sh\nendif\n"
        one_side = "all:\nifeq ($(OS))\n\tbuild.bat\nelse\n\t./build.sh\nendif\n"
        both_branches = [("build.bat",), ("./build.sh",)]
        for makefile, expected in ((quoted, [("./build.sh",)]), (unread, both_branches), (one_side, both_branches)):
            with self.subTest(makefile=makefile.splitlines()[1]):
                files = {"Makefile": makefile, **github_job("ubuntu-latest", "make")}
                self.assertEqual(_expanded(project_facts(files)), expected)

    def test_a_reference_whose_name_is_computed_is_expanded_once_its_name_is(self) -> None:
        """`$(q_$(V))` with `V ?= 0` is `q_0`'s value (erlang.mk)."""
        makefile = "V ?= 0\nq_0 = @\nQ = $(q_$(V))\nall:\n\t$(Q)echo hi\n"
        files = {"Makefile": makefile, **github_job("ubuntu-latest", "make")}
        self.assertEqual(_expanded(project_facts(files)), [("echo", "hi")])

    def test_a_reference_to_a_variable_inside_its_own_value_stays_as_written(self) -> None:
        """A self-reference stays as written; substituting it repeatedly would double the value each time (argo-cd)."""
        makefile = "A = $(A) x\nD := $(if $(D),$(D),now)\nall:\n\techo $(A)\n\techo $(D)\n"
        files = {"Makefile": makefile, **github_job("ubuntu-latest", "make")}
        expanded = _expanded(project_facts(files))
        self.assertIn(("echo", "$(A)", "x"), expanded)
        self.assertIn(("echo", "$(if $(D),$(D),now)"), expanded)

    def test_makes_eval_in_a_recipe_gives_the_shell_nothing_to_run(self) -> None:
        """`$(eval …)` is make's own function, not the shell's `eval` (upstream #743, compiler-explorer)."""
        makefile = (
            "NPM := npm-not-found\n"
            "all:\n"
            "\t@$(eval NPM := $(shell dirname $(shell cat .node-bin))/npm)\n"
            "\t@${eval PATH = $(dir $(NPM)):$(PATH)} echo a $(eval\tA := {)b$(eval B := 2)$(eval )\n"
            "\t$(NPM) ci\n"
        )
        facts = project_facts({"Makefile": makefile, **github_job("x", "make")})
        self.assertEqual(_expanded(facts), [("echo", "a", "b"), ("npm-not-found", "ci")])
        self.assertEqual(list(facts.of(Unknown)), [])

    def test_what_only_looks_like_makes_eval_is_left_as_written(self) -> None:
        """A variable whose name starts with it, the shell's own `eval` (`$$(eval …)`), and a call never closed."""
        cases = {
            "$(evaluate) now": ([], ["the recipe '$(evaluate) now'"]),
            "$$(eval echo ok)": ([("$(eval echo ok)",)], []),
            "echo a $(eval A := $(shell date)": ([("echo", "a", "$(eval", "A", ":=", "$(shell date)")], []),
        }
        for recipe, expected in cases.items():
            with self.subTest(recipe=recipe):
                facts = project_facts({"Makefile": f"all:\n\t{recipe}\n", **github_job("x", "make")})
                self.assertEqual((_expanded(facts), [fact.subject for fact in facts.of(Unknown)]), expected)

    def test_a_program_s_first_letter_is_no_prefix(self) -> None:
        files = {"Makefile": "all:\n\t@Xvfb :99\n", **github_job("x", "make")}
        self.assertEqual(_expanded(project_facts(files)), [("Xvfb", ":99")])

    def test_only_the_program_s_own_name_makes_a_recipe_unknown(self) -> None:
        """A variable in the directory the program is in, or in an argument, hides nothing."""
        recipes = {
            "bin/$(ARCH)/tool out/$(NAME) now": [],
            "  $(TOOLS)/bin/$(ARCH)/tool": [],
            "bin/$(TOOL) --check": ["the recipe 'bin/$(TOOL) --check'"],
            "$(TOOL)": ["the recipe '$(TOOL)'"],
        }
        for recipe, unknown in recipes.items():
            with self.subTest(recipe=recipe):
                facts = project_facts({"Makefile": f"all:\n\t{recipe}\n", **github_job("x", "make")})
                self.assertEqual([fact.subject for fact in facts.of(Unknown)], unknown)
                self.assertEqual(_expanded(facts), [] if unknown else [tuple(recipe.split())])

    def test_a_prerequisite_runs_where_make_does(self) -> None:
        files = {
            "docs/Makefile": "lint: words\n\tvale .\nwords:\n\tvale sync\n",
            **github_job("x", "make -C docs lint"),
        }
        found = [(command.argv, command.directory) for command in project_facts(files).of(Command) if command.via]
        self.assertEqual(found, [(("vale", "sync"), "docs"), (("vale", "."), "docs")])

    def test_a_prerequisite_reached_through_a_branch_runs_only_what_holds_there(self) -> None:
        makefile = (
            "all:\nifeq ($(OS),Windows_NT)\nall: package\nendif\npackage: tool\n\tcpack\n"
            "tool:\nifeq ($(OS),Windows_NT)\n\ttool.exe\nelse\n\t./tool\nendif\n"
        )
        files = {"Makefile": makefile, **github_job("self-hosted", "make")}
        self.assertEqual(_expanded(project_facts(files)), [("tool.exe",), ("cpack",)])

    def test_a_recipe_whose_program_is_unknown_is_reported_once_whatever_its_arguments(self) -> None:
        makefile = "ifdef DEBUG\nFLAGS = -g\nelse\nFLAGS = -O2\nendif\nall:\n\t$(TOOL) $(FLAGS)\n"
        facts = project_facts({"Makefile": makefile, **GITLAB_MAKE})
        recipes = [fact.subject for fact in facts.of(Unknown) if fact.subject.startswith("the recipe")]
        self.assertEqual(recipes, ["the recipe '$(TOOL) -g'"])

    def test_the_goals_make_is_given_decide_a_conditional_on_them(self) -> None:
        """MAKECMDGOALS holds the goals, so `$(filter install,…)` decides a conditional (uutils/coreutils)."""
        makefile = (
            "ifneq (,$(filter install, $(MAKECMDGOALS)))\n PROFILE?=release\nendif\nPROFILE ?= debug\n"
            "build:\n\tcargo build --profile=$(PROFILE)\ninstall:\n\tcargo install --profile=$(PROFILE)\n"
        )
        for line, expected in (
            ("make build", [("cargo", "build", "--profile=debug")]),
            ("make install", [("cargo", "install", "--profile=release")]),
        ):
            with self.subTest(line=line):
                files = {"Makefile": makefile, **github_job("ubuntu-latest", line)}
                self.assertEqual(_expanded(project_facts(files)), expected)

    def test_text_functions_with_known_arguments_are_evaluated(self) -> None:
        """One whose arguments are not all known (`$U` is set nowhere) stays as written."""
        recipes = (
            "$(filter %.c,$(A))",
            "$(filter-out %.c,$(A))",
            "$(findstring y,$(A)) [$(findstring q,$(A))]",
            "[$(strip   a   b  )]",
            "$(addprefix test-,$(B))",
            "$(addsuffix .o,$(B))",
            "$(subst sh,SH,$(B))",
            "$(patsubst %.c,%.o,$(A))",
            "$(filter %.c,$U)",
        )
        makefile = "A = x.c y.h z.c\nB = sh bash\nall:\n" + "".join(f"\techo {recipe}\n" for recipe in recipes)
        files = {"Makefile": makefile, **github_job("ubuntu-latest", "make")}
        self.assertEqual(
            _expanded(project_facts(files)),
            [
                ("echo", "x.c", "z.c"),
                ("echo", "y.h"),
                ("echo", "y", "[]"),
                ("echo", "[a", "b]"),
                ("echo", "test-sh", "test-bash"),
                ("echo", "sh.o", "bash.o"),
                ("echo", "SH", "baSH"),
                ("echo", "x.o", "y.h", "z.o"),
                ("echo", "$(filter %.c,$U)"),
            ],
        )

    def test_rules_named_by_a_text_function_are_rules(self) -> None:
        """`$(addprefix test-,$(SHELLS))` as targets names a rule per shell that `make test-bash` runs (#376, nvm)."""
        makefile = (
            "SHELLS := sh bash\nSHELL_TARGETS := $(addprefix test-,$(SHELLS))\n"
            "$(SHELL_TARGETS):\n\turchin -f test/fast\n"
        )
        facts = project_facts({"Makefile": makefile, **github_job("ubuntu-latest", "make test-bash")})
        self.assertEqual(_expanded(facts), [("urchin", "-f", "test/fast")])

    def test_prerequisites_named_by_a_variable_are_expanded_as_the_targets_are(self) -> None:
        """`test-docker: $(PREFIX)` and `$(PREFIX):` (pyenv)."""
        makefile = "PREFIX = test-unit\ntest-docker: $(PREFIX)\n$(PREFIX):\n\tbats test\n"
        facts = project_facts({"Makefile": makefile, **github_job("ubuntu-latest", "make test-docker")})
        self.assertEqual(_expanded(facts), [("bats", "test")])

    def test_a_rule_written_in_a_branch_runs_only_where_it_holds(self) -> None:
        makefile = "all: test\nifeq ($(OS),Windows_NT)\nall: package\nendif\ntest:\n\tctest\npackage:\n\tcpack\n"
        for runner, expected in (("ubuntu-latest", [("ctest",)]), ("windows-latest", [("ctest",), ("cpack",)])):
            with self.subTest(runner=runner):
                files = {"Makefile": makefile, **github_job(runner, "make")}
                self.assertEqual(_expanded(project_facts(files)), expected)

    def test_what_the_environment_may_override_decides_no_conditional(self) -> None:
        """Where a service's settings may override make's defaults or `?=`, a conditional on them reads every branch.

        A GitHub job's environment is all it sets, so make's default holds there (upstream #361)."""
        for makefile in (
            "all:\nifeq ($(CC),clang)\n\tclang-tidy a.c\nelse\n\tcppcheck a.c\nendif\n",
            "CC ?= gcc\nall:\nifeq ($(CC),clang)\n\tclang-tidy a.c\nelse\n\tcppcheck a.c\nendif\n",
            "CC += -m64\nall:\nifeq ($(CC),clang -m64)\n\tclang-tidy a.c\nelse\n\tcppcheck a.c\nendif\n",
        ):
            with self.subTest(makefile=makefile.splitlines()[0]):
                files = {"Makefile": makefile, **GITLAB_MAKE}
                self.assertEqual(_expanded(project_facts(files)), [("clang-tidy", "a.c"), ("cppcheck", "a.c")])
                github = {"Makefile": makefile, **github_job("ubuntu-latest", "make")}
                self.assertEqual(_expanded(project_facts(github)), [("cppcheck", "a.c")])

    def test_a_branch_not_taken_defines_nothing(self) -> None:
        makefile = parse_makefile("CC = gcc\nifeq ($(CC),clang)\nFLAGS = -Weverything\nfirst:\nendif\nall:\n")
        self.assertNotIn("FLAGS", makefile.variables)
        self.assertEqual((makefile.default, list(makefile.rules)), ("all", ["all"]))

    def test_a_define_body_is_no_rule(self) -> None:
        makefile = parse_makefile("define HELP\nusage: make all\nendef\nall:\n\techo ok\n")
        self.assertEqual((makefile.default, list(makefile.rules)), ("all", ["all"]))
        self.assertEqual(_value(makefile, "HELP"), "usage: make all")

    def test_includes_of_included_makefiles_are_followed(self) -> None:
        files = {
            "Makefile": "include mk/common.mk\n",
            "mk/common.mk": "include mk/lint.mk\n",
            "mk/lint.mk": "lint:\n\tclang-tidy src/a.c\n",
            **github_job("x", "make lint"),
        }
        self.assertEqual(_expanded(project_facts(files)), [("clang-tidy", "src/a.c")])

    def test_a_makefile_that_includes_itself_is_read_once_and_says_so(self) -> None:
        files = {
            "Makefile": "include a.mk\nall:\n\techo top\n",
            "a.mk": "include Makefile\n",
            **github_job("x", "make"),
        }
        facts = project_facts(files)
        self.assertEqual(_expanded(facts), [("echo", "top")])
        self.assertIn("Makefile includes itself, through Makefile → a.mk", [fact.reason for fact in facts.of(Unknown)])

    def test_a_pattern_rule_covers_the_goals_it_matches_with_their_stem(self) -> None:
        makefile = "lint-%:\n\techo $* $@\n%.check: %.src\n\ttest -f $<\n"
        files = {"Makefile": makefile, **github_job("x", "make lint-docs")}
        self.assertEqual(_expanded(project_facts(files)), [("echo", "docs", "lint-docs")])
        for goal in ("lint-", "lintdocs", "other"):
            with self.subTest(goal=goal):
                facts = project_facts({"Makefile": makefile, **github_job("x", f"make {goal}")})
                self.assertEqual(_expanded(facts), [])

    def test_a_missing_makefile_is_unknown(self) -> None:
        facts = project_facts(github_job("ubuntu-latest", "make check"))
        self.assertEqual(
            [(fact.subject, fact.reason) for fact in facts.of(Unknown)],
            [("the makefile", "none is found where make runs")],
        )


_NOTEBOOKS = ((".", r"\.ipynb$", REGEX),)


def _hooks_run(config: str) -> list[Command]:
    """The commands `pre-commit run` runs from `config`."""
    files = {".pre-commit-config.yaml": config, **github_job("ubuntu-latest", "pre-commit run")}
    return [found for found in project_facts(files).of(Command) if found.origin.path == ".pre-commit-config.yaml"]


class PreCommitTests(unittest.TestCase):
    CONFIG = """\
        repos:
          - repo: https://github.com/astral-sh/ruff-pre-commit
            rev: v0.14.0
            hooks:
              - id: ruff
                args: [--fix]
              - id: ruff-format
          - repo: local
            hooks:
              - id: mypy
                name: mypy
                entry: mypy --strict
                language: system
                args: [src]
              - id: manual-only
                entry: lizard -L 30
                language: system
                stages: [manual]
        """

    def test_a_configuration_named_by_either_option_is_read(self) -> None:
        for line in ("pre-commit run --config ci/hooks.yaml", "pre-commit run -c ci/hooks.yaml", "pre-commit run"):
            with self.subTest(line=line):
                facts = project_facts({"ci/hooks.yaml": self.CONFIG, **github_job("ubuntu-latest", line)})
                expected = (
                    []
                    if line == "pre-commit run"
                    else [("ruff", "--fix"), ("ruff-format",), ("mypy", "--strict", "src")]
                )
                self.assertEqual(_expanded(facts), expected)

    def test_skip_names_the_hooks_left_out_and_a_configuration_without_repos_runs_none(self) -> None:
        files = {".pre-commit-config.yaml": self.CONFIG, **github_job("ubuntu-latest", "SKIP=ruff,mypy pre-commit run")}
        self.assertEqual(_expanded(project_facts(files)), [("ruff-format",)])
        for config in ("- a list\n", "repos:\n"):
            with self.subTest(config=config):
                self.assertEqual(_hooks_run(config), [])

    def test_pre_commit_run_runs_each_hook(self) -> None:
        files = {".pre-commit-config.yaml": self.CONFIG, **github_job("ubuntu-latest", "pre-commit run --all-files")}
        facts = project_facts(files)
        self.assertEqual(_expanded(facts), [("ruff", "--fix"), ("ruff-format",), ("mypy", "--strict", "src")])
        ruff = next(command for command in facts.of(Command) if command.argv[0] == "ruff")
        self.assertEqual(
            (ruff.line, ruff.origin),
            (
                "the ruff hook of https://github.com/astral-sh/ruff-pre-commit",
                Origin(path=".pre-commit-config.yaml", at=("repos", 0, "hooks", 0), span=Span(5, 9, 7, 7)),
            ),
        )

    def test_a_hook_runs_on_its_files_and_on_no_notebook_its_types_leave_out(self) -> None:
        config = """\
            repos:
              - repo: https://github.com/Astral-sh/ruff-pre-commit.git
                rev: v0.5.7
                hooks:
                  - id: ruff
                    files: ^src/
                    exclude: ^src/generated/
              - repo: https://github.com/astral-sh/ruff-pre-commit
                rev: 0123abcd  # frozen: v0.6.1
                hooks:
                  - id: ruff-format
              - repo: https://github.com/astral-sh/ruff-pre-commit/
                rev: 4567cdef  # frozen: v0.5.0
                hooks:
                  - id: ruff-check
            """
        self.assertEqual(
            [(found.argv[0], found.included, found.excluded) for found in _hooks_run(config)],
            [
                ("ruff", ((".", "^src/", REGEX),), ((".", "^src/generated/", REGEX), *_NOTEBOOKS)),
                ("ruff-format", (), ()),
                ("ruff-check", (), _NOTEBOOKS),
            ],
        )

    def test_a_hook_s_own_types_decide_whether_it_reads_notebooks(self) -> None:
        listed = [("types", "[python]"), ("exclude_types", "[jupyter]"), ("types", "[text]"), ("types_or", "[jupyter]")]
        listed.append(("types_or", "[]"))  # filters nothing
        listed.append(("files", "^src/"))
        hooks = "".join(
            f"      - id: h{index}\n        entry: ruff check\n        language: system\n        {key}: {tags}\n"
            for index, (key, tags) in enumerate(listed)
        )
        self.assertEqual(
            [(found.included, found.excluded) for found in _hooks_run(f"repos:\n  - repo: local\n    hooks:\n{hooks}")],
            [*(((), unread) for unread in (_NOTEBOOKS, _NOTEBOOKS, (), (), ())), (((".", "^src/", REGEX),), ())],
        )

    def test_a_named_hook_or_stage_runs_only_those_hooks(self) -> None:
        for command, expected in (
            ("pre-commit run mypy --all-files", [("mypy", "--strict", "src")]),
            (
                "prek run --hook-stage manual",
                [("ruff", "--fix"), ("ruff-format",), ("mypy", "--strict", "src"), ("lizard", "-L", "30")],
            ),
        ):
            with self.subTest(command=command):
                files = {".pre-commit-config.yaml": self.CONFIG, **github_job("ubuntu-latest", command)}
                self.assertEqual(_expanded(project_facts(files)), expected)

    def test_options_that_take_a_value_name_no_hook(self) -> None:
        """`prek run --to-ref HEAD` runs every hook: HEAD is the option's value, not a hook id (#221)."""
        every = [("ruff", "--fix"), ("ruff-format",), ("mypy", "--strict", "src")]
        for command in (
            "prek run --from-ref origin/main --to-ref HEAD --show-diff-on-failure",
            "pre-commit run --source origin/main --origin HEAD",
            "pre-commit run -s origin/main -o HEAD",
        ):
            with self.subTest(command=command):
                files = {".pre-commit-config.yaml": self.CONFIG, **github_job("ubuntu-latest", command)}
                self.assertEqual(_expanded(project_facts(files)), every)

    def test_a_missing_or_broken_configuration_is_unknown(self) -> None:
        for files, reason in (
            ({}, "no pre-commit configuration is found"),
            ({".pre-commit-config.yaml": "repos: [\n"}, ".pre-commit-config.yaml does not parse"),
        ):
            with self.subTest(reason=reason):
                facts = project_facts({**files, **github_job("ubuntu-latest", "pre-commit run -a")})
                unknown = facts.of(Unknown)[0]
                self.assertEqual((unknown.subject, unknown.reason[: len(reason)]), ("the hooks", reason))

    def test_malformed_hooks_are_skipped(self) -> None:
        config = "repos:\n  - text\n  - repo: local\n    hooks: [text, {name: no id}, {id: ok, entry: echo ok}]\n"
        files = {".pre-commit-config.yaml": config, **github_job("ubuntu-latest", "pre-commit run")}
        self.assertEqual(_expanded(project_facts(files)), [("echo", "ok")])

    def test_other_pre_commit_commands_run_no_hooks(self) -> None:
        files = {".pre-commit-config.yaml": self.CONFIG, **github_job("ubuntu-latest", "pre-commit install")}
        self.assertEqual(_expanded(project_facts(files)), [])

    DEVENV = """\
        { pkgs, ... }:
        {
          git-hooks = {
            package = pkgs.prek;
            hooks = {
              nixfmt = { enable = true; files = "\\\\.nix$"; };
              rustfmt.enable = true;
              markdownlint.enable = false;
              clippy.settings.denyWarnings = true;
            };
          };
        }
        """

    def test_without_a_configuration_the_hooks_devenv_enables_run(self) -> None:
        """Without a configuration, `prek run` runs the hooks `devenv.nix` enables (upstream #285)."""
        cases = {
            "prek run -a": [("nixfmt",), ("rustfmt",)],
            "devenv shell -- prek run -a": [("prek", "run", "-a"), ("nixfmt",), ("rustfmt",)],
            "pre-commit run rustfmt": [("rustfmt",)],
            "SKIP=nixfmt prek run": [("rustfmt",)],
        }
        for line, expected in cases.items():
            with self.subTest(line=line):
                facts = project_facts({"devenv.nix": self.DEVENV, **github_job("ubuntu-latest", line)})
                self.assertEqual(_expanded(facts), expected)
                self.assertEqual(facts.of(Unknown), ())
        rustfmt = next(command for command in facts.of(Command) if command.argv == ("rustfmt",))
        self.assertEqual(
            (rustfmt.line, rustfmt.origin),
            ("the rustfmt hook of devenv.nix", Origin(path="devenv.nix", at=("git-hooks", "hooks", "rustfmt"))),
        )

    def test_hooks_devenv_sets_in_a_way_not_read_are_unknown(self) -> None:
        """Nothing learned of the hooks a devenv.nix sets is unknown, not none (#814)."""
        for devenv in (
            "{ git-hooks.hooks = lib.mkIf ci { rustfmt.enable = true; }; }",
            "{ git-hooks.hooks = someHooks; }",
            # Other settings, and another `hooks`, are not the hooks.
            "{ languages.python.enable = true; env.hooks.x = 1; git-hooks.hooks = lib.mkIf ci { a.enable = true; }; }",
        ):
            with self.subTest(devenv=devenv):
                facts = project_facts({"devenv.nix": devenv, **github_job("ubuntu-latest", "prek run -a")})
                self.assertEqual(
                    [(unknown.subject, unknown.reason) for unknown in facts.of(Unknown)],
                    [("the hooks", "the hooks devenv.nix enables are set in a way that is not read")],
                )
        facts = project_facts(
            {"devenv.nix": "{ git-hooks.hooks.rustfmt = x; }", **github_job("ubuntu-latest", "prek run")}
        )
        self.assertEqual(facts.of(Unknown), ())  # a hook is read, though not what it sets

    def test_the_configuration_or_devenv_is_found_where_the_command_runs(self) -> None:
        for files, expected in (
            ({"sub/.pre-commit-config.yaml": self.CONFIG}, ("ruff", "--fix")),
            ({"sub/devenv.nix": self.DEVENV}, ("nixfmt",)),
        ):
            with self.subTest(files=list(files)):
                facts = project_facts({**files, **github_job("ubuntu-latest", "cd sub && prek run -a")})
                self.assertEqual(_expanded(facts)[:1], [expected])

    def test_devenvs_older_name_for_its_hooks_is_read(self) -> None:
        devenv = "{ pre-commit.hooks.shellcheck.enable = true; }"
        facts = project_facts({"devenv.nix": devenv, **github_job("ubuntu-latest", "pre-commit run -a")})
        self.assertEqual(_expanded(facts), [("shellcheck",)])

    def test_a_committed_or_named_configuration_wins_over_devenv(self) -> None:
        for files, line, expected in (
            ({".pre-commit-config.yaml": self.CONFIG}, "prek run", [("ruff", "--fix"), ("ruff-format",)]),
            ({}, "prek run -c hooks.yaml", []),
        ):
            with self.subTest(line=line):
                facts = project_facts({"devenv.nix": self.DEVENV, **files, **github_job("ubuntu-latest", line)})
                self.assertEqual(_expanded(facts)[:2], expected)


TOX_INI = """\
[tox]
env_list =
    lint,
    3.1{2-3}-tests,  # each version
    typing-{mypy,ty}

[testenv]
commands =
    tests: pytest {posargs:-n auto}
    !tests: echo not-tests
    typing-mypy: mypy src \\
        tests
    typing-ty: ty check

[testenv:lint]
commands = ruff check {toxinidir}

[testenv:3.1{2,3}-tests]
commands = coverage run -m pytest
"""


def _tox(files: dict[str, str], line: str) -> list[tuple[str, ...]]:
    commands = project_facts({**files, **github_job("ubuntu-latest", line)}).of(Command)
    return [command.argv for command in commands if command.via]


class ToxTests(unittest.TestCase):
    def test_an_environment_s_sections_expand_their_ranges(self) -> None:
        """`[testenv:py3{8-9}]` defines py39; `[testenv]` with no commands defines none; with them, every environment's
        (#714)."""
        import configparser

        from emptyproof.ecosystems.python.tox import _holds, _ini_envs

        def parsed(ini: str) -> configparser.ConfigParser:
            parser = configparser.ConfigParser(interpolation=None)
            parser.read_string(ini)
            return parser

        self.assertEqual(
            _ini_envs(parsed("[testenv:py3{8-9}]\ncommands = pytest\n"), "py39"), [("testenv:py3{8-9}", "pytest")]
        )
        self.assertEqual(_ini_envs(parsed("[testenv]\ndeps = x\n"), "lint"), [])
        self.assertEqual(_ini_envs(parsed("[testenv]\ncommands = pytest\n"), "lint"), [("testenv", "pytest")])
        self.assertTrue(_holds("py3{8-9}", {"py39"}))
        self.assertFalse(_holds("!py38", {"py38"}))

    def test_braces_expand_into_alternatives_and_ranges(self) -> None:
        self.assertEqual(braces("py3{11-13}-{a,b}", ranges=True), [f"py3{n}-{x}" for n in (11, 12, 13) for x in "ab"])

    def test_a_number_range_is_tox_s_alone(self) -> None:
        """A glob's `{0-3}` is that text, not tox's range (#714)."""
        self.assertEqual(braces("v{0-3}/*.{cs,vb}"), ["v{0-3}/*.cs", "v{0-3}/*.vb"])

    def test_options_that_take_a_value_name_no_subcommand(self) -> None:
        """`tox -e fuzz --result-json 3.11`: the value is the option's, not a subcommand (#199)."""
        for line in ("tox -e lint --result-json 3.11", "tox --hashseed 1 -e lint", "tox --skip-env x -e lint"):
            with self.subTest(line=line):
                self.assertEqual(_tox({"tox.ini": TOX_INI}, line), [("ruff", "check", ".")])

    def test_environments_run_their_own_section_or_the_lines_of_their_factors(self) -> None:
        files = {"tox.ini": TOX_INI}
        cases = {
            "tox -e lint": [("ruff", "check", ".")],
            "tox run -e typing-mypy,typing-ty": [
                ("echo", "not-tests"),
                ("mypy", "src", "tests"),
                ("echo", "not-tests"),
                ("ty", "check"),
            ],
            "tox p -f typing": [
                ("echo", "not-tests"),
                ("mypy", "src", "tests"),
                ("echo", "not-tests"),
                ("ty", "check"),
            ],
            # A factor from a variable matches each section its other parts fit.
            # `coverage run -m pytest` runs pytest.
            "tox run -e $PYTHON-tests": [("coverage", "run", "-m", "pytest"), ("pytest",)],
            "tox list": [],
            # An environment matching every factor given, by either spelling.
            "tox p --factors typing,mypy": [("echo", "not-tests"), ("mypy", "src", "tests")],
        }
        for line, expected in cases.items():
            with self.subTest(line=line):
                self.assertEqual([argv for argv in _tox(files, line) if argv[0] != "tox"], expected)

    def test_without_an_environment_tox_runs_its_env_list(self) -> None:
        found = _tox({"tox.ini": TOX_INI}, "uvx tox")
        self.assertIn(("ruff", "check", "."), found)
        self.assertIn(("coverage", "run", "-m", "pytest"), found)
        self.assertIn(("ty", "check"), found)

    def test_an_env_list_leaves_out_comments_and_reads_lists(self) -> None:
        ini = "[tox]\nenv_list = lint  # the linters # all\n[testenv:lint]\ncommands = ruff check\n"
        self.assertEqual(_tox({"tox.ini": ini}, "tox"), [("ruff", "check")])
        toml = 'env_list = ["lint", "test"]\n[env.lint]\ncommands = [["ruff", "check"]]\n'
        toml += '[env.test]\ncommands = [["pytest"]]\n'
        self.assertEqual(_tox({"tox.toml": toml}, "tox"), [("ruff", "check"), ("pytest",)])

    def test_no_env_list_runs_no_environment(self) -> None:
        self.assertEqual(_tox({"tox.toml": '[env_run_base]\ncommands = [["pytest"]]\n'}, "tox"), [])

    def test_toml_configurations(self) -> None:
        pyproject = '[tool.tox]\nenv_list = ["lint"]\n[tool.tox.env.lint]\ncommands = [["ruff", "check"]]\n'
        self.assertIn(("ruff", "check"), _tox({"pyproject.toml": pyproject}, "tox"))
        toml = '[env_run_base]\ncommands = [["pytest", "{posargs}"]]\n'
        self.assertIn(("pytest", "."), _tox({"tox.toml": toml}, "tox -e py"))
        # Replacement tables (tox-dev/tox): posargs gives its default, extended or not; env its default or variable.
        posargs = (
            '{ replace = "posargs", default = ["-n", { replace = "env", name = "N", default = "auto" }, "tests"] }'
        )
        toml = f'[env_run_base]\ncommands = [["pytest", {posargs}], ["pytest", {{ replace = "env", name = "A" }}]]\n'
        self.assertEqual(_tox({"tox.toml": toml}, "tox -e py"), [("pytest", "-n", "auto", "tests"), ("pytest", "$A")])

    def test_an_environment_s_commands_run_where_its_changedir_says(self) -> None:
        """An environment's commands run in its `changedir` (upstream #575, pytest)."""

        def directories(files: dict[str, str], line: str) -> list[str | None]:
            found = project_facts({**files, **github_job("ubuntu-latest", line)}).of(Command)
            return [command.directory for command in found if command.via and command.argv[0] == "pytest"]

        ini = "[testenv]\ncommands = pytest\n[testenv:plugins]\nchangedir = testing/plugins\ncommands = pytest\n"
        self.assertEqual(directories({"tox.ini": ini}, "tox -e plugins"), ["testing/plugins"])
        self.assertEqual(directories({"tox.ini": ini}, "tox -e py"), ["."])
        based = "[testenv]\nchange_dir = {toxinidir}/tests\ncommands = pytest\n"
        self.assertEqual(directories({"tox.ini": based}, "tox -e py"), ["tests"])
        toml = (
            '[env_run_base]\nchange_dir = "tests"\ncommands = [["pytest"]]\n'
            '[env.a]\nchange_dir = "a"\ncommands = [["pytest"]]\n'
        )
        self.assertEqual(directories({"tox.toml": toml}, "tox -e py"), ["tests"])
        self.assertEqual(directories({"tox.toml": toml}, "tox -e a"), ["a"])
        # A place outside the project, or from an unsettled substitution, is left as it is.
        outside = "[testenv]\nchangedir = {envtmpdir}\ncommands = pytest\n"
        self.assertEqual(directories({"tox.ini": outside}, "tox -e py"), ["."])

    def test_the_configuration_read_is_the_one_named_or_found_where_tox_runs(self) -> None:
        for line, files in (
            ("tox -c ci/tox.ini -e lint", {"ci/tox.ini": TOX_INI}),
            ("tox --conf ci/tox.ini -e lint", {"ci/tox.ini": TOX_INI}),
            ("cd sub && tox -e lint", {"sub/tox.ini": TOX_INI}),
        ):
            with self.subTest(line=line):
                self.assertEqual([argv for argv in _tox(files, line) if argv[0] != "tox"], [("ruff", "check", ".")])

    def test_what_cannot_be_read_is_unknown(self) -> None:
        for files in ({}, {"pyproject.toml": "[project]\n"}, {"tox.ini": "[tox\n"}, {"tox.toml": "env = ["}):
            with self.subTest(files=files):
                unknowns = project_facts({**files, **github_job("ubuntu-latest", "tox -e lint")}).of(Unknown)
                # Other readers of a broken tox.ini report it too.
                self.assertIn("the tox environments", [unknown.subject for unknown in unknowns])
        for files in ({}, {"pyproject.toml": "[project]\n"}):
            with self.subTest(files=files):
                unknowns = project_facts({**files, **github_job("ubuntu-latest", "tox -e lint")}).of(Unknown)
                reasons = [unknown.reason for unknown in unknowns if unknown.subject == "the tox environments"]
                self.assertEqual(reasons, ["no tox configuration is found"])
        # An environment no section defines runs nothing.
        self.assertEqual(_tox({"tox.ini": "[tox]\nenv_list = a\n"}, "tox"), [])
        self.assertEqual(_tox({"tox.toml": "[env.a]\ndescription = 'x'\n"}, "tox -e a"), [])


# pypa/sampleproject's noxfile.py, shortened (upstream #486).
NOXFILE = """\
import nox
from nox import session as nox_session

nox.options.sessions = ["lint"]


@nox.session
def lint(session):
    session.install("flake8")
    session.run("flake8", "--exclude", ".nox,*.egg", "--select", "E,W,F", ".")


def _build(session):
    session.run("python", "-m", "build")


@nox.session(python=["3.12", "3.13"])
def tests(session):
    _build(session)
    session.run("pytest", "tests/", *session.posargs)


@nox_session(name="type-check")
def mypy(session):
    session.run("mypy", SOURCES)
    session.run(*COMMAND)
"""


def _nox(files: dict[str, str], line: str) -> list[tuple[str, ...]]:
    return [argv for argv in _tox(files, line) if argv[0] not in ("nox", "python")]


class NoxTests(unittest.TestCase):
    def test_sessions_run_their_commands_and_the_functions_they_call(self) -> None:
        files = {"noxfile.py": NOXFILE}
        cases = {
            "nox -s lint": [("flake8", "--exclude", ".nox,*.egg", "--select", "E,W,F", ".")],
            "python -m nox --session tests-3.12": [("build",), ("pytest", "tests/")],
            "nox": [("flake8", "--exclude", ".nox,*.egg", "--select", "E,W,F", ".")],
            "nox -s type-check": [("mypy", "$SOURCES")],
            "nox --list": [],
        }
        for line, expected in cases.items():
            with self.subTest(line=line):
                self.assertEqual(_nox(files, line), expected)

    def test_what_cannot_be_read_is_unknown(self) -> None:
        def unknowns(files: dict[str, str], line: str) -> list[tuple[str, str]]:
            found = project_facts({**files, **github_job("ubuntu-latest", line)}).of(Unknown)
            return [(unknown.subject, unknown.reason) for unknown in found]

        self.assertEqual(
            unknowns({"noxfile.py": NOXFILE}, "nox -s type-check"),
            [("the nox session type-check's command", "its program is not a string the noxfile.py writes")],
        )
        self.assertEqual(
            unknowns({"noxfile.py": NOXFILE}, "nox -s docs"), [("the nox session docs", "noxfile.py defines none")]
        )
        self.assertEqual(
            unknowns({"noxfile.py": "def broken(:\n"}, "nox"),
            [("the nox sessions", "noxfile.py does not parse: invalid syntax (line 1)")],
        )
        for option in ("-k lint", "-t lint", "--tags=lint"):
            self.assertEqual(
                unknowns({"noxfile.py": NOXFILE}, f"nox {option}"),
                [("the nox sessions", "the sessions -k or -t chooses are not read")],
            )
        self.assertEqual(unknowns({}, "nox -s lint"), [("the nox sessions", "no noxfile.py is found")])

    def test_a_run_behind_an_environment_guard_counts_only_where_ci_meets_it(self) -> None:
        """An `if` reading the environment is judged against the nox command's (found in 40cef7d3); others guard
        nothing."""
        noxfile = (
            "import os\nimport nox\nIN_CI = os.environ.get('CI') == 'true'\n\n@nox.session\ndef tests(session):\n"
            "    if IN_CI:\n        session.run('pytest', '--cov')\n    else:\n        session.run('pytest')\n"
            "    if 'SLOW' in os.environ:\n        session.run('pytest', '--slow')\n"
            "    if not os.getenv('DOCS', ''):\n        session.run('sphinx-build', 'docs')\n"
            "    if session.posargs:\n        session.run('coverage', 'report')\n"
        )
        step = {"run": "nox -s tests", "env": {"DOCS": "${{ secrets.DOCS }}"}}
        workflow = {GITHUB_WORKFLOW: json.dumps({"jobs": {"t": {"runs-on": "ubuntu-latest", "steps": [step]}}})}
        facts = project_facts({"noxfile.py": noxfile, **workflow})
        ran = {command.argv: command.requires for command in facts.of(Command) if command.via}
        self.assertEqual(
            ran,
            {
                ("pytest", "--cov"): "",
                ("sphinx-build", "docs"): "not os.getenv('DOCS', '')",
                ("coverage", "report"): "",
            },
        )

    def test_guards_joined_by_and_or_reading_environ_by_key_are_judged(self) -> None:
        """`os.environ["X"]` and `and`/`or` read the environment; a variable named by a value, a comparison without
        one, or one other than `==`, `!=` and `in`, guard nothing."""
        noxfile = (
            "import os, sys\nimport nox\n\n@nox.session\ndef tests(session):\n"
            "    if os.environ['CI'] == 'true' and 'SLOW' in os.environ:\n        session.run('pytest', '--slow')\n"
            "    if os.environ['CI'] != 'true' or os.getenv(NAME):\n        session.run('pytest', '--local')\n"
            "    if sys.platform == 'linux':\n        session.run('pytest', '--linux')\n"
            "    if os.environ.get('TOKEN') is not None:\n        session.run('pytest', '--upload')\n"
        )
        facts = project_facts({"noxfile.py": noxfile, **github_job("ubuntu-latest", "nox -s tests")})
        ran = {command.argv: command.requires for command in facts.of(Command) if command.via}
        self.assertEqual(ran, {("pytest", "--local"): "", ("pytest", "--linux"): "", ("pytest", "--upload"): ""})


class HatchTests(unittest.TestCase):
    def test_a_hatch_configuration_that_does_not_parse_is_unknown(self) -> None:
        facts = project_facts({"hatch.toml": "envs = [\n", **github_job("ubuntu-latest", "hatch run test:cov")})
        self.assertEqual([unknown.subject for unknown in facts.of(Unknown)], ["the hatch script test:cov"])


class ShellScriptTests(unittest.TestCase):
    SCRIPT: ClassVar[dict[str, str]] = {"ci/lint.sh": "#!/usr/bin/env bash\nset -e\nruff check .\n"}

    def test_a_script_of_the_project_runs_its_commands(self) -> None:
        for line in (
            "bash ci/lint.sh",
            "./ci/lint.sh",
            "sh -e ci/lint.sh",
            "cd ci && ./lint.sh",
            ". ci/lint.sh",
            "source ci/lint.sh",
        ):
            with self.subTest(line=line):
                found = _tox(self.SCRIPT, line)
                self.assertIn(("ruff", "check", "."), found)

    def test_a_scripts_commands_are_placed_where_the_file_has_them_and_a_steps_are_not(self) -> None:
        """A script's commands are placed in the file; a `run:` step's are not (the workflow already names it)."""
        script = {"ci/build.sh": "#!/bin/sh\nset -e\nif true; then\n  make all\nfi\n"}
        facts = project_facts({**script, **github_job("ubuntu-latest", "./ci/build.sh\necho done")})
        placed = {command.argv: str(command.origin) for command in facts.of(Command)}
        self.assertEqual(placed[("make", "all")], "ci/build.sh:4:3")
        self.assertEqual(placed[("echo", "done")], f"{GITHUB_WORKFLOW}:1:60 (jobs.build.steps[0].run)")

    def test_batch_and_powershell_script_files_are_read_in_their_shells_dialect(self) -> None:
        files = {
            "scripts/build.bat": "@echo off\r\ncmake --build build --config %1\r\nif errorlevel 1 exit /b 1\r\n",
            "ci/test.ps1": "Invoke-Pester -Path tests `\n  -CI\n",
        }
        for shell, line, expected in (
            ("cmd", "call scripts\\build.bat Release", ("cmake", "--build", "build", "--config", "%1")),
            ("bash", "cmd /c scripts/build.bat", ("cmake", "--build", "build", "--config", "%1")),
            ("pwsh", "pwsh -File ci/test.ps1", ("Invoke-Pester", "-Path", "tests", "-CI")),
            ("pwsh", "./ci/test.ps1", ("Invoke-Pester", "-Path", "tests", "-CI")),
        ):
            with self.subTest(line=line):
                job = {"runs-on": "windows-latest", "steps": [{"run": line, "shell": shell}]}
                facts = project_facts({**files, GITHUB_WORKFLOW: json.dumps({"jobs": {"test": job}})})
                self.assertIn(expected, _expanded(facts))

    def test_a_batch_file_the_project_does_not_hold_is_not_followed_nor_unknown(self) -> None:
        """Most are generated (`vendor/bin/phpunit.bat`) or programs (`npm.cmd`), not the project's."""
        steps = [
            {"run": "call vendor\\bin\\phpunit.bat\nnpm.cmd ci\ncall C:\\BuildTools\\vcvars64.bat", "shell": "cmd"}
        ]
        job = {"runs-on": "windows-latest", "steps": steps}
        facts = project_facts({GITHUB_WORKFLOW: json.dumps({"jobs": {"test": job}})})
        self.assertEqual([fact.subject for fact in facts.of(Unknown)], [])

    def test_a_ci_file_scanned_heuristically_is_read_as_cmd_on_windows(self) -> None:
        """Catch2's AppVeyor runs `.\\tools\\misc\\appveyorBuildConfigurationScript.bat`."""
        files = {
            "appveyor.yml": "image: Visual Studio 2019\nbuild_script:\n  - cmd: .\\tools\\build.bat\n",
            "tools/build.bat": "cmake --build build\r\n",
        }
        facts = project_facts(files)
        self.assertIn(("cmake", "--build", "build"), _expanded(facts))
        self.assertEqual([fact.subject for fact in facts.of(Unknown) if fact.subject.startswith("the script")], [])

    def test_a_scripts_arguments_are_its_commands_arguments(self) -> None:
        """`./format.sh --lint` passes `--lint` to the script's `"$@"` (#482, SwiftFormat)."""
        script = {
            "format.sh": '#!/bin/bash\nASSET=swiftformat\n"$ASSET" . --cache ignore "$@"\nf() {\n  echo "$@"\n}\nf\n'
        }
        facts = project_facts({**script, **github_job("ubuntu-latest", "./format.sh --lint")})
        found = [resolved(command) for command in facts.of(Command) if command.via]
        self.assertIn(("swiftformat", ".", "--cache", "ignore", "--lint"), found)
        self.assertIn(("echo",), found)  # a function has its own arguments: its call gives none
        sourced = _expanded(project_facts({**script, **github_job("ubuntu-latest", ". ./format.sh --lint")}))
        self.assertIn(("$ASSET", ".", "--cache", "ignore", "$@"), sourced)

    def test_other_files_and_inline_scripts_are_not_followed(self) -> None:
        files = {**self.SCRIPT, "tools/run.py": "print('x')\n", "ci/notes": "ruff check .\n"}
        for line in (
            "bash -c 'echo hi'",
            "./tools/run.py",
            "/usr/bin/env.sh",
            "sh ci/missing.sh",
            "./ci/notes",
            "bash",
        ):
            with self.subTest(line=line):
                self.assertNotIn(("ruff", "check", "."), _tox(files, line))


_LIB = "lint() {\n  ruff check .\n  ruff format --check .\n}\n"


def _step(run: str, **step: object) -> dict[str, str]:
    jobs = {"check": {"runs-on": "ubuntu-latest", "steps": [{"run": run, **step}]}}
    return {GITHUB_WORKFLOW: json.dumps({"jobs": jobs}), "pyproject.toml": "[project]\nname = 'app'\n"}


class ShellFunctionTests(unittest.TestCase):
    """Upstream #804: what a shell function runs, where it is called."""

    def test_a_script_s_call_to_a_function_it_sources_is_the_body_s_commands(self) -> None:
        files = {"ci/lib.sh": _LIB, "ci/run.sh": ". ci/lib.sh\nlint\n", **_step("bash ci/run.sh")}
        found = [command.argv[:2] for command in project_facts(files).of(Command)]
        self.assertEqual(found, [("bash", "ci/run.sh"), (".", "ci/lib.sh"), ("ruff", "check"), ("ruff", "format")])

    def test_a_sourced_function_s_commands_are_placed_where_it_is_defined(self) -> None:
        facts = project_facts({"ci/lib.sh": _LIB, **_step("source ci/lib.sh\nlint")})
        found = {
            (command.origin.path, command.origin.span) for command in facts.of(Command) if command.argv[0] == "ruff"
        }
        self.assertEqual(found, {("ci/lib.sh", Span(1, 1, 4, 2))})

    def test_what_a_function_s_body_cannot_read_is_its_job_s(self) -> None:
        files = {"ci/lib.sh": "docs() {\n  nox -s docs\n}\n", **_step("source ci/lib.sh\ndocs")}
        found = [(unknown.subject, unknown.job) for unknown in project_facts(files).of(Unknown)]
        self.assertEqual(found, [("the nox sessions", ".github/workflows/ci.yml:check")])

    def test_a_command_with_no_arguments_calls_no_function(self) -> None:
        command = Command(argv=(), origin=Origin(path="ci.sh"), job="j", line="")
        self.assertIsNone(called(command, {}))


class ExpanderContractTests(unittest.TestCase):
    """What `expand_command` asks of the expanders it is given."""

    def _expanded(self, directory: str | None, *expanders: CommandExpander) -> list[tuple[str, ...]]:
        command = Command(argv=("tool",), origin=Origin(path="ci.yml"), job="j", line="tool", directory=directory)
        with temp_project({}) as root:
            found = expand_command(command, make_context(root), expanders)
            return [fact.argv if isinstance(fact, Command) else (type(fact).__name__,) for fact in found]

    def test_outside_the_project_only_expanders_reading_no_files_run(self) -> None:
        reads, launches = _running("reads", "read"), _running("launches", "launched", anywhere=True)
        self.assertEqual(self._expanded(None, reads, launches), [("read",), ("launched",)])
        self.assertEqual(self._expanded("/srv/app", reads, launches), [("launched",)])

    def test_an_expander_that_cannot_split_its_command_leaves_the_next_to_run(self) -> None:
        def unsplittable(command: Command, _context: object) -> list[Script] | None:
            if command.argv == ("tool",):
                raise ShellSyntaxError("unclosed quote")
            return None

        broken = CommandExpander(name="broken", expand=unsplittable)
        self.assertEqual(self._expanded(None, broken, _running("reads", "read")), [("Unknown",), ("read",)])


def _running(name: str, program: str, *, anywhere: bool = False) -> CommandExpander:
    """An expander that finds `tool` runs a script of one command, `program`."""
    script = Script(text=program, origin=Origin(path=f"{name}.sh"))
    return CommandExpander(
        name=name, expand=lambda command, _context: [script] if command.argv == ("tool",) else None, anywhere=anywhere
    )


class ExpansionPlaceTests(unittest.TestCase):
    def test_a_command_run_outside_the_project_is_not_the_project_s(self) -> None:
        files = {"Makefile": "lint:\n\truff check .\n", **_step("cd /srv/app && make lint")}
        self.assertEqual(
            [command.argv for command in project_facts(files).of(Command)], [("cd", "/srv/app"), ("make", "lint")]
        )

    def test_a_session_run_outside_the_project_is_not_the_project_s(self) -> None:
        nox = "import nox\n\n@nox.session\ndef docs(session):\n    session.run('sphinx-build', 'docs', 'out')\n"
        facts = project_facts({"noxfile.py": nox, **_step("cd /srv/app && nox -s docs")})
        self.assertEqual([command.argv for command in facts.of(Command)], [("cd", "/srv/app"), ("nox", "-s", "docs")])

    def test_what_a_step_s_commands_run_requires_what_the_step_does(self) -> None:
        files = {
            "Makefile": "lint:\n\tbash ci.sh\n",
            "ci.sh": "pytest\n",
            **_step("make lint", **{"if": "secrets.T != ''"}),
        }
        found = {command.argv[0]: command.requires for command in project_facts(files).of(Command)}
        self.assertEqual(found, dict.fromkeys(("make", "bash", "pytest"), "secrets.T != ''"))

    def test_what_a_guarded_run_runs_requires_its_guard_once(self) -> None:
        """Two levels down (a nox session's make target, then its script), the guard is required as written."""
        noxfile = "import os\nimport nox\n\n@nox.session\ndef docs(session):\n    if not os.getenv('DOCS', ''):\n"
        files = {
            "noxfile.py": noxfile + "        session.run('make', 'html')\n",
            "Makefile": "html:\n\tsphinx-build docs out\n\tbash ci.sh\n",
            "ci.sh": "pytest\n",
            **_step("nox -s docs", env={"DOCS": "${{ secrets.DOCS }}"}),
        }
        found = {command.argv[0]: command.requires for command in project_facts(files).of(Command)}
        guard = "not os.getenv('DOCS', '')"
        self.assertEqual(found, {"nox": "", "make": guard, "sphinx-build": guard, "bash": guard, "pytest": guard})


class KnownUnsetTests(unittest.TestCase):
    def test_a_job_in_a_container_leaves_no_variable_known_unset(self) -> None:
        """Its image may set any; the shell's tests and the other readers agree (#830)."""
        for container, expected in ((None, UNSET), ("ruby:3.3", UNSETTLED)):
            job = {"runs-on": "ubuntu-latest", "steps": [{"run": "make"}]}
            workflow = {"jobs": {"build": job if container is None else {**job, "container": container}}}
            with self.subTest(container=container):
                facts = project_facts({GITHUB_WORKFLOW: json.dumps(workflow)})
                [make] = (found for found in facts.of(Command) if found.argv == ("make",))
                self.assertIs(variable(make, "COVERAGE", facts), expected)

    def test_a_variable_is_as_the_command_s_own_job_and_provider_set_it(self) -> None:
        """Another job's container does not reach it; a provider documents `CI`, one unlisted (AppVeyor) leaves it
        unsettled, as it is for a command in no job."""
        workflow = {
            "jobs": {
                "plain": {"runs-on": "ubuntu-latest", "steps": [{"run": "make"}]},
                "boxed": {"runs-on": "ubuntu-latest", "container": "gcc", "steps": [{"run": "ninja"}]},
            }
        }
        facts = project_facts({GITHUB_WORKFLOW: json.dumps(workflow), "appveyor.yml": "test_script:\n  - ctest\n"})
        commands = {found.argv[0]: found for found in facts.of(Command)}
        self.assertEqual(
            [variable(commands["make"], "COVERAGE", facts), variable(commands["make"], "CI", facts)], [UNSET, "true"]
        )
        self.assertIs(variable(commands["ninja"], "COVERAGE", facts), UNSETTLED)
        self.assertIs(variable(commands["ctest"], "CI", facts), UNSETTLED)
        alone = replace(commands["make"], job="none")
        self.assertIs(variable(alone, "CI", facts), UNSETTLED)


class RuledOutAssignmentTests(unittest.TestCase):
    def test_a_branch_a_variable_known_unset_rules_out_sets_nothing(self) -> None:
        """Its commands are dropped, and its assignments too (#823); in a container the variable may be set."""
        script = 'T=all\nif [ -n "$X" ]; then T=check; fi\nmake $T'
        for container, made in ((None, [("make", "all")]), ("gcc:14", [("make", "all"), ("make", "check")])):
            job = {"runs-on": "ubuntu-latest", "steps": [{"run": script}]}
            workflow = {"jobs": {"build": job if container is None else {**job, "container": container}}}
            with self.subTest(container=container):
                facts = project_facts({GITHUB_WORKFLOW: json.dumps(workflow)})
                makes = sorted(resolved(found) for found in facts.of(Command) if found.argv[0] == "make")
                self.assertEqual(makes, made)


class ArrayCommandTests(unittest.TestCase):
    """A command held in an array stands for its words, as one in a scalar does (upstream #768)."""

    @staticmethod
    def _run(script: str) -> tuple[list[tuple[str, ...]], list[str]]:
        facts = project_facts(github_job("ubuntu-latest", script))
        commands = [resolved(found) for found in facts.of(Command) if found.argv[0] != "actions/checkout"]
        return commands, [found.reason for found in facts.of(Unknown)]

    def test_an_array_s_words_are_the_command(self) -> None:
        held = 'cmd=(ctest -C Release)\ncmd+=(-L unit)\n"${cmd[@]}" -j 2 || code=$?'
        self.assertEqual(self._run(held), ([("ctest", "-C", "Release", "-L", "unit", "-j", "2")], []))

    def test_an_array_nothing_sets_is_unknown(self) -> None:
        said = "its program is the variable ${nothing[@]}, which nothing the job runs is seen to set"
        self.assertEqual(self._run('"${nothing[@]}" -j 2')[1], [said])

    def test_only_an_option_before_the_separator_stops_an_unset_program(self) -> None:
        """After `--` an option is the program's argument, as for tool runs (#833)."""
        said = "its program is the variable $CC, which nothing the job runs is seen to set"
        self.assertEqual(self._run('"$CC" --version')[1], [])
        self.assertEqual(self._run('"$CC" -- --version')[1], [said])

    def test_a_file_sourced_anywhere_may_set_the_program(self) -> None:
        """Inside an `if` too; `cp a .` sources nothing (#825)."""
        said = "its program is the variable $CC, which nothing the job runs is seen to set"
        for script, unknowns in (
            ('if [ -f env.sh ]; then . ./env.sh; fi\n"$CC" a.c', []),
            ('for f in ci/*.sh; do source "$f"; done\n"$CC" a.c', []),
            ('eval "$(conda shell.bash hook)"\n"$CC" a.c', []),
            ('cp a .\n"$CC" a.c', [said]),
            ('eval "skip=1"\n"$CC" a.c', [said]),
        ):
            with self.subTest(script=script):
                self.assertEqual([reason for reason in self._run(script)[1] if "$CC" in reason], unknowns)

    def test_an_array_set_to_what_is_not_known_is_no_unset_one(self) -> None:
        for script in ('cmd=($(which ctest))\n"${cmd[@]}" -j 2', 'cmd=("my prog" -x)\n"${cmd[@]}" -j 2'):
            with self.subTest(script=script):
                commands, unknowns = self._run(script)
                self.assertEqual((commands[-1], unknowns), (("${cmd[@]}", "-j", "2"), []))


class AnywhereTests(unittest.TestCase):
    def test_launchers_run_outside_the_project_but_definitions_are_not_read_there(self) -> None:
        """After `cd` to a variable's directory, launchers still run (#482); a makefile there is not the project's."""
        files = {"Makefile": "test:\n\tpytest\n", **github_job("ubuntu-latest", "cd $BUILD && sudo make test")}
        argvs = [command.argv for command in project_facts(files).of(Command)]
        self.assertIn(("make", "test"), argvs)
        self.assertNotIn(("pytest",), argvs)


class CiEnvironmentTests(unittest.TestCase):
    """What a job's environment holds as its steps run, and what its commands' programs are."""

    def _facts(self, *steps: str) -> Facts:
        return project_facts(github_steps(*steps))

    def test_github_env_is_set_for_the_later_steps(self) -> None:
        facts = self._facts('run: echo "CABAL=cabal -v" >> "$GITHUB_ENV"', "run: $CABAL test")
        [command] = [fact for fact in facts.of(Command) if fact.argv[0] == "$CABAL"]
        self.assertEqual(resolved(command), ("cabal", "-v", "test"))
        self.assertFalse([fact for fact in facts.of(Unknown) if "$CABAL" in fact.subject])

    def test_a_word_that_is_one_variable_splits(self) -> None:
        command = Command(
            origin=Origin(path="ci.yml"),
            job="job",
            argv=("$CC", "-c", "x$Y"),
            line="",
            env={"CC": "gcc -m32", "Y": "a b"},
        )
        self.assertEqual(resolved(command), ("gcc", "-m32", "-c", "xa b"))
        # Resolved once, when the command is made; derived, so not recorded among the facts.
        self.assertIs(resolved(command), command.words)
        self.assertNotIn("words", as_dict(command))

    def test_a_program_the_job_does_not_set_is_unknown(self) -> None:
        facts = self._facts("run: $CABAL v2-test all", "run: ${HOME}/bin/tool")
        [unknown] = facts.of(Unknown)
        self.assertIn("$CABAL", unknown.reason)

    def test_a_variable_in_the_programs_name_is_unknown_but_one_in_its_directory_is_not(self) -> None:
        """`$DIR/$TOOL` and `${PREFIX}ruff` run a program whose name is not seen; `${HOME}/bin/tool` runs `tool`."""
        for line, unknown in (
            ("$DIR/$TOOL --lint .", True),
            ("${PREFIX}ruff check .", True),
            ("$DIR/tool", False),
            ("website/version-${{ inputs.version }}/build.sh", False),
            ('"$0" --again', False),
            ('"$BASH" -c true', False),
            ("$_.Name", False),
            ('{"with": {"approved": "${{ true }}"}}', False),
            ("ghostty-${{ needs.setup.outputs.version }}.zip", False),
            ("$PWD/${{ env.EXE }} --test", True),
        ):
            with self.subTest(line=line):
                self.assertEqual(bool(self._facts(f"run: {line}").of(Unknown)), unknown)

    def test_an_unknown_program_says_which_command_and_variable(self) -> None:
        for line, reason in (
            ("$CABAL test", "its program is the variable $CABAL, which"),
            ("${PREFIX}ruff check .", "its program is named by the variable ${PREFIX}, which"),
        ):
            with self.subTest(line=line):
                [unknown] = self._facts(f"run: {line}").of(Unknown)
                self.assertTrue(unknown.reason.startswith(reason), unknown.reason)
                self.assertEqual(unknown.subject, f"the command {line!r}")

    def test_a_program_that_is_an_expression_not_evaluated_is_unknown(self) -> None:
        """`run: ${{ matrix.runs.test }}` with the matrix computed at run time runs what is not seen."""
        workflow = {
            "jobs": {
                "test": {
                    "runs-on": "ubuntu-latest",
                    "strategy": {"matrix": "${{ fromJSON(needs.generate.outputs.strategy) }}"},
                    "steps": [{"run": "${{ matrix.runs.test }}"}],
                }
            }
        }
        with temp_project({GITHUB_WORKFLOW: json.dumps(workflow)}) as root:
            facts = make_context(root).facts
        [unknown] = [unknown for unknown in facts.of(Unknown) if unknown.hides == "commands"]
        self.assertIn("${{ matrix.runs.test }}", unknown.reason)
        # In a folder, given files: the files tell what it may check.
        workflow["jobs"]["test"]["steps"] = [{"run": "./${{ matrix.runs.test }} a.py"}]
        with temp_project({GITHUB_WORKFLOW: json.dumps(workflow)}) as root:
            [unknown] = [unknown for unknown in make_context(root).facts.of(Unknown) if unknown.hides == "commands"]
        self.assertEqual(unknown.subject, "the command './${{ matrix.runs.test }} a.py'")
        self.assertEqual(unknown.languages, frozenset({"Python"}))

    def test_a_scripts_constant_assignment_is_resolved(self) -> None:
        """A value set once to plain text is substituted: `export PREFIX=""` then `${PREFIX}ruff` runs ruff (httpx)."""
        for script in ('export PREFIX=""\n${PREFIX}ruff check .', "PREFIX=\n${PREFIX}ruff check ."):
            with self.subTest(script=script):
                facts = self._facts(f"run: |\n  {script.replace(chr(10), chr(10) + '  ')}")
                self.assertIn(("ruff", "check", "."), [resolved(command) for command in facts.of(Command)])
                self.assertFalse(facts.of(Unknown))

    def test_a_variable_assigned_twice_or_from_a_command_is_not_resolved(self) -> None:
        """Except a lookup of a program (policy/command_lines.toml's program_lookups), which stands for it."""
        for script, found in (
            ("T=ruff\nT=black\n$T check .", False),
            ("T=$(ruff --print)\n$T check .", False),
            ("T=$(which ruff)\n$T check .", True),
        ):
            with self.subTest(script=script):
                facts = self._facts(f"run: |\n  {script.replace(chr(10), chr(10) + '  ')}")
                ran = [resolved(command) for command in facts.of(Command)]
                self.assertEqual(("ruff", "check", ".") in ran, found)

    def test_scripts_ci_runs_are_held_to_the_same_rule_unless_they_source_others(self) -> None:
        """A repository script's unset program is unknown too; one that sources another file may be set by it."""
        for text, unknown in (('#!/bin/sh\n"$DIR/$TOOL" --lint .\n', True), ("#!/bin/sh\n. ./env.sh\n$CC x\n", False)):
            with self.subTest(text=text):
                files = {"lint.sh": text, "env.sh": "export CC=gcc\n", **github_steps("run: ./lint.sh")}
                with temp_project(files) as root:
                    facts = make_context(root).facts
                self.assertEqual(bool(facts.of(Unknown)), unknown, facts.of(Unknown))

    def test_a_conditional_expression_is_not_a_command(self) -> None:
        """`[[ ... ]]` is a shell keyword: nothing in it runs, so a variable in it is no unknown program."""
        for script in (
            'if [[ "$TOTAL" -eq 0 || "$TOTAL" -eq 1 ]]; then exit 1; fi',
            '[[ -n "$NAME" ]] && echo ok',
            'while [[ "$N" -gt 0 ]]; do echo "$N"; done',
        ):
            with self.subTest(script=script):
                self.assertFalse(self._facts(f"run: {script}").of(Unknown))

    def test_a_loop_header_is_not_a_command(self) -> None:
        """`for x in a b; do …; done` and `case $x in` run no program called `for` or `case`."""
        facts = self._facts(
            "run: for price in 1 2; do total=$((total + price)); done", "run: case $X in a) echo a;; esac"
        )
        self.assertFalse([fact.argv for fact in facts.of(Command) if fact.argv[0] in ("for", "case", "a)")])

    def test_a_program_the_script_sets_is_known(self) -> None:
        for script in ("CC=gcc; $CC -c a.c", "for f in a b; do $f; done", "read -r TOOL; ${TOOL} x"):
            with self.subTest(script=script):
                self.assertFalse(self._facts(f"run: {script}").of(Unknown))
        powershell = github_job("windows-latest", "$tool = 'x'", "$tool --version")
        with temp_project(powershell) as root:
            self.assertFalse(make_context(root).facts.of(Unknown))

    def test_a_variable_carried_to_later_steps_is_set(self) -> None:
        resolvable = self._facts('run: HC=/opt/ghc/bin/ghc-9.8; echo "HC=$HC" >> "$GITHUB_ENV"', "run: $HC --version")
        [command] = [fact for fact in resolvable.of(Command) if fact.argv[0] == "$HC"]
        self.assertEqual(resolved(command), ("/opt/ghc/bin/ghc-9.8", "--version"))
        unresolved = self._facts('run: echo "HC=$(which ghc)" >> "$GITHUB_ENV"', "run: $HC --version")
        self.assertFalse(unresolved.of(Unknown))


class SubstitutionFolderTests(unittest.TestCase):
    """lazygit: `D=$(cd "$D" && pwd)` runs `cd` in a subshell, so the script's next command runs where it was."""

    def test_a_cd_in_a_substitution_does_not_move_the_script(self) -> None:
        files = github_job("ubuntu-latest", 'D=$(cd "$D" && pwd)\ngo test ./...')
        with temp_project(files) as root:
            found = [found.directory for found in make_context(root).facts.of(Command) if found.argv[:1] == ("go",)]
        self.assertEqual(found, [None])
