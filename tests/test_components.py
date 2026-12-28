"""Components are found in their modules, and the caches built from them last while the plugins stay the same."""

from __future__ import annotations

import types
import unittest

from project_validator.components import add_plugin_modules, isolated_plugins, known
from project_validator.facts.tools import Tool


class _Widget:
    """A kind of component no built-in module defines."""


def _plugin(name: str, *widgets: _Widget) -> types.ModuleType:
    module = types.ModuleType(name)
    module.WIDGETS = widgets  # type: ignore[attr-defined]  # a module made at run time declares no WIDGETS
    return module


class KnownTests(unittest.TestCase):
    def test_adding_no_plugin_keeps_what_is_known(self) -> None:
        found = known(Tool)
        add_plugin_modules([])
        self.assertIs(known(Tool), found)

    def test_a_plugin_s_components_are_known_until_its_plugins_are_undone(self) -> None:
        widget = _Widget()
        with isolated_plugins():
            self.assertEqual(known(_Widget), ())
            add_plugin_modules([_plugin("widget_plugin", widget)])
            self.assertEqual(known(_Widget), (widget,))
            # The same module again changes nothing; a replacement module replaces its components.
            add_plugin_modules([_plugin("widget_plugin", widget)])
            self.assertEqual(known(_Widget), (widget,))
            other = _Widget()
            add_plugin_modules([_plugin("widget_plugin", other)])
            self.assertEqual(known(_Widget), (other,))
        self.assertEqual(known(_Widget), ())

    def test_built_in_components_are_found_once_each(self) -> None:
        tools = known(Tool)
        self.assertTrue(tools)
        self.assertEqual(len({id(tool) for tool in tools}), len(tools))
