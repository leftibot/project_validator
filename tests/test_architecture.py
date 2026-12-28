"""The structure that keeps ecosystems and practices apart: profiles hold ecosystem knowledge, checks stay generic."""

from __future__ import annotations

import ast
import importlib
import pkgutil
import sys
import unittest
from collections import defaultdict
from pathlib import Path

from project_validator import ecosystems, policy_tables
from project_validator.ecosystems import BUILT_IN, PROFILES, Ecosystem, languages_of
from tests import layouts as tests_layouts
from tests.support import FIXTURES, PACKAGE, package_modules

TESTS = Path(__file__).parent
CHECKS = PACKAGE / "checks"
QUESTIONS = PACKAGE / "questions"
POLICY = PACKAGE / "policy"
# Outside those folders, the modules that judge or score (#899).
JUDGING_MODULES = (PACKAGE / "core.py", PACKAGE / "judging.py")
# Other modules of `checks/` and `questions/` that read text by regex, and what they read; may only shrink (#537).
REGEX_READERS = {
    "checks/dependency_management": "vendored notice file names and .gitmodules",
    "questions/fuzz_corpus": "README badges and seed files",
    "questions/fuzzing": "ctest's own -R and -E regexes, and libFuzzer options in a test's words",
    "questions/pinning": "the form of an action's ref",
}
# Regex over text: `re`, and the matchers of `text.pattern`s.
REGEX_IMPORTS = frozenset(
    {
        "re",
        "project_validator.text.pattern",
        "project_validator.text.matching_names",
    }
)
# Reads of other objects' private attributes in tests (ruff's SLF001); may only fall (#608).
PRIVATE_ACCESSES_IN_TESTS = 46
PROFILE_MODULES = frozenset(
    f"project_validator.ecosystems.{module.name}"
    for module in pkgutil.iter_modules(ecosystems.__path__)
    if module.name != "model"
)


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            found |= {node.module, *(f"{node.module}.{alias.name}" for alias in node.names)}
        elif isinstance(node, ast.Import):
            found |= {alias.name for alias in node.names}
    return found


def _is_strings(node: ast.expr) -> bool:
    """A tuple, list or set (or `frozenset`/`tuple` of one) of two or more string literals."""
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in {"frozenset", "tuple"}:
        node = node.args[0] if len(node.args) == 1 else node
    elts = node.elts if isinstance(node, ast.Tuple | ast.List | ast.Set) else []
    return len(elts) >= 2 and all(isinstance(elt, ast.Constant) and isinstance(elt.value, str) for elt in elts)


def _is_table(node: ast.expr) -> bool:
    """A dict (or `MappingProxyType` of one) of two or more entries keyed by string literals or names of them
    (`POWERSHELL`, #899)."""
    if isinstance(node, ast.Call) and len(node.args) == 1:
        node = node.args[0]
    keys = node.keys if isinstance(node, ast.Dict) else []
    return len(keys) >= 2 and all(
        isinstance(key, ast.Name) or (isinstance(key, ast.Constant) and isinstance(key.value, str)) for key in keys
    )


def _is_number(node: ast.expr) -> bool:
    """A number literal (or its negation) other than 0 and 1; booleans are not numbers here."""
    value = node.operand if isinstance(node, ast.UnaryOp) else node
    return isinstance(value, ast.Constant) and type(value.value) in {int, float} and value.value not in {0, 1}


def _policy_constants(path: Path) -> set[str]:
    """`module.NAME` for each module-level constant in `path` that looks like a policy value."""
    module = ".".join(path.relative_to(PACKAGE.parent).with_suffix("").parts)
    found = set()
    for statement in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(statement, ast.Assign):
            target, value = statement.targets[0], statement.value
        elif isinstance(statement, ast.AnnAssign) and statement.value is not None:
            target, value = statement.target, statement.value
        else:
            continue
        if isinstance(target, ast.Name) and (_is_number(value) or _is_strings(value) or _is_table(value)):
            found.add(f"{module}.{target.id}")
    return found - {f"{module}.__all__"}


def _normalised_body(function: ast.FunctionDef) -> str:
    """A function's body without its docstring, its parameters renamed by position."""
    arguments = function.args
    every = [*arguments.posonlyargs, *arguments.args, *arguments.kwonlyargs, arguments.vararg, arguments.kwarg]
    renamed = {argument.arg: f"_{index}" for index, argument in enumerate(every) if argument is not None}
    body = function.body[1:] if ast.get_docstring(function) is not None else function.body
    copy = ast.parse("\n".join(map(ast.unparse, body)))
    for node in ast.walk(copy):
        if isinstance(node, ast.Name) and node.id in renamed:
            node.id = renamed[node.id]
    return f"{len(renamed)}:{ast.unparse(copy)}"


def _test_functions() -> dict[str, set[str]]:
    """Each normalised body of a function in the test code, with the modules defining it; `# duplicate: ok` on the
    `def` line leaves a function out."""
    modules: dict[str, set[str]] = defaultdict(set)
    for path in sorted(TESTS.rglob("*.py")):
        if FIXTURES in path.parents:
            continue
        text = path.read_text(encoding="utf-8")
        lines = text.splitlines()
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.FunctionDef) and "# duplicate: ok" not in lines[node.lineno - 1]:
                modules[_normalised_body(node)].add(str(path.relative_to(TESTS)))
    return modules


def _own_code() -> list[Path]:
    """Every Python file of the validator, its reports and its tests, fixtures aside."""
    roots = (PACKAGE, PACKAGE.parent / "project_reports", TESTS)
    return sorted(path for root in roots for path in root.rglob("*.py") if FIXTURES not in path.parents)


def _bound(statement: ast.stmt) -> list[str]:
    """The names a statement of a module or class body binds: a definition, or an assignment's names. Overloads and
    property setters and deleters rebind on purpose."""
    if isinstance(statement, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
        decorators = [ast.unparse(found) for found in statement.decorator_list]
        rebinds = (
            found in {"overload", "typing.overload"} or found.endswith((".setter", ".deleter")) for found in decorators
        )
        return [] if any(rebinds) else [statement.name]
    if isinstance(statement, ast.Assign):
        return [target.id for target in statement.targets if isinstance(target, ast.Name)]
    if isinstance(statement, ast.AnnAssign) and statement.value is not None and isinstance(statement.target, ast.Name):
        return [statement.target.id]
    return []


def _bound_twice(path: Path) -> list[str]:
    """`owner.name` for each name bound twice in one module or class body (not inside `if` or `try`)."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    bodies = [
        ("module", tree.body),
        *((node.name, node.body) for node in ast.walk(tree) if isinstance(node, ast.ClassDef)),
    ]
    twice = []
    for owner, body in bodies:
        names = [name for statement in body for name in _bound(statement)]
        twice += sorted(f"{owner}.{name}" for name in set(names) if names.count(name) > 1)
    return twice


def _private_accesses(path: Path) -> int:
    """How often `path` reads another object's private attribute (ruff's SLF001): `x._name`, not `self._name`."""
    count = 0
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if not isinstance(node, ast.Attribute) or not node.attr.startswith("_") or node.attr.startswith("__"):
            continue
        owner = node.value
        own = isinstance(owner, ast.Name) and owner.id in {"self", "cls", "mcs"}
        parent = isinstance(owner, ast.Call) and isinstance(owner.func, ast.Name) and owner.func.id == "super"
        count += node.attr != "_" and not own and not parent
    return count


def _check_kinds(path: Path) -> set[str]:
    """How the module's checks are made: `answered_check`, `repository_check` or a plain `check`."""
    kinds = {"answered_check", "repository_check", "check"}
    calls = (node.func for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))) if isinstance(node, ast.Call))
    return {call.id for call in calls if isinstance(call, ast.Name) and call.id in kinds}


def _check_modules() -> list[Path]:
    return sorted(path for path in CHECKS.glob("*.py") if path.stem != "__init__")


def _is_profile(module: str) -> bool:
    return any(module == profile or module.startswith(f"{profile}.") for profile in PROFILE_MODULES)


def _import_fresh(module: str) -> None:
    """Import `module` as if nothing of the package were imported yet, then put the original modules back."""
    saved = dict(sys.modules)
    try:
        for name in [name for name in sys.modules if name.split(".")[0] == "project_validator"]:
            del sys.modules[name]
        importlib.import_module(module)
    finally:
        sys.modules.clear()
        sys.modules.update(saved)


class ArchitectureTests(unittest.TestCase):
    def test_checks_never_import_an_ecosystem_profile(self) -> None:
        for path in sorted(CHECKS.glob("*.py")):
            with self.subTest(check=path.stem):
                profiles = sorted(module for module in _imported_modules(path) if _is_profile(module))
                self.assertEqual(profiles, [])

    def test_checks_never_name_languages(self) -> None:
        """Even a one-ecosystem practice (cxx-extensions) gets its languages from the registry or its components."""
        languages = languages_of(BUILT_IN)
        for path in sorted(CHECKS.glob("*.py")):
            with self.subTest(check=path.stem):
                text = path.read_text(encoding="utf-8")
                self.assertNotIn("project_validator.ecosystems.C_FAMILY", _imported_modules(path))
                self.assertNotRegex(text, r"languages=(?:frozenset\(\s*)?[{\[(]")
                self.assertEqual([language for language in languages if f'"{language}"' in text], [])

    def test_every_check_is_answered_or_of_the_repository(self) -> None:
        """A plain `check` with its own logic is the shape #537 retired."""
        kinds = {path.stem: _check_kinds(path) for path in _check_modules()}
        plain = {stem for stem, made in kinds.items() if not made or made - {"answered_check", "repository_check"}}
        self.assertEqual(plain, set())

    def test_only_repository_checks_and_listed_modules_use_regex(self) -> None:
        """Commands are claimed by argv (facts/arguments.py); a regex over command text also matches an `echo`."""
        repository = {f"checks/{path.stem}" for path in _check_modules() if "repository_check" in _check_kinds(path)}
        allowed = repository | set(REGEX_READERS)
        found = {
            f"{path.parent.name}/{path.stem}"
            for path in sorted([*CHECKS.glob("*.py"), *QUESTIONS.glob("*.py")])
            if _imported_modules(path) & REGEX_IMPORTS
        }
        self.assertEqual(found - allowed, set())
        self.assertEqual(set(REGEX_READERS) - found, set(), "a module no longer uses regex: drop it from the list")

    def test_policy_values_are_tables_or_allowed_constants(self) -> None:
        """Values that decide a result live in policy/*.toml (#538); policy/allowed_constants.toml names the rest."""
        allowed = {name for names in policy_tables.load("allowed_constants").values() for name in names}
        paths = sorted(
            {*(path for folder in (POLICY, QUESTIONS, CHECKS) for path in folder.glob("*.py")), *JUDGING_MODULES}
        )
        found = set().union(*map(_policy_constants, paths))
        self.assertEqual(found - allowed, set(), "move it to a policy table, or name it in allowed_constants.toml")
        for name in sorted(allowed):
            module, _, constant = name.rpartition(".")
            with self.subTest(constant=name):
                self.assertTrue(hasattr(importlib.import_module(module), constant), "gone: drop it from the list")

    def test_no_function_is_copied_into_three_test_modules(self) -> None:
        """jscpd misses short helpers (#539): a body three modules define belongs in tests/support.py."""
        copied = {body: sorted(found) for body, found in _test_functions().items() if len(found) >= 3}
        self.assertEqual(copied, {}, "move it to tests/support.py, or mark a per-module test `# duplicate: ok`")

    def test_no_name_is_bound_twice_in_one_body(self) -> None:
        """The second definition silently replaces the first (#608)."""
        twice = {str(path.relative_to(PACKAGE.parent)): found for path in _own_code() if (found := _bound_twice(path))}
        self.assertEqual(twice, {})

    def test_tests_read_private_attributes_ever_less(self) -> None:
        """Tests reaching into private attributes (#608) may only fall: lower the count when it does."""
        found = sum(_private_accesses(path) for path in _own_code() if TESTS in path.parents)
        self.assertEqual(found, PRIVATE_ACCESSES_IN_TESTS)

    def test_every_module_imports_on_its_own(self) -> None:
        """An import cycle shows up only for the module that is imported first, so each one is tried first."""
        for module in package_modules():
            with self.subTest(module=module):
                _import_fresh(module)


class ProfileTests(unittest.TestCase):
    """A profile is found by its module, so adding one edits no shared list."""

    def test_each_profile_module_defines_one_ecosystem(self) -> None:
        for name in sorted(PROFILES):
            module = importlib.import_module(f"project_validator.ecosystems.{name}")
            with self.subTest(profile=name):
                found = {id(value) for value in vars(module).values() if isinstance(value, Ecosystem)}
                self.assertEqual(found, {id(PROFILES[name])})

    def test_every_profile_is_built_in(self) -> None:
        self.assertEqual(set(BUILT_IN), set(PROFILES.values()))
        self.assertEqual({f"project_validator.ecosystems.{name}" for name in PROFILES}, PROFILE_MODULES)

    def test_every_profile_has_test_layouts(self) -> None:
        layouts = {module.name for module in pkgutil.iter_modules(tests_layouts.__path__)} - {"model"}
        self.assertEqual(layouts, set(PROFILES))
