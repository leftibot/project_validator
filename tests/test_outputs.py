"""The build output model: which outputs a language's project has, by the build systems it uses."""

from __future__ import annotations

import re
import unittest

from project_validator.facts.outputs import BuildOutput, directory_output, outputs_of


def _output(name: str, *build_systems: str, language: str = "L") -> BuildOutput:
    return BuildOutput(
        languages=frozenset({language}),
        name=name,
        globs=re.compile(name),
        paths=(name,),
        hint="",
        build_systems=frozenset(build_systems),
    )


class OutputsOfTests(unittest.TestCase):
    def test_a_build_systems_outputs_add_to_the_languages_own(self) -> None:
        own, maven, gradle = _output("own"), _output("maven", "Maven"), _output("gradle", "Gradle")
        other = _output("x", language="M")
        outputs = (own, maven, gradle, other)
        self.assertEqual(outputs_of("L", frozenset({"Maven"}), outputs), (own, maven))
        self.assertEqual(outputs_of("L", frozenset(), outputs), (own,))
        self.assertEqual(outputs_of("L", frozenset({"Maven", "Gradle"}), outputs), (own, maven, gradle))
        self.assertEqual(outputs_of("M", frozenset({"Maven"}), outputs), (other,))


class DirectoryOutputTests(unittest.TestCase):
    """The folder-shaped build output each ecosystem builds with `directory_output` (#913)."""

    def test_its_usual_wording_and_patterns(self) -> None:
        found = directory_output("target", languages=frozenset({"Rust"}), also=(".cargo/",), artifacts=("*.rlib",))
        self.assertEqual(found.name, "the target directory")
        self.assertEqual(found.hint, "consider ignoring target/ and .cargo/")
        self.assertEqual(found.artifacts, ("target/", "*.rlib"))
        self.assertEqual(found.paths, ("target", "target/"))

    def test_its_own_wording_and_the_root_s_folder_only(self) -> None:
        found = directory_output("out", languages=frozenset({"SQL"}), rooted=True, name="dbt's out", hint="ignore out/")
        self.assertEqual((found.name, found.hint, found.artifacts), ("dbt's out", "ignore out/", ("/out/",)))


class OutputFactoryTests(unittest.TestCase):
    """The outputs ecosystems make at import, made again at test time for mutation testing (#913)."""

    def test_a_directory_output_has_every_part(self) -> None:
        from project_validator.facts.outputs import directories, ignored_at_top_level

        found = directory_output("a.b", languages=frozenset({"C"}), build_systems=frozenset({"Make"}))
        expected = (frozenset({"C"}), frozenset({"Make"}), ignored_at_top_level(re.escape("a.b")), directories("a.b"))
        self.assertEqual((found.languages, found.build_systems, found.globs, found.paths), expected)

    def test_clojure_and_dbt_directories(self) -> None:
        from project_validator.ecosystems.clojure import CLOJURE, _directory
        from project_validator.ecosystems.sql import DBT, SQL_LANGUAGE, _dbt_output

        written = frozenset({"Leiningen"})
        self.assertEqual(
            _directory("target", written_by=written),
            directory_output("target", languages=CLOJURE, build_systems=written, rooted=True),
        )
        self.assertEqual(
            _dbt_output("logs", "where dbt logs"),
            directory_output(
                "logs",
                languages=SQL_LANGUAGE,
                build_systems=frozenset({DBT.name}),
                rooted=True,
                name="dbt's logs directory",
                hint="ignore logs/, where dbt logs",
            ),
        )
