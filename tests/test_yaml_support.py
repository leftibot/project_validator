from __future__ import annotations

import unittest
from unittest import mock

from project_validator import yaml_support
from project_validator.parsing import Span


class YamlSupportTests(unittest.TestCase):
    def test_a_missing_install_is_detected(self) -> None:
        with mock.patch("importlib.import_module", side_effect=ImportError):
            self.assertIsNone(yaml_support._import_yaml())

    def test_loading_without_pyyaml_explains_how_to_install_it(self) -> None:
        with mock.patch.object(yaml_support, "_yaml", None), self.assertRaises(yaml_support.YamlError) as raised:
            yaml_support.load("a: 1")
        self.assertEqual(str(raised.exception), yaml_support.MISSING_MESSAGE)

    def test_checking_without_pyyaml_explains_how_to_install_it(self) -> None:
        with mock.patch.object(yaml_support, "_yaml", None), self.assertRaises(yaml_support.YamlError) as raised:
            yaml_support.check_documents("a: 1")
        self.assertEqual(str(raised.exception), yaml_support.MISSING_MESSAGE)

    def test_invalid_yaml_is_reported_on_one_line(self) -> None:
        with self.assertRaises(yaml_support.YamlError) as raised:
            yaml_support.load("a: [unclosed\n")
        self.assertNotIn("\n", str(raised.exception))

    def test_an_escape_past_the_last_character_is_a_yaml_error_not_a_crash(self) -> None:
        """PyYAML passes `\\U99999999` to chr(), which raises ValueError (found by fuzzing)."""
        for check in (yaml_support.load, yaml_support.check_documents):
            with self.subTest(check=check.__name__), self.assertRaises(yaml_support.YamlError) as raised:
                check('a: 1\nb: "x\\U99999999"\n')
            self.assertIn("escape", str(raised.exception))
            self.assertEqual((raised.exception.line, raised.exception.column), (2, 4))

    def test_deep_nesting_is_a_yaml_error_not_a_crash(self) -> None:
        deep = (
            "[" * 5000 + "]" * 5000,
            "{a: " * 5000 + "1" + "}" * 5000,
            "".join("  " * i + "- \n" for i in range(5000)),
        )
        for text in deep:
            with self.subTest(text=text[:12]):
                with self.assertRaisesRegex(yaml_support.YamlError, "nested too deeply to read"):
                    yaml_support.load(text)
                with self.assertRaisesRegex(yaml_support.YamlError, "nested too deeply to read"):
                    yaml_support.check_documents(text)


class ValueTests(unittest.TestCase):
    """How CI readers take YAML values (#859)."""

    def test_a_list_or_one_item(self) -> None:
        self.assertEqual(yaml_support.one_or_many(["a", "b"]), ["a", "b"])
        self.assertEqual(yaml_support.one_or_many("a"), ["a"])
        self.assertEqual(yaml_support.one_or_many(None), [])
        self.assertEqual(yaml_support.items(["a"]), ["a"])
        self.assertEqual(yaml_support.items("a"), [])

    def test_a_scalar_as_written(self) -> None:
        for value, written in ((True, "true"), (False, "false"), (3, "3"), ("Yes", "Yes")):
            with self.subTest(value=value):
                self.assertEqual(yaml_support.scalar(value), written)

    def test_text_that_turns_a_setting_off(self) -> None:
        for value in ("", " 0", "false", "No", "OFF "):
            with self.subTest(value=value):
                self.assertTrue(yaml_support.turned_off(value))
        for value in ("1", "true", "on", "yes", "x"):
            with self.subTest(value=value):
                self.assertFalse(yaml_support.turned_off(value))


class PlacesTests(unittest.TestCase):
    TEXT = (
        "defaults: &defaults\n"
        "  image: gcc\n"
        "jobs:\n"
        "  test:\n"
        "    <<: *defaults\n"
        "    steps:\n"
        "      - uses: actions/checkout@v4\n"
        "      - run: |\n"
        "          make\n"
        "          ctest\n"
    )

    def test_each_key_is_placed_from_itself_through_its_value_and_each_item_at_itself(self) -> None:
        places = yaml_support.places(self.TEXT)
        self.assertEqual(places(("jobs", "test", "steps", 1, "run")), Span(8, 9, 11, 1))
        self.assertEqual(places(("jobs", "test", "steps", 0)), Span(7, 9, 8, 7))
        self.assertEqual(places(("jobs",)), Span(3, 1, 11, 1))

    def test_a_merged_key_is_placed_where_it_is_written(self) -> None:
        self.assertEqual(yaml_support.places(self.TEXT)(("jobs", "test", "image")), Span(2, 3, 2, 13))

    def test_a_place_the_document_does_not_have_is_none(self) -> None:
        places = yaml_support.places(self.TEXT)
        self.assertEqual([places(("jobs", "build")), places(("jobs", "test", "steps", 7)), places(())], [None] * 3)
        self.assertIsNone(yaml_support.places("a: [unclosed\n")(("a",)))


class TaggedTests(unittest.TestCase):
    def test_a_tagged_constructor_keeps_the_whole_tag_and_the_value(self) -> None:
        """Called directly: the loader builds its constructors once, so a run's first test alone would reach them."""
        import yaml

        from project_validator.yaml_support import _tagged

        loader = mock.Mock()
        construct = _tagged("!")
        for node, method in (
            (yaml.SequenceNode("!x", []), "construct_sequence"),
            (yaml.MappingNode("!x", []), "construct_mapping"),
            (yaml.ScalarNode("!x", "v"), "construct_scalar"),
        ):
            with self.subTest(method=method):
                found = construct(loader, "Ref", node)
                self.assertEqual(found, yaml_support.Tagged(tag="!Ref", value=getattr(loader, method).return_value))
                getattr(loader, method).assert_called_with(node)

    def test_local_tags_are_kept_as_tagged_values(self) -> None:
        document = yaml_support.load("a: !reference [.x, script]\nb: !Ref Name\nc: !Sub {x: 1}\n")
        self.assertEqual(
            document,
            {
                "a": yaml_support.Tagged(tag="!reference", value=[".x", "script"]),
                "b": yaml_support.Tagged(tag="!Ref", value="Name"),
                "c": yaml_support.Tagged(tag="!Sub", value={"x": 1}),
            },
        )

    def test_a_tagged_collection_as_a_key_is_a_yaml_error_not_a_crash(self) -> None:
        for text in ("? !t {a: 1}\n: x\n", "? !t [a]\n: x\n", "jobs:\n? !est:\n  run: x\n"):
            with self.subTest(text=text), self.assertRaisesRegex(yaml_support.YamlError, "unhashable key"):
                yaml_support.load(text)
        self.assertEqual(yaml_support.load("? !t a\n: x\n"), {yaml_support.Tagged("!t", "a"): "x"})

    def test_a_flow_entry_may_start_with_a_colon_and_json_keys_keep_their_values(self) -> None:
        text = 'a: [:x, :y]\nb: {"k":1, :z: 2}\nc: [ x:y ]\n'
        self.assertEqual(yaml_support.load(text), {"a": [":x", ":y"], "b": {"k": 1, ":z": 2}, "c": ["x:y"]})
        yaml_support.check_documents(text)
        with self.assertRaises(yaml_support.YamlError):
            yaml_support.check_documents("a: [: x]\n")


class TabTests(unittest.TestCase):
    """YAML 1.2 forbids tabs only in indentation; elsewhere a tab is white space like a space."""

    def test_a_tab_after_a_value_is_separation(self) -> None:
        """Every line ending in a tab (argocd-example-apps, #474)."""
        text = (
            "apiVersion: v1\t\nkind: Service\t\nmetadata:\t\n  name: guestbook-ui\t\nspec:\t\n  ports:\t\n"
            "  - port: 80\t\n    targetPort: 80\t\n  selector:\t\n    app: guestbook-ui\n"
        )
        expected = {
            "apiVersion": "v1",
            "kind": "Service",
            "metadata": {"name": "guestbook-ui"},
            "spec": {"ports": [{"port": 80, "targetPort": 80}], "selector": {"app": "guestbook-ui"}},
        }
        self.assertEqual(yaml_support.load(text), expected)
        yaml_support.check_documents(text)

    def test_a_tab_separates_words_values_and_comments(self) -> None:
        cases = {
            "a:\tb\n": {"a": "b"},
            "a: b\t# note\n": {"a": "b"},
            "a: two\twords\n": {"a": "two\twords"},
            "a\t: b\n": {"a": "b"},
            "-\tx\n": ["x"],
            "a: [x,\ty]\n": {"a": ["x", "y"]},
            "a: 1\n\t# note\n\t\nb: 2\n": {"a": 1, "b": 2},
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(yaml_support.load(text), expected)
                yaml_support.check_documents(text)

    def test_the_specs_examples_of_tabs_parse(self) -> None:
        """YAML 1.2.2's example 5.12, "Tabs and Spaces", and 6.1, "Indentation Spaces"."""
        tabs_and_spaces = 'quoted: "Quoted \t"\nblock:\t|\n  void main() {\n  \tprintf("Hello, world!\\n");\n  }\n'
        self.assertEqual(
            yaml_support.load(tabs_and_spaces),
            {"quoted": "Quoted \t", "block": 'void main() {\n\tprintf("Hello, world!\\n");\n}\n'},
        )
        indentation = (
            "  # Leading comment line spaces are\n   # neither content nor indentation.\n    \nNot indented:\n"
            " By one space: |\n    By four\n      spaces\n Flow style: [    # Leading spaces\n   By two,        # in"
            " flow style\n  Also by two,    # are neither\n  \tStill by two   # content nor\n    ]             #"
            " indentation.\n"
        )
        self.assertEqual(
            yaml_support.load(indentation),
            {
                "Not indented": {
                    "By one space": "By four\n  spaces\n",
                    "Flow style": ["By two", "Also by two", "Still by two"],
                }
            },
        )

    def test_a_tab_in_indentation_is_still_an_error(self) -> None:
        for text in ("a:\n\tb: 1\n", "\ta: 1\n"):
            with self.subTest(text=text), self.assertRaises(yaml_support.YamlError):
                yaml_support.load(text)
