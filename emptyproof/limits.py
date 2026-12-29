"""How deep readers follow nested things: every limit in one place, levels in `policy/limits.toml`'s `nesting`.

Past a limit, what lies deeper is unknown and says why (`Limit.reason`); readers never cut off silently.
Each limit is tested at its value and one past it (tests/test_limits.py).
"""

from __future__ import annotations

from dataclasses import dataclass

from emptyproof import policy_tables


@dataclass(frozen=True, slots=True)
class Limit:
    """A reader follows `what` at most `most` levels deep."""

    what: str
    most: int

    def allows(self, levels: int) -> bool:
        """Whether a chain `levels` long is followed."""
        return levels <= self.most

    @property
    def reason(self) -> str:
        return f"{self.what} nest more than {self.most} levels deep"


_LEVELS: dict[str, int] = policy_tables.load("limits")["nesting"]
# Function calls followed in one shell script, or in one shell across the scripts it sources (#804).
SHELL_CALLS: int = policy_tables.load("limits")["shell"]["calls_followed"]

# CMake functions and macros calling each other, include() and add_subdirectory().
CMAKE_NESTING = Limit("calls, includes or subdirectories", _LEVELS["cmake"])
# GitLab's own depth limits for includes, `extends` and `!reference` tags.
GITLAB_INCLUDES = Limit("its includes", _LEVELS["gitlab_includes"])
GITLAB_EXTENDS = Limit("the templates it extends", _LEVELS["gitlab_extends"])
GITLAB_REFERENCES = Limit("its !reference tags", _LEVELS["gitlab_references"])
# The rc files a .bazelrc imports, transitively.
BAZELRC_IMPORTS = Limit("its imports", _LEVELS["bazelrc_imports"])
# Azure Pipelines' documented template nesting limit.
AZURE_TEMPLATES = Limit("the templates it includes", _LEVELS["azure_templates"])
# The makefiles a makefile includes, transitively.
MAKE_INCLUDES = Limit("its includes", _LEVELS["make_includes"])
# GitHub's reusable-workflow depth limit; composite actions are followed as deep.
REUSABLE_WORKFLOWS = Limit("the reusable workflows it calls", _LEVELS["reusable_workflows"])
COMPOSITE_ACTIONS = Limit("the composite actions it uses", _LEVELS["composite_actions"])
# Local tsconfig files a configuration extends, followed for its strictness.
TSCONFIG_EXTENDS = Limit("the configurations it extends", _LEVELS["tsconfig_extends"])
# GitHub's runner rejects deeper expression trees (its MaxDepth); parentheses count too.
GITHUB_EXPRESSION_NESTING = Limit("its operators, calls and parentheses", _LEVELS["github_expression"])
# Nested command substitutions in a shell script.
SHELL_NESTING = Limit("its command substitutions", _LEVELS["shell_substitutions"])
# Nested compound commands ({ }, if, for, functions, ...); deeper ones are read without nesting further. This and
# the next two keep the shell reader's recursion well inside Python's stack.
SHELL_COMPOUNDS = Limit("its compound commands", _LEVELS["shell_compounds"])
# Nested quotes and parameter expansions (`"${a"${b…`), across substitutions; deeper ones are plain word text.
SHELL_QUOTING = Limit("its quotes and parameter expansions", _LEVELS["shell_quoting"])
# Deeper JSON is read without recursion: Python's decoder depth depends on the interpreter, and a report must not.
JSON_NESTING = Limit("its arrays and objects", _LEVELS["json"])
