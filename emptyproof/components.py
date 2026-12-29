"""Components (command expanders, actions, settings readers, tools, questions), found in their modules, never listed.

Built-in ones live in `_PACKAGES` or in the profile of the only language that uses them (docs/architecture.md);
a plugin's live in its own module (`add_plugin_modules`).
"""

from __future__ import annotations

import importlib
import pkgutil
import weakref
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from functools import cache
from types import ModuleType
from typing import Any, cast

# The packages whose modules may define components, besides the profiles.
_PACKAGES = (
    "emptyproof.build_systems",
    "emptyproof.c_family",
    "emptyproof.ci",
    "emptyproof.tools",
    "emptyproof.questions",
)
# Plugin modules, by name: a plugin loaded again replaces its earlier module.
_plugins: dict[str, ModuleType] = {}


def _built_in_modules() -> Iterator[ModuleType]:
    from emptyproof.ecosystems import PROFILES

    for package_name in _PACKAGES:
        package = importlib.import_module(package_name)
        for info in sorted(pkgutil.iter_modules(package.__path__), key=lambda module: module.name):
            yield importlib.import_module(f"{package_name}.{info.name}")
    for name in PROFILES:
        profile = importlib.import_module(f"emptyproof.ecosystems.{name}")
        yield profile
        # A profile that is a package keeps its components in its modules.
        for info in sorted(pkgutil.iter_modules(getattr(profile, "__path__", [])), key=lambda module: module.name):
            yield importlib.import_module(f"{profile.__name__}.{info.name}")


# Every cache computed from the known components, cleared together (see `component_cache`).
_caches: weakref.WeakSet[Any] = weakref.WeakSet()


def component_cache[**P, R](compute: Callable[P, R]) -> Callable[P, R]:
    """`functools.cache` for values computed from the known components or ecosystems; `forget` clears them all."""
    cached = cache(compute)
    _caches.add(cached)
    return cast("Callable[P, R]", cached)


def forget() -> None:
    """Clear every `component_cache`, after the components or ecosystems change."""
    for cached in _caches:
        cached.cache_clear()


def add_plugin_modules(modules: Iterable[ModuleType]) -> None:
    """Make the components that plugin `modules` define known."""
    before = dict(_plugins)
    _plugins.update((module.__name__, module) for module in modules)
    # Every run adds its plugins, most often none: the caches stay valid while the plugins are the same.
    if _plugins != before:
        forget()


@contextmanager
def isolated_plugins() -> Iterator[None]:
    """Undo on exit every plugin module added inside (for tests)."""
    saved = dict(_plugins)
    try:
        yield
    finally:
        _plugins.clear()
        _plugins.update(saved)
        forget()


def _values(modules: Iterable[ModuleType]) -> Iterator[object]:
    """What `modules` define; a module may define a family of components as a tuple (one analyzer per NuGet
    package)."""
    for module in modules:
        for value in vars(module).values():
            yield from value if isinstance(value, tuple) else (value,)


@cache
def _built_in_values() -> tuple[object, ...]:
    """What the built-in modules define: they never change, so they are read once, whatever `forget` clears."""
    return tuple(_values(_built_in_modules()))


@component_cache
def known[T](kind: type[T]) -> tuple[T, ...]:
    """Every component of type `kind` that a built-in or plugin module defines."""
    found = (*_built_in_values(), *_values(_plugins.values()))
    # A component imported by several modules is found once; components need not be hashable.
    return tuple({id(value): value for value in found if isinstance(value, kind)}.values())


__all__ = ["add_plugin_modules", "component_cache", "forget", "isolated_plugins", "known"]
