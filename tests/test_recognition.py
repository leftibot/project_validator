"""How a project is recognised as ecosystems: build files, source suffixes, content probes, unclaimed suffixes."""

from __future__ import annotations

import unittest
from collections.abc import Iterator, Mapping
from contextlib import contextmanager

from emptyproof.build_systems.cmake.build import CMAKE
from emptyproof.core import Context, Project
from emptyproof.ecosystems import (
    BUILT_IN,
    BuildSystem,
    Ecosystem,
    RegistryError,
    claim_conflicts,
    isolated_registry,
    register,
)
from emptyproof.facts.structure import BuildFile, SourceFile, Unit
from emptyproof.project_map import ProjectStructure
from tests.support import FORMAT_ECOSYSTEM, make_context, temp_project

WIDGET = frozenset({"Widget"})


def _manifest_probe(project: Project) -> frozenset[str]:
    """A Widget project may only say so inside its manifest."""
    if project.exists("manifest.toml") and "[widget]" in project.read_head("manifest.toml"):
        return frozenset({"Widget", "Gadget"})
    return frozenset()


WIDGET_ECOSYSTEM = Ecosystem(
    label="Widget",
    languages=WIDGET,
    build_systems=(BuildSystem(name="Widget build", files=("Widgetfile", "*.widget", "*.wproj/"), languages=WIDGET),),
    source_suffixes={".wdg": "Widget"},
    ambiguous_suffixes={".wi": "Widget"},
    detect=_manifest_probe,
)


@contextmanager
def _context(files: Mapping[str, str]) -> Iterator[Context]:
    with isolated_registry():
        register(WIDGET_ECOSYSTEM)
        register(FORMAT_ECOSYSTEM)
        with temp_project(files) as root:
            yield make_context(root)


@contextmanager
def _structure(files: Mapping[str, str]) -> Iterator[ProjectStructure]:
    with _context(files) as context:
        yield context.structure


class BuildFileTests(unittest.TestCase):
    def test_build_files_are_recognised_by_name_or_pattern(self) -> None:
        for name in ("Widgetfile", "app.widget", "nested/dir/tool.widget"):
            with self.subTest(name), _structure({name: ""}) as structure:
                self.assertEqual(structure.build_systems, frozenset({"Widget build"}))
                self.assertEqual(structure.languages, WIDGET)
                self.assertEqual(structure.recognised_by, {"Widget": (f"build file {name.rsplit('/', 1)[-1]}",)})

    def test_a_pattern_must_match_the_whole_name(self) -> None:
        with _structure({"app.widget.bak": "", "Widgetfile.old": ""}) as structure:
            self.assertEqual(structure.build_systems, frozenset())

    def test_build_directories_are_recognised_by_the_files_inside_them(self) -> None:
        with _structure({"App.wproj/project.data": "", "App.wproj/settings/user.data": ""}) as structure:
            self.assertEqual(structure.build_systems, frozenset({"Widget build"}))
            self.assertEqual(structure.recognised_by, {"Widget": ("build directory App.wproj",)})
            # The build directory's own files are not reported as unrecognised.
            self.assertEqual(structure.unrecognised_suffixes, ())


def _build_files(files: Mapping[str, str]) -> list[tuple[str, str]]:
    with temp_project(files) as root:
        return sorted((found.origin.path, found.build_system) for found in make_context(root).facts.of(BuildFile))


class BuildFileFactTests(unittest.TestCase):
    def test_a_file_another_build_system_generates_beside_it_shows_no_build(self) -> None:
        """erlang.mk writes the rebar.config in its own folder; the build files after it still show."""
        files = {"sub/erlang.mk": "", "sub/rebar.config": "", "tools/CMakeLists.txt": "", "tools/main.c": ""}
        self.assertEqual(_build_files(files), [("sub/erlang.mk", "erlang.mk"), ("tools/CMakeLists.txt", "CMake")])

    def test_a_build_directory_is_one_build_file_however_many_files_it_holds(self) -> None:
        files = {"App.xcodeproj/project.pbxproj": "", "App.xcodeproj/xcshareddata/a.xcscheme": ""}
        self.assertEqual(_build_files(files), [("App.xcodeproj/", "Xcode")])

    def test_a_file_s_other_build_systems_still_show_when_one_is_left_out(self) -> None:
        """A go.mod with no Go code is not Go's (#980), but it is still in the Xcode project around it."""
        self.assertEqual(_build_files({"App.xcodeproj/go.mod": "module x\n"}), [("App.xcodeproj/", "Xcode")])


class SuffixTests(unittest.TestCase):
    def test_an_ambiguous_suffix_counts_only_once_the_ecosystem_is_recognised(self) -> None:
        with _structure({"script.wi": ""}) as structure:
            self.assertEqual(structure.languages, frozenset())
            self.assertEqual(structure.unrecognised_suffixes, ((".wi", 1),))
        with _structure({"script.wi": "", "main.wdg": ""}) as structure:
            self.assertEqual(structure.languages, WIDGET)
            self.assertEqual(structure.recognised_by, {"Widget": (".wdg files", ".wi files")})
            self.assertEqual(structure.unrecognised_suffixes, ())

    def test_an_ambiguous_suffix_without_a_language_adds_none(self) -> None:
        """CMake code is a format, which adds no language; a header alone is C (see tests/test_c_and_cxx.py)."""
        with _structure({"CMakeLists.txt": "", "include/app.h": "", "cmake/Warnings.cmake": ""}) as structure:
            self.assertEqual(structure.languages, frozenset({"C"}))
            self.assertEqual(
                structure.recognised_by,
                {"C": ("build file CMakeLists.txt", ".h files"), "CMake": (".cmake files", "CMakeLists.txt files")},
            )
            self.assertEqual(structure.unrecognised_suffixes, ())
        with _structure({"include/app.h": ""}) as structure:
            self.assertEqual(structure.languages, frozenset())
            self.assertEqual(structure.unrecognised_suffixes, ((".h", 1),))


class ContentProbeTests(unittest.TestCase):
    def test_a_probe_recognises_what_file_names_cannot_show(self) -> None:
        with _structure({"manifest.toml": "[widget]\nname = 'app'\n"}) as structure:
            # Languages outside the probe's ecosystem (Gadget) are ignored; the TOML manifest is a format.
            self.assertEqual(structure.languages, WIDGET)
            self.assertEqual(structure.recognised_by, {"Data": (".toml files",), "Widget": ("content",)})

    def test_a_probe_that_finds_nothing_recognises_nothing(self) -> None:
        with _structure({"manifest.toml": "[package]\n"}) as structure:
            self.assertEqual(structure.languages, frozenset())
            self.assertEqual(structure.recognised_by, {"Data": (".toml files",)})

    def test_a_probe_reads_only_the_head_of_a_file(self) -> None:
        with temp_project({"big.txt": "a" * 10_000 + "[widget]"}) as root:
            head = Project(root).read_head("big.txt")
        self.assertEqual(len(head), 4096)
        self.assertNotIn("[widget]", head)


class UnrecognisedSuffixTests(unittest.TestCase):
    def test_suffixes_of_no_ecosystem_are_counted_most_common_first(self) -> None:
        files = {
            "src/a.odin": "",
            "src/b.odin": "",
            "tools/c.nim": "",
            "tools/d.awk": "",
            "README.md": "",
            "docs/logo.PNG": "",
            "config.h.in": "",
            "src/main.cpp~": "",
            "LICENSE": "",
            "meson.build": "project('app', 'c')\n",
        }
        with _structure(files) as structure:
            self.assertEqual(structure.unrecognised_suffixes, ((".odin", 2), (".awk", 1), (".nim", 1)))
            mapped = structure.as_dict()
        self.assertEqual(
            mapped["unrecognised_suffixes"],
            [{"suffix": ".odin", "files": 2}, {"suffix": ".awk", "files": 1}, {"suffix": ".nim", "files": 1}],
        )
        self.assertEqual(mapped["ecosystems"], {"C": ["build file meson.build"], "Meson": ["meson.build files"]})

    def test_a_suffix_a_source_has_is_recognised_on_a_file_that_is_no_source(self) -> None:
        """A `.ts` video beside TypeScript is binary, so no source, but its suffix is no unknown language."""
        with _structure({"src/a.ts": "export {};\n", "media/clip.ts": "G\x00\x00\x10"}) as structure:
            self.assertEqual(structure.unrecognised_suffixes, ())

    def test_a_version_number_is_no_suffix(self) -> None:
        """A file named for a version (`3.12.0`, pyenv) has no suffix (#198, #241)."""
        files = {"plugins/python-build/share/python-build/3.12.0": "", "share/2.7.18": "", "a.nim": ""}
        with _structure(files) as structure:
            self.assertEqual(structure.unrecognised_suffixes, ((".nim", 1),))
        # A release tail (`3.13.0t`, `3.4-dev`) is part of the version; a digit-led suffix after a name is not (`.4th`).
        tails = ("3.13.0t", "3.4-dev", "pypy3.10-7.3.13-src", "2.1.0-beta-src", "anaconda3-2024.06-1", "9.4.0-0")
        files = {**{f"share/python-build/{name}": "" for name in tails}, "src/words.4th": ""}
        with _structure(files) as structure:
            self.assertEqual(structure.unrecognised_suffixes, ((".4th", 1),))

    def test_a_suffix_an_ecosystem_reads_in_any_case_is_recognised(self) -> None:
        """`.XSD` is read as `.xsd` (#241)."""
        with _structure({"schemas/a.XSD": "<xs:schema/>\n", "schemas/b.xsd": "<xs:schema/>\n"}) as structure:
            self.assertEqual(structure.unrecognised_suffixes, ())

    def test_erlang_term_files_are_the_beam_ecosystems(self) -> None:
        """`.app` and `relx.config` are Erlang term files: the ecosystem's, adding no language (#241)."""
        files = {"rebar.config": "{deps, []}.\n", "src/a.erl": "-module(a).\n", "ebin/a.app": "", "relx.config": ""}
        with _structure(files) as structure:
            self.assertEqual(structure.unrecognised_suffixes, ())

    def test_common_test_specs_and_r_test_files_are_their_ecosystems(self) -> None:
        """`.spec` is a Common Test spec; `.Rraw` and `.Rout.save` are R test files (#241)."""
        cases = {
            "BEAM": {"rebar.config": "{deps, []}.\n", "src/a.erl": "-module(a).\n", "test/cowboy.spec": ""},
            "R": {
                "DESCRIPTION": "Package: shop\n",
                "R/a.R": "",
                "inst/tests/tests.Rraw": "",
                "tests/main.Rout.save": "",
            },
        }
        for name, files in cases.items():
            with self.subTest(ecosystem=name), _structure(files) as structure:
                self.assertEqual(structure.unrecognised_suffixes, ())


class ClaimConflictTests(unittest.TestCase):
    def test_built_in_ecosystems_claim_no_file_twice(self) -> None:
        self.assertEqual(claim_conflicts(BUILT_IN), [])

    def _rejected(self, **claims: object) -> str:
        # The test passes claims of any type.
        ecosystem = Ecosystem(label="Widget", languages=WIDGET, **claims)  # type: ignore[arg-type]
        with isolated_registry(), self.assertRaises(RegistryError) as raised:
            register(ecosystem)
        return str(raised.exception)

    def test_an_ecosystem_must_not_claim_another_ones_build_files(self) -> None:
        cases = {
            "the same name": ("CMakeLists.txt", "build file CMakeLists.txt is already claimed by CMake"),
            "an overlapping pattern": ("CMake*.txt", "build file CMake*.txt overlaps CMakeLists.txt of CMake"),
        }
        for case, (name, expected) in cases.items():
            with self.subTest(case):
                system = BuildSystem(name="Widget build", files=(name,), languages=WIDGET)
                self.assertEqual(self._rejected(build_systems=(system,)), f"Widget: {expected}")

    def test_an_ecosystem_must_not_claim_another_ones_source_suffixes(self) -> None:
        for claims in ({"source_suffixes": {".py": "Widget"}}, {"ambiguous_suffixes": {".py": "Widget"}}):
            with self.subTest(claims=claims):
                self.assertEqual(self._rejected(**claims), "Widget: source suffix .py is already claimed by Python")

    def test_ecosystems_may_share_ambiguous_suffixes_and_build_systems(self) -> None:
        ecosystem = Ecosystem(
            label="Widget", languages=WIDGET, build_systems=(CMAKE,), ambiguous_suffixes={".h": "Widget"}
        )
        with isolated_registry():
            register(ecosystem)


class FormatRecognitionTests(unittest.TestCase):
    """A format's files add no language, are read in hidden configuration directories too, and sit beside languages."""

    def test_a_formats_files_make_it_the_projects_format_not_its_language(self) -> None:
        with _structure({"src/a.wdata": "", "src/main.wdg": ""}) as structure:
            self.assertEqual((structure.languages, structure.formats), (WIDGET, frozenset({"WDATA"})))
            self.assertEqual(structure.languages_and_formats, WIDGET | {"WDATA"})
            self.assertEqual(structure.recognised_by, {"Widget": (".wdg files",), "Widget data": (".wdata files",)})
            [unit] = structure.units
            self.assertEqual((unit.languages, unit.formats), (WIDGET, frozenset({"WDATA"})))
            mapped = structure.as_dict()
        self.assertEqual((mapped["languages"], mapped["formats"]), (["Widget"], ["WDATA"]))
        self.assertEqual(
            mapped["units"],
            [{"directory": ".", "role": "product", "build_systems": [], "languages": ["Widget"], "formats": ["WDATA"]}],
        )

    def test_hidden_directories_are_read_as_product_code_but_tool_state(self) -> None:
        """Every hidden directory but tool state and caches is read (#810)."""
        files = {".github/settings.wdata": "", ".github/scripts/run.wdg": "", ".cache/a.wdata": "", "README.md": ""}
        with _context(files) as context:
            self.assertEqual((context.structure.languages, context.structure.formats), (WIDGET, {"WDATA"}))
            sources = sorted((found.path, found.language, found.role) for found in context.facts.of(SourceFile))
            self.assertEqual(
                sources, [(".github/scripts/run.wdg", "Widget", "ci"), (".github/settings.wdata", "WDATA", "ci")]
            )
            [unit] = context.facts.of(Unit)
            self.assertEqual((unit.directory, unit.languages, unit.formats), (".", WIDGET, frozenset({"WDATA"})))

    def test_vendored_data_adds_no_format(self) -> None:
        with _structure({"third_party/lib/a.wdata": "", "src/b.wdata": ""}) as structure:
            self.assertEqual(structure.formats, frozenset({"WDATA"}))
            self.assertEqual(structure.vendored, ("third_party/lib/a.wdata",))
        with _structure({"third_party/lib/a.wdata": ""}) as structure:
            self.assertEqual((structure.formats, structure.unrecognised_suffixes), (frozenset(), ()))

    def test_a_formats_suffix_is_never_unrecognised(self) -> None:
        with _structure({"a.wdata": "", "b.odin": ""}) as structure:
            self.assertEqual(structure.unrecognised_suffixes, ((".odin", 1),))
