"""Where a build applies a setting: it counts where it reaches a target, and the files other targets compile lack it
(#938)."""

from __future__ import annotations

import re
import unittest

from project_validator.facts import Facts, Origin, as_dict
from project_validator.facts.build import BuildTarget
from project_validator.facts.scopes import (
    Reached,
    applied,
    covering,
    missed,
    own_sources,
    package_reader,
    unset,
    unset_by,
    without,
)
from project_validator.facts.structure import SourceFile, Unit
from project_validator.facts.tools import ToolRun

AT = ("C++", ".")


def _target(name: str, *sources: str, build: str = "CMake") -> BuildTarget:
    return BuildTarget(
        origin=Origin(path="CMakeLists.txt"), build_system=build, name=name, directory=".", sources=sources
    )


def _source(path: str, language: str = "C++") -> SourceFile:
    return SourceFile(origin=Origin(path=path), language=language, lines=10)


# `lib` compiles a.cpp, `app` b.cpp, and both compile shared.cpp; c.c is C, and `other` belongs to another build.
FACTS = Facts(
    [
        _target("lib", "a.cpp", "shared.cpp"),
        _target("app", "b.cpp", "shared.cpp"),
        _target("other", "a.cpp", build="Meson"),
        _source("a.cpp"),
        _source("b.cpp"),
        _source("shared.cpp"),
        _source("c.c", "C"),
    ]
)
LIB, APP = Reached("CMake", frozenset({"lib"})), Reached("CMake", frozenset({"app"}))


class OwnFilesTests(unittest.TestCase):
    def test_vendored_and_generated_files_are_not_the_project_s(self) -> None:
        """`app` compiles them without the setting `lib` has, but only b.cpp is the project's own."""
        vendored = SourceFile(origin=Origin(path="v.cpp"), language="C++", lines=10, role="vendored")
        generated = SourceFile(origin=Origin(path="g.cpp"), language="C++", lines=10, generator="protoc")
        app = _target("app", "b.cpp", "v.cpp", "g.cpp")
        facts = Facts([_target("lib", "a.cpp"), app, _source("a.cpp"), _source("b.cpp"), vendored, generated])
        self.assertEqual(unset([LIB], AT, facts), {"b.cpp"})

    def test_own_sources_by_language_and_unit(self) -> None:
        """One grouping for practices and scopes (#861): neither vendored, generated nor of no language."""
        facts = Facts(
            [
                Unit(origin=Origin(path="lib"), build_systems=(), languages=frozenset({"C"})),
                _source("a.cpp"),
                _source("lib/b.c", "C"),
                _source("lib/c.c", "C"),
                SourceFile(origin=Origin(path="v.cpp"), language="C++", lines=10, role="vendored"),
                SourceFile(origin=Origin(path="g.cpp"), language="C++", lines=10, generator="protoc"),
                SourceFile(origin=Origin(path="README"), language=None),
            ]
        )
        self.assertEqual(own_sources(facts), {("C++", "."): ("a.cpp",), ("C", "lib"): ("lib/b.c", "lib/c.c")})


class CoveringTests(unittest.TestCase):
    def test_a_setting_counts_where_it_reaches_a_target_compiling_the_code(self) -> None:
        self.assertEqual(covering([LIB], AT, FACTS), {LIB})
        self.assertEqual(covering([Reached("CMake", frozenset({"tests"}))], AT, FACTS), frozenset())
        # A build no target of which compiles the code here: its settings all count.
        meson = Reached("Meson", frozenset())
        self.assertEqual(covering([meson], ("C", "."), FACTS), {meson})

    def test_settings_the_build_does_not_scope_count_beside_scoped_ones(self) -> None:
        found = ("everywhere", "lib only", "nowhere")
        where = {"everywhere": None, "lib only": LIB, "nowhere": Reached("CMake", frozenset({"tests"}))}
        self.assertEqual(applied(found, where.__getitem__, AT, FACTS), ("everywhere", "lib only"))


class UnsetTests(unittest.TestCase):
    def test_the_files_a_target_compiles_without_the_setting_lack_it(self) -> None:
        # A file both targets compile lacks it while one of them goes without.
        self.assertEqual(unset([LIB], AT, FACTS), {"b.cpp", "shared.cpp"})
        self.assertEqual(unset([APP], AT, FACTS), {"a.cpp", "shared.cpp"})
        self.assertEqual(unset([LIB, APP], AT, FACTS), frozenset())
        self.assertEqual(unset([], AT, FACTS), frozenset())
        # Each build answers for its own targets only.
        self.assertEqual(unset([Reached("Meson", frozenset({"other"}))], AT, FACTS), frozenset())

    def test_a_compiler_setting_lacks_where_any_build_compiles_without_it(self) -> None:
        """Meson's `other` builds a.cpp with it, CMake's `lib` without: CMake's build of a.cpp lacks it."""
        self.assertEqual(unset([APP, Reached("Meson", frozenset({"other"}))], AT, FACTS), {"a.cpp", "shared.cpp"})


class WithoutTests(unittest.TestCase):
    def test_the_targets_compiling_the_unit_s_files_without_the_setting_are_named(self) -> None:
        """#727: each file with the targets that miss it there, so the result can say which miss it."""
        self.assertEqual(without([LIB], AT, FACTS), {("b.cpp", "app"), ("shared.cpp", "app")})
        self.assertEqual(without([APP], AT, FACTS), {("a.cpp", "lib"), ("shared.cpp", "lib")})
        self.assertEqual(without([LIB, APP], AT, FACTS), frozenset())
        self.assertEqual(without([], AT, FACTS), frozenset())
        # Each build answers for its own targets only, and only for the language's files in the unit.
        self.assertEqual(without([Reached("Meson", frozenset({"tests"}))], AT, FACTS), {("a.cpp", "other")})
        self.assertEqual(without([LIB], ("C", "."), FACTS), frozenset())


class MissedTests(unittest.TestCase):
    def test_a_tool_reaches_the_files_any_target_running_it_compiles(self) -> None:
        # shared.cpp: `app` runs it there, though `lib` does not.
        self.assertEqual(missed([APP], AT, FACTS), {"a.cpp"})
        self.assertEqual(missed([LIB], AT, FACTS), {"b.cpp"})
        self.assertEqual(missed([], AT, FACTS), frozenset())
        # No target of the build compiles C here: it misses no C file, as no setting of it lacks.
        self.assertEqual(
            (missed([LIB], ("C", "."), FACTS), unset([LIB], ("C", "."), FACTS)), (frozenset(), frozenset())
        )

    def test_a_file_one_build_runs_it_on_is_analysed(self) -> None:
        """Meson's `other` runs it on a.cpp, which CMake's `app` leaves out (review of PR 92)."""
        self.assertEqual(missed([APP, Reached("Meson", frozenset({"other"}))], AT, FACTS), frozenset())
        self.assertEqual(missed([APP, Reached("Meson", frozenset({"tests"}))], AT, FACTS), {"a.cpp"})
        # Meson never compiles b.cpp: running it on `other` does not reach it (re-review of PR 92).
        self.assertEqual(missed([LIB, Reached("Meson", frozenset({"other"}))], AT, FACTS), {"b.cpp"})
        self.assertEqual(unset_by([APP], lambda each: each, AT, FACTS, missed), {"a.cpp"})


class UnsetByTests(unittest.TestCase):
    def test_a_setting_the_build_does_not_scope_reaches_every_file(self) -> None:
        self.assertEqual(unset_by([LIB, None], lambda each: each, AT, FACTS, unset), frozenset())
        self.assertEqual(unset_by([], lambda each: each, AT, FACTS, unset), frozenset())
        self.assertEqual(unset_by([LIB], lambda each: each, AT, FACTS, unset), {"b.cpp", "shared.cpp"})

    def test_a_run_reaches_no_file_its_setting_is_unset_for(self) -> None:
        run = ToolRun(
            origin=Origin(path="CMakeLists.txt"), job="build", tool="clang-tidy", languages=frozenset({"C++"})
        )
        self.assertTrue(run.reaches("b.cpp"))
        narrowed = ToolRun(
            origin=run.origin, job=run.job, tool=run.tool, languages=run.languages, unset=frozenset({"b.cpp"})
        )
        self.assertEqual((narrowed.reaches("a.cpp"), narrowed.reaches("b.cpp")), (True, False))
        # Set per question: not recorded, and no other run.
        self.assertEqual(narrowed, run)
        self.assertNotIn("unset", as_dict(narrowed))


class PackageReaderTests(unittest.TestCase):
    def test_each_manifest_the_pattern_matches_is_a_target_named_by_its_path(self) -> None:
        reader = package_reader("Cargo", ("Cargo.toml",), re.compile(r"^\[package\]", re.MULTILINE))
        self.assertEqual((reader.name, reader.files), ("Cargo packages", ("Cargo.toml",)))
        crate = BuildTarget(
            origin=Origin(path="crates/a/Cargo.toml"),
            build_system="Cargo",
            name="crates/a/Cargo.toml",
            directory="crates/a",
        )
        self.assertEqual(list(reader.read("crates/a/Cargo.toml", "[package]\nname = 'a'\n")), [crate])
        self.assertEqual(list(reader.read("Cargo.toml", "[workspace]\n")), [])
        every = package_reader("npm", ("package.json",))
        root = BuildTarget(origin=Origin(path="package.json"), build_system="npm", name="package.json", directory=".")
        self.assertEqual(list(every.read("package.json", "{}")), [root])


if __name__ == "__main__":
    unittest.main()


class PackageReachTests(unittest.TestCase):
    def test_a_workspace_s_profile_reaches_the_packages_below_it(self) -> None:
        """`below` (a workspace's `[profile]`) reaches the members too; a manifest's lints its own package (#913)."""
        from project_validator.ecosystems.rust.lints import package_reach
        from tests.support import project_facts

        facts = project_facts(
            {
                "Cargo.toml": "[workspace]\nmembers = ['a']\n[package]\nname = 'root'\n",
                "src/lib.rs": "",
                "a/Cargo.toml": "[package]\nname = 'a'\n",
                "a/src/lib.rs": "",
            }
        )
        own, below = package_reach("Cargo.toml", facts), package_reach("Cargo.toml", facts, below=True)
        self.assertLess(own.targets, below.targets)
