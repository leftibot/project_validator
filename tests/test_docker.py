"""The Docker profile: Dockerfiles, their parser, hadolint, misconfiguration scanners and image auditors."""

from __future__ import annotations

import unittest
from dataclasses import replace

from project_validator.checks.compiler_warnings import compiler_warnings
from project_validator.checks.data_wellformed import data_wellformed
from project_validator.checks.dependency_audit import dependency_audit
from project_validator.checks.security_scanning import security_scanning
from project_validator.checks.static_analysis import static_analysis
from project_validator.checks.tests_run import tests_run
from project_validator.checks.vcs_ignore import vcs_ignore
from project_validator.checks.warnings_as_errors import warnings_as_errors
from project_validator.core import Detail, Result, Status
from project_validator.ecosystems import claim_conflicts
from project_validator.ecosystems.docker import DOCKER
from project_validator.ecosystems.docker.dockerfile import DOCKERFILE_PARSER, Flag, Heredoc, Instruction, instructions
from project_validator.ecosystems.docker.files import dockerfiles
from project_validator.ecosystems.docker.strict import lacking
from project_validator.ecosystems.docker.testing import DEVCONTAINERS_CI
from project_validator.ecosystems.model import Ecosystem
from project_validator.facts.tools import ABOVE_THRESHOLD
from project_validator.facts.wellformed import ParseError
from project_validator.parsing import Span
from project_validator.policy.docker_ignore import HINT as DOCKER_IGNORE_HINT
from project_validator.questions.docker_ignore import docker_ignore_answers
from tests.support import (
    LayoutTestCase,
    ci,
    github_action,
    make_context,
    temp_project,
    uses,
    workflow_steps,
)

LAYOUT = "Dockerfile"
_RUNS_IT = (
    "container-structure-test test --image <image> --config <tests.yaml>, dgoss run <image> or devcontainers/ci with "
    "runCmd (or devcontainer exec)"
)
FROM = "FROM alpine:3.20\n"
DOCKERFILE = """\
# syntax=docker/dockerfile:1
# The base image.
FROM nginx:1.27-alpine AS serve

COPY site/ /usr/share/nginx/html/
RUN apk add --no-cache \\
    # a comment inside the continuation
    curl \\
    wget
RUN <<EOF
set -eu
chown -R nginx:nginx /usr/share/nginx/html
EOF
USER nginx
expose 8080
"""


def _problem(text: str) -> tuple[str, int | None]:
    try:
        DOCKERFILE_PARSER.parse("Dockerfile", text.encode())
    except ParseError as error:
        return error.message, error.line
    return "", None


class RecognitionTests(unittest.TestCase):
    def test_the_project_s_own_dockerfiles_are_listed(self) -> None:
        files = {
            "Dockerfile": FROM,
            ".devcontainer/Dockerfile": FROM,
            "third_party/lib/Dockerfile": FROM,
            "compose.yaml": "services: {}\n",
            "main.py": "",
        }
        with temp_project(files) as root:
            found = sorted(dockerfiles(make_context(root)))
        self.assertEqual(found, [".devcontainer/Dockerfile", "Dockerfile"])

    def test_dockerfiles_by_name_and_by_suffix_are_the_format(self) -> None:
        files = {
            "Dockerfile": FROM,
            "deploy/Containerfile": FROM,
            "Dockerfile.dev": FROM,
            "build/app.Dockerfile": FROM,
            # A different base name: on a case-insensitive file system, app.dockerfile would be the file above.
            "build/web.dockerfile": FROM,
            "compose.yaml": "services: {}\n",
        }
        with temp_project(files) as root:
            structure = make_context(root).structure
        self.assertEqual((structure.languages, structure.formats), (frozenset(), frozenset({"Dockerfile", "YAML"})))
        signals = (
            ".Dockerfile files",
            ".dockerfile files",
            "Containerfile files",
            "Dockerfile files",
            "Dockerfile.* files",
        )
        self.assertEqual(structure.recognised_by["Docker"], signals)
        self.assertEqual(structure.unrecognised_suffixes, ())
        self.assertEqual((DOCKER.kind, DOCKER.toolchain, DOCKER.build_systems), ("format", None, ()))

    def test_ci_usage(self) -> None:
        used = ("docker build -t app .", "docker buildx build .", "podman build .", "hadolint Dockerfile")
        for text in (*used, "uses: docker/build-push-action@v6", "trivy image app:ci"):
            with self.subTest(text=text):
                self.assertTrue(uses(DOCKER, text))
        for text in ("npm test", "docker run app", "trivy fs ."):
            with self.subTest(text=text):
                self.assertFalse(uses(DOCKER, text))


class ParserTests(unittest.TestCase):
    def test_instructions_are_read_as_buildkit_reads_them(self) -> None:
        found = list(instructions(DOCKERFILE))
        self.assertEqual(
            found,
            [
                Instruction(line=3, keyword="FROM", arguments="nginx:1.27-alpine AS serve"),
                Instruction(line=5, keyword="COPY", arguments="site/ /usr/share/nginx/html/"),
                Instruction(line=6, keyword="RUN", arguments="apk add --no-cache curl wget"),
                Instruction(
                    line=10,
                    keyword="RUN",
                    arguments="<<EOF",
                    heredocs=(Heredoc("EOF", "set -eu\nchown -R nginx:nginx /usr/share/nginx/html"),),
                ),
                Instruction(line=14, keyword="USER", arguments="nginx"),
                Instruction(line=15, keyword="EXPOSE", arguments="8080"),
            ],
        )

    def test_the_escape_directive_and_quoted_heredocs(self) -> None:
        text = "# escape=`\nFROM a\nRUN echo `\n  hi\nCOPY <<-'EOT' <<\"EOU\" /x\n  one\nEOT\ntwo\nEOU\nCMD run\n"
        found = [(instruction.keyword, instruction.arguments) for instruction in instructions(text)]
        self.assertEqual(found, [("FROM", "a"), ("RUN", "echo hi"), ("COPY", "<<-'EOT' <<\"EOU\" /x"), ("CMD", "run")])
        # A heredoc never closed, or a continuation on the last line, runs to the end of the file.
        self.assertEqual([i.keyword for i in instructions("FROM a\nRUN <<EOF\necho\n")], ["FROM", "RUN"])
        self.assertEqual([i.arguments for i in instructions("FROM a\nRUN echo \\\n")], ["a", "echo"])

    def test_flags_are_read_apart_from_the_arguments(self) -> None:
        text = (
            "FROM a\nCOPY --from=build --chown=app:app /src /dst\n"
            "RUN --mount=type=cache,target=/c --network=none make\nCOPY --link x y\n"
        )
        found = [(i.keyword, i.flags, i.arguments) for i in instructions(text)]
        self.assertEqual(
            found,
            [
                ("FROM", (), "a"),
                ("COPY", (Flag("from", "build"), Flag("chown", "app:app")), "/src /dst"),
                ("RUN", (Flag("mount", "type=cache,target=/c"), Flag("network", "none")), "make"),
                ("COPY", (Flag("link", None),), "x y"),
            ],
        )

    def test_heredoc_bodies_are_kept_with_their_instruction(self) -> None:
        text = "FROM a\nCOPY <<-'EOT' <<\"EOU\" /x\n\tone\nEOT\ntwo\nEOU\nRUN <<EOF\necho\n"
        heredocs = [i.heredocs for i in instructions(text)]
        self.assertEqual(
            heredocs,
            [(), (Heredoc("EOT", "\tone", strip_tabs=True), Heredoc("EOU", "two")), (Heredoc("EOF", "echo"),)],
        )

    def test_an_instruction_spans_its_continuations_and_heredocs(self) -> None:
        spans = [i.span for i in instructions(DOCKERFILE)]
        self.assertEqual(spans[2], Span(6, 1, 9, 9))
        self.assertEqual(spans[3], Span(10, 1, 13, 4))
        self.assertEqual(spans[0], Span(3, 1, 3, 32))

    def test_spaces_after_the_escape_still_continue_the_line(self) -> None:
        """A backslash followed by spaces still continues the line, as BuildKit reads it (data.table)."""
        text = "FROM r\nRUN Rscript -e ' \\ \nread.dcf(x) \\\n  names()'\n"
        self.assertEqual([i.keyword for i in instructions(text)], ["FROM", "RUN"])

    def test_flags_alone_are_arguments_enough_for_well_formedness(self) -> None:
        """BuildKit judges a flag-only instruction, not the parse: what was well formed stays so."""
        self.assertEqual(_problem("FROM a\nCOPY --from=b\n"), ("", None))

    def test_well_formed_dockerfiles_and_the_problems_found(self) -> None:
        for text in (DOCKERFILE, FROM, "ARG VERSION=3.20\nFROM alpine:$VERSION\n", "from alpine\n"):
            with self.subTest(text=text):
                self.assertEqual(_problem(text), ("", None))
        problems = (
            ("", "no instructions: a Dockerfile starts with FROM", None),
            ("# only a comment\n\n", "no instructions: a Dockerfile starts with FROM", None),
            ("FROM\n", "FROM has no arguments", 1),
            ("RUN apk add curl\nFROM alpine\n", "the first instruction is RUN, not FROM", 1),
            ("FROM alpine\n\nFOO bar\n", "unknown instruction FOO", 3),
            ("ARG VERSION=1\n", "no build stage: a Dockerfile needs a FROM", 1),
        )
        for text, message, line in problems:
            with self.subTest(text=text):
                self.assertEqual(_problem(text), (message, line))
        with self.assertRaises(ParseError):
            DOCKERFILE_PARSER.parse("Dockerfile", b"\xff\xfe")


class DockerTests(LayoutTestCase, layout=LAYOUT):
    def test_every_dockerfile_must_parse_and_ci_must_parse_it(self) -> None:
        unchecked = self._run(data_wellformed, {})
        self.assertEqual(unchecked.status, Status.FAIL)
        self.assertEqual(unchecked.message, "1 Dockerfile file parses today, but nothing in CI checks it")
        self.assertIn("check it in CI: hadolint, docker build --check, or build the image", unchecked.details)
        for line, by in (
            ("hadolint Dockerfile", "checks it with hadolint"),
            ("docker build .", "reads it with docker"),
            ("docker buildx build -t app .", "reads it with docker"),
            ("podman build .", "reads it with podman"),
        ):
            with self.subTest(line=line):
                self.assertIn(
                    f"Docker: 1 Dockerfile file parses, and CI {by}", self._run(data_wellformed, ci(line)).message
                )
        result = self._run(data_wellformed, {"Dockerfile": "RUN apk add curl\nFROM alpine\n"})
        self.assertEqual(result.status, Status.FAIL)
        self.assertIn("Dockerfile:1:1: the first instruction is RUN, not FROM", result.details)

    def test_a_compose_build_reads_the_dockerfiles_its_services_build(self) -> None:
        """`docker compose build` builds each service's `build` (#913)."""
        composed = {"compose.yaml": "services:\n  app:\n    build: .\n"}
        for line, by in (
            ("docker compose build", "reads it with docker"),
            ("docker compose build app", "reads it with docker"),
            ("docker-compose -f compose.yaml build app", "reads it with docker-compose"),
        ):
            with self.subTest(line=line):
                result = self._run(data_wellformed, {**composed, **ci(line)})
                self.assertIn(f"Docker: 1 Dockerfile file parses, and CI {by}", result.message)
        # A Compose file elsewhere: named by -f or --file, or the default one where the step runs.
        elsewhere = {"ci/compose.ci.yaml": "services:\n  app:\n    build: ..\n"}
        for line in ("docker compose -f ci/compose.ci.yaml build", "docker compose --file ci/compose.ci.yaml build"):
            with self.subTest(line=line):
                result = self._run(data_wellformed, {**elsewhere, **ci(line)})
                self.assertIn("Docker: 1 Dockerfile file parses, and CI reads it with docker", result.message)
        for files in (
            {**composed, **ci("docker compose -f other.yaml build")},
            {**composed, **ci("docker compose up")},
            {**composed, **ci("docker compose run app make build")},
            {**composed, **ci("docker-compose -p build up")},
            {"compose.yaml": "services:\n  app:\n    image: alpine\n", **ci("docker compose build")},
            {
                "compose.yaml": "services:\n  app:\n    build: https://github.com/a/b.git\n",
                **ci("docker compose build"),
            },
        ):
            with self.subTest(files=files):
                self.assertIn("nothing in CI checks it", self._run(data_wellformed, files).message)

    def test_a_compose_build_without_f_reads_the_override_files_where_compose_looks(self) -> None:
        """Without -f, Compose reads the override file too, in the step's folder or `--project-directory` (#913)."""
        override = {
            "compose.yaml": "services:\n  app:\n    image: x\n",
            "compose.override.yaml": "services:\n  app:\n    build: .\n",
            **ci("docker compose build"),
        }
        in_ci = "services:\n  app:\n    build: ..\n"
        moved = {"ci/compose.yaml": in_ci, **ci("docker compose --project-directory ci build")}
        step = {"ci/compose.yaml": in_ci, **workflow_steps({"run": "docker compose build", "working-directory": "ci"})}
        # `-f` names its file from the step's folder, whatever --project-directory says.
        named = {
            "compose.ci.yaml": "services:\n  app:\n    build: .\n",
            **ci("docker compose --project-directory ci -f compose.ci.yaml build"),
        }
        step_named = {
            "ci/compose.ci.yaml": in_ci,
            **workflow_steps({"run": "docker compose -f compose.ci.yaml build", "working-directory": "ci"}),
        }
        for files in (override, moved, step, named, step_named):
            with self.subTest(files=sorted(files)):
                self.assertIn("CI reads it with docker", self._run(data_wellformed, files).message)

    def test_hadolint_lints_and_its_security_rules_scan(self) -> None:
        for files in (ci("hadolint Dockerfile"), github_action("hadolint/hadolint-action@v3")):
            with self.subTest(files=files):
                self.assertEqual(self._run(static_analysis, files), Result.passed("hadolint runs"))
                result = self._run(security_scanning, files)
                self.assertEqual(
                    (result.status, result.message),
                    (Status.PASS, "CI scans the code for security problems with hadolint"),
                )
        configured = {".hadolint.yaml": "ignored: [DL3018]\n", **ci("hadolint Dockerfile")}
        self.assertEqual(self._run(static_analysis, configured), Result.passed("hadolint (.hadolint.yaml) runs"))
        for line in ("hadolint --config ci/hadolint.yaml Dockerfile", "hadolint -c ci/hadolint.yaml Dockerfile"):
            with self.subTest(line=line):
                named = {"ci/hadolint.yaml": "ignored: []\n", **ci(line)}
                self.assertEqual(self._run(static_analysis, named), Result.passed("hadolint (ci/hadolint.yaml) runs"))
        # Another program's `--config` is not hadolint's.
        other = {"ci/hadolint.yaml": "", **ci("yamllint --config ci/hadolint.yaml .", "hadolint Dockerfile")}
        self.assertEqual(self._run(static_analysis, other), Result.passed("hadolint runs"))
        by_action = {"ci/hadolint.yaml": "", **github_action("hadolint/hadolint-action@v3", config="ci/hadolint.yaml")}
        self.assertEqual(self._run(static_analysis, by_action), Result.passed("hadolint (ci/hadolint.yaml) runs"))
        self.assertEqual(self._run(static_analysis, ci("docker build .")).status, Status.FAIL)

    def test_docker_build_checks_analyse(self) -> None:
        for line in ("docker build --check .", "docker buildx build --call=check .", "docker build --call check ."):
            with self.subTest(line=line):
                self.assertEqual(self._run(static_analysis, ci(line)), Result.passed("Docker build checks runs"))
        self.assertEqual(self._run(static_analysis, ci("docker build --call outline .")).status, Status.FAIL)

    def test_the_linter_must_fail_on_any_finding(self) -> None:
        for files in (
            ci("hadolint Dockerfile"),
            ci("hadolint --failure-threshold style Dockerfile"),
            ci("hadolint -t none --failure-threshold INFO Dockerfile"),
            ci("docker build --check ."),
            github_action("hadolint/hadolint-action@v3"),
            github_action("hadolint/hadolint-action@v3", **{"failure-threshold": "info"}),
        ):
            with self.subTest(files=files):
                self.assertEqual(self._run(warnings_as_errors, files).status, Status.PASS)
        for files in (
            ci("hadolint -t warning Dockerfile"),
            github_action("hadolint/hadolint-action@v3", **{"failure-threshold": "error"}),
        ):
            with self.subTest(files=files):
                result = self._run(warnings_as_errors, files)
                self.assertEqual(result.status, Status.WARN, result)
                self.assertIn(f"runs in CI, but {ABOVE_THRESHOLD.removeprefix('it ')}", result.details[-1])
        for files in (
            {},
            ci("hadolint --failure-threshold none Dockerfile"),
            ci("hadolint --no-fail Dockerfile"),
            github_action("hadolint/hadolint-action@v3", **{"no-fail": "true"}),
        ):
            with self.subTest(files=files):
                self.assertEqual(self._run(warnings_as_errors, files).status, Status.FAIL)

    def test_a_misconfiguration_scanner_failing_on_any_finding_is_the_linter_too(self) -> None:
        """docs/rules.md section 8 names checkov, `trivy config` and KICS beside hadolint: each fails on any finding
        unless told not to (#906)."""
        for files in (
            ci("checkov -d ."),
            ci("trivy config --exit-code 1 ."),
            ci("kics scan -p ."),
            ci("kics scan -p . --ignore-on-exit errors"),
            github_action("bridgecrewio/checkov-action@v12"),
            github_action("checkmarx/kics-github-action@v2"),
            github_action("aquasecurity/trivy-action@0.30.0", **{"scan-type": "config", "exit-code": "1"}),
        ):
            with self.subTest(files=files):
                self.assertEqual(self._run(warnings_as_errors, files).status, Status.PASS)
        for files in (
            ci("checkov -d . --soft-fail"),
            ci("trivy config ."),
            ci("kics scan -p . --ignore-on-exit results"),
            ci("kics scan -p . --ignore-on-exit=all"),
            github_action("bridgecrewio/checkov-action@v12", soft_fail="true"),
            github_action("checkmarx/kics-github-action@v2", ignore_on_exit="results"),
            github_action("aquasecurity/trivy-action@0.30.0", **{"scan-type": "config"}),
        ):
            with self.subTest(files=files):
                self.assertEqual(self._run(warnings_as_errors, files).status, Status.FAIL)

    def test_the_misconfiguration_scanners_analyse_and_scan(self) -> None:
        for files in (
            ci("checkov -d ."),
            ci("trivy config --exit-code 1 ."),
            ci("trivy fs --scanners misconfig,vuln --exit-code 1 ."),
            ci("kics scan -p ."),
            github_action("aquasecurity/trivy-action@0.30.0", **{"scan-type": "config", "exit-code": "1"}),
            github_action("bridgecrewio/checkov-action@v12"),
            github_action("checkmarx/kics-github-action@v2"),
        ):
            with self.subTest(files=files):
                self.assertEqual(self._run(static_analysis, files).status, Status.PASS)
                self.assertEqual(self._run(security_scanning, files).status, Status.PASS)
        self.assertEqual(self._run(security_scanning, ci("trivy fs .")).status, Status.FAIL)

    def test_trivy_exiting_0_on_findings_is_report_only(self) -> None:
        """trivy's `--exit-code` is 0 unless given, so its findings fail nothing, for either check (#562)."""
        for files in (
            ci("trivy config ."),
            ci("trivy config --exit-code 0 ."),
            github_action("aquasecurity/trivy-action@0.30.0", **{"scan-type": "config"}),
        ):
            with self.subTest(files=files):
                for check in (security_scanning, static_analysis):
                    result = self._run(check, files)
                    self.assertEqual(result.status, Status.FAIL, result)
                    self.assertRegex(result.message, r"trivy (exits 0 whatever it finds|cannot fail CI)")

    def test_the_image_is_audited_for_vulnerable_packages(self) -> None:
        for line, tool in (
            ("trivy image --exit-code 1 shop:ci", "trivy"),
            ("trivy i shop:ci", "trivy"),
            ("grype shop:ci", "grype"),
            ("docker scout cves shop:ci", "Docker Scout"),
        ):
            with self.subTest(line=line):
                expected = Result.passed(f"CI audits the dependencies with {tool}")
                self.assertEqual(self._run(dependency_audit, ci("docker build -t shop:ci .", line)), expected)
        for files, tool in (
            (github_action("aquasecurity/trivy-action@0.30.0", **{"image-ref": "shop:ci"}), "trivy"),
            (github_action("anchore/scan-action@v6", image="shop:ci"), "grype"),
            (github_action("docker/scout-action@v1", command="cves,recommendations", image="shop:ci"), "Docker Scout"),
        ):
            with self.subTest(files=files):
                self.assertEqual(
                    self._run(dependency_audit, files), Result.passed(f"CI audits the dependencies with {tool}")
                )
        for files in (ci("trivy fs ."), github_action("aquasecurity/trivy-action@0.30.0", **{"scan-type": "k8s"})):
            with self.subTest(files=files):
                self.assertEqual(self._run(dependency_audit, files).status, Status.FAIL)


class StrictModeTests(unittest.TestCase):
    def test_each_run_must_stop_on_its_first_failure(self) -> None:
        """A pipe without pipefail is the linter's (hadolint's DL4006), not judged here."""
        for body, lines in (
            ("RUN a && b\n", []),
            ("RUN a; b\n", [2]),
            ("RUN a\nRUN b; c\n", [3]),
            ("RUN set -eux; a; b\n", []),
            ("RUN a | b\n", []),
            ("RUN a | b; c\n", [2]),
            ('SHELL ["/bin/bash", "-eo", "pipefail", "-c"]\nRUN a; b | c\n', []),
            ('SHELL ["/bin/sh", "-e", "-c"]\nFROM alpine:3.20\nRUN a; b\n', [4]),
            ('SHELL ["pwsh", "-Command"]\nRUN a; b\n', []),
            ('SHELL ["/bin/bash", "-c"]\nRUN a; b\n', [3]),
            ('SHELL ["/bin/sh", "-e", "-c"]\nRUN a; b\n', []),
            ("SHELL []\nRUN a; b\n", []),
            ('RUN ["a", "b"]\n', []),
            ("RUN <<EOF\na\nb\nEOF\n", [2]),
            ("RUN <<EOF\nset -e\na\nb\nEOF\n", []),
            ("RUN python3 <<EOF\nx = 1\nprint(x)\nEOF\n", []),
            ("RUN a 'unclosed\n", []),
            ("SHELL /bin/bash -c\nRUN a; b\n", []),
            ('RUN ["sh", "-c", "a"]\n', []),
            ("RUN <<'EOF'\na\nb\nEOF\n", [2]),
            ('RUN <<-"EOF"\n\ta\n\tb\n\tEOF\n', [2]),
            ("RUN <<EOF a\nb\nc\nEOF\n", []),
        ):
            with self.subTest(body=body):
                self.assertEqual(lacking(FROM + body), lines)
        self.assertEqual(lacking("RUN a; b\nFROM alpine:3.20\n"), [])  # no shell before the first FROM


class StrictModeCheckTests(LayoutTestCase, layout=LAYOUT):
    def test_a_run_going_on_after_a_failure_fails(self) -> None:
        self.assertEqual(
            self._run(compiler_warnings, {"Dockerfile": FROM + "RUN a && b\nRUN c | d\n"}),
            Result.passed("strict mode is on in 1 Dockerfile"),
        )
        failed = self._run(compiler_warnings, {"Dockerfile": FROM + "RUN a; b\nRUN c\nRUN d; e\n"})
        self.assertEqual(
            failed,
            replace(
                Result.failed(
                    "strict mode is off in 1 Dockerfile",
                    "Dockerfile: lacks set -e (RUN on lines 2, 4)",
                    "start each RUN with set -e, or join its commands with &&",
                ),
                floor=0.0,
            ),
        )
        self.assertIn(
            "Dockerfile: lacks set -e (RUN on line 2)",
            self._run(compiler_warnings, {"Dockerfile": FROM + "RUN a; b\n"}).details,
        )

    def test_a_dockerfile_in_a_configuration_folder_is_asked_and_a_vendored_one_is_not(self) -> None:
        lax = FROM + "RUN a; b\n"
        for files, status in (
            ({".devcontainer/Dockerfile": lax}, Status.FAIL),
            ({"vendor/lib/Dockerfile": lax}, Status.PASS),
            ({"vendor/lib/Dockerfile": lax, "z/Dockerfile": lax}, Status.FAIL),
        ):
            with self.subTest(files=files):
                self.assertEqual(self._run(compiler_warnings, files).status, status)


class SourceNameTests(unittest.TestCase):
    def test_a_source_name_is_claimed_by_one_ecosystem(self) -> None:
        other = Ecosystem(label="Other", languages=frozenset({"Other"}), source_names={"Dockerfile": "Other"})
        self.assertEqual(
            claim_conflicts([DOCKER, other]), ["Other: source name Dockerfile is already claimed by Docker"]
        )
        self.assertEqual(claim_conflicts([DOCKER, Ecosystem(label="O", languages=frozenset({"O"}))]), [])


class DockerIgnoreTests(unittest.TestCase):
    """Each Dockerfile's build context has a `.dockerignore`, judged in `vcs-ignore` (#690)."""

    def _docker(self, files: dict[str, str]) -> Result:
        project = {".gitignore": "build/\n", **files}
        with temp_project(project) as root:
            result = vcs_ignore.run(make_context(root))
        return next(place.result for place in result.places if place.ecosystem == "Docker")

    def test_a_dockerfile_without_one_fails(self) -> None:
        self.assertEqual(
            self._docker({"Dockerfile": FROM}),
            Result.failed(
                "1 Dockerfile builds in a context without a .dockerignore",
                "Dockerfile: no .dockerignore in .",
                DOCKER_IGNORE_HINT,
            ),
        )
        [where, _] = self._docker({"Dockerfile": FROM}).details
        self.assertIsInstance(where, Detail)
        self.assertEqual(getattr(where, "file", None), "Dockerfile")
        self.assertEqual(self._docker({"Dockerfile": FROM, ".dockerignore": "# nothing\n\n"}).status, Status.FAIL)
        self.assertEqual(
            self._docker({"Dockerfile": FROM, ".dockerignore": ".git\n"}),
            Result.passed("1 Dockerfile builds in a context with a .dockerignore"),
        )

    def test_several_dockerfiles_are_counted(self) -> None:
        three = {f"{directory}/Dockerfile": FROM for directory in ("a", "b", "c")}
        self.assertEqual(
            self._docker({**three, ".dockerignore": ".git\n"}).message,
            "each of 3 Dockerfiles builds in a context with a .dockerignore",
        )
        self.assertEqual(
            self._docker({**three, "c/.dockerignore": ".git\n"}).message,
            "2 of 3 Dockerfiles build in a context without a .dockerignore",
        )

    def test_a_docker_only_project_needs_no_version_control_ignore_file(self) -> None:
        with temp_project({"Dockerfile": FROM, ".dockerignore": ".git\n"}) as root:
            result = vcs_ignore.run(make_context(root))
        self.assertEqual(result, Result.passed("1 Dockerfile builds in a context with a .dockerignore"))
        with temp_project({"Dockerfile": FROM}) as root:
            lacking = vcs_ignore.run(make_context(root))
        self.assertEqual(lacking.message, "1 Dockerfile builds in a context without a .dockerignore")
        with temp_project({"Dockerfile": FROM, ".dockerignore": ".git\n", "main.py": "print(1)\n"}) as root:
            mixed = vcs_ignore.run(make_context(root))
        self.assertTrue(mixed.message.startswith("no version control ignore file found"), mixed.message)

    def test_without_a_known_build_its_directory_or_the_root_will_do(self) -> None:
        for ignore in (".dockerignore", "docker/.dockerignore", "docker/Dockerfile.dockerignore"):
            with self.subTest(ignore=ignore):
                self.assertEqual(self._docker({"docker/Dockerfile": FROM, ignore: ".git\n"}).status, Status.PASS)
        self.assertEqual(self._docker({"docker/Dockerfile": FROM, "other/.dockerignore": ".git\n"}).status, Status.FAIL)

    def test_the_contexts_ci_builds_in_each_need_one(self) -> None:
        for line, ignore, status in (
            ("docker build -f docker/Dockerfile -t app .", "docker/.dockerignore", Status.FAIL),
            ("docker build -f docker/Dockerfile -t app .", ".dockerignore", Status.PASS),
            ("docker build --file=docker/Dockerfile --no-cache .", ".dockerignore", Status.PASS),
            ("docker buildx build --build-arg X=1 --pull docker", ".dockerignore", Status.FAIL),
            ("docker buildx build --build-arg X=1 --pull docker", "docker/.dockerignore", Status.PASS),
            ("podman build ./docker", "docker/.dockerignore", Status.PASS),
            ("docker build -f docker/Dockerfile .", "docker/Dockerfile.dockerignore", Status.PASS),
            ("docker build --check", "docker/.dockerignore", Status.PASS),
        ):
            with self.subTest(line=line, ignore=ignore):
                files = {"docker/Dockerfile": FROM, ignore: ".git\n", **ci(line)}
                self.assertEqual(self._docker(files).status, status)
        built = {
            "docker/Dockerfile": FROM,
            "docker/.dockerignore": ".git\n",
            **ci("docker build -f docker/Dockerfile ."),
        }
        self.assertIn("docker/Dockerfile: no .dockerignore in .", self._docker(built).details)

    def test_a_dev_container_s_context(self) -> None:
        devcontainer = '{\n  // the image\n  "build": {"dockerfile": "Dockerfile", "context": ".."}\n}\n'
        files = {".devcontainer/Dockerfile": FROM, ".devcontainer/devcontainer.json": devcontainer}
        lacking = self._docker({**files, ".devcontainer/.dockerignore": ".git\n"})
        self.assertIn(".devcontainer/Dockerfile: no .dockerignore in .", lacking.details)
        self.assertEqual(self._docker({**files, ".dockerignore": ".git\n"}).status, Status.PASS)
        default = {**files, ".devcontainer/devcontainer.json": '{"build": {"dockerfile": "Dockerfile"}}'}
        self.assertEqual(self._docker({**default, ".devcontainer/.dockerignore": ".git\n"}).status, Status.PASS)
        self.assertEqual(self._docker({**default, ".dockerignore": ".git\n"}).status, Status.FAIL)
        image_only = {
            ".devcontainer/devcontainer.json": '{"image": "ubuntu"}',
            "Dockerfile": FROM,
            ".dockerignore": "a\n",
        }
        self.assertEqual(self._docker(image_only).status, Status.PASS)

    def test_a_compose_service_s_context(self) -> None:
        """A service's `build.context`, and its `build.dockerfile` within it (#913)."""
        compose = "services:\n  app:\n    build:\n      context: ..\n      dockerfile: docker/Dockerfile\n"
        files = {"docker/Dockerfile": FROM, "deploy/compose.yaml": compose, "docker/.dockerignore": ".git\n"}
        self.assertIn("docker/Dockerfile: no .dockerignore in .", self._docker(files).details)
        self.assertEqual(self._docker({**files, ".dockerignore": ".git\n"}).status, Status.PASS)

    def test_test_and_vendored_dockerfiles_are_not_asked(self) -> None:
        self.assertEqual(self._docker({"tests/fixtures/app/Dockerfile": FROM}), Result.skipped("no Dockerfile"))
        with temp_project({".gitignore": "build/\n", "vendor/lib/Dockerfile": FROM, "app.Dockerfile": FROM}) as root:
            found = docker_ignore_answers("Dockerfile", make_context(root).facts).units[0]
        self.assertEqual(found.dockerfiles, (("app.Dockerfile", "."),))


class ImageTestsTests(unittest.TestCase):
    """`tests-run`: the image built before merge is the core, a test that runs it the rest (#691)."""

    def _run(self, files: dict[str, str]) -> Result:
        with temp_project({"Dockerfile": FROM, **files}) as root:
            return tests_run.run(make_context(root))

    def test_an_image_never_built_fails(self) -> None:
        self.assertEqual(
            self._run({}),
            Result.failed(
                "Dockerfiles: 1 file, but no CI configuration runs docker build . (or docker/build-push-action), "
                f"{_RUNS_IT}",
                f"run them in CI with docker build . (or docker/build-push-action), {_RUNS_IT}",
            ),
        )
        for linted in ("docker build --check .", "docker buildx build --call check ."):
            with self.subTest(linted=linted):
                self.assertEqual(self._run(ci(linted)).status, Status.FAIL)

    def test_an_image_only_built_warns(self) -> None:
        built = (
            ci("docker build -t app ."),
            ci("podman build ."),
            ci("docker compose build"),
            github_action("docker/build-push-action@v6"),
            github_action("devcontainers/ci@v0.3"),
        )
        for files in built:
            with self.subTest(files=files):
                self.assertEqual(
                    self._run(files),
                    Result.warned(
                        "image build runs, but only builds the image, and runs nothing in it",
                        f"run them in CI with {_RUNS_IT}",
                        "image build runs in CI, but only builds the image, and runs nothing in it",
                        cause="core-only",
                    ),
                )

    def test_an_image_a_test_runs_passes(self) -> None:
        for files, by in (
            (ci("container-structure-test test --image app --config t.yaml"), "container-structure-test"),
            (ci("dgoss run app"), "goss"),
            (ci("dcgoss run app"), "goss"),
            (ci("devcontainer exec --workspace-folder . make test"), "dev container"),
            (github_action("devcontainers/ci@v0.3", runCmd="make test"), "dev container"),
        ):
            with self.subTest(files=files):
                self.assertEqual(self._run(files), Result.passed(f"Dockerfiles: 1 file, run by {by}"))

    def test_a_test_s_own_dockerfile_and_a_vendored_one_are_not_asked(self) -> None:
        for path in ("test/Dockerfile", "vendor/lib/Dockerfile"):
            with (
                self.subTest(path=path),
                temp_project({path: FROM, "main.c": "int main(void) { return 0; }\n"}) as root,
            ):
                result = tests_run.run(make_context(root))
            docker = [place.result.status for place in result.places if place.ecosystem == "Docker"]
            self.assertIn(docker, ([Status.SKIP], []))

    def test_devcontainers_ci_builds_and_runs_its_command(self) -> None:
        self.assertEqual(
            DEVCONTAINERS_CI.runs({"subFolder": "app", "runCmd": " make  test "}),
            (("devcontainer", "build", "--workspace-folder", "app"), ("devcontainer", "exec", "--", "make", "test")),
        )
        self.assertEqual(DEVCONTAINERS_CI.runs({}), (("devcontainer", "build", "--workspace-folder", "."),))
