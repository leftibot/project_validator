"""For Docker's `vcs-ignore`: whether each Dockerfile's build context has a `.dockerignore`, keeping `.git`, secrets
and build trees out of what the build sends (docs/rules.md, Dockerfiles).

A context is what CI's builds give it (`docker build -f docker/Dockerfile .`) and what a dev container gives it;
with neither, a `.dockerignore` beside the Dockerfile or at the root counts: the usual contexts. BuildKit's
`<Dockerfile>.dockerignore` beside the Dockerfile counts wherever it is built.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import PurePosixPath

from project_validator.ecosystems.docker import DOCKERFILE, IMAGE_BUILDS
from project_validator.ecosystems.docker.ignore import DOCKERIGNORE, BuildContext, DockerIgnore
from project_validator.facts import Command, Facts, resolved
from project_validator.facts.arguments import starts_with
from project_validator.facts.paths import directory_of
from project_validator.facts.structure import SourceFile
from project_validator.questions import Answer, LanguageAnswers, answer_dict

# `docker build` options that take no value; any other option is followed by its value unless written `--name=value`.
_FLAGS = frozenset(
    {"--no-cache", "--pull", "-q", "--quiet", "--rm", "--force-rm", "--load", "--push", "--check", "--compress"}
)


@dataclass(frozen=True, slots=True, kw_only=True)
class DockerIgnoreAnswer:
    """Each Dockerfile, with the build contexts it lacks a `.dockerignore` in ("" when none)."""

    language: str
    unit: str = "."
    answer: Answer
    dockerfiles: tuple[tuple[str, str], ...] = ()

    def as_dict(self) -> dict[str, object]:
        return answer_dict(self, self.answer, dockerfiles=[list(found) for found in self.dockerfiles])


def _built(argv: tuple[str, ...], prefix: tuple[str, ...]) -> tuple[str, str] | None:
    """The Dockerfile and context a build command names: `-f`/`--file`, and its one positional word."""
    dockerfile, context, words = "", "", iter(argv[len(prefix) :])
    for word in words:
        option, given, value = word.partition("=")
        if option in ("-f", "--file"):
            # Not mutated: a `-f` with no value after it reads as no `-f`, whatever the default.
            dockerfile = value if given else next(words, "")  # pragma: no mutate
        elif word.startswith("-"):
            if not given and word not in _FLAGS:
                # Not mutated: the option's value is skipped, whatever the default.
                next(words, "")  # pragma: no mutate
        elif not context:
            context = word
    if not context:
        return None
    return _normal(dockerfile or f"{context}/Dockerfile"), _normal(context)


def _normal(path: str) -> str:
    """`path` without a leading `./` (`.` for the project's root): `PurePosixPath` drops it, and reads "" as `.`."""
    return str(PurePosixPath(path))


def _contexts(facts: Facts) -> dict[str, set[str]]:
    """The contexts each Dockerfile is built in, by CI's commands and dev containers."""
    found: dict[str, set[str]] = {}
    for fact in facts.of(BuildContext):
        found.setdefault(fact.dockerfile, set()).add(fact.context)
    for command in facts.of(Command):
        argv = resolved(command)
        if (prefix := starts_with(argv, *IMAGE_BUILDS)) is not None and (built := _built(argv, prefix)):
            found.setdefault(built[0], set()).add(built[1])
    return found


def _lacking(dockerfile: str, contexts: set[str], ignored: set[str]) -> Iterator[str]:
    """The contexts of `dockerfile` without a `.dockerignore`; with none known, its directory or the root will do."""
    if f"{dockerfile}{DOCKERIGNORE}" in ignored:  # BuildKit's `Dockerfile.dockerignore`
        return
    if contexts:
        yield from sorted(context for context in contexts if _ignore_file(context) not in ignored)
        return
    directory = directory_of(dockerfile)
    if not {_ignore_file(directory), DOCKERIGNORE} & ignored:
        yield directory


def _ignore_file(context: str) -> str:
    return DOCKERIGNORE if context == "." else f"{context}/{DOCKERIGNORE}"


def docker_ignore_answers(language: str, facts: Facts) -> LanguageAnswers[DockerIgnoreAnswer]:
    dockerfiles = sorted(
        source.path
        for source in facts.of(SourceFile)
        if source.language == DOCKERFILE and source.role not in ("test", "vendored")
    )
    if not dockerfiles:
        return LanguageAnswers(
            language=language, units=(DockerIgnoreAnswer(language=language, answer=Answer.IMPOSSIBLE),)
        )
    ignored = {fact.origin.path for fact in facts.of(DockerIgnore) if fact.patterns}
    contexts = defaultdict(set, _contexts(facts))
    found = tuple((path, ", ".join(_lacking(path, contexts[path], ignored))) for path in dockerfiles)
    answer = Answer.NO if any(lacks for _, lacks in found) else Answer.YES
    return LanguageAnswers(
        language=language, units=(DockerIgnoreAnswer(language=language, answer=answer, dockerfiles=found),)
    )


__all__ = ["DOCKERFILE", "DockerIgnoreAnswer", "docker_ignore_answers"]
