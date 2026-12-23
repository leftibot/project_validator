"""Dependency updater configuration (Dependabot, Renovate, Scala Steward) as `Updates` facts, and the `Reused`
references an updater can move (pre-commit hook repositories, action and Compose images).

Readers match these names in any directory; the question counts only the places each updater reads.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping

from project_validator import yaml_support
from project_validator.ecosystems.model import ACTION_FILES
from project_validator.facts import Fact, Origin, PartlyRead
from project_validator.facts.manifests import load_json
from project_validator.facts.settings import SettingsReader, unreadable
from project_validator.facts.updates import (
    COMPOSE_IMAGES,
    GITHUB_IMAGES,
    PRE_COMMIT_HOOKS,
    Reused,
    Updates,
    UpdatesNothing,
    versioned_image,
)
from project_validator.parsing import Span
from project_validator.yaml_support import Place

DEPENDABOT = "Dependabot"
RENOVATE = "Renovate"
SCALA_STEWARD = "Scala Steward"

DEPENDABOT_FILES = (".github/dependabot.yml", ".github/dependabot.yaml")
# Renovate's documented configuration files (package.json's `renovate` key aside).
RENOVATE_FILES = (
    "renovate.json",
    "renovate.json5",
    ".github/renovate.json",
    ".github/renovate.json5",
    ".gitlab/renovate.json",
    ".gitlab/renovate.json5",
    ".renovaterc",
    ".renovaterc.json",
    ".renovaterc.json5",
)
# The public Scala Steward reads one of these; a self-run instance uses the action, read from the workflows.
SCALA_STEWARD_FILES = (".scala-steward.conf", ".github/.scala-steward.conf", ".config/.scala-steward.conf")
SCALA_STEWARD_ACTION = "scala-steward-org/scala-steward-action"


def _directory(written: object) -> str:
    """A Dependabot directory (`/docs/`) as a project directory ("." for the root)."""
    return str(written).strip().strip("/") or "."


def _directories(entry: Mapping[object, object]) -> tuple[str, ...]:
    """An entry's `directories` (may be globs), or its `directory`."""
    written = entry.get("directories")
    if isinstance(written, list) and written:
        return tuple(_directory(item) for item in written)
    return (_directory(entry.get("directory", "/")),)


def _switched_off(entry: Mapping[object, object]) -> str:
    """The setting that keeps a Dependabot entry from opening any update (#867), as written; "" if none does.

    An `ignore` of every dependency switches it off unless it is limited to some `versions` or `update-types`."""
    if str(entry.get("open-pull-requests-limit")).strip() == "0":
        return "`open-pull-requests-limit: 0`"
    ignored = entry.get("ignore")
    for rule in ignored if isinstance(ignored, list) else ():
        if _ignores_all(rule):
            return f"an `ignore` of every dependency, `dependency-name: {rule['dependency-name']}`"
    return ""


def _ignores_all(rule: object) -> bool:
    """Whether a Dependabot `ignore` rule names every dependency (`*`) at every version and update type."""
    return (
        isinstance(rule, Mapping)
        and set(str(rule.get("dependency-name"))) == {"*"}
        and not rule.get("versions")
        and not rule.get("update-types")
    )


def _dependabot(path: str, text: str) -> Iterator[Fact]:
    """One `Updates` per entry of `updates` that names its ecosystem; `UpdatesNothing` when there is none."""
    try:
        document = yaml_support.load(text)
    except yaml_support.YamlError as error:
        yield unreadable(DEPENDABOT, path, error)
        return
    entries = document.get("updates") if isinstance(document, Mapping) else None
    places = yaml_support.places(text)
    listed = enumerate(entries if isinstance(entries, list) else ())
    found = [updates for index, entry in listed if (updates := _entry(path, index, entry, places)) is not None]
    yield from found
    if not found:
        yield UpdatesNothing(origin=Origin(path=path), updater=DEPENDABOT)


def _entry(path: str, index: int, entry: object, places: Callable[[Place], Span | None]) -> Updates | None:
    """What a Dependabot `updates` entry updates; None if it names no ecosystem."""
    if not isinstance(entry, Mapping) or not (ecosystem := entry.get("package-ecosystem")):
        return None
    origin = Origin(path=path, at=("updates", index), span=places(("updates", index)))
    cooldown = "yes" if isinstance(entry.get("cooldown"), Mapping) and entry["cooldown"] else ""
    off = _switched_off(entry)
    return Updates(
        origin=origin,
        updater=DEPENDABOT,
        ecosystem=str(ecosystem),
        directories=_directories(entry),
        cooldown=cooldown,
        enabled=not off,
        switched_off=off,
    )


def _renovate(path: str, text: str) -> Iterator[Fact]:
    """Renovate's configuration with the managers it enables and disables.

    Unparsable settings (JSON5 beyond comments and trailing commas) are noted and Renovate's defaults taken.
    """
    origin = Origin(path=path)
    try:
        config = load_json(text, comments=True) if text.strip() else {}
    except ValueError as error:
        yield PartlyRead(origin=origin, subject=f"the {RENOVATE} settings", reason=f"{error}; its defaults are taken")
        yield Updates(origin=origin, updater=RENOVATE)
        return
    config = config if isinstance(config, Mapping) else {}
    only = config.get("enabledManagers")
    toggled = {
        str(name): value["enabled"]
        for name, value in config.items()
        if isinstance(value, Mapping) and isinstance(value.get("enabled"), bool)
    }
    yield Updates(
        origin=origin,
        updater=RENOVATE,
        on=tuple(name for name, enabled in toggled.items() if enabled),
        off=tuple(name for name, enabled in toggled.items() if not enabled),
        only=tuple(map(str, only)) if isinstance(only, list) else None,
        enabled=config.get("enabled") is not False,
        cooldown=_renovate_cooldown(config),
    )


# Renovate's own presets that set a minimum release age.
_COOLDOWN_PRESETS = ("security:minimumReleaseAgeNpm",)


def _renovate_cooldown(config: Mapping[object, object]) -> str:
    """ "yes" when Renovate waits before adopting a release, "" when not, or the outside presets it depends on."""
    rules = config.get("packageRules")
    scopes = [config, *(rule for rule in rules if isinstance(rule, Mapping))] if isinstance(rules, list) else [config]
    if any(scope.get("minimumReleaseAge") or scope.get("stabilityDays") for scope in scopes):
        return "yes"
    extends = config.get("extends")
    presets = [str(preset) for preset in extends] if isinstance(extends, list) else []
    if any(preset.startswith(_COOLDOWN_PRESETS) for preset in presets):
        return "yes"
    # Renovate's own presets start with a scope it knows (`config:`, `:`, `security:`); others live elsewhere.
    outside = [preset for preset in presets if preset.startswith(("github>", "gitlab>", "local>", "@", "bitbucket>"))]
    return f"depends on {', '.join(outside)}" if outside else ""


def _pre_commit_hooks(path: str, text: str) -> Iterator[Fact]:
    """Each hook repository at its `rev:`; parse errors are left to data-wellformed."""
    try:
        config = yaml_support.load(text)
    except yaml_support.YamlError:
        return
    repos = config.get("repos") if isinstance(config, Mapping) else None
    for index, repo in enumerate(repos if isinstance(repos, list) else ()):
        if isinstance(repo, Mapping) and (rev := repo.get("rev")) and repo.get("repo") not in (None, "local", "meta"):
            origin = Origin(path=path, at=("repos", index))
            yield Reused(origin=origin, kind=PRE_COMMIT_HOOKS, reference=f"{repo['repo']}@{rev}")


def _compose_images(path: str, text: str) -> Iterator[Fact]:
    """Each versioned image a Compose file's services name; parse errors are left to data-wellformed."""
    try:
        document = yaml_support.load(text)
    except yaml_support.YamlError:
        return
    services = document.get("services") if isinstance(document, Mapping) else None
    for name, service in services.items() if isinstance(services, Mapping) else ():
        image = service.get("image") if isinstance(service, Mapping) else None
        if isinstance(image, str) and versioned_image(image):
            origin = Origin(path=path, at=("services", str(name), "image"))
            yield Reused(origin=origin, kind=COMPOSE_IMAGES, reference=image)


def _action_image(path: str, text: str) -> Iterator[Fact]:
    """The versioned `docker://` image a container action runs (a Dockerfile is read as one)."""
    try:
        document = yaml_support.load(text)
    except yaml_support.YamlError:
        return
    runs = document.get("runs") if isinstance(document, Mapping) else None
    image = runs.get("image") if isinstance(runs, Mapping) else None
    if isinstance(image, str) and image.startswith("docker://") and versioned_image(image.removeprefix("docker://")):
        yield Reused(origin=Origin(path=path, at=("runs", "image")), kind=GITHUB_IMAGES, reference=image)


def _scala_steward(path: str, _text: str) -> Iterator[Fact]:
    yield Updates(origin=Origin(path=path), updater=SCALA_STEWARD)


DEPENDABOT_READER = SettingsReader(name="Dependabot configuration", files=DEPENDABOT_FILES, read=_dependabot)
RENOVATE_READER = SettingsReader(name="Renovate configuration", files=RENOVATE_FILES, read=_renovate)
SCALA_STEWARD_READER = SettingsReader(
    name="Scala Steward configuration", files=SCALA_STEWARD_FILES, read=_scala_steward
)

PRE_COMMIT_HOOKS_READER = SettingsReader(
    name="pre-commit hook repositories",
    files=(".pre-commit-config.yaml", ".pre-commit-config.yml"),
    read=_pre_commit_hooks,
)

ACTION_IMAGE_READER = SettingsReader(name="action images", files=ACTION_FILES, read=_action_image)
COMPOSE_IMAGES_READER = SettingsReader(
    name="Compose images",
    files=("compose.yaml", "compose.yml", "docker-compose.yaml", "docker-compose.yml"),
    read=_compose_images,
)

__all__ = [
    "ACTION_IMAGE_READER",
    "COMPOSE_IMAGES_READER",
    "DEPENDABOT",
    "DEPENDABOT_FILES",
    "DEPENDABOT_READER",
    "PRE_COMMIT_HOOKS_READER",
    "RENOVATE",
    "RENOVATE_FILES",
    "RENOVATE_READER",
    "SCALA_STEWARD",
    "SCALA_STEWARD_ACTION",
    "SCALA_STEWARD_FILES",
    "SCALA_STEWARD_READER",
]
