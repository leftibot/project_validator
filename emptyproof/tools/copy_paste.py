"""Copy-paste detectors (PMD CPD, jscpd, Duplo, Simian, CCFinderX), each with the languages it reads."""

from __future__ import annotations

from emptyproof.facts import Command, Facts, resolved
from emptyproof.facts.arguments import program
from emptyproof.facts.copy_paste import COPY_PASTE, DETECTED, detected
from emptyproof.facts.tools import Claim, Condition, Run, Tool, any_of, starts, when
from emptyproof.tools import jscpd

# The languages each detector reads, among those with a profile here.
SIMIAN_LANGUAGES = frozenset({"C", "C++", "C#", "Java", "JavaScript", "Groovy", "Ruby"})
CCFINDERX_LANGUAGES = frozenset({"C", "C++", "C#", "Java"})
DUPLO_LANGUAGES = CCFINDERX_LANGUAGES
PMD_CPD_LANGUAGES = SIMIAN_LANGUAGES | {
    "Dart",
    "Fortran",
    "Go",
    "Julia",
    "Kotlin",
    "Lua",
    "Objective-C",
    "PHP",
    "Perl",
    "Python",
    "Rust",
    "SQL",
    "Scala",
    "Swift",
    "TypeScript",
}
JSCPD_LANGUAGES = PMD_CPD_LANGUAGES | {
    "Clojure",
    "Common Lisp",
    "Elixir",
    "Emacs Lisp",
    "Erlang",
    "F#",
    "Haskell",
    "LaTeX",
    "Nix",
    "OCaml",
    "PowerShell",
    "R",
    "Shell",
}


def _java(*names: str) -> Condition:
    """`java` running a main class or a jar whose name starts with one of `names` (`simian-4.0.0.jar`)."""

    def runs(command: Command) -> bool:
        argv = resolved(command)
        return program(argv) == "java" and any(word.rsplit("/", 1)[-1].startswith(names) for word in argv[1:])

    return runs


def _jscpd(command: Command, facts: Facts) -> Run | None:
    """jscpd; inert when its settings ignore every file, advisory when it cannot fail CI (upstream #477)."""
    argv = jscpd.arguments(command)
    if argv is None:
        return None
    return Run(
        provides=detected().provides,
        inert=jscpd.ignores_everything(facts),
        advisory=jscpd.cannot_fail(facts, command),
    )


def _detector(name: str, languages: frozenset[str], how: str, claims: Claim) -> Tool:
    return Tool(name=name, languages=languages, can={COPY_PASTE: {DETECTED: how}}, claims=claims)


PMD_CPD = _detector(
    "PMD CPD",
    PMD_CPD_LANGUAGES,
    "PMD CPD (pmd cpd --dir .)",
    when(
        any_of(starts(("pmd", "cpd"), ("run.sh", "cpd"), ("cpd",), ("cpd.sh",)), _java("net.sourceforge.pmd.cpd.")),
        detected,
    ),
)
JSCPD = _detector("jscpd", JSCPD_LANGUAGES, "jscpd (npx jscpd --threshold 0 .)", _jscpd)
DUPLO = _detector("Duplo", DUPLO_LANGUAGES, "Duplo", when(starts(("duplo",)), detected))
SIMIAN = _detector("Simian", SIMIAN_LANGUAGES, "Simian", when(any_of(starts(("simian",)), _java("simian")), detected))
CCFINDERX = _detector(
    "CCFinderX", CCFINDERX_LANGUAGES, "CCFinderX", when(starts(("ccfx",), ("ccfinderx",), ("ccfinder",)), detected)
)

__all__ = ["CCFINDERX", "DUPLO", "JSCPD", "PMD_CPD", "SIMIAN"]
