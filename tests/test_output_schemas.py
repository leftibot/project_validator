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
from tests.support import FIXTURES

SNAPSHOTS = Path(__file__).parent / "snapshots"
# Each format's version and its schema's SHA-256 (canonical JSON). Changing a schema changes the format: bump its
# version in `JSON_FORMATS`, note it in the changelog, then update the pin.
PINNED = {
    "results": ("10", "aaa110bb575032fc4dc378ec82fdefef7e81af13a3aa8754bf550dc0727cf0e5"),
    "facts": ("2", "928d3804d0a423d6d69a64684f6abd08117c6c77241965c81c78654c430958c5"),
    "answers": ("1", "0a032baaab037138811c2cdde62900f569f4aadea4caad683aa2895be8c9d339"),
    "map": ("1", "c1588797dfa19634a7845bce0381c8e2c7bc6893231457f8e52a5a5305f89d0c"),
    "checks": ("1", "dcb4c8c81229d5c1d20781bfff92fd9e97052e4a746630bc61de37f0fdebb82e"),
    "support-matrix": ("1", "477a859cc2782c431461c2a37e095839862ccef5926943371701447238cdd8c1"),
    "project-reports": ("1", "9622ebcca5bfe233f0a8e9195dd21f782ba971a44ed53e1cb279524aeb4e6a13"),
}
# Per snapshot file: the definition it follows, and whether it holds one item per key (results, by check).
SNAPSHOT_PARTS = {
    ".facts.json": {"facts": ("facts", "facts", False), "map": ("map", "map", False)},
    ".json": {
        "answers": ("answers", "answers", False),
        "about": ("results", "about", True),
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
    return hashlib.sha256(json.dumps(schemas.schema(name), sort_keys=True).encode()).hexdigest()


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
                self.assertEqual(properties["format"], {"const": name})  # type: ignore[index]
                self.assertEqual(properties["version"], {"const": version})  # type: ignore[index]
                self.assertEqual(PINNED[name], (version, _digest(name)), "bump the format's version, then the pin")

    def test_the_schemas_ship_with_the_package(self) -> None:
        pyproject = tomllib.loads((Path(__file__).parent.parent / "pyproject.toml").read_text(encoding="utf-8"))
        self.assertEqual(
            pyproject["tool"]["setuptools"]["package-data"]["project_validator.schemas"], ["*.schema.json"]
        )

    def test_the_enums_are_the_code_s_own(self) -> None:
        results: Mapping[str, Mapping[str, object]] = schemas.schema("results")["$defs"]  # type: ignore[assignment]
        answers: Mapping[str, Mapping[str, object]] = schemas.schema("answers")["$defs"]  # type: ignore[assignment]
        self.assertEqual(results["status"]["enum"], [status.value for status in Status])
        self.assertEqual(results["tier"]["enum"], [CORE, AUXILIARY, PROJECT])
        self.assertEqual(results["cause"]["enum"], list(CAUSES))
        self.assertEqual(answers["answer"]["enum"], [answer.value for answer in Answer])
        reports: Mapping[str, object] = schemas.schema("project-reports")["properties"]  # type: ignore[assignment]
        row = reports["project-reports"]["items"]["properties"]  # type: ignore[index]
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
        before = _stdout("--format", "json", "--score", str(FIXTURES / "bare_python"))
        with tempfile.TemporaryDirectory() as directory:
            earlier = Path(directory) / "before.json"
            earlier.write_text(json.dumps(before), encoding="utf-8")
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
