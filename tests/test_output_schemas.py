"""The JSON outputs' schemas (upstream #467): every output follows them, enums match the code, versions pin them."""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import tempfile
import tomllib
import unittest
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from project_reports import KINDS
from project_reports.site import LARGE, SIZES
from project_validator import schemas
from project_validator.cli import JSON_FORMATS, main
from project_validator.core import Status
from project_validator.losses import CAUSES
from project_validator.questions import Answer
from project_validator.score import AUXILIARY, CORE, PROJECT
from tests.support import FIXTURES, earlier_score

SNAPSHOTS = Path(__file__).parent / "snapshots"
# Each format's version and its schema's SHA-256 (canonical JSON). Changing a schema changes the format: bump its
# version in `JSON_FORMATS`, note it in the changelog, then update the pin.
PINNED = {
    "results": ("12", "760117d33a8eb65a4d6abaae9e1829321679e183ff2e53565462feacd8431a24"),
    "facts": ("2", "28549fddb154a1fc97d6b0154f2f950d32f266bb8ed587209bc382c27a055b20"),
    "answers": ("2", "d880358f73fb00eaf261d126bcbca9c8f43a33c45291a20f342a6ddbe3a06ad6"),
    "map": ("1", "76e9aef1fb4149d7cd6ddbd086d20a8c6a4ae3a154067ecbc1fe5c15fadab21e"),
    "checks": ("1", "c361b310b62052d351153e8482177555df2c1ed1a8b406d75e781790f36f9ac5"),
    "support-matrix": ("1", "4c8230e4cb8bd63b2a07d0bba50ac8af969c9ea3b4ddb9f57f02aaf16ffeffe2"),
    "project-reports": ("1", "d227659d641b1e47902a02c54b60982e28c588ad7020d53dfef3488d7464bf12"),
}
# Per snapshot file: the definition it follows, and whether it holds one item per key (results, by check).
SNAPSHOT_PARTS = {
    ".facts.json": {"facts": ("facts", "facts", False), "map": ("map", "map", False)},
    ".json": {
        "answers": ("answers", "answers", False),
        "about": ("results", "about", True),
        "notes": ("results", "note", True),
        "results": ("results", "snapshot-result", True),
    },
}
# Fixtures whose fresh outputs are checked, covering languages, formats, units and vendored code.
FRESH = ("well_configured_cpp", "well_configured_python", "bare_c", "bare_javascript", "well_configured_data")


def schema_errors(document: object, name: str, definition: str = "") -> list[str]:
    """Where `document` breaks schema `name` (or its `definition`)."""
    schema = schemas.schema(name)
    target = {"$defs": schema["$defs"], "$ref": f"#/$defs/{definition}"} if definition else schema
    validator = Draft202012Validator(target)
    return [f"{'/'.join(map(str, error.absolute_path))}: {error.message}" for error in validator.iter_errors(document)]


def assert_conforms(test: unittest.TestCase, document: object, name: str, definition: str = "") -> None:
    test.assertEqual(schema_errors(document, name, definition)[:5], [])


def _stdout(*arguments: str) -> Any:
    stdout = io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(io.StringIO()):
        main(list(arguments))
    return json.loads(stdout.getvalue())


def _digest(name: str) -> str:
    """The schema's content: its `$id`, the address it is published at, is no part of the document's shape (#955)."""
    content = {key: value for key, value in schemas.schema(name).items() if key != "$id"}
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()


class SchemaTests(unittest.TestCase):
    def test_every_format_has_a_draft_2020_12_schema_pinned_beside_its_version(self) -> None:
        self.assertEqual(set(schemas.names()), set(JSON_FORMATS))
        for name in schemas.names():
            with self.subTest(schema=name):
                schema = schemas.schema(name)
                Draft202012Validator.check_schema(schema)
                self.assertEqual(schema["$schema"], "https://json-schema.org/draft/2020-12/schema")
                self.assertTrue(str(schema["$id"]).endswith(f"/{name}.schema.json"))
        for name, version in JSON_FORMATS.items():
            with self.subTest(format=name):
                properties = schemas.schema(name)["properties"]
                # A schema is JSON, typed object.
                self.assertEqual(properties["format"], {"const": name})  # type: ignore[index]
                # A schema is JSON, typed object.
                self.assertEqual(properties["version"], {"const": version})  # type: ignore[index]
                self.assertEqual(PINNED[name], (version, _digest(name)), "bump the format's version, then the pin")

    def test_the_schemas_ship_with_the_package(self) -> None:
        pyproject = tomllib.loads((Path(__file__).parent.parent / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(
            pyproject["tool"]["setuptools"]["package-data"]["project_validator.schemas"], ["*.schema.json"]
        )

    def test_the_enums_are_the_code_s_own(self) -> None:
        # A schema is JSON, typed object.
        results: Mapping[str, Mapping[str, object]] = schemas.schema("results")["$defs"]  # type: ignore[assignment]
        # A schema is JSON, typed object.
        answers: Mapping[str, Mapping[str, object]] = schemas.schema("answers")["$defs"]  # type: ignore[assignment]
        self.assertEqual(results["status"]["enum"], [status.value for status in Status])
        self.assertEqual(results["tier"]["enum"], [CORE, AUXILIARY, PROJECT])
        self.assertEqual(results["cause"]["enum"], list(CAUSES))
        self.assertEqual(answers["answer"]["enum"], [answer.value for answer in Answer])
        # A schema is JSON, typed object.
        reports: Mapping[str, object] = schemas.schema("project-reports")["properties"]  # type: ignore[assignment]
        row = reports["project-reports"]["items"]["properties"]  # type: ignore[index]  # a schema is JSON, typed object
        self.assertEqual(row["kind"]["enum"], list(KINDS))
        self.assertEqual(row["size"]["enum"], ["", *(name for _, name in SIZES), LARGE])

    def test_a_status_outside_the_enum_is_refused(self) -> None:
        verdict = {"status": "MAYBE", "message": "", "details": []}
        errors = schema_errors(verdict, "results", "snapshot-result")
        self.assertIn("status: 'MAYBE' is not one of ['PASS', 'WARN', 'FAIL', 'UNKNOWN', 'SKIP']", errors)


class SnapshotSchemaTests(unittest.TestCase):
    def test_every_snapshot_follows_the_schemas(self) -> None:
        paths = sorted(SNAPSHOTS.glob("*.json"))
        self.assertTrue(paths)
        for path in paths:
            if path.name == "registry.json":
                continue  # the tools and checks the validator knows: not an output
            parts = SNAPSHOT_PARTS[".facts.json" if path.name.endswith(".facts.json") else ".json"]
            snapshot = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(set(snapshot), set(parts), path.name)
            for key, (name, definition, each) in parts.items():
                with self.subTest(snapshot=path.name, part=key):
                    items = snapshot[key].values() if each and isinstance(snapshot[key], dict) else snapshot[key]
                    for item in items if each else [snapshot[key]]:
                        assert_conforms(self, item, name, definition)


class FreshOutputSchemaTests(unittest.TestCase):
    def test_every_cli_output_follows_its_schema(self) -> None:
        for fixture in FRESH:
            root = str(FIXTURES / fixture)
            for arguments, name in (
                (("--format", "json", "--score", root), "results"),
                (("--format", "json", root), "results"),
                (("--facts", root), "facts"),
                (("--answers", root), "answers"),
                (("--map", root), "map"),
            ):
                with self.subTest(fixture=fixture, format=name, arguments=arguments[:-1]):
                    assert_conforms(self, _stdout(*arguments), name)
        for arguments, name in (
            (("--list", "--format", "json"), "checks"),
            (("--support-matrix", "--format", "json"), "support-matrix"),
        ):
            with self.subTest(format=name):
                assert_conforms(self, _stdout(*arguments), name)

    def test_a_comparison_follows_the_schema(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            earlier = earlier_score(directory, str(FIXTURES / "bare_python"))
            after = _stdout(
                "--format", "json", "--score", "--compare", str(earlier), str(FIXTURES / "well_configured_python")
            )
        self.assertTrue(after["compared"]["gains"])
        assert_conforms(self, after, "results")

    def test_ids_and_details_are_held_to_their_shape(self) -> None:
        """Results version 2 (upstream #550): results, places and next steps have ids; details have text, file, line."""
        output = _stdout("--format", "json", "--score", str(FIXTURES / "bare_python"))
        output["results"][0]["details"] = ["a detail as text"]
        output["results"][1]["id"] = "Coverage"
        del output["score"]["next_steps"][0]["place"]
        self.assertEqual(
            sorted(error.split(":")[0] for error in schema_errors(output, "results")),
            ["results/0/details/0", "results/1/id", "score/next_steps/0"],
        )

    def test_a_result_that_breaks_the_shape_is_refused(self) -> None:
        output = _stdout("--format", "json", "--score", str(FIXTURES / "bare_python"))
        output["score"]["cells"][0]["tier"] = "primary"
        output["results"][0]["surprise"] = 1
        self.assertEqual(
            sorted(error.split(":")[0] for error in schema_errors(output, "results")),
            ["results/0", "score/cells/0/tier"],
        )
