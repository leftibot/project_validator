"""XML schemas (`.xsd`, RELAX NG, Schematron) and XSLT stylesheets, recognised by suffix.

Asked: CI validates documents against the schemas (xmllint, jing, SchXslt) and runs the stylesheets' XSpec suites;
both are formatted with prettier's XML plugin. An XSD declares its `targetNamespace`, and each of its documents names
the schema's location (`xsi:schemaLocation` or an `xml-model` instruction); RELAX NG and Schematron are not asked.
A validator run on an `examples` directory checks the examples. The XML parser never fetches external entities."""

from __future__ import annotations

import io
import re
from collections.abc import Iterator
from pathlib import PurePosixPath
from xml.etree import ElementTree

from emptyproof.core import Project
from emptyproof.ecosystems.jvm import Wiring, wired_run
from emptyproof.ecosystems.model import Ecosystem
from emptyproof.facts import Command, Facts, resolved
from emptyproof.facts.arguments import has_option, program
from emptyproof.facts.declaration import Declaration, Declares, declaring
from emptyproof.facts.schema import example_checker, examples_checked, names_examples, validated, validator
from emptyproof.facts.testing import TestFiles, test_runner, tested, tests_of
from emptyproof.facts.tools import Run, all_of, combined, starts, when
from emptyproof.tools.prettier import prettier_tool

XML_SCHEMA, XSLT = "XML Schema", "XSLT"
XML_SCHEMA_ONLY, XSLT_ONLY = frozenset({XML_SCHEMA}), frozenset({XSLT})
XML_FORMATS = XML_SCHEMA_ONLY | XSLT_ONLY
XML = frozenset({"XML"})

# XSD, RELAX NG (and its compact syntax), Schematron and NVDL.
_SUFFIXES = {XML_SCHEMA: frozenset({".xsd", ".rng", ".rnc", ".sch", ".nvdl"}), XSLT: frozenset({".xsl", ".xslt"})}


def xml_schema_files(project: Project) -> Iterator[tuple[str, str]]:
    """(path, format) of each schema and stylesheet, by suffix."""
    for path in project.files():
        suffix = PurePosixPath(path).suffix.lower()
        yield from ((path, name) for name, own in _SUFFIXES.items() if suffix in own)


XML_SCHEMAS_ECOSYSTEM = Ecosystem(
    label="XML schemas",
    links={"XML Schema": "https://www.w3.org/XML/Schema", "XSLT": "https://www.w3.org/TR/xslt-30/"},
    kind="format",
    languages=XML_FORMATS,
    # RELAX NG compact syntax and DTDs (with their `.ent` and `.mod` files) belong to a schema project without being
    # formats. A DTD alone often describes a program's configuration, and `.mod` is also Fortran or Modula-2.
    ambiguous_suffixes={".rnc": None, ".dtd": None, ".ent": None, ".mod": None},
    locate=xml_schema_files,
    ci_programs=(("xmllint",), ("jing",), ("onvdl",), ("schxslt",), ("xspec",), ("xspec.sh",), ("xspec.bat",)),
)


# --- Declaration ----------------------------------------------------------------------------------------------------

_SCHEMA_ELEMENT = re.compile(r"<(?:[\w.-]+:)?schema\b([^>]*)>")
_TARGET_NAMESPACE = re.compile(r"\btargetNamespace\s*=\s*[\"']([^\"']*)[\"']")


def xsd_files(project: Project) -> Iterator[str]:
    return (path for path in project.files() if PurePosixPath(path).suffix.lower() == ".xsd")


def _read_xsd(text: str) -> Declaration | None:
    """An XSD's `targetNamespace`; None without a `schema` element."""
    element = _SCHEMA_ELEMENT.search(text)
    if element is None:
        return None
    namespace = _TARGET_NAMESPACE.search(element[1])
    return declaring({"targetNamespace": namespace[1] if namespace else None})


XSD_DECLARES = Declares(format=XML_SCHEMA, what="targetNamespace", find=xsd_files, read=_read_xsd)

_XS, _XSI = "{http://www.w3.org/2001/XMLSchema}", "{http://www.w3.org/2001/XMLSchema-instance}"
_XML_MODEL = re.compile(r"<\?xml-model\b[^>]*?\bhref\s*=\s*[\"']([^\"']+)[\"']")


def _root(text: str) -> ElementTree.Element | None:
    """An XML document's root element and attributes, reading no further (and no external entity); None if it fails."""
    try:
        # The project's own schema files; ElementTree resolves no external entities.
        events = ElementTree.iterparse(io.StringIO(text), events=("start",))  # noqa: S314
        root: ElementTree.Element | None = next((element for _, element in events), None)
    except ElementTree.ParseError:
        return None
    return root


def _schema_targets(project: Project) -> tuple[frozenset[str], frozenset[str]]:
    """The XSDs' target namespaces, and the global elements (possible roots) of XSDs without one."""
    namespaces: set[str] = set()
    elements: set[str] = set()
    for path in xsd_files(project):
        try:
            # The project's own schema files; ElementTree resolves no external entities.
            schema = ElementTree.fromstring(project.read_text(path))  # noqa: S314 - the project's own files
        except ElementTree.ParseError:
            continue
        if schema.tag != f"{_XS}schema":
            continue
        if namespace := schema.get("targetNamespace"):
            namespaces.add(namespace)
        else:
            elements.update(name for element in schema.iterfind(f"{_XS}element") if (name := element.get("name")))
    return frozenset(namespaces), frozenset(elements)


def schema_documents(project: Project) -> Iterator[str]:
    """`.xml` files whose root is in an XSD's namespace, or a global element of one without a namespace."""
    namespaces, elements = _schema_targets(project)
    if not namespaces and not elements:
        return
    for path in project.files():
        if PurePosixPath(path).suffix.lower() != ".xml" or (root := _root(project.read_text(path))) is None:
            continue
        namespace, _, name = root.tag.rpartition("}")
        if (namespace and namespace[1:] in namespaces) or (not namespace and name in elements):
            yield path


def _read_document(text: str) -> Declaration | None:
    """Where a document says its schema is (`xsi:*SchemaLocation` on the root, or `xml-model`); None if it does not
    parse (`data-wellformed` reports that)."""
    try:
        # The project's own schema files; ElementTree resolves no external entities.
        root = ElementTree.fromstring(text)  # noqa: S314 - the project's own files, parsed without fetching anything
    except ElementTree.ParseError:
        return None
    model = _XML_MODEL.search(text)
    location = root.get(f"{_XSI}schemaLocation") or root.get(f"{_XSI}noNamespaceSchemaLocation")
    return declaring({"schema location": location or (model[1] if model else None)})


XML_DOCUMENT_DECLARES = Declares(format=XML_SCHEMA, what="schema location", find=schema_documents, read=_read_document)


# --- Validation -----------------------------------------------------------------------------------------------------

_XMLLINT_SCHEMAS = ("--schema", "--relaxng", "--schematron", "--dtdvalid", "--valid")


def _xmllint_with_schema(command: Command) -> bool:
    """xmllint given a schema (`--schema`, `--relaxng`, `--schematron`); without one it only parses."""
    argv = resolved(command)
    return program(argv) == "xmllint" and has_option(argv, *_XMLLINT_SCHEMAS)


# A validator run on an `examples` directory checks the schema's examples.
XMLLINT = combined(
    validator(
        name="xmllint",
        languages=XML_SCHEMA_ONLY,
        how="xmllint --noout --schema <schema> <documents> (or --relaxng, --schematron)",
        validates=when(_xmllint_with_schema, validated),
    ),
    example_checker(
        name="xmllint",
        languages=XML_SCHEMA_ONLY,
        how="xmllint --noout --schema <schema> examples/valid/*.xml",
        checks=when(all_of(_xmllint_with_schema, names_examples), examples_checked),
    ),
)
JING = combined(
    validator(
        name="jing",
        languages=XML_SCHEMA_ONLY,
        how="jing <schema> <documents> (RELAX NG, or an XSD with -c)",
        validates=when(starts(("jing",)), validated),
    ),
    example_checker(
        name="jing",
        languages=XML_SCHEMA_ONLY,
        how="jing <schema> examples/valid/*.xml",
        checks=when(all_of(starts(("jing",)), names_examples), examples_checked),
    ),
)
# onvdl, jing's NVDL validator, validates each part of a document against its namespace's schema.
ONVDL = validator(
    name="onvdl",
    languages=XML_SCHEMA_ONLY,
    how="onvdl <script.nvdl> <documents>",
    validates=when(starts(("onvdl",)), validated),
)
# Norm Walsh's RELAX NG validation plugin for Gradle, whose tasks run in the build.
_RELAXNG_PLUGIN = Wiring(
    report=re.compile(r"\w*[Rr]elax[Nn][Gg]\w*"),
    maven_plugin="relaxng-maven-plugin",
    bound_goal=None,
    gradle_plugin="com.nwalsh.gradle.relaxng.validate",
)


def _relaxng_plugin(command: Command, facts: Facts) -> Run | None:
    read = wired_run(_RELAXNG_PLUGIN, command, facts)
    return None if read is None else validated(read=read)


RELAXNG_GRADLE = validator(
    name="the RELAX NG validation Gradle plugin",
    languages=XML_SCHEMA_ONLY,
    how="the com.nwalsh.gradle.relaxng.validate Gradle plugin, in a build CI runs",
    validates=_relaxng_plugin,
)
SCHXSLT = validator(
    name="SchXslt",
    languages=XML_SCHEMA_ONLY,
    how="schxslt -s <schema.sch> -d <document>",
    validates=when(starts(("schxslt",), ("schxslt-cli",)), validated),
)


# --- XSpec: the stylesheets' tests ----------------------------------------------------------------------------------

XSPEC_SUITES = TestFiles(
    name="XSpec suites (*.xspec)",
    languages=XSLT_ONLY,
    path=re.compile(r"\.xspec$"),
    contains=re.compile(r"<x:description\b"),
    written_in=XML,
)
XSPEC = test_runner(
    name="XSpec",
    languages=XSLT_ONLY,
    how="xspec.sh -t tests/*.xspec (or the XSpec Maven or Ant targets)",
    runs=when(starts(("xspec",), ("xspec.sh",), ("xspec.bat",)), tested),
    tests=tests_of(XSPEC_SUITES.name),
)


# --- Formatting -----------------------------------------------------------------------------------------------------

# prettier formats XML with @prettier/plugin-xml.
PRETTIER = prettier_tool(XML_FORMATS)
