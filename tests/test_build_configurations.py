"""Build configurations: the build types each build system reads from its commands, and sanitizers."""

from __future__ import annotations

import json
import unittest

from project_validator.build_configurations import UNNAMED, BuildConfiguration, build_type_kinds, named_sanitizers
from project_validator.build_systems.cmake.build import cmake_build_types, unread_preset
from project_validator.build_systems.meson.build import meson_build_types
from project_validator.ecosystems.rust import cargo_build_types
from project_validator.facts.arguments import option_values
from project_validator.facts.jobs import Job
from project_validator.job_configurations import configurations
from tests.support import ci_jobs, command, github_job, project_facts


class CMakeBuildTypeTests(unittest.TestCase):
    def test_the_build_type_a_configuration_defines(self) -> None:
        self.assertEqual(cmake_build_types(command("cmake -DCMAKE_BUILD_TYPE:STRING=RelWithDebInfo")), {"release"})
        self.assertEqual(cmake_build_types(command("cmake -S . -D CMAKE_BUILD_TYPE=Debug")), {"debug"})
        self.assertEqual(cmake_build_types(command("cmake -DCMAKE_BUILD_TYPE=$TYPE", {"TYPE": "Debug"})), {"debug"})

    def test_a_wrapped_configuration_is_read_where_the_wrapper_runs_it(self) -> None:
        [job] = ci_jobs(github_job("ubuntu-latest", "emcmake cmake -S . -DCMAKE_BUILD_TYPE=Release"))
        self.assertEqual({configuration.build_type for configuration in job.configurations}, {"release"})

    def test_the_environment_variable_counts_when_configuring(self) -> None:
        self.assertEqual(
            cmake_build_types(command("cmake -S . -B build", {"CMAKE_BUILD_TYPE": "Release"})), {"release"}
        )
        self.assertEqual(cmake_build_types(command("cmake --build build", {"CMAKE_BUILD_TYPE": "Release"})), set())

    def test_multi_config_builds_and_tests(self) -> None:
        self.assertEqual(cmake_build_types(command("cmake --build build --config MinSizeRel")), {"release"})
        self.assertEqual(cmake_build_types(command("ctest --test-dir build -C Debug")), {"debug"})
        self.assertEqual(cmake_build_types(command("ctest.exe --build-config=Release")), {"release"})

    def test_unknown_or_unresolved_values_and_other_programs_build_nothing(self) -> None:
        self.assertEqual(
            cmake_build_types(command("cmake -DCMAKE_BUILD_TYPE=${{ env.TYPE }} --config Coverage")), set()
        )
        self.assertEqual(cmake_build_types(command("echo -DCMAKE_BUILD_TYPE=Debug")), set())


class UnreadPresetTests(unittest.TestCase):
    def test_a_configure_naming_a_preset_and_no_build_type_takes_it_from_the_preset(self) -> None:
        """Presets are not read, so the build type the preset sets is not known (#767)."""
        self.assertEqual(unread_preset(("cmake", "--preset", "conan-release")), "conan-release")
        self.assertEqual(unread_preset(("cmake", "--preset=ci", "-B", "build")), "ci")
        self.assertIsNone(unread_preset(("cmake", "--preset", "ci", "-DCMAKE_BUILD_TYPE=Debug")))
        self.assertIsNone(unread_preset(("cmake", "--build", "--preset", "ci")))
        self.assertIsNone(unread_preset(("cmake", "-S", ".", "-B", "build")))


class MesonBuildTypeTests(unittest.TestCase):
    def test_the_build_type_setup_chooses(self) -> None:
        for line, expected in (
            ("meson setup build --buildtype=debugoptimized", {"release"}),
            ("meson setup build --buildtype release", {"release"}),
            ("meson setup build -Dbuildtype=minsize", {"release"}),
            ("meson configure build -D buildtype=debug", {"debug"}),
            ("meson setup build", {"debug"}),  # Meson's default
            ("meson setup build --buildtype=plain", set()),
            ("meson configure build", set()),
            ("meson test -C build", set()),
        ):
            with self.subTest(line=line):
                self.assertEqual(meson_build_types(command(line)), expected)


class CargoBuildTypeTests(unittest.TestCase):
    def test_profiles(self) -> None:
        for line, expected in (
            ("cargo build", {"debug"}),
            ("cargo +nightly test --release", {"release"}),
            ("cargo nextest run --profile=release", {"release"}),
            ("cargo test --profile ci", set()),
            ("cargo clippy --release", set()),
            ("cargo doc --release", set()),
        ):
            with self.subTest(line=line):
                self.assertEqual(cargo_build_types(command(line)), expected)


class OptionTests(unittest.TestCase):
    def test_option_values_in_every_spelling(self) -> None:
        argv = ("ctest", "-C", "Debug", "--build-config=Release", "-CRelWithDebInfo", "-C")
        self.assertEqual(option_values(argv, "-C", "--build-config"), ["Debug", "Release", "RelWithDebInfo"])

    def test_build_type_kinds(self) -> None:
        self.assertEqual(build_type_kinds("RelWithDebInfo", "DEBUG", "Coverage"), {"release", "debug"})


class JobConfigurationTests(unittest.TestCase):
    def _configurations(self, *steps: str) -> set[BuildConfiguration]:
        [job] = ci_jobs(github_job("ubuntu-latest", *steps))
        return set(job.configurations)

    def test_the_sanitizers_a_command_names(self) -> None:
        for text, expected in (
            ('-DCMAKE_CXX_FLAGS="-fsanitize=address,undefined"', ("address", "undefined")),
            ("-Dmyproject_ENABLE_SANITIZER_ADDRESS:BOOL=ON -Dmyproject_ENABLE_SANITIZER_MEMORY=OFF", ("address",)),
            ("-DENABLE_SANITIZERS=ON", (UNNAMED,)),
            ("-Db_sanitize=thread", ("thread",)),
        ):
            with self.subTest(text=text):
                self.assertEqual(
                    self._configurations(f"cmake -S . {text} -DCMAKE_BUILD_TYPE=Debug"),
                    {BuildConfiguration(build_type="debug", sanitizers=expected)},
                )
        rust = self._configurations('RUSTFLAGS="-Zsanitizer=address" cargo +nightly test')
        self.assertEqual(rust, {BuildConfiguration(build_type="debug", sanitizers=("address",))})

    def test_no_sanitizer_without_one_named_or_switched_on(self) -> None:
        """cmake_template's maintainer mode says nothing by itself: its options decide (`settled`)."""
        for text in ("", "-DENABLE_SANITIZERS=OFF", "-DX_PACKAGING_MAINTAINER_MODE=OFF", "-DX=-fsanitize=fuzzer"):
            with self.subTest(text=text):
                self.assertEqual(
                    self._configurations(f"cmake -S . {text}", "cmake --build build --config Release"),
                    {BuildConfiguration(build_type="release")},
                )

    def test_a_matrix_value_no_command_uses_builds_nothing(self) -> None:
        [job] = ci_jobs(github_job("ubuntu-latest", "cmake -S . -B build", matrix={"build_type": ["Release"]}))
        self.assertEqual(job.configurations, frozenset())

    def test_no_build_type_means_no_configuration(self) -> None:
        self.assertEqual(self._configurations("clang++ -fsanitize=address main.cpp"), set())


class OptionSanitizerTests(unittest.TestCase):
    def test_an_option_s_default_adds_its_sanitizer_only_to_jobs_that_configure(self) -> None:
        workflow = {
            "jobs": {
                "configures": {"runs-on": "ubuntu-latest", "steps": [{"run": "cmake -B b -DCMAKE_BUILD_TYPE=Debug"}]},
                "only_tests": {"runs-on": "ubuntu-latest", "steps": [{"run": "ctest -C Debug"}]},
            }
        }
        facts = project_facts(
            {
                "CMakeLists.txt": 'project(x CXX)\noption(ENABLE_SANITIZER_ADDRESS "" ON)\n',
                ".github/workflows/ci.yml": json.dumps(workflow),
            }
        )
        found = {job.job.rsplit(":", 1)[1]: configurations(job, facts) for job in facts.of(Job)}
        self.assertEqual(
            found,
            {
                "configures": {BuildConfiguration(build_type="debug", sanitizers=("address",))},
                "only_tests": {BuildConfiguration(build_type="debug")},
            },
        )


class NamedSanitizerTests(unittest.TestCase):
    def test_every_spelling(self) -> None:
        for text, expected in (
            ("/fsanitize=address", {"address"}),
            ("swift test --sanitize=thread", {"thread"}),
            ("xcodebuild -enableUndefinedBehaviorSanitizer YES", {"undefined"}),
            ("xcodebuild -enableAddressSanitizer NO", set()),
            ("sanitizer: address", {"address"}),
            ("SANITIZERS=memory,leak", {"memory", "leak"}),
            ("-fsanitize-recover=all -fno-sanitize=address", set()),
        ):
            with self.subTest(text=text):
                self.assertEqual(named_sanitizers((text,)), expected)

    def test_a_configuration_shows_its_sanitizers(self) -> None:
        self.assertEqual(
            str(BuildConfiguration(build_type="debug", sanitizers=("address", "undefined"))), "Debug + ASan, UBSan"
        )
        self.assertEqual(str(BuildConfiguration(build_type="release", sanitizers=(UNNAMED,))), "Release + sanitizers")
        self.assertEqual(str(BuildConfiguration(build_type="release")), "Release")
