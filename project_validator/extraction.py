"""Builds the fact database: the extractors, each in the order its facts are needed by the next.

1. Structure: source files, languages and formats, build files, units (`facts.structure`).
2. Data files parsed (`facts.wellformed`); schemas read for what they declare (`facts.declaration`).
3. Repository: untracked files and committed build outputs of the project's languages (`facts.repository`).
4. Test files (`facts.testing`).
5. CI files, jobs, and the commands and steps they run, expanded (`ci`, `facts.expansion`).
6. What each job builds with and on (`ci.job_facts`).
7. Configuration settings (`facts.settings`); then other languages' tests of native modules the project builds.
8. Tool runs and what each provides (`facts.tools`).

Plugins add components to a stage but never change the order. Each stage asks its module for components
(`tools.known_tools()`), so tests can substitute them.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sized
from itertools import chain
from typing import TYPE_CHECKING

from project_validator import ci
from project_validator.core import ExtractionError, Progress
from project_validator.facts import (
    Facts,
    compiled,
    declaration,
    expansion,
    history,
    local,
    outputs,
    repository,
    settings,
    skipped,
    structure,
    testing,
    tools,
    wellformed,
)
from project_validator.facts.suppressions import configured_off, suppressions
from project_validator.tools import licenses as license_files

if TYPE_CHECKING:
    from project_validator.core import Context, Project
    from project_validator.facts.expansion import CommandExpander


def _stage[T](context: Context, name: str, compute: Callable[[], T], before: Facts | None = None) -> T:
    """Run a stage, notifying observers of start and end (time, new facts beyond `before`).

    An extractor that raises makes the whole extraction an `ExtractionError` naming the stage.
    """
    context.notify(Progress(kind="stage", name=name, done=False))
    started = time.perf_counter()
    try:
        found = compute()
    except ExtractionError:
        raise
    except Exception as error:
        raise ExtractionError(name, error) from error
    count = len(found.all) if isinstance(found, Facts) else len(found) if isinstance(found, Sized) else 0
    count -= len(before.all) if before is not None else 0
    seconds = time.perf_counter() - started
    context.notify(Progress(kind="stage", name=name, done=True, seconds=seconds, found=count))
    return found


def _data_facts(project: Project, found: Facts) -> Facts:
    """The parsed data files and what the schemas declare."""
    found = found + wellformed.data_file_facts(project, found, wellformed.known_parsers())
    return found + declaration.declaration_facts(project, found, declaration.known_declarers())


def _project_facts(context: Context) -> Facts:
    """The stages that read the project's own files: structure, data, repository, history, tests."""
    project = context.project
    found = _stage(context, "the project's structure", lambda: Facts(structure.structure_facts(project)))
    found = _stage(context, "the data files", lambda: _data_facts(project, found), before=found)
    # Only build outputs of the project's languages and formats (a documentation site's) can be committed by it.
    names = structure.project_languages(found) | structure.project_formats(found)
    built = (out for out in outputs.known_build_outputs() if out.languages & names)
    found = _stage(context, "the repository", lambda: found + repository.repository_facts(project, built), before=found)
    found = _stage(context, "the history", lambda: found + history.history_facts(project), before=found)
    found = _stage(
        context,
        "the test files",
        lambda: found + testing.test_file_facts(project, found, testing.known_test_files()),
        before=found,
    )
    return found


def extract_facts(context: Context) -> Facts:
    """Every fact about the project, by the stages above; raises `ExtractionError` when a stage fails."""
    project = context.project
    found = _project_facts(context)
    jobs = _stage(context, "the CI configuration", lambda: ci.live_ci_facts(context))
    expanders, actions = expansion.known_expanders(), expansion.known_actions()
    found = _stage(
        context, "the CI commands", lambda: found + expansion.expanded(jobs, context, expanders, actions), before=found
    )
    found = _stage(context, "the CI jobs", lambda: found + ci.job_facts(found, project), before=found)
    found = _stage(context, "the units CI tests", lambda: structure.ci_test_units(project, found), before=found)
    found = _stage(context, "local automation", lambda: found + _local(context, found, expanders), before=found)
    found = _configured(context, found)
    # After the license files, which the configuration readers read.
    found = _stage(
        context, "the copyright holders", lambda: found + license_files.other_holders(project, found), before=found
    )
    return _runs(context, found)


def _runs(context: Context, found: Facts) -> Facts:
    """The tests CI selects, what configuration turns off, the tool runs and the suppressions."""
    project = context.project
    # Only tools of the project's languages and formats: another language's tool answers no question and would only
    # grow the facts.
    names = structure.project_languages(found) | structure.project_formats(found)
    used = tuple(tool for tool in tools.known_tools() if tool.languages & names)
    found = _stage(
        context,
        "the tests CI selects",
        lambda: found + chain(testing.unselected(project, found), testing.loading_packages(project, found)),
        before=found,
    )
    found = _stage(
        context, "what configuration turns off", lambda: found + configured_off(project, found), before=found
    )
    found = _stage(context, "the tool runs", lambda: found + tools.tool_runs(found, used), before=found)
    return _stage(context, "the suppressions", lambda: found + suppressions(project, found), before=found)


def _local(context: Context, found: Facts, expanders: tuple[CommandExpander, ...]) -> Facts:
    """Local automation CI never runs, expanded, without what could not be read (`facts.local`); a file that does not
    parse is noted."""
    commands = local.local_commands(context, found)
    runs = local.local_runs(expansion.expanded(commands, context, expanders), found)  # commands only: no action steps
    return Facts((*runs, *local.local_notes(context)))


def _configured(context: Context, found: Facts) -> Facts:
    """Configuration settings, then tests importing the native modules they build (one stage: settings name them), and
    the files some checks skip that ecosystems find."""
    readers, binders = settings.known_settings_readers(), testing.known_binders()

    def read() -> Facts:
        configured = found + settings.settings_facts(context, readers, found)
        configured = configured + testing.native_module_tests(context.project, configured, binders)
        configured = configured + skipped.skippable_facts(context.project, configured)
        return configured + compiled.unlisted_facts(context.project, configured)

    return _stage(context, "the settings", read, before=found)


__all__ = ["extract_facts"]
