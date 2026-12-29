"""The XML schemas profile: schemas validated (xmllint, jing, SchXslt), stylesheets tested (XSpec), prettier."""

from __future__ import annotations

import unittest

from emptyproof.checks.code_formatting import code_formatting
from emptyproof.checks.data_wellformed import data_wellformed
from emptyproof.checks.schema_validation import schema_validation
from emptyproof.checks.tests_run import tests_run
from emptyproof.core import Check, Result, Status
from emptyproof.ecosystems.xml_schemas import XML_SCHEMAS_ECOSYSTEM
from tests.layouts.xml_schemas import XSD, XSL
from tests.support import ci, make_context, run_in_layout, temp_project, uses

VALIDATED = "CI validates the documents against their schemas with {}"
XSPEC = {
    "tests/total.xspec": (
        '<?xml version="1.0"?>\n<x:description xmlns:x="http://www.jenitennison.com/xslt/xspec" '
        'stylesheet="../xslt/total.xsl">\n  <x:scenario label="sums"><x:context><catalog/></x:context>'
        '<x:expect label="zero">0</x:expect></x:scenario>\n</x:description>\n'
    )
}


# A DTD with its entity file and a module of declarations it includes (docbook's `dbpoolx.mod`).
DTD = {
    "dtd/catalog.dtd": "<!ELEMENT catalog EMPTY>\n",
    "dtd/names.ent": "<!ENTITY shop 'Shop'>\n",
    "dtd/pool.mod": "<!ELEMENT para (#PCDATA)>\n",
}


class RecognitionTests(unittest.TestCase):
    def test_schemas_and_stylesheets_are_told_by_their_suffixes(self) -> None:
        cases = (
            ({"schema/catalog.xsd": XSD}, {"XML Schema", "XML"}),
            ({"schema/catalog.rng": "<grammar xmlns='http://relaxng.org/ns/structure/1.0'/>\n"}, {"XML Schema", "XML"}),
            ({"schema/catalog.rnc": "start = element catalog { empty }\n"}, {"XML Schema"}),
            ({"rules/catalog.sch": "<schema xmlns='http://purl.oclc.org/dsdl/schematron'/>\n"}, {"XML Schema", "XML"}),
            # NVDL scripts, and DTDs with entity files beside RELAX NG (upstream #289, docbook).
            ({"schema/catalog.rnc": "start = element catalog { empty }\n", **DTD}, {"XML Schema"}),
            (
                {"nvdl/catalog.nvdl": "<rules xmlns='http://purl.oclc.org/dsdl/nvdl/ns/structure/1.0'/>\n"},
                {"XML Schema", "XML"},
            ),
            ({"xslt/total.xsl": XSL}, {"XSLT", "XML"}),
            ({"xslt/total.xslt": XSL, **XSPEC}, {"XSLT", "XML"}),
        )
        for files, formats in cases:
            with self.subTest(files=files), temp_project(files) as root:
                structure = make_context(root).structure
                self.assertEqual((structure.languages, structure.formats), (frozenset(), frozenset(formats)))
                self.assertEqual(structure.unrecognised_suffixes, ())
        with temp_project({"data/catalog.xml": "<catalog/>\n"}) as root:
            self.assertEqual(make_context(root).structure.formats, frozenset({"XML"}))
        # A DTD alone makes no schema project: it may describe the project's own configuration files.
        with temp_project(
            {"src/main.c": "int main(void) { return 0; }\n", "gio/gschema.dtd": DTD["dtd/catalog.dtd"]}
        ) as root:
            self.assertEqual(make_context(root).structure.formats, frozenset())
        self.assertEqual((XML_SCHEMAS_ECOSYSTEM.kind, XML_SCHEMAS_ECOSYSTEM.toolchain), ("format", None))

    def test_a_mod_file_beside_fortran_makes_no_schema_project(self) -> None:
        """A `.mod` is also a compiled Fortran module."""
        with temp_project({"src/m.f90": "module m\nend module m\n", "build/m.mod": "\x00"}) as root:
            self.assertEqual(make_context(root).structure.formats, frozenset())

    def test_ci_usage(self) -> None:
        for text in ("xmllint --noout --schema s.xsd d.xml", "jing s.rng d.xml", "xspec.sh -t tests/total.xspec"):
            with self.subTest(text=text):
                self.assertTrue(uses(XML_SCHEMAS_ECOSYSTEM, text))
        self.assertFalse(uses(XML_SCHEMAS_ECOSYSTEM, "npm test"))


class XmlSchemaTests(unittest.TestCase):
    def _run(self, selected: Check, files: dict[str, str]) -> Result:
        return run_in_layout(self, "XML Schema", selected, files)

    def test_the_documents_are_validated_against_the_schemas(self) -> None:
        for line, tool in (
            ("xmllint --noout --schema schema/catalog.xsd data/catalog.xml", "xmllint"),
            ("xmllint --relaxng schema/catalog.rng data/*.xml", "xmllint"),
            ("xmllint --noout --schematron rules.sch data/catalog.xml", "xmllint"),
            ("jing schema/catalog.rng data/catalog.xml", "jing"),
            ("schxslt -s rules.sch -d data/catalog.xml", "SchXslt"),
            ("onvdl nvdl/catalog.nvdl data/catalog.xml", "onvdl"),
        ):
            with self.subTest(line=line):
                self.assertEqual(self._run(schema_validation, ci(line)), Result.passed(VALIDATED.format(tool)))
        # A Gradle plugin the build runs validates RELAX NG schemas (docbook).
        gradle = {"build.gradle": "plugins {\n  id 'com.nwalsh.gradle.relaxng.validate' version '0.0.8'\n}\n"}
        self.assertEqual(
            self._run(schema_validation, {**gradle, **ci("./gradlew build")}),
            Result.passed(VALIDATED.format("the RELAX NG validation Gradle plugin")),
        )
        self.assertEqual(self._run(schema_validation, {**gradle, **ci("./gradlew tasks")}).status, Status.FAIL)
        # xmllint without a schema only parses.
        self.assertEqual(self._run(schema_validation, ci("xmllint --noout data/catalog.xml")).status, Status.FAIL)
        # Validating parses the schema and the document; nothing parsing them is FAIL.
        validated = ci("xmllint --noout --schema schema/catalog.xsd data/catalog.xml")
        self.assertEqual(self._run(data_wellformed, validated).status, Status.PASS)
        self.assertEqual(self._run(data_wellformed, {}).status, Status.FAIL)

    def test_prettier_formats_the_schemas(self) -> None:
        checked = ci("npx --yes prettier --plugin=@prettier/plugin-xml --check schema")
        self.assertEqual(self._run(code_formatting, checked), Result.passed("CI enforces the prettier style"))
        self.assertEqual(self._run(code_formatting, ci("prettier --write schema")).status, Status.FAIL)


class XsltTests(unittest.TestCase):
    def test_xspec_runs_the_stylesheets_suites(self) -> None:
        for line in ("xspec.sh -t tests/total.xspec", "xspec -t tests/total.xspec", "xspec.bat -t tests/total.xspec"):
            with self.subTest(line=line):
                result = run_in_layout(self, "XSLT stylesheet", tests_run, {**XSPEC, **ci(line)})
                self.assertEqual(result, Result.passed("XSpec suites (*.xspec): 1 file, run by XSpec"))
        self.assertEqual(
            run_in_layout(self, "XSLT stylesheet", tests_run, {**XSPEC, **ci("prettier --check .")}).status,
            Status.FAIL,
        )
        self.assertEqual(
            run_in_layout(self, "XSLT stylesheet", tests_run, ci("xspec.sh -t tests/total.xspec")).status, Status.FAIL
        )
        # A schema project has no stylesheet to test.
        self.assertEqual(
            run_in_layout(self, "XML Schema", tests_run, ci("xspec.sh -t tests/total.xspec")).status, Status.SKIP
        )
