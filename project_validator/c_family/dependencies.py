"""C and C++ package managers: vcpkg and Conan, without lockfiles, suggested to projects that declare no dependencies;
and the auditors reading Conan's lock file (osv-scanner, trivy, #734).

CPM, FetchContent and Meson wraps belong to the build systems (`project_validator.build_systems`)."""

from __future__ import annotations

from project_validator.build_systems.model import C_AND_CXX
from project_validator.ecosystems.model import C_FAMILY
from project_validator.facts.dependencies import Dependencies, Lock, PackageManager, manifest_reader
from project_validator.facts.manifests import load_json
from project_validator.tools.audits import multi_ecosystem_audits


def _declares(_path: str, _text: str) -> bool:
    return True


def _vcpkg_dependencies(_path: str, text: str) -> Dependencies:
    """The ports vcpkg.json depends on (names or objects with a name); vcpkg has no development dependencies."""
    manifest = load_json(text)
    listed = manifest.get("dependencies") if isinstance(manifest, dict) else None
    names = (entry.get("name") if isinstance(entry, dict) else entry for entry in listed or ())
    return [name for name in names if isinstance(name, str)], []


VCPKG_MANIFESTS = manifest_reader(
    name="vcpkg manifest", manager="vcpkg", files=("vcpkg.json",), declares=_declares, lists=_vcpkg_dependencies
)
CONAN_MANIFESTS = manifest_reader(
    name="Conan recipe", manager="Conan", files=("conanfile.txt", "conanfile.py"), declares=_declares
)

C_FAMILY_PACKAGE_MANAGERS = tuple(
    PackageManager(name=name, languages=C_FAMILY, lock=Lock.NEVER, suggested=True) for name in ("vcpkg", "Conan")
)
AUDITORS = multi_ecosystem_audits(C_AND_CXX)
