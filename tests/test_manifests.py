"""Reading manifests: JSON or YAML documents that are mappings (#913)."""

from __future__ import annotations

import unittest

from project_validator.facts.manifests import read_mapping


class ReadMappingTests(unittest.TestCase):
    def test_a_json_or_yaml_mapping(self) -> None:
        for text in ('{"name": "x"}', "name: x\n", '{\t"name": "x"}'):
            with self.subTest(text=text):
                self.assertEqual(read_mapping(text), {"name": "x"})

    def test_anything_else_is_none(self) -> None:
        for text in ("[1, 2]\n", "just text\n", "a: [\n", "5\n"):
            with self.subTest(text=text):
                self.assertIsNone(read_mapping(text))
