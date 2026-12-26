"""What a CMake variable settles to in one CI build (`build_systems.cmake.settled`)."""

from __future__ import annotations

import unittest
from dataclasses import replace

from project_validator.build_systems.cmake.settled import Build, applies_in, defined, settled, settled_text
from project_validator.facts import Facts, Origin
from project_validator.facts.build import Applies, BuildSetting

LINUX = Build(compiler="gcc", platform="linux", configuration="debug")
WINDOWS = Build(compiler="clang", platform="windows", configuration="release")


def _setting(name: str, value: str, *, default: bool = True, **applies: frozenset[str]) -> BuildSetting:
    return BuildSetting(
        origin=Origin(path="CMakeLists.txt", at=("option" if default else "set",)),
        build_system="CMake",
        name=name,
        value=value,
        applies=Applies(**applies),
        default=default,
    )


class BuildTests(unittest.TestCase):
    def test_a_ci_build_is_on_its_job_s_os_and_emscripten_s_on_its_own_platform(self) -> None:
        """ChaiScript's WebAssembly job (#725): code under `if(EMSCRIPTEN)` is its, not Linux's."""
        self.assertEqual(
            Build.of("clang", "linux", "debug"), Build(compiler="clang", platform="linux", configuration="debug")
        )
        self.assertEqual(Build.of("emscripten", "linux"), Build(compiler="emscripten", platform="emscripten"))
        facts = Facts([_setting("WASM", "ON", platforms=frozenset({"emscripten"}))])
        self.assertIs(settled("WASM", Build.of("emscripten", "linux"), {}, facts), True)
        self.assertIsNone(settled("WASM", Build.of("clang", "linux"), {}, facts))

    def test_what_applies_in_a_build(self) -> None:
        """Its compiler and platform, as the dimensions name them (one not named is "other"), and its build type if
        known."""
        msvc = Applies(compilers=frozenset({"msvc"}), platforms=frozenset({"windows"}))
        self.assertTrue(applies_in(msvc, Build.of("msvc", "windows")))
        self.assertFalse(applies_in(msvc, Build.of("clang", "windows")))
        self.assertFalse(applies_in(msvc, Build.of("msvc", "linux")))
        other = Applies(compilers=frozenset({"other"}), platforms=frozenset({"other"}))
        self.assertTrue(applies_in(other, Build.of("tcc", "haiku")))
        release = Applies(configurations=frozenset({"release"}))
        self.assertTrue(applies_in(release, Build.of("gcc", "linux")))
        self.assertTrue(applies_in(release, Build.of("gcc", "linux", "release")))
        self.assertFalse(applies_in(release, Build.of("gcc", "linux", "debug")))


class SettledTests(unittest.TestCase):
    def test_a_set_wins_then_the_definition_then_the_default(self) -> None:
        facts = Facts([_setting("A", "ON"), _setting("B", "ON"), _setting("B", "OFF", default=False)])
        self.assertIs(settled("A", LINUX, {}, facts), True)
        self.assertIs(settled("A", LINUX, {"A": "OFF"}, facts), False)
        self.assertIs(settled("B", LINUX, {"B": "ON"}, facts), False)
        self.assertIs(settled("C", LINUX, {"C": "yes"}, facts), True)
        self.assertIsNone(settled("C", LINUX, {}, facts))

    def test_a_setting_counts_where_its_compiler_platform_and_build_type_allow(self) -> None:
        facts = Facts(
            [
                _setting("A", "ON", platforms=frozenset({"linux"})),
                _setting("A", "OFF", platforms=frozenset({"windows"}), compilers=frozenset({"clang"})),
                _setting("D", "ON", configurations=frozenset({"debug"})),
            ]
        )
        self.assertIs(settled("A", LINUX, {}, facts), True)
        self.assertIs(settled("A", WINDOWS, {}, facts), False)
        self.assertIs(settled("A", Build(compiler="nvcc", platform="haiku"), {}, facts), None)
        self.assertIs(settled("D", LINUX, {}, facts), True)
        self.assertIsNone(settled("D", WINDOWS, {}, facts))

    def test_required_switches_are_settled_in_turn_and_unsettled_ones_hold(self) -> None:
        facts = Facts(
            [
                _setting("ASAN", "OFF", requires=frozenset({"MAINTAINER"})),
                _setting("ASAN", "ON", requires=frozenset({"NOT MAINTAINER", "HAS_LINK_SUPPORT"})),
                _setting("ASAN", "OFF", requires=frozenset({"NOT MAINTAINER", "NOT HAS_LINK_SUPPORT"})),
            ]
        )
        self.assertIs(settled("ASAN", LINUX, {"MAINTAINER": "OFF"}, facts), True)
        self.assertIs(settled("ASAN", LINUX, {"MAINTAINER": "ON"}, facts), False)
        # Nothing settles MAINTAINER: it holds, so only the first setting counts.
        self.assertIs(settled("ASAN", LINUX, {}, facts), False)

    def test_a_required_switch_is_settled_for_the_same_build(self) -> None:
        """cmake_template: `SUPPORTS_ASAN` is set per platform and compiler, and the option's default follows it."""
        facts = Facts(
            [
                _setting("SUPPORTS", "OFF", default=False, platforms=frozenset({"windows"})),
                _setting("SUPPORTS", "ON", default=False, platforms=frozenset({"linux"})),
                _setting("ASAN", "ON", requires=frozenset({"SUPPORTS"})),
                _setting("ASAN", "OFF", requires=frozenset({"NOT SUPPORTS"})),
            ]
        )
        self.assertIs(settled("ASAN", LINUX, {}, facts), True)
        self.assertIs(settled("ASAN", WINDOWS, {}, facts), False)

    def test_a_set_value_s_switch_is_settled_by_the_definitions(self) -> None:
        facts = Facts([_setting("X", "ON", default=False, requires=frozenset({"M"}))])
        self.assertIs(settled("X", LINUX, {"M": "ON"}, facts), True)
        self.assertIsNone(settled("X", LINUX, {"M": "OFF"}, facts))

    def test_a_compiler_or_platform_the_dimensions_do_not_name_is_other(self) -> None:
        facts = Facts([_setting("A", "ON", compilers=frozenset({"other"}), platforms=frozenset({"other"}))])
        self.assertIs(settled("A", Build(compiler="nvcc", platform="haiku"), {}, facts), True)
        self.assertIsNone(settled("A", LINUX, {}, facts))

    def test_settings_that_disagree_or_refer_to_themselves_settle_nothing(self) -> None:
        facts = Facts([_setting("A", "ON"), _setting("A", "OFF"), _setting("L", "ON", requires=frozenset({"NOT L"}))])
        self.assertIsNone(settled("A", LINUX, {}, facts))
        self.assertIsNone(settled("L", LINUX, {}, facts))
        cycle = Facts([_setting("P", "ON", requires=frozenset({"Q"})), _setting("Q", "ON", requires=frozenset({"P"}))])
        self.assertIs(settled("P", LINUX, {}, cycle), True)


class SettledTextTests(unittest.TestCase):
    def test_the_text_is_settled_as_a_switch_is(self) -> None:
        facts = Facts(
            [
                _setting("T", "10", requires=frozenset({"FUZZ"})),
                _setting("T", "20", default=False, platforms=frozenset({"windows"})),
                _setting("FUZZ", "ON", default=False, platforms=frozenset({"linux"})),
                _setting("U", "5", requires=frozenset({"NOT FUZZ"})),
                replace(_setting("FUZZ", "ON"), build_system="Meson"),
            ]
        )
        self.assertEqual(settled_text("T", LINUX, {}, facts), "10")
        self.assertEqual(settled_text("T", LINUX, {"T": "30"}, facts), "30")
        self.assertEqual(settled_text("T", WINDOWS, {"T": "30"}, facts), "20")
        self.assertIsNone(settled_text("U", LINUX, {}, facts))
        self.assertIsNone(settled_text("U", LINUX, {"FUZZ": "OFF"}, facts))
        self.assertEqual(settled_text("U", WINDOWS, {"FUZZ": "OFF"}, facts), "5")
        self.assertIsNone(settled_text("V", LINUX, {}, facts))

    def test_a_set_text_s_switch_is_settled_by_the_definitions(self) -> None:
        facts = Facts([_setting("W", "7", default=False, requires=frozenset({"M"}))])
        self.assertEqual(settled_text("W", LINUX, {"M": "ON"}, facts), "7")
        self.assertIsNone(settled_text("W", LINUX, {"M": "OFF"}, facts))

    def test_a_text_whose_switches_refer_back_to_it_settles_nothing(self) -> None:
        loop = Facts(
            [
                _setting("T", "10", requires=frozenset({"NOT B"})),
                _setting("B", "ON", requires=frozenset({"C"})),
                _setting("C", "ON", requires=frozenset({"T"})),
            ]
        )
        self.assertIsNone(settled_text("T", LINUX, {}, loop))


class DefinedTests(unittest.TestCase):
    def test_an_unresolved_prefix_matches_the_one_name_the_build_files_set_or_test(self) -> None:
        facts = Facts([_setting("p_ASAN", "ON", requires=frozenset({"NOT p_MAINTAINER"})), _setting("q_X", "ON")])
        self.assertEqual(
            defined({"${{ env.NAME }}_MAINTAINER": "OFF", "${PREFIX}_ASAN": "ON", "PLAIN": "1"}, facts),
            {"p_MAINTAINER": "OFF", "p_ASAN": "ON", "PLAIN": "1"},
        )

    def test_literal_text_around_and_between_unresolved_parts_must_match(self) -> None:
        facts = Facts([_setting("pre_a_mid_b", "ON"), _setting("pre_a_end", "ON"), _setting("ra_mid_b", "ON")])
        self.assertEqual(defined({"pre_${X}_mid_${Y}": "ON"}, facts), {"pre_a_mid_b": "ON"})

    def test_an_unresolved_name_matching_several_or_none_is_kept(self) -> None:
        facts = Facts([_setting("p_X", "ON"), _setting("q_X", "ON")])
        self.assertEqual(defined({"$P_X": "ON", "$P_Y": "ON"}, facts), {"$P_X": "ON", "$P_Y": "ON"})
