"""pytest's settings for the unittest suite (`python -m unittest` never reads this file).

Under `-x` (mutmut always passes it), a unittest test stops at its first failing subtest, as unittest's failfast does;
otherwise a mutant killed by a whole-matrix test's first layout would still pay for every other layout (#307).

Under mutmut, each call of a mutated function adds trampoline frames, so readers that recurse to their nesting limits
(the shell reader needs about 640 of Python's 1,000 frames) would overflow. The limit is raised under mutmut only, so
an ordinary run still tests that no nesting exhausts the stack.

Each test starts from the state collection left (`fresh_state`), so no test depends on what ran before it (#541);
pytest-randomly shuffles the order to expose any that would.
"""

from __future__ import annotations

import copy
import importlib
import sys
from dataclasses import dataclass
from types import ModuleType
from typing import Any

import pytest
from _pytest.unittest import TestCaseFunction


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_setup(item: pytest.Item) -> None:
    # pytest passes the item to unittest as its result, and unittest's subTest stops on `result.failfast`.
    if isinstance(item, TestCaseFunction) and item.config.getoption("maxfail") == 1:
        item.failfast = True


# Room for mutmut's trampoline frames: a few per call, on the deepest chain an ordinary run takes.
_MUTATED_RECURSION_LIMIT = 5000


@dataclass(frozen=True)
class _Collected:
    """The package as collection left it (see `fresh_state`): the conditions diagram, its dimensions' values, and every
    top-level `functools.cache` and `lru_cache`."""

    diagram: dict[str, Any]
    values: dict[str, list[str]]
    caches: tuple[Any, ...]


_COLLECTED = pytest.StashKey[_Collected]()


def pytest_collection_finish(session: pytest.Session) -> None:
    # Collection imported the project; a mutated module imports mutmut's trampoline.
    if "mutmut.mutation.trampoline" in sys.modules:
        sys.setrecursionlimit(max(sys.getrecursionlimit(), _MUTATED_RECURSION_LIMIT))
    session.config.stash[_COLLECTED] = _collected()


def _collected() -> _Collected:
    """The package once every module is imported, which extends the dimensions (`conditions.extend`) and adds the
    test modules' conditions to the diagram. Done outside any test so mutmut credits no test with import-time code."""
    from emptyproof.facts import conditions
    from tests.support import package_modules

    modules = [importlib.import_module(module) for module in package_modules()]
    values = {dimension: list(known) for dimension, known in conditions.DIMENSIONS.items()}
    return _Collected(copy.deepcopy(vars(conditions._DIAGRAM)), values, _caches(modules))


def _caches(modules: list[ModuleType]) -> tuple[Any, ...]:
    """The top-level caches of `modules`, each once; found rather than listed so a new one is cleared too."""
    found = (value for module in modules for value in vars(module).values())
    return tuple({id(value): value for value in found if callable(getattr(value, "cache_clear", None))}.values())


@pytest.fixture(autouse=True)
def fresh_state(request: pytest.FixtureRequest) -> None:
    """Restore the state collection left and clear every cache, the component caches `components.forget` clears too.

    It runs no package function, `forget` included: mutmut credits a test with every function run during it, setup
    included."""
    from emptyproof import components
    from emptyproof.facts import conditions

    collected = request.config.stash[_COLLECTED]
    for cached in (*collected.caches, *components._caches):
        cached.cache_clear()
    vars(conditions._DIAGRAM).update(copy.deepcopy(collected.diagram))
    for dimension, known in collected.values.items():
        conditions._VALUES[dimension][:] = known
