"""CodeQL's autobuild is read as the build its documented order picks, for the compiled languages its job analyses
(upstream #747); it builds nothing for interpreted languages."""

from __future__ import annotations

import json
import unittest
from collections.abc import Callable, Mapping

from emptyproof.facts import ActionStep, Command, Origin, Unknown
from emptyproof.facts.expansion import Action, UnreadableInput, action_commands
from emptyproof.facts.shell_syntax import ShellSyntaxError
from tests.support import GITHUB_WORKFLOW, github_steps, project_facts

STEPS = (
    "uses: github/codeql-action/init@v3",
    "uses: github/codeql-action/autobuild@v3",
    "uses: github/codeql-action/analyze@v3",
)


def _found(files: dict[str, str]) -> tuple[set[tuple[str, ...]], list[Unknown]]:
    facts = project_facts({**github_steps(*STEPS), **files})
    autobuild = [unknown for unknown in facts.of(Unknown) if "autobuild" in unknown.subject]
    return {command.argv for command in facts.of(Command)}, autobuild


def _naming(languages: str, matrix: list[str] | None = None) -> dict[str, str]:
    """A workflow whose CodeQL `init` step names `languages`, in a job with `matrix` as its `language` values."""
    init = {"uses": "github/codeql-action/init@v3", "with": {"languages": languages}}
    steps = [init, *({"uses": step.removeprefix("uses: ")} for step in STEPS[1:])]
    job: dict[str, object] = {"runs-on": "ubuntu-latest", "steps": steps}
    if matrix is not None:
        job["strategy"] = {"matrix": {"language": matrix}}
    return {GITHUB_WORKFLOW: json.dumps({"jobs": {"build": job}})}


# compiler-explorer: a TypeScript project with C examples, whose makefile runs its tests.
MIXED = {"Makefile": "all:\n\tnpm test\n", "app.ts": "export const one = 1;\n", "x.c": "", "pom.xml": "<project/>\n"}
MAKE, MAVEN, DOTNET = ("make",), ("mvn", "clean", "package", "-DskipTests"), ("dotnet", "build")
AUTOBUILD = "codeql-autobuild"


class AutobuildTests(unittest.TestCase):
    def test_it_runs_the_first_build_of_the_documented_order(self) -> None:
        cases = {
            "redis: make": ({"Makefile": "all:\n\tcc -c x.c\n", "x.c": ""}, ("make",)),
            "CMake": ({"CMakeLists.txt": "project(p C)\n", "x.c": ""}, ("cmake", "-S", ".", "-B", "_codeql_build")),
            "a build script wins": (
                {"build.sh": "#!/bin/sh\nmake\n", "Makefile": "all:\n", "x.c": ""},
                ("./build.sh",),
            ),
            "Maven": ({"pom.xml": "<project/>\n", "App.java": ""}, MAVEN),
        }
        for name, (files, expected) in cases.items():
            with self.subTest(name):
                argvs, unknowns = _found(files)
                self.assertIn(expected, argvs)
                self.assertEqual(unknowns, [])

    def test_it_builds_nothing_for_interpreted_languages(self) -> None:
        """celery, rich: a Python project's autobuild runs nothing and hides nothing."""
        argvs, unknowns = _found({"pyproject.toml": "[project]\nname = 'app'\n", "app.py": ""})
        self.assertFalse([argv for argv in argvs if argv and argv[0] in ("make", "cmake", "mvn", "dotnet")])
        self.assertEqual(unknowns, [])

    def test_it_builds_only_the_compiled_languages_its_init_step_names(self) -> None:
        cases = {
            "javascript": set(),
            "python": set(),
            "cpp": {MAKE},
            "C-CPP": {MAKE},
            "java-kotlin": {MAVEN},
            "javascript, java ,cpp": {MAKE, MAVEN},
            "no-such-language": set(),
        }
        for languages, expected in cases.items():
            with self.subTest(languages=languages):
                argvs, unknowns = _found({**MIXED, **_naming(languages)})
                self.assertEqual(argvs & {MAKE, MAVEN, DOTNET}, expected)
                self.assertEqual(unknowns, [])
        self.assertEqual(_found({**MIXED, "app.sln": "", **_naming("csharp")})[0] & {MAKE, MAVEN, DOTNET}, {DOTNET})

    def test_a_compiled_language_with_no_build_at_the_root_leaves_its_build_unknown(self) -> None:
        """The rule (section 6): none matching is unknown, in that language (upstream #754)."""
        why = "what it builds is not known: none of the builds CodeQL looks for is at the root ({})"
        c_builds = "build, build.sh, configure, CMakeLists.txt, Makefile, GNUmakefile, makefile"
        nested = {"src/Makefile": "all:\n\tcc -c x.c\n", "src/x.c": "", "App.java": "", "pom.xml": "<project/>\n"}
        argvs, unknowns = _found(nested)
        self.assertEqual(argvs & {MAKE, MAVEN}, {MAVEN})
        said = [(unknown.subject, unknown.reason, unknown.languages, unknown.hides) for unknown in unknowns]
        self.assertEqual(said, [("CodeQL's autobuild", why.format(c_builds), frozenset({"C"}), "commands")])
        # Of the family's languages, those the job analyses.
        _, [named] = _found({**nested, **_naming("cpp")})
        self.assertEqual(named.languages, frozenset({"C", "C++"}))
        argvs, [csharp] = _found({**MIXED, "src/app.sln": "", **_naming("csharp, cpp")})
        self.assertEqual(argvs & {MAKE, MAVEN, DOTNET}, {MAKE})
        self.assertEqual(
            (csharp.reason, csharp.languages), (why.format("*.sln, *.csproj, build.sh"), frozenset({"C#"}))
        )

    def test_it_looks_for_the_build_where_the_step_runs(self) -> None:
        """The action's `working-directory` input: the folder autobuild runs in."""
        steps = [{"uses": "github/codeql-action/autobuild@v3", "with": {"working-directory": "src"}}]
        workflow = {GITHUB_WORKFLOW: json.dumps({"jobs": {"build": {"runs-on": "ubuntu-latest", "steps": steps}}})}
        nested = {"src/Makefile": "all:\n\tcc -c x.c\n", "src/x.c": "", "src/deep/pom.xml": "", "src/App.java": ""}
        facts = project_facts({**nested, **workflow})
        self.assertEqual([command.directory for command in facts.of(Command) if command.argv == MAKE], ["src"])
        [java] = [unknown for unknown in facts.of(Unknown) if "autobuild" in unknown.subject]
        builds = "gradlew, build.gradle, build.gradle.kts, pom.xml, build.xml"
        why = f"what it builds is not known: none of the builds CodeQL looks for is in src/ ({builds})"
        self.assertEqual((java.reason, java.languages), (why, frozenset({"Java"})))
        # A build at the root is not the one it finds there.
        argvs = {command.argv for command in project_facts({**nested, **workflow, "pom.xml": ""}).of(Command)}
        self.assertNotIn(MAVEN, argvs)

    def test_two_families_with_the_same_build_run_it_once(self) -> None:
        files = {"Makefile": "all:\n\tgo build\n", "x.c": "", "main.go": "package main\n"}
        facts = project_facts({**github_steps(*STEPS), **files})
        self.assertEqual([command.argv for command in facts.of(Command)].count(MAKE), 1)

    def test_a_matrix_gives_each_job_its_language(self) -> None:
        facts = project_facts({**MIXED, **_naming("${{ matrix.language }}", ["javascript", "cpp"])})
        ran = {(command.job.rpartition(":")[2], command.argv) for command in facts.of(Command)}
        self.assertLessEqual({("build[0]", (AUTOBUILD, "javascript")), ("build[1]", (AUTOBUILD, "cpp"))}, ran)
        self.assertEqual({job for job, argv in ran if argv == MAKE}, {"build[1]"})
        self.assertFalse([unknown for unknown in facts.of(Unknown) if "autobuild" in unknown.subject])

    def test_with_no_language_named_it_builds_those_the_project_has(self) -> None:
        typescript = {"Makefile": "all:\n\tnpm test\n", "app.ts": "export const one = 1;\n"}
        for name, files in {"none named": github_steps(*STEPS), "a blank name": _naming(" , ")}.items():
            with self.subTest(name):
                self.assertNotIn(MAKE, _found({**typescript, **files})[0])
                self.assertEqual(_found({**MIXED, **files})[0] & {MAKE, MAVEN}, {MAKE})
        self.assertIn(MAKE, _found({**typescript, "x.c": "", **github_steps(*STEPS[1:])})[0])

    def test_the_names_are_those_of_its_own_job_s_last_init_step_before_it(self) -> None:
        def init(languages: str) -> dict[str, object]:
            return {"uses": "github/codeql-action/init@v3", "with": {"languages": languages}}

        autobuild: dict[str, object] = {"uses": "github/codeql-action/autobuild@v3"}
        cases: dict[str, tuple[dict[str, list[dict[str, object]]], set[tuple[str, ...]]]] = {
            "the last before it": ({"build": [init("cpp"), init("java"), autobuild]}, {MAVEN}),
            "not one after it": ({"build": [init("java"), autobuild, init("cpp")]}, {MAVEN}),
            "not another job's": ({"first": [init("java")], "second": [autobuild]}, {MAKE}),
        }
        for name, (jobs, expected) in cases.items():
            with self.subTest(name):
                workflow = {"jobs": {job: {"runs-on": "ubuntu-latest", "steps": steps} for job, steps in jobs.items()}}
                files = {**MIXED, GITHUB_WORKFLOW: json.dumps(workflow)}
                self.assertEqual(_found(files)[0] & {MAKE, MAVEN}, expected)

    def test_a_language_an_expression_names_leaves_the_build_unknown(self) -> None:
        argvs, unknowns = _found({**MIXED, **_naming("${{ inputs.language }}, cpp")})
        self.assertFalse(argvs & {MAKE, MAVEN})
        [unknown] = unknowns
        reason = "which languages it builds is not known: its init step names `languages: ${{ inputs.language }}, cpp`"
        self.assertEqual((unknown.subject, unknown.reason, unknown.hides), ("CodeQL's autobuild", reason, "commands"))


if __name__ == "__main__":
    unittest.main()


class PlaceTests(unittest.TestCase):
    """What the autobuild gives is at its step."""

    STEP = ("jobs", "build", "steps", 1)

    def test_the_build_it_runs(self) -> None:
        facts = project_facts({**github_steps(*STEPS), "a.c": "int x;\n", "Makefile": "all:\n\tcc a.c\n"})
        [make] = [command for command in facts.of(Command) if command.argv == ("make",)]
        self.assertEqual((make.origin.at, [via.at for via in make.via]), (self.STEP, [self.STEP]))

    def test_what_it_cannot_tell(self) -> None:
        """No build it looks for is there; its languages are an expression no matrix settles."""
        for name, files in {"no build": {}, "languages": _naming("${{ inputs.languages }}")}.items():
            with self.subTest(name):
                _, [unknown] = _found({"a.c": "int x;\n", **files})
                self.assertEqual(unknown.origin.at, self.STEP)


def _unreadable(inputs: Mapping[str, str]) -> list[tuple[str, ...]]:
    raise UnreadableInput(f"its filter {inputs['filter']!r} is no regular expression")


def _unsplit(inputs: Mapping[str, str]) -> list[tuple[str, ...]]:
    raise ShellSyntaxError(f"no closing quote in {inputs['filter']!r}")


def _lint(inputs: Mapping[str, str]) -> list[tuple[str, ...]]:
    return [("lint", inputs["filter"])]


class UnreadActionTests(unittest.TestCase):
    """An action whose inputs it cannot read: asked of actions made here."""

    ORIGIN = Origin(path="ci.yml", at=("steps", 0))

    def _found(self, runs: Callable[[Mapping[str, str]], list[tuple[str, ...]]]) -> list[tuple[type, object]]:
        """What a step of two actions of one name gives, the first with `runs`: each fact's type and what it says."""
        step = ActionStep(origin=self.ORIGIN, job="a", uses="Acme/Lint@v1", inputs={"filter": "("})
        actions = [Action(name="acme/lint", runs=runs), Action(name="acme/lint", runs=_lint)]
        found = action_commands(step, actions)
        return [(type(fact), fact.argv if isinstance(fact, Command) else fact) for fact in found]

    def test_it_hides_its_commands_for_the_reason_it_gives(self) -> None:
        unknown = Unknown(
            origin=self.ORIGIN,
            subject="the action Acme/Lint@v1",
            reason="its filter '(' is no regular expression",
            hides="commands",
        )
        self.assertEqual(self._found(_unreadable)[0], (Unknown, unknown))

    def test_inputs_that_do_not_split_into_words_say_so(self) -> None:
        [(_, unknown), _] = self._found(_unsplit)
        self.assertEqual(
            getattr(unknown, "reason", None), "its inputs do not split into words: no closing quote in '('"
        )

    def test_another_action_of_its_name_is_still_read(self) -> None:
        self.assertEqual(self._found(_unreadable)[1], (Command, ("lint", "(")))
