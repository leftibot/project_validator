from __future__ import annotations

import importlib
import pkgutil
import unittest
from pathlib import Path

from emptyproof import checks
from emptyproof.core import Check, Result, Status, check, repository_check
from emptyproof.ecosystems import BUILT_IN, applies_to, isolated_registry, registered
from emptyproof.plugins import PluginError, Plugins, discover
from emptyproof.runner import run_check
from tests.support import ECOSYSTEM_PLUGIN, make_context, temp_project

CHECK_MODULES = tuple(sorted(info.name for info in pkgutil.iter_modules(checks.__path__)))
CHECK_TESTS = Path(__file__).parent / "checks"
KEBAB_CASE = r"^[a-z0-9]+(?:-[a-z0-9]+)*$"

PLUGIN = """
from emptyproof.ci import CiProvider
from emptyproof.core import Result, check

EXAMPLE_CI = CiProvider(name="Example CI", files=("example-ci.yml",))


@check(name="readme", description="Has a README")
def readme(context):
    return Result.passed("ok") if context.project.exists("README.md") else Result.failed("missing")
"""


class DiscoverTests(unittest.TestCase):
    def test_discovers_built_in_checks_and_providers(self) -> None:
        plugins = discover()
        self.assertEqual(len(plugins.checks), len(CHECK_MODULES))
        self.assertTrue({"GitHub Actions", "GitLab CI", "Travis CI"} <= {p.name for p in plugins.providers})

    def test_every_built_in_check_module_defines_exactly_one_check(self) -> None:
        for name in CHECK_MODULES:
            with self.subTest(module=name):
                module = importlib.import_module(f"{checks.__name__}.{name}")
                self.assertEqual(len([value for value in vars(module).values() if isinstance(value, Check)]), 1)

    def test_a_check_keeps_its_description_and_languages(self) -> None:
        made = check(name="n", description="Has a thing", languages=frozenset({"C"}))(lambda _: Result.passed(""))
        self.assertEqual((made.description, made.languages), ("Has a thing", frozenset({"C"})))
        repository = repository_check(name="r", description="Has another")(made.run)
        self.assertEqual((repository.name, repository.description), ("r", "Has another"))

    def test_built_in_check_names_are_unique_and_kebab_case(self) -> None:
        names = [found.name for found in discover().checks]
        self.assertEqual(len(names), len(set(names)))
        for name in names:
            with self.subTest(check=name):
                self.assertRegex(name, KEBAB_CASE)

    def test_every_built_in_check_module_has_its_own_test_file(self) -> None:
        for name in CHECK_MODULES:
            with self.subTest(module=name):
                self.assertTrue((CHECK_TESTS / f"test_{name}.py").is_file())

    def test_loads_extra_plugin_directories(self) -> None:
        with temp_project({"readme.py": PLUGIN}) as directory:
            plugins = discover([directory])
        self.assertIn("readme", [c.name for c in plugins.checks])
        self.assertIn("Example CI", [p.name for p in plugins.providers])

    def test_plugins_of_one_name_in_two_directories_are_two_modules(self) -> None:
        files = {f"{folder}/p.py": PLUGIN.replace('"readme"', f'"readme-{folder}"') for folder in ("one", "two")}
        with temp_project(files) as root:
            found = {c.name: c for c in discover([root / "one", root / "two"]).checks}
        one, two = found["readme-one"], found["readme-two"]
        self.assertNotEqual(one.run.__module__, two.run.__module__)

    def test_rejects_a_duplicate_check_name(self) -> None:
        with temp_project({"a.py": PLUGIN, "b.py": PLUGIN}) as directory, self.assertRaises(PluginError) as raised:
            discover([directory])
        self.assertEqual(str(raised.exception), "duplicate check name: readme")

    def test_rejects_several_duplicate_check_names_together(self) -> None:
        two = PLUGIN + PLUGIN.split("\n\n\n")[-1].replace("readme", "another")
        with temp_project({"a.py": two, "b.py": two}) as directory, self.assertRaises(PluginError) as raised:
            discover([directory])
        self.assertEqual(str(raised.exception), "duplicate check names: another, readme")

    def test_reports_broken_plugins(self) -> None:
        with (
            temp_project({"broken.py": "raise RuntimeError('boom')"}) as directory,
            self.assertRaisesRegex(PluginError, "boom"),
        ):
            discover([directory])

    def test_reports_missing_plugin_directories(self) -> None:
        with temp_project({}) as directory, self.assertRaisesRegex(PluginError, "does not exist"):
            discover([directory / "missing"])


CRYSTAL_PROJECT = {
    "shard.yml": "name: shop\nversion: 0.1.0\n",
    "src/shop.cr": "",
    ".github/workflows/ci.yml": (
        "jobs:\n  t:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: crystal-lang/install-crystal@v1\n"
        "        with:\n          crystal: '1.14.0'\n      - run: crystal tool format --check && crystal spec\n"
    ),
}


class EcosystemPluginTests(unittest.TestCase):
    def setUp(self) -> None:
        registry = isolated_registry()
        registry.__enter__()
        self.addCleanup(registry.__exit__, None, None, None)

    def _discover_crystal(self) -> Plugins:
        with temp_project({"crystal.py": ECOSYSTEM_PLUGIN}) as directory:
            return discover([directory])

    def test_a_plugin_ecosystem_is_registered_and_practices_apply_to_it(self) -> None:
        plugins = self._discover_crystal()
        self.assertEqual(
            [ecosystem.label for ecosystem in registered()],
            [*(ecosystem.label for ecosystem in BUILT_IN), "Crystal"],
        )
        formatting = next(found for found in plugins.checks if found.name == "code-formatting")
        self.assertIn("Crystal", formatting.languages)
        self.assertIn("Crystal", applies_to(formatting))

    def test_a_plugin_ecosystem_is_detected_and_judged(self) -> None:
        plugins = self._discover_crystal()
        checks = {found.name: found for found in plugins.checks}
        with temp_project(CRYSTAL_PROJECT) as root:
            context = make_context(root)
            self.assertEqual(context.structure.languages, frozenset({"Crystal"}))
            self.assertEqual(context.structure.build_systems, frozenset({"Shards"}))
            self.assertEqual(
                run_check(checks["code-formatting"], context),
                Result.passed("CI enforces the crystal tool format style"),
            )
            self.assertEqual(run_check(checks["coverage"], context).status, Status.SKIP)
            self.assertIn("1.14.0", run_check(checks["platform-matrix"], context).message)

    def test_loading_a_plugin_again_replaces_its_ecosystem(self) -> None:
        self._discover_crystal()
        self._discover_crystal()
        self.assertEqual(
            [ecosystem.label for ecosystem in registered()],
            [*(ecosystem.label for ecosystem in BUILT_IN), "Crystal"],
        )

    def test_rejects_an_ecosystem_with_a_built_in_label(self) -> None:
        clash = ECOSYSTEM_PLUGIN.replace('label="Crystal"', 'label="Python"')
        with (
            temp_project({"clash.py": clash}) as directory,
            self.assertRaisesRegex(PluginError, "Python is a built-in ecosystem"),
        ):
            discover([directory])

    def test_rejects_two_plugin_ecosystems_with_the_same_label(self) -> None:
        with (
            temp_project({"a.py": ECOSYSTEM_PLUGIN, "b.py": ECOSYSTEM_PLUGIN}) as directory,
            self.assertRaisesRegex(PluginError, "duplicate ecosystem label"),
        ):
            discover([directory])

    def test_rejects_an_ecosystem_that_claims_another_ones_files(self) -> None:
        clash = ECOSYSTEM_PLUGIN.replace('{".cr": "Crystal"}', '{".cr": "Crystal", ".rs": "Crystal"}')
        with (
            temp_project({"clash.py": clash}) as directory,
            self.assertRaisesRegex(PluginError, "Crystal: source suffix .rs is already claimed by Rust"),
        ):
            discover([directory])

    def test_the_registry_is_restored_after_isolation(self) -> None:
        with isolated_registry():
            self._discover_crystal()
        self.assertEqual(registered(), BUILT_IN)
