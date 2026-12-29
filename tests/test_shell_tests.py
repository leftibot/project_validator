"""A branch whose simple test the job settles runs, or not, as the test says (ground-truth rule, 2026-12-07; lazygit:
`go test -cover` sits in `if [ -n "$LAZYGIT_GOCOVERDIR" ]`, which CI never sets)."""

from __future__ import annotations

import json
import unittest

from emptyproof.checks.coverage import coverage
from emptyproof.core import Options, Status
from emptyproof.facts import Command
from emptyproof.facts.expansion import runner_values
from emptyproof.facts.jobs import Job
from emptyproof.facts.shell import ShellCommand, split_script
from tests.support import GITHUB_WORKFLOW, ci_jobs, facts_with_steps, make_context, temp_project

_GO = {
    "go.mod": "module example.com/a\n\ngo 1.22\n",
    "a.go": "package a\n\nfunc One() int { return 1 }\n",
    "a_test.go": 'package a\n\nimport "testing"\n\nfunc TestOne(t *testing.T) { if One() != 1 { t.Fatal() } }\n',
}
_COVER = "go test -cover ./..."


def _judged(
    script: str,
    env: dict[str, str] | None = None,
    *,
    container: bool = False,
    runs_on: object = "ubuntu-latest",
    step_shell: str | None = None,
    files: dict[str, str] | None = None,
    allow_unknown: bool = False,
) -> tuple[Status, str]:
    """What `coverage` says of the Go code. The message tells the two test commands apart: without a threshold both
    fail."""
    job: dict[str, object] = {
        "runs-on": runs_on,
        "steps": [{"run": script, **({"shell": step_shell} if step_shell else {})}],
    }
    if env:
        job["env"] = env
    if container:
        job["container"] = "golang:1.22"
    with temp_project({**_GO, **(files or {}), GITHUB_WORKFLOW: json.dumps({"jobs": {"build": job}})}) as root:
        result = coverage.run(make_context(root, Options(allow_unknown=allow_unknown)))
    return next((place.result.status, place.result.message) for place in result.places if place.ecosystem == "Go")


def _branch(test: str, then: str = _COVER, otherwise: str = "go test ./...") -> str:
    return f"if {test}; then\n  {then}\nelse\n  {otherwise}\nfi"


class HelperTests(unittest.TestCase):
    def test_the_two_test_commands_are_judged_differently(self) -> None:
        """Every test here compares the two: were they judged alike, none would test anything."""
        self.assertEqual(
            _judged(_COVER)[1],
            "statement coverage is reported with go test -cover, but no threshold fails CI when it falls",
        )
        self.assertEqual(_judged("go test ./...")[1], "no statement coverage measurement found in what CI runs")


class SettledTests(unittest.TestCase):
    def test_a_variable_the_job_never_sets_rules_out_its_n_branch(self) -> None:
        self.assertEqual(_judged("go test ./..."), _judged(_branch('[ -n "$GOCOVERDIR" ]')))
        self.assertEqual(_judged(_COVER), _judged(_branch('[ -z "$GOCOVERDIR" ]')))
        self.assertEqual(_judged("go test ./..."), _judged(_branch('[ "$GOCOVERDIR" ]')))

    def test_the_job_s_value_settles_it(self) -> None:
        script = _branch('[ -n "$GOCOVERDIR" ]', then="go test ./...", otherwise=_COVER)
        self.assertEqual(_judged("go test ./..."), _judged(script, {"GOCOVERDIR": "out"}))

    def test_comparisons_against_literals(self) -> None:
        self.assertEqual(_judged(_COVER), _judged(_branch("[[ $MODE == cover ]]"), {"MODE": "cover"}))
        self.assertEqual(_judged("go test ./..."), _judged(_branch('test "$MODE" = cover'), {"MODE": "plain"}))
        self.assertEqual(_judged(_COVER), _judged(_branch('[ "$MODE" != cover ]'), {"MODE": "plain"}))
        self.assertEqual(_judged("go test ./..."), _judged(_branch('! [ -z "$UNSET" ]')))

    def test_elif_and_else_follow_the_earlier_tests(self) -> None:
        script = (
            f'if [ -n "$UNSET" ]; then\n  {_COVER}\nelif [ -z "$UNSET" ]; then\n  go test ./...\nelse\n  {_COVER}\nfi'
        )
        self.assertEqual(_judged("go test ./..."), _judged(script))

    def test_the_value_where_the_test_is(self) -> None:
        lazygit = (
            'if [ -n "$COVERDIR" ]; then\n  COVERDIR=$(pwd)\n  export COVERDIR\n  '
            + _COVER
            + "\nelse\n  go test ./...\nfi"
        )
        self.assertEqual(_judged("go test ./..."), _judged(lazygit))
        earlier = "MODE=plain\n" + _branch('[ "$MODE" = cover ]')
        self.assertEqual(_judged("go test ./..."), _judged(earlier))


def _matrix_jobs(step: str) -> tuple[Job, ...]:
    """The jobs of a C project whose bash `step` runs on a matrix of Linux, macOS and Windows runners."""
    job = {
        "runs-on": "${{ matrix.os }}",
        "strategy": {"matrix": {"os": ["ubuntu-24.04", "macos-15", "windows-2022"]}},
        "defaults": {"run": {"shell": "bash"}},
        "steps": [{"uses": "actions/checkout@v4"}, {"run": step}],
    }
    cmake = "cmake_minimum_required(VERSION 3.20)\nproject(app C)\nadd_executable(app main.c)\n"
    files = {"CMakeLists.txt": cmake, "main.c": "int main(void) { return 0; }\n"}
    return ci_jobs({**files, GITHUB_WORKFLOW: json.dumps({"on": "pull_request", "jobs": {"build": job}})})


def _ran(script: str) -> list[str]:
    """The commands a job's step `script` runs, each as written, without its tests."""
    found = facts_with_steps(_GO, script)
    return [" ".join(command.argv) for command in found.of(Command) if command.argv[0] != "["]


class SubstitutionTests(unittest.TestCase):
    """A substitution's commands run where the command they are part of runs (upstream #776: EnergyPlus and OpenStudio
    name each OS's compiler in `COMPILER="clang-$(clang -dumpversion | cut -d'.' -f 1)"`)."""

    def test_one_in_a_branch_the_test_rules_out_is_not_read(self) -> None:
        for body in (
            "X=$(vswhere -latest)",
            'X="msvc-$(vswhere -latest)"',
            'echo "$(vswhere -latest)"',
            'X="clang-$(clang -dumpversion | cut -d. -f1)"',
            "X=$(clang -dumpversion) Y=$(cut -d. -f1)",
            "brew install ccache\n  X=$(vswhere -latest)\n  brew update",
        ):
            with self.subTest(body=body):
                self.assertEqual(_ran(f'if [ -n "$NEVER_SET" ]; then\n  {body}\nfi\necho end'), ["echo end"])

    def test_one_in_the_branch_that_runs_is_read(self) -> None:
        script = (
            'if [ -z "$NEVER_SET" ]; then\n  X="clang-$(clang -dumpversion | cut -d. -f1)"\nelse\n  Y=$(vswhere)\nfi'
        )
        self.assertEqual(_ran(script), ["clang -dumpversion", "cut -d. -f1"])

    def test_one_in_a_branch_nothing_settles_is_read(self) -> None:
        script = 'if [ -f a ]; then\n  X=$(vswhere -latest)\nelse\n  echo "$(clang -dumpversion)"\nfi'
        self.assertEqual(_ran(script), ["vswhere -latest", "clang -dumpversion", "echo $(clang -dumpversion)"])

    def test_one_inside_another_follows_the_outer_command(self) -> None:
        script = 'if [ -n "$NEVER_SET" ]; then\n  X=$(dirname "$(which clang)")\nfi\nY=$(dirname "$(which gcc)")'
        self.assertEqual(_ran(script), ["which gcc", "dirname $(which gcc)"])

    def test_its_commands_are_a_substitution_s_under_the_outer_command_s_test(self) -> None:
        script = 'if [ -n "$A" ]; then\n  X="clang-$(clang -dumpversion | cut -d. -f1)"\n  echo "$(uname -s)"\nfi'
        found = [command for command in split_script(script) if isinstance(command, ShellCommand)]
        self.assertEqual(
            [(command.argv[0], command.nested, [guard[:2] for guard in command.guards]) for command in found[1:]],
            [
                ("clang", True, [(("-n", "$A"), True)]),
                # The last command of a lone assignment stands in for it.
                ("cut", False, [(("-n", "$A"), True)]),
                ("uname", True, [(("-n", "$A"), True)]),
                ("echo", False, [(("-n", "$A"), True)]),
            ],
        )

    def test_one_that_is_part_of_no_command_is_read(self) -> None:
        """A loop's list and a `case` word are no command's: nothing is known to rule them out."""
        self.assertEqual(_ran("for f in $(ls src); do\n  echo $f\ndone"), ["ls src", "echo $f"])
        self.assertEqual(_ran('case "$(uname -s)" in\n  Linux) echo linux ;;\nesac'), ["uname -s", "echo linux"])

    def test_a_branch_inside_one_keeps_its_own_test(self) -> None:
        script = 'X=$(if [ -n "$NEVER_SET" ]; then clang -dumpversion; else gcc -dumpversion; fi)'
        self.assertEqual(_ran(script), ["gcc -dumpversion"])

    def test_each_os_names_its_compiler_in_a_substitution(self) -> None:
        """The setup action of both projects."""
        step = (
            'if [ "$RUNNER_OS" == "Linux" ]; then\n  COMPILER="gcc-$(gcc -dumpversion)"\n'
            'elif [ "$RUNNER_OS" == "Windows" ]; then\n  COMPILER="msvc-$(vswhere -latest -property x)"\n'
            'elif [ "$RUNNER_OS" == "macOS" ]; then\n  COMPILER="clang-$(clang -dumpversion | cut -d. -f 1)"\nfi\n'
            "cmake -B build && cmake --build build"
        )
        jobs = _matrix_jobs(step)
        self.assertEqual(
            {job.os: sorted(job.compilers) for job in jobs}, {"linux": ["gcc"], "macos": ["clang"], "windows": ["msvc"]}
        )


_PLAIN = "go test ./..."


class RunnerOsTests(unittest.TestCase):
    """`RUNNER_OS` holds the name of the OS the job's runner settles (upstream #766: OpenStudio's jobs name a compiler
    in another OS's branch)."""

    def test_a_test_on_the_runner_s_os_settles_by_the_job_s_runner(self) -> None:
        cover, plain = _judged(_COVER), _judged(_PLAIN)
        for runs_on, name, other in (
            ("ubuntu-24.04", "Linux", "macOS"),
            ("macos-15", "macOS", "Windows"),
            (["self-hosted", "linux"], "Linux", "macOS"),
        ):
            with self.subTest(runs_on=runs_on):
                self.assertEqual(cover, _judged(_branch(f'[ "$RUNNER_OS" == "{name}" ]'), runs_on=runs_on))
                self.assertEqual(plain, _judged(_branch(f'[ "$RUNNER_OS" == "{other}" ]'), runs_on=runs_on))
                self.assertEqual(plain, _judged(_branch(f'[[ "$RUNNER_OS" != "{name}" ]]'), runs_on=runs_on))

    def test_windows_settles_it_too(self) -> None:
        script = _branch('[ "$RUNNER_OS" == "Windows" ]')
        self.assertEqual(_judged(_COVER), _judged(script, runs_on="windows-2022", step_shell="bash"))
        self.assertEqual(_judged(_PLAIN), _judged(script, runs_on="ubuntu-24.04", step_shell="bash"))

    def test_a_script_the_step_runs_reads_it_the_same(self) -> None:
        files = {"ci/test.sh": "#!/bin/bash\nset -e\n" + _branch('[ "$RUNNER_OS" == "macOS" ]') + "\n"}
        self.assertEqual(_judged(_COVER), _judged("./ci/test.sh", runs_on="macos-15", files=files))
        self.assertEqual(_judged(_PLAIN), _judged("./ci/test.sh", runs_on="ubuntu-24.04", files=files))

    def test_a_script_a_script_runs_reads_it_too(self) -> None:
        files = {
            "ci/all.sh": "#!/bin/bash\nset -e\n./ci/test.sh\n",
            "ci/test.sh": "#!/bin/bash\nset -e\n" + _branch('[ "$RUNNER_OS" == "macOS" ]') + "\n",
        }
        self.assertEqual(_judged(_COVER), _judged("./ci/all.sh", runs_on="macos-15", files=files))
        self.assertEqual(_judged(_PLAIN), _judged("./ci/all.sh", runs_on="ubuntu-24.04", files=files))

    def test_a_runner_whose_os_is_not_known_settles_nothing(self) -> None:
        script = _branch('[ "$RUNNER_OS" == "macOS" ]', then=_PLAIN, otherwise=_COVER)
        other = _branch('[ "$RUNNER_OS" == "macOS" ]')
        for runs_on in ("${{ inputs.runner }}", "self-hosted", ["self-hosted", "gpu"]):
            with self.subTest(runs_on=runs_on):
                self.assertEqual(_judged(_COVER), _judged(script, runs_on=runs_on))
                self.assertEqual(_judged(_COVER), _judged(other, runs_on=runs_on))

    def test_the_job_s_own_value_comes_first(self) -> None:
        script = _branch('[ "$RUNNER_OS" == "macOS" ]')
        self.assertEqual(_judged(_COVER), _judged(script, {"RUNNER_OS": "macOS"}, runs_on="ubuntu-24.04"))

    def test_a_script_that_sets_it_keeps_its_own_value(self) -> None:
        found = facts_with_steps(_GO, "RUNNER_OS=Plan9\n" + _branch('[ "$RUNNER_OS" == "Plan9" ]'))
        tests = [command for command in found.all if isinstance(command, Command) and command.argv[:1] == ("go",)]
        self.assertEqual(
            [(command.argv, dict(command.env)) for command in tests],
            [(("go", "test", "-cover", "./..."), {"RUNNER_OS": "Plan9"})],
        )

    def test_the_name_is_the_provider_s_for_the_job_s_os(self) -> None:
        self.assertEqual(runner_values("GitHub Actions", "linux"), {"RUNNER_OS": "Linux"})
        self.assertEqual(runner_values("GitHub Actions", "macos"), {"RUNNER_OS": "macOS"})
        self.assertEqual(runner_values("GitHub Actions", "windows"), {"RUNNER_OS": "Windows"})
        self.assertEqual(runner_values("GitHub Actions", "unknown"), {})
        self.assertEqual(runner_values("GitLab CI", "linux"), {})
        self.assertEqual(runner_values("No such CI", "linux"), {})

    def test_each_os_of_a_matrix_gets_its_own_branch(self) -> None:
        """The issue's shape: the compiler one OS's branch names is that OS's alone."""
        step = (
            'if [ "$RUNNER_OS" == "macOS" ]; then\n  export CC=clang\nelif [ "$RUNNER_OS" == "Windows" ]; then\n'
            "  MSVC_DIR=$(vswhere -latest -property installationPath)\nfi\ncmake -B build && cmake --build build"
        )
        jobs = _matrix_jobs(step)
        self.assertEqual(
            {job.os: (sorted(job.compilers), job.default_compiler) for job in jobs},
            {"linux": (["gcc"], True), "macos": (["clang"], False), "windows": (["msvc"], True)},
        )

    def test_the_commands_environment_is_what_the_job_and_script_set(self) -> None:
        """The runner's value settles tests; it is no variable the job sets."""
        found = facts_with_steps(_GO, "MODE=fast\n" + _branch('[ "$RUNNER_OS" == "Linux" ]'))
        tests = [command for command in found.all if isinstance(command, Command) and command.argv[:1] == ("go",)]
        self.assertEqual(
            [(command.argv, dict(command.env)) for command in tests],
            [(("go", "test", "-cover", "./..."), {"MODE": "fast"})],
        )


class EitherBranchTests(unittest.TestCase):
    """What is not settled leaves either branch possible: the coverage branch may run."""

    def test_runner_variables_and_unknown_tests(self) -> None:
        cover = _judged(_COVER)
        self.assertEqual(cover, _judged(_branch('[ -z "$CI" ]', then="go test ./...", otherwise=_COVER)))
        self.assertEqual(cover, _judged(_branch('[ "$GITHUB_EVENT_NAME" = push ]')))
        self.assertEqual(cover, _judged(_branch("[ -f go.sum ]")))
        self.assertEqual(cover, _judged(_branch("[[ $MODE == c* ]]"), {"MODE": "plain"}))
        self.assertEqual(cover, _judged(_branch('[ -n "$GOCOVERDIR" ]'), container=True))

    def test_a_branch_in_a_function_runs_where_it_is_called(self) -> None:
        """#804: nothing calls it, so it runs nothing; called, its tests settle by what is set at the call."""
        script = "f() {\n" + _branch('[ -n "$GOCOVERDIR" ]') + "\n}"
        self.assertEqual(_judged(script), _judged("true"))
        self.assertEqual(_judged(script + "\nf", {"GOCOVERDIR": "x"}), _judged(_COVER))
        self.assertEqual(_judged(script + "\nf"), _judged("go test ./..."))

    def test_eval_may_set_any(self) -> None:
        script = 'eval "$(./env.sh)"\n' + _branch('[ -n "$GOCOVERDIR" ]')
        # What eval runs is not read, so both are unknown unless allowed (docs/rules.md section 1, rule 2).
        self.assertEqual(_judged(_COVER, allow_unknown=True), _judged(script, allow_unknown=True))
        self.assertEqual(_judged(script)[0], Status.UNKNOWN)

    def test_a_variable_the_script_sets(self) -> None:
        script = "GOCOVERDIR=$(mktemp -d)\n" + _branch('[ -n "$GOCOVERDIR" ]')
        self.assertEqual(_judged(_COVER), _judged(script))


class ArgumentDefaultsTests(unittest.TestCase):
    """go-github's script/test.sh: `if [ "$#" = "0" ]; then set -- <defaults>; fi`, then `go test "$@"`."""

    _SCRIPT = '#!/bin/sh\nif [ "$#" = "0" ]; then\n  set -- -race ./...\nfi\ngo test "$@"\n'

    def _argv(self, step: str, script: str = _SCRIPT) -> list[tuple[str, ...]]:
        found = facts_with_steps({"script/t.sh": script, **_GO}, step)
        return [
            command.argv for command in found.all if isinstance(command, Command) and command.argv[:2] == ("go", "test")
        ]

    def test_the_arguments_given_skip_the_defaults(self) -> None:
        self.assertEqual(self._argv("script/t.sh -cover ./..."), [("go", "test", "-cover", "./...")])

    def test_no_arguments_take_the_defaults(self) -> None:
        self.assertEqual(self._argv("script/t.sh"), [("go", "test", "-race", "./...")])

    def test_set_with_a_variable_leaves_them_unknown(self) -> None:
        self.assertEqual(self._argv("script/t.sh", '#!/bin/sh\nset -- "$X" a\ngo test "$@"\n'), [("go", "test", "$@")])


if __name__ == "__main__":
    unittest.main()
