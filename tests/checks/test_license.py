from __future__ import annotations

import unittest
from collections.abc import Mapping

from project_validator.checks.license import license_
from project_validator.core import Detail, Result, Status
from project_validator.facts.licenses import LicenseFile
from project_validator.policy.license import HINT, judge_license
from project_validator.questions import Answer
from project_validator.questions.license import LicenseAnswer, Mismatch, license_answer
from project_validator.questions.license import licenses as license_answers
from project_validator.tools.licenses import _read, based_on, copyright_holders
from tests.support import FIXTURES, fixture_files, make_context, temp_project

MIT = (FIXTURES / "well_configured_cpp" / "LICENSE").read_text(encoding="utf-8")
APACHE = "                                 Apache License\n                           Version 2.0, January 2004\n"

# SPDX identifier -> the opening of the license's text, as it appears in a license file.
OPENINGS = {
    "AGPL-3.0": "GNU AFFERO GENERAL PUBLIC LICENSE\n   Version 3, 19 November 2007",
    "LGPL-3.0": "GNU LESSER GENERAL PUBLIC LICENSE\n   Version 3, 29 June 2007",
    "LGPL-2.1": "GNU LESSER GENERAL PUBLIC LICENSE\n   Version 2.1, February 1999",
    "LGPL-2.0": "GNU LIBRARY GENERAL PUBLIC LICENSE\n   Version 2, June 1991",
    "GPL-3.0": "GNU GENERAL PUBLIC LICENSE\n   Version 3, 29 June 2007",
    "GPL-2.0": "GNU GENERAL PUBLIC LICENSE\n   Version 2, June 1991",
    "Apache-2.0": APACHE,
    "MPL-2.0": "Mozilla Public License Version 2.0\n==================================",
    "EPL-2.0": "Eclipse Public License - v 2.0\n\n    THE ACCOMPANYING PROGRAM IS PROVIDED",
    "BSL-1.0": "Boost Software License - Version 1.0 - August 17th, 2003",
    "Unlicense": "This is free and unencumbered software released into the public domain.",
    "CC0-1.0": "Creative Commons Legal Code\n\nCC0 1.0 Universal",
    "MIT": MIT,
    "BSD-3-Clause": (
        "Redistribution and use in source and binary forms, with or without\nmodification, are permitted"
        "...\n3. Neither the name of the copyright holder nor the names of its contributors"
    ),
    "BSD-2-Clause": "Redistribution and use in source and binary forms, with or without\nmodification, are permitted",
    "ISC": (
        "Permission to use, copy, modify, and/or distribute this software for any\npurpose with or without fee"
        " is hereby granted, provided that the above copyright notice"
    ),
    "0BSD": (
        "Permission to use, copy, modify, and/or distribute this software for any\npurpose with or without fee"
        " is hereby granted.\n\nTHE SOFTWARE IS PROVIDED"
    ),
    "Zlib": "This software is provided 'as-is', without any express or implied\nwarranty.",
}


def _run(files: Mapping[str, str], auxiliary: tuple[str, ...] = ()) -> Result:
    with temp_project(files) as root:
        return license_.run(make_context(root, auxiliary=auxiliary))


class LicenseTests(unittest.TestCase):
    def assert_licensed(self, files: Mapping[str, str], licenses: str, *paths: str) -> None:
        self.assertEqual(_run(files), Result.passed(f"the project is licensed under {licenses}", *paths))

    def test_applies_to_every_language(self) -> None:
        self.assertEqual(license_.languages, frozenset())

    def test_fails_without_a_license_file(self) -> None:
        for files in ({}, {"docs/LICENSE": MIT, "src/license.cpp": ""}):
            with self.subTest(files=list(files)):
                result = _run(files)
                self.assertEqual(result.status, Status.FAIL)
                self.assertEqual(result.message, "no license file")

    def test_recognises_the_text_of_known_licenses(self) -> None:
        for spdx, opening in OPENINGS.items():
            with self.subTest(spdx):
                self.assert_licensed({"LICENSE": opening}, spdx, "LICENSE")

    def test_license_files_go_by_many_names(self) -> None:
        for name in (
            "LICENSE",
            "LICENSE.md",
            "LICENSE.txt",
            "license",
            "LICENCE",
            "COPYING",
            "UNLICENSE",
            "COPYING.LESSER",
        ):
            with self.subTest(name):
                self.assert_licensed({name: MIT}, "MIT", name)

    def test_each_license_of_a_dual_licensed_project_is_recognised(self) -> None:
        self.assert_licensed(
            {"LICENSE-APACHE": APACHE, "LICENSE-MIT": MIT}, "Apache-2.0, MIT", "LICENSE-APACHE", "LICENSE-MIT"
        )

    def test_an_spdx_identifier_names_the_license(self) -> None:
        files = {"LICENSE": "/* SPDX-License-Identifier: GPL-2.0-only WITH Linux-syscall-note */\nCustom text\n"}
        self.assert_licensed(files, "GPL-2.0-only", "LICENSE")
        dual = {"COPYING": f"SPDX-License-Identifier: MIT OR Apache-2.0\n\n{MIT}"}
        self.assert_licensed(dual, "Apache-2.0, MIT", "COPYING")

    def test_reuse_names_each_license_file_by_its_identifier(self) -> None:
        files = {"LICENSES/MIT.txt": "any text", "LICENSES/CC-BY-4.0.txt": "any text", "src/main.c": ""}
        self.assert_licensed(files, "CC-BY-4.0, MIT", "LICENSES/CC-BY-4.0.txt", "LICENSES/MIT.txt")

    def test_warns_when_the_license_is_not_recognised(self) -> None:
        result = _run({"LICENSE": "All rights reserved.\n", "COPYING": MIT})
        self.assertEqual(result.status, Status.WARN)
        self.assertEqual(result.message, "the license in LICENSE is not recognised (the others hold MIT)")
        self.assertEqual(result.causes, ("core-only",))  # the ledger books it as core but not the rest

    def test_a_note_about_the_license_files_beside_them_is_no_license(self) -> None:
        """A note pointing at the license files beside it (CRAN's `MIT + file LICENSE` stub, a COPYING saying which
        apply) holds no license itself; the others do (#238)."""
        unlicense = OPENINGS["Unlicense"]
        cran = {"LICENSE": "YEAR: 2026\nCOPYRIGHT HOLDER: dplyr authors\n", "LICENSE.md": MIT}
        self.assert_licensed(cran, "MIT", "LICENSE.md")
        pointer = (
            "This project is dual-licensed under the Unlicense and MIT licenses.\n\n"
            "You may use this code under the terms of either license.\n"
        )
        ripgrep = {"COPYING": pointer, "LICENSE-MIT": MIT, "UNLICENSE": unlicense}
        self.assert_licensed(ripgrep, "MIT, Unlicense", "LICENSE-MIT", "UNLICENSE")

    def test_a_note_alone_is_not_recognised(self) -> None:
        result = _run({"LICENSE": "YEAR: 2026\nCOPYRIGHT HOLDER: dplyr authors\n"})
        self.assertEqual(result.message, "the license in LICENSE is not recognised")

    def test_a_license_file_that_only_declares_the_license_warns_that_the_text_is_missing(self) -> None:
        """An SPDX line, or a license's name, declares the license without its text (upstream #480)."""
        declarations = {
            "SPDX-License-Identifier: LPPL-1.3c\n": "LPPL-1.3c",
            "SPDX-License-Identifier: GPL-3.0-only\n": "GPL-3.0-only",
            "Copyright (c) 2026 Ann\nSPDX-License-Identifier: MIT OR Apache-2.0\n": "Apache-2.0, MIT",
            "MIT\n": "MIT",
            "MIT License\n": "MIT",
            "# MIT License\n": "MIT",
            "Apache License 2.0\n": "Apache-2.0",
            "GPL-3.0-or-later\n": "GPL-3.0-or-later",
        }
        for text, licenses in declarations.items():
            with self.subTest(text=text):
                result = _run({"LICENSE": text})
                self.assertEqual(result.status, Status.WARN)
                self.assertEqual(
                    result.message, f"LICENSE only names the license ({licenses}); the license text is missing"
                )

    def test_a_declaration_beside_the_text_of_its_license_is_licensed(self) -> None:
        """REUSE keeps the texts in `LICENSES/`; a root LICENSE may only declare which apply."""
        files = {"LICENSE": "SPDX-License-Identifier: MIT\n", "LICENSES/MIT.txt": MIT}
        self.assert_licensed(files, "MIT", "LICENSE", "LICENSES/MIT.txt")
        pointer = {"LICENSE": "See LICENSES/ for the license texts.\n", "LICENSES/MIT.txt": MIT}
        self.assert_licensed(pointer, "MIT", "LICENSES/MIT.txt")
        missing = _run({"LICENSE": "SPDX-License-Identifier: MIT OR Apache-2.0\n", "LICENSES/MIT.txt": MIT})
        self.assertEqual(
            missing.message, "LICENSE only names the license (Apache-2.0, MIT); the license text is missing"
        )


# pi-hole's LICENSE: a preface of the project's, then the EUPL's text (upstream #595).
PI_HOLE = (
    "Copyright (C) 2017 Pi-hole, LLC (https://pi-hole.net)\nPi-hole Core\n\n"
    "This software is licensed under the European Union Public License (EUPL)\n"
    "The license is available in the 22 official languages of the EU. The English version is included here.\n\n"
    "This license applies to the whole project EXCEPT:\n\n"
    " - any commits made to the master branch prior to the release of version 3.0\n\n"
    "-------------------------------------------------------------\n"
    "EUROPEAN UNION PUBLIC LICENCE v. 1.2\n\nEUPL \u00a9 the European Union 2007, 2016\n"
)
# tmux's COPYING: the ISC terms, altered ("and distribute"), which no standard text is.
TMUX = (
    "Copyright (c) Various Authors\n\nPermission to use, copy, modify, and distribute this software for any\n"
    "purpose with or without fee is hereby granted, provided that the above\ncopyright notice and this permission"
    " notice appear in all copies.\n"
)


# The BSD conditions and disclaimer, with `{further}` between the last condition and the disclaimer.
BSD = (
    "Redistribution and use in source and binary forms, with or without modification, are permitted provided that "
    "the following conditions are met:\n\n1. Redistributions of source code must retain the above copyright "
    "notice.\n\n{advertising}{n}. Neither the name of the copyright holder nor the names of its contributors may be "
    "used to endorse or promote products derived from this software without specific prior written permission."
    '\n\n{further}THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS"\n'
)
ADVERTISING = (
    "3. All advertising materials mentioning features or use of this software must display the following "
    "acknowledgement: This product includes software developed by the organization.\n\n"
)


class FurtherConditionTests(unittest.TestCase):
    """EnergyPlus (#789): a BSD text with a fourth condition is no BSD-3-Clause."""

    def test_the_advertising_condition_makes_bsd_4_clause(self) -> None:
        text = BSD.format(advertising=ADVERTISING, n=4, further="")
        self.assertEqual(
            _run({"LICENSE": text}), Result.passed("the project is licensed under BSD-4-Clause", "LICENSE")
        )

    def test_an_alternative_license_is_no_further_condition(self) -> None:
        """#789: "Alternatively, ... the GPL" offers another license beside BSD-3-Clause; it adds no condition."""
        alternative = (
            "Alternatively, this software may be distributed under the terms of the GNU General Public License "
            '("GPL") version 2 as published by the Free Software Foundation.\n\n'
        )
        text = BSD.format(advertising="", n=3, further=alternative)
        self.assertEqual(based_on(text), "")
        self.assertEqual(_run({"LICENSE": text}).status, Status.PASS)

    def test_another_condition_is_a_license_based_on_bsd_3_clause(self) -> None:
        further = '(4) Use of EnergyPlus(TM) Name. Licensee must refer to the software as "EnergyPlus version X".\n\n'
        found = _run({"LICENSE.txt": BSD.format(advertising="", n=3, further=further)})
        self.assertEqual(found.status, Status.WARN)
        self.assertEqual(found.message, "LICENSE.txt holds a license based on BSD-3-Clause, with a further condition")
        self.assertEqual(
            found.details,
            (
                Detail.whole("LICENSE.txt"),
                "a further condition makes it no standard license: drop it, or name it where users of the project look",
            ),
        )

    def test_each_file_with_a_further_condition_is_named(self) -> None:
        further = "(4) Licensee must refer to the software by its name.\n\n"
        text = BSD.format(advertising="", n=3, further=further)
        found = _run({"LICENSE.txt": text, "COPYING": text})
        self.assertEqual(
            found.message,
            "; ".join(
                f"{path} holds a license based on BSD-3-Clause, with a further condition"
                for path in ("COPYING", "LICENSE.txt")
            ),
        )
        self.assertEqual(found.details[:2], (Detail.whole("COPYING"), Detail.whole("LICENSE.txt")))

    def test_only_a_bsd_3_clause_text_is_read_for_a_further_condition(self) -> None:
        further = "4. Licensee must refer to the software by its name.\n\n"
        self.assertEqual(based_on(BSD.format(advertising="", n=3, further=further)), "BSD-3-Clause")
        self.assertEqual(based_on(BSD.format(advertising="", n=3, further="\n \n")), "")
        self.assertEqual(
            based_on("SPDX-License-Identifier: BSD-3-Clause\n" + BSD.format(advertising="", n=3, further=further)), ""
        )
        self.assertEqual(based_on(BSD.format(advertising=ADVERTISING, n=4, further=further)), "")
        self.assertEqual(based_on(MIT), "")

    def test_a_text_with_a_further_condition_holds_no_license_but_one_named_by_reuse_does(self) -> None:
        text = BSD.format(advertising="", n=3, further="4. Licensee must refer to the software by its name.\n\n")
        with temp_project({"LICENSE": text, "LICENSES/BSD-3-Clause.txt": text}) as root:
            found = {
                fact.origin.path: (fact.licenses, fact.based_on) for fact in make_context(root).facts.of(LicenseFile)
            }
        self.assertEqual(found["LICENSE"], (frozenset(), "BSD-3-Clause"))
        self.assertEqual(found["LICENSES/BSD-3-Clause.txt"], (frozenset({"BSD-3-Clause"}), ""))

    def test_the_three_conditions_alone_are_bsd_3_clause(self) -> None:
        text = BSD.format(advertising="", n=3, further="")
        self.assertEqual(
            _run({"LICENSE": text}), Result.passed("the project is licensed under BSD-3-Clause", "LICENSE")
        )


class LicenseFileTests(unittest.TestCase):
    def test_a_recognised_license_names_no_other(self) -> None:
        """A license it holds is no license it names: only an unrecognised text is read for names."""
        text = "SPDX-License-Identifier: MIT\n\nThis project is licensed under the Apache License 2.0.\n"
        [found] = _read("LICENSE", text)
        self.assertEqual((found.licenses, found.named), ({"MIT"}, frozenset()))


class CopyrightHolderTests(unittest.TestCase):
    """The holders a source's comment lines name (#721)."""

    def test_years_marks_addresses_and_rights_are_no_part_of_the_holder(self) -> None:
        head = (
            "// Copyright (c) 2013-2017, Matt Godbolt <m@x.org>. All rights reserved.\n"
            "# Copyright © 2009 - present by Jason Turner (jason@x.org)\n"
            "/* COPYRIGHT 2020, https://example.org Some One */\n"
            "-- Copyright 2021 Matt Godbolt\n"
            "// Copyright 2022 Xavier Roe-X\n"
        )
        self.assertEqual(copyright_holders(head), ("Matt Godbolt", "Jason Turner", "Some One", "Xavier Roe-X"))

    def test_licence_prose_and_code_name_no_holder(self) -> None:
        head = (
            " * copyright notice and this permission notice appear in all copies.\n"
            " * Copyright holders may not be named.\n"
            'const char* about = "Copyright Someone";\n'
            "// the above copyright notice\n"
        )
        self.assertEqual(copyright_holders(head), ())

    def test_a_holder_on_the_next_line_is_read(self) -> None:
        self.assertEqual(
            copyright_holders(" *  Copyright (C) 1998, 2009\n *\n *  Paul E. Jones <p@x.org>\n"), ("Paul E. Jones",)
        )
        for name in ("The Shop Authors", "University of Somewhere", "Some One and Other One", "Acme Corp."):
            with self.subTest(name=name):
                self.assertEqual(copyright_holders(f"// Copyright 2019\n// {name}\n"), (name.rstrip("."),))
        self.assertEqual(copyright_holders("// Copyright 2009\n"), ())
        self.assertEqual(copyright_holders("// Copyright 2009\n\n"), ())
        # Only the next line that is not blank, and not when it is licence prose (#721).
        for head in (
            "// Copyright 2019\n// Licensed under the MIT license\n",
            "// Copyright 2019\n//\n// SPDX-License-Identifier: MIT\n",
            "# Copyright 2019\n#\n# This file is part of shop.\n",
            "// Copyright 2019\n\nint main() {}\n// Some One\n",
            # It must read as a holder: names, no sentence, label, licence name or date.
            "/* Copyright (C) 2020\n * Author: Some One\n */\n",
            "// Copyright 2019\n// Unless required by applicable law\n",
            "// Copyright 2019\n// Redistribution and use in source\n",
            "// Copyright 2019\n// Written by Some One\n",
            "// Copyright 2019\n// MIT License\n",
            "// Copyright 2019\n// GNU General Public License v2\n",
            "// Copyright 2019\n// Created on 2020-01-01\n",
        ):
            with self.subTest(head=head):
                self.assertEqual(copyright_holders(head), ())


class ReadmeAndPrefaceTests(unittest.TestCase):
    """A license named only in the README warns; a standard text after a preface is recognised (upstream #595)."""

    def test_a_license_only_the_readme_names_warns(self) -> None:
        readmes = {
            "This work may be distributed and/or modified under the conditions of the LaTeX Project Public License,"
            " either version 1.3 of this license or (at your option) any later version.\n": "LPPL-1.3c",
            "Licensed under the MIT License.\n": "MIT",
            "Released under GPL-3.0-or-later.\n": "GPL-3.0-or-later",
            "This library is licensed under the GNU Lesser General Public License version 2.1.\n": "LGPL-2.1",
        }
        for text, licenses in readmes.items():
            with self.subTest(text=text):
                result = _run({"README.md": f"# biblatex\n\n## Licence\n{text}"})
                self.assertEqual(
                    result,
                    Result.warned(
                        f"no license file; README.md says the project is under {licenses}, without its text",
                        HINT,
                        "README.md",
                        cause="core-only",
                    ),
                )

    def test_a_readme_that_names_no_license_still_fails(self) -> None:
        for text in ("See the website for terms.\n", "Distributed under a license of its own.\n"):
            with self.subTest(text=text):
                self.assertEqual(_run({"README.md": text}).status, Status.FAIL)

    def test_a_license_file_is_what_counts_beside_the_readme(self) -> None:
        self.assert_licensed(
            {"README.md": "Licensed under the Apache License 2.0.\n", "LICENSE": MIT}, "MIT", "LICENSE"
        )

    def test_a_standard_text_after_a_preface_is_recognised_and_the_preface_noted(self) -> None:
        self.assertEqual(
            _run({"LICENSE": PI_HOLE}),
            Result.passed(
                "the project is licensed under EUPL-1.2",
                "LICENSE",
                "LICENSE has a preface of the project's before the license text",
            ),
        )

    def test_a_title_copyright_or_introducing_line_is_no_preface(self) -> None:
        for text in (
            MIT,
            f"The MIT License (MIT)\n\n{MIT}",
            f"This project is licensed under the MIT License:\n\n{MIT}",
        ):
            with self.subTest(text=text[:40]):
                self.assert_licensed({"LICENSE": text}, "MIT", "LICENSE")

    def test_an_altered_text_stays_unrecognised(self) -> None:
        self.assertEqual(_run({"COPYING": TMUX}).message, "the license in COPYING is not recognised")

    def assert_licensed(self, files: Mapping[str, str], licenses: str, *paths: str) -> None:
        self.assertEqual(_run(files), Result.passed(f"the project is licensed under {licenses}", *paths))


class ReadmeLinkTests(unittest.TestCase):
    def test_a_root_readme_links_its_license_files_by_relative_path(self) -> None:
        """A Markdown or HTML link to a license file, `./` and its anchor dropped; a link to anything else, to another
        site, to the site's root or from a README below the root is none."""
        from project_validator.facts import Origin
        from project_validator.facts.licenses import LicenseLink
        from project_validator.tools.licenses import _read_links

        readme = (
            "[a](./LICENSE#top) <a href='COPYING.md'>b</a> [c](README.md) [d](https://x.org/LICENSE) [e](/LICENSE)\n"
        )
        origin = Origin(path="README.md")
        self.assertEqual(
            list(_read_links("README.md", readme)),
            [LicenseLink(origin=origin, target="LICENSE"), LicenseLink(origin=origin, target="COPYING.md")],
        )
        self.assertEqual(list(_read_links("docs/README.md", readme)), [])

    def test_a_readme_states_a_license_by_its_first_word_s_identifier(self) -> None:
        from project_validator.tools.licenses import _readme_licenses

        self.assertEqual(_readme_licenses("Licensed under BSL-1.0, see LICENSE.\n"), frozenset({"BSL-1.0"}))
        self.assertEqual(_readme_licenses("Released under these BSL-1.0 terms.\n"), frozenset())


class DeclaredLicenseTests(unittest.TestCase):
    def test_passes_when_the_manifests_declare_the_license_of_the_files(self) -> None:
        cases = {
            "pyproject.toml": ("[project]\nlicense = 'MIT'\n", {"LICENSE": MIT}),
            "Cargo.toml": (
                "[package]\nlicense = 'MIT OR Apache-2.0'\n",
                {"LICENSE-MIT": MIT, "LICENSE-APACHE": APACHE},
            ),
        }
        for manifest, (text, licenses) in cases.items():
            with self.subTest(manifest):
                self.assertEqual(_run({manifest: text, **licenses}).status, Status.PASS)

    def test_or_later_and_exceptions_are_not_part_of_the_license_text(self) -> None:
        cases = {
            "GPL-3.0-or-later": OPENINGS["GPL-3.0"],
            "GPL-2.0+": OPENINGS["GPL-2.0"],
            "Apache-2.0 WITH LLVM-exception": APACHE,
            "(MIT)": MIT,
        }
        for declared, text in cases.items():
            with self.subTest(declared):
                result = _run({"Cargo.toml": f"[package]\nlicense = '{declared}'\n", "LICENSE": text})
                self.assertEqual(result.status, Status.PASS, result)

    def test_warns_when_a_manifest_declares_another_license(self) -> None:
        result = _run({"pyproject.toml": "[project]\nlicense = 'Apache-2.0'\n", "LICENSE": MIT})
        self.assertEqual(
            result,
            Result.warned(
                "the manifest declares another license than the license files",
                "pyproject.toml declares Apache-2.0, but the license files are MIT",
                "make the manifest's license and the license files agree",
                cause="core-only",
            ),
        )

    def test_manifests_that_name_no_spdx_expression_are_not_compared(self) -> None:
        for text in ("[project]\nlicense = {text = 'Apache'}\n", "[project\n", "project = 1\n", "[project]\n"):
            with self.subTest(text=text):
                self.assertEqual(_run({"pyproject.toml": text, "LICENSE": MIT}).status, Status.PASS)
        # A Python project without a pyproject.toml declares nothing.
        self.assertEqual(_run({"setup.py": "", "LICENSE": MIT}).status, Status.PASS)


class NearestLicenseTests(unittest.TestCase):
    MEMBER = "packages/core/package.json"

    def test_a_member_with_license_files_of_its_own_is_compared_with_them(self) -> None:
        files = {"LICENSE": MIT, "packages/core/LICENSE": APACHE, self.MEMBER: '{"license": "Apache-2.0"}'}
        self.assertEqual(_run(files), Result.passed("the project is licensed under MIT", "LICENSE"))

    def test_a_member_without_is_compared_with_those_above_it(self) -> None:
        result = _run({"LICENSE": MIT, self.MEMBER: '{"license": "Apache-2.0"}'})
        declared = f"{self.MEMBER} declares Apache-2.0, but the license files are MIT"
        self.assertEqual(result.details, (declared, "make the manifest's license and the license files agree"))

    def test_every_manifest_is_compared_until_auxiliary_names_its_code(self) -> None:
        for manifest, named in (("docs/package.json", "docs"), ("examples/app/package.json", "examples/")):
            with self.subTest(manifest):
                files = {"LICENSE": MIT, manifest: '{"license": "GPL-3.0"}'}
                self.assertEqual(_run(files).status, Status.WARN)
                self.assertEqual(_run(files, auxiliary=(named,)).status, Status.PASS)
        fixture = {"LICENSE": MIT, "tests/fixtures/app/package.json": '{"license": "GPL-3.0"}'}
        self.assertEqual(_run(fixture, auxiliary=("test",)).status, Status.PASS)
        self.assertEqual(_run({"LICENSE": MIT, "vendor/x/package.json": '{"license": "GPL-3.0"}'}).status, Status.PASS)

    def test_license_files_below_the_root_are_not_the_projects_own(self) -> None:
        self.assertEqual(_run({"packages/core/LICENSE": MIT}), Result.failed("no license file", HINT))
        # A manifest with no license file at or above it is compared with nothing.
        sibling = {"packages/core/LICENSE": MIT, "packages/cli/package.json": '{"license": "GPL-3.0"}'}
        self.assertEqual(_run(sibling), Result.failed("no license file", HINT))

    def test_reuse_licenses_the_directory_that_holds_it(self) -> None:
        files = {"LICENSES/MIT.txt": MIT, "Cargo.toml": "[package]\nlicense = 'Apache-2.0'\n"}
        self.assertEqual(_run(files).status, Status.WARN)

    def test_each_language_compares_its_own_manifests(self) -> None:
        files = {"LICENSE": MIT, "package.json": '{"license": "Apache-2.0"}', "pyproject.toml": ""}
        with temp_project(files) as root:
            facts = make_context(root).facts
        [javascript] = license_answers("JavaScript", facts).units
        [python] = license_answers("Python", facts).units
        self.assertEqual((javascript.answer, python.answer), (Answer.NO, Answer.YES))
        self.assertEqual(python.licenses(), frozenset({"MIT"}))
        # `as_dict()` gives JSON-shaped values, typed object.
        self.assertEqual(javascript.as_dict()["mismatches"][0]["manifest"], "package.json")  # type: ignore[index]


class MonorepoLicenseTests(unittest.TestCase):
    def test_packages_licensed_without_a_root_license_warn(self) -> None:
        mit = fixture_files("well_configured_go")["LICENSE"]
        files = {
            "Cargo.toml": '[workspace]\nmembers = ["a", "b"]\n',
            **{f"{name}/Cargo.toml": f'[package]\nname = "{name}"\n' for name in ("a", "b")},
            **{f"{name}/src/lib.rs": "" for name in ("a", "b")},
            "a/LICENSE": mit,
            "b/LICENSE": mit,
        }
        with temp_project(files) as root:
            result = license_.run(make_context(root))
        self.assertEqual(result.status, Status.WARN)
        self.assertEqual(result.message, "no license file at the root; 2 package license files (MIT)")
        self.assertEqual(
            result.details,
            ("add a LICENSE at the root too, so that the repository says how it is licensed", "a/LICENSE", "b/LICENSE"),
        )
        for theirs, names in (
            ((mit, APACHE), "Apache-2.0, MIT"),
            (("Do as you like.\n",) * 2, "unrecognised licenses"),
        ):
            licensed = {**files, "a/LICENSE": theirs[0], "b/LICENSE": theirs[1]}
            with self.subTest(names=names), temp_project(licensed) as root:
                message = license_.run(make_context(root)).message
                self.assertEqual(message, f"no license file at the root; 2 package license files ({names})")

    def test_with_a_root_license_the_packages_are_not_listed(self) -> None:
        mit = fixture_files("well_configured_go")["LICENSE"]
        files = {
            "Cargo.toml": '[workspace]\nmembers = ["a"]\n',
            "a/Cargo.toml": '[package]\nname = "a"\n',
            "a/src/lib.rs": "",
            "a/LICENSE": mit,
            "LICENSE": mit,
        }
        with temp_project(files) as root:
            answer = license_answer(make_context(root).facts)
        self.assertEqual((answer.language, answer.packages), ("", ()))


class LicenseWordingTests(unittest.TestCase):
    """Each warning names every file and license it found, joined as said."""

    MIT, APACHE = frozenset({"MIT"}), frozenset({"Apache-2.0", "BSD-3-Clause"})

    def _judged(self, **fields: object) -> Result:
        # The test passes fields of any type.
        answer = LicenseAnswer(language="Python", answer=Answer.NO, **fields)  # type: ignore[arg-type]
        return judge_license(answer, allow_unknown=False)

    def test_files_that_only_name_their_licenses(self) -> None:
        both = (("LICENSE", self.MIT), ("COPYING", self.APACHE))
        found = self._judged(files=both, names_only=both)
        self.assertEqual(
            (found.message, found.details),
            (
                "LICENSE, COPYING only name the license (Apache-2.0, BSD-3-Clause, MIT); the license text is missing",
                (
                    "put the license's full text in the file (https://choosealicense.com has each), or in REUSE's "
                    "LICENSES/<identifier>.txt",
                    "LICENSE",
                    "COPYING",
                ),
            ),
        )
        one = self._judged(files=both[:1], names_only=both[:1])
        self.assertEqual(one.message, "LICENSE only names the license (MIT); the license text is missing")

    def test_a_manifest_declaring_another_license_names_each_file_license(self) -> None:
        found = self._judged(
            files=(("LICENSE", self.APACHE),),
            mismatches=(Mismatch(manifest="Cargo.toml", declared="MIT", licenses=self.APACHE),),
        )
        self.assertEqual(
            found.details[0], "Cargo.toml declares MIT, but the license files are Apache-2.0, BSD-3-Clause"
        )

    def test_manifests_alone_are_each_named(self) -> None:
        found = self._judged(declarations=(("package.json", "MIT"), ("Cargo.toml", "Apache-2.0")))
        self.assertEqual(
            found.message,
            "no license file; package.json declares MIT; Cargo.toml declares Apache-2.0, without its text",
        )

    def test_readmes_alone_are_each_named_with_their_licenses(self) -> None:
        found = self._judged(readme=(("README.md", self.APACHE), ("docs/README.md", self.MIT)))
        self.assertEqual(
            found.message,
            "no license file; README.md says the project is under Apache-2.0, BSD-3-Clause; docs/README.md says the "
            "project is under MIT, without its text",
        )
