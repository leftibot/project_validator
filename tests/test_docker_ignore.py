"""Docker's `vcs-ignore` question: the build contexts each Dockerfile is built in, and the `.dockerignore` each lacks
(#690)."""

from __future__ import annotations

import json
import unittest

from project_validator.checks.vcs_ignore import IGNORE_FILE_NAMES, _needing_an_ignore_file
from project_validator.core import Check, Result
from project_validator.ecosystems.docker.ignore import BuildContext
from project_validator.ecosystems.docker.tools import DOCKER_BUILD_CHECKS
from project_validator.facts import Facts, Origin
from project_validator.questions import Answer
from project_validator.questions.docker_ignore import DockerIgnoreAnswer, _built, docker_ignore_answers
from tests.support import command, github_job, make_context, project_facts, temp_project

FROM = "FROM alpine:3.20\n"


def _composed(compose: str, path: str = "deploy/compose.yaml") -> set[tuple[str, str]]:
    found = project_facts({path: compose}).of(BuildContext)
    return {(fact.dockerfile, fact.context) for fact in found}


class ComposeContextTests(unittest.TestCase):
    """The Dockerfile each Compose service builds, in its context (#913)."""

    def test_a_service_s_build_context_and_dockerfile(self) -> None:
        for build, built in (
            ("build: app", {("deploy/app/Dockerfile", "deploy/app")}),
            ("build:\n      context: app\n      dockerfile: x.Dockerfile", {("deploy/app/x.Dockerfile", "deploy/app")}),
            ("build:\n      dockerfile: x.Dockerfile", {("deploy/x.Dockerfile", "deploy")}),
            ("build: {}", {("deploy/Dockerfile", "deploy")}),
        ):
            with self.subTest(build=build):
                self.assertEqual(_composed(f"services:\n  web:\n    {build}\n"), built)

    def test_a_compose_file_by_any_of_its_names(self) -> None:
        compose = "services:\n  web:\n    build: .\n"
        for path, built in (
            ("ci/docker-compose.override.yml", True),
            ("ci/compose.ci.yaml", True),
            ("ci/composer.yaml", False),
        ):
            with self.subTest(path=path):
                self.assertEqual(bool(_composed(compose, path)), built)

    def test_remote_contexts_and_odd_files_build_nothing(self) -> None:
        for compose in (
            "services:\n  web:\n    build: https://github.com/a/b.git\n",
            "services:\n  web:\n    build: git@github.com:a/b.git\n",
            "services:\n  web:\n    image: alpine\n",
            "services: [web]\n",
            "services:\n  web:\n    build: 5\n",
            "[",
        ):
            with self.subTest(compose=compose):
                self.assertEqual(_composed(compose), set())


def _answer(files: dict[str, str]) -> DockerIgnoreAnswer:
    [answer] = docker_ignore_answers("Dockerfile", project_facts(files)).units
    return answer


class AnswerTests(unittest.TestCase):
    def test_the_answers_are_the_language_s(self) -> None:
        for files in ({"main.py": ""}, {"Dockerfile": FROM}):
            with self.subTest(files=files):
                self.assertEqual(docker_ignore_answers("Dockerfile", project_facts(files)).language, "Dockerfile")

    def test_no_dockerfile_cannot_lack_one(self) -> None:
        self.assertEqual(_answer({"main.py": ""}), DockerIgnoreAnswer(language="Dockerfile", answer=Answer.IMPOSSIBLE))

    def test_the_answer_says_whether_any_dockerfile_lacks_one(self) -> None:
        self.assertEqual(
            _answer({"Dockerfile": FROM}),
            DockerIgnoreAnswer(language="Dockerfile", answer=Answer.NO, dockerfiles=(("Dockerfile", "."),)),
        )
        self.assertEqual(
            _answer({"Dockerfile": FROM, ".dockerignore": ".git\n"}),
            DockerIgnoreAnswer(language="Dockerfile", answer=Answer.YES, dockerfiles=(("Dockerfile", ""),)),
        )

    def test_each_context_ci_builds_in_is_asked(self) -> None:
        files = {
            "Dockerfile": FROM,
            "b/.dockerignore": ".git\n",
            **github_job(
                "ubuntu-latest",
                "docker build -f Dockerfile a",
                "docker build -f Dockerfile c",
                "docker build -f Dockerfile b",
            ),
        }
        self.assertEqual(_answer(files).dockerfiles, (("Dockerfile", "a, c"),))


class AsDictTests(unittest.TestCase):
    def test_each_dockerfile_is_listed_with_the_contexts_it_lacks_one_in(self) -> None:
        found = DockerIgnoreAnswer(language="Dockerfile", answer=Answer.NO, dockerfiles=(("Dockerfile", "a, c"),))
        self.assertEqual(
            found.as_dict(),
            {"language": "Dockerfile", "unit": ".", "answer": "no", "dockerfiles": [["Dockerfile", "a, c"]]},
        )


class NeedingAnIgnoreFileTests(unittest.TestCase):
    HINT = "consider adding a .gitignore (or your version control system's equivalent) that ignores build outputs"

    def _run(self, files: dict[str, str]) -> Result:
        # The judgement names what it was given: the project's context.
        judged = Check(name="judged", description="", run=lambda context: Result.passed(type(context).__name__))
        with temp_project(files) as root:
            return _needing_an_ignore_file(judged).run(make_context(root))

    def test_an_ignore_file_or_only_dockerfiles_is_judged(self) -> None:
        for files in ({".gitignore": "build/\n", "main.cpp": ""}, {"Dockerfile": FROM, "Dockerfile.dev": FROM}):
            with self.subTest(files=files):
                self.assertEqual(self._run(files), Result.passed("Context"))

    def test_a_dockerfile_beside_code_with_outputs_needs_an_ignore_file(self) -> None:
        self.assertEqual(
            self._run({"Dockerfile": FROM, "main.cpp": ""}),
            Result.failed(
                f"no version control ignore file found ({IGNORE_FILE_NAMES}); build outputs can be committed by "
                "accident",
                self.HINT,
            ),
        )

    def test_ignore_files_with_no_patterns_are_named(self) -> None:
        for files, named in (
            ({".gitignore": "# x\n"}, ".gitignore holds"),
            ({".gitignore": "#\n", ".hgignore": "#\n"}, ".gitignore, .hgignore hold"),
        ):
            with self.subTest(files=files):
                self.assertEqual(
                    self._run({**files, "main.cpp": ""}),
                    Result.failed(
                        f"{named} no patterns, only comments and blank lines, so it ignores nothing; build outputs "
                        "can be committed by accident",
                        self.HINT,
                    ),
                )


class BuildCommandTests(unittest.TestCase):
    def test_the_dockerfile_and_context_a_build_names(self) -> None:
        prefix = ("docker", "build")
        for words, expected in (
            ((".",), ("Dockerfile", ".")),
            (("./app",), ("app/Dockerfile", "app")),
            (("-f", "d/Dockerfile", "."), ("d/Dockerfile", ".")),
            (("--file", "d/Dockerfile", "."), ("d/Dockerfile", ".")),
            (("--file=d/Dockerfile", "."), ("d/Dockerfile", ".")),
            (("--tag", "x", "--pull", "."), ("Dockerfile", ".")),
            (("--tag=x",), None),
        ):
            with self.subTest(words=words):
                self.assertEqual(_built((*prefix, *words), prefix), expected)


class DevContainerTests(unittest.TestCase):
    def test_a_root_dev_container_configuration_builds_its_dockerfile(self) -> None:
        for path in (".devcontainer.json", ".devcontainer/devcontainer.json"):
            with self.subTest(path=path):
                configuration = json.dumps({"build": {"dockerfile": "Dockerfile"}})
                [found] = project_facts({path: configuration}).of(BuildContext)
                directory = path.rpartition("/")[0] or "."
                expected = f"{directory}/Dockerfile" if directory != "." else "Dockerfile"
                self.assertEqual(found, BuildContext(origin=Origin(path=path), dockerfile=expected, context=directory))


class BuildChecksTests(unittest.TestCase):
    def test_only_docker_s_builds_have_build_checks(self) -> None:
        for line, checks in (
            ("docker build --check .", True),
            ("docker image build --check .", True),
            ("podman build --check .", False),
        ):
            with self.subTest(line=line):
                self.assertEqual(DOCKER_BUILD_CHECKS.claims(command(line), Facts([])) is not None, checks)
