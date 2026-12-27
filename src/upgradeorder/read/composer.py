"""Reads composer.json, and nothing that it points at."""

import re
from collections.abc import Mapping

from upgradeorder.model import Kind, Manifest, Release, Requirement
from upgradeorder.read.values import ReadError, parse_json, table, text, texts
from upgradeorder.rules.composer import STABILITIES, ComposerRules, asks_for_branch

FILE = "composer.json"
ECOSYSTEM = "composer"
SELF = "self.version"
RULES = ComposerRules()
PLATFORM = re.compile(
    r"php-(?:64bit|ipv6|zts|debug)|hhvm|(?:ext|lib)-.+|composer(?:-(?:plugin|runtime)-api)?"
)
MACHINE = re.compile(r"(?:ext|lib)-.+|php-(?:64bit|ipv6|zts|debug)")
Links = tuple[tuple[str, str], ...]


def is_platform(name: str) -> bool:
    return PLATFORM.fullmatch(name) is not None


def links(values: Mapping[str, object], part: str, version: str) -> Links:
    """Names with constraints. The name of a package is not sensitive to case."""
    return tuple(
        (name.lower(), version if version and constraint == SELF else constraint)
        for name, constraint in texts(values, part).items()
        if not is_platform(name.lower())
    )


def extensions(values: Mapping[str, object], *parts: str) -> tuple[str, ...]:
    """What the machine has to have, such as an extension of PHP."""
    found = {name.lower() for part in parts for name in texts(values, part)}
    return tuple(sorted(name for name in found if MACHINE.fullmatch(name)))


def release(values: Mapping[str, object], version: str) -> Release:
    """What a published version asks of the ones who install it."""
    return Release(
        version,
        tuple(Requirement(*link) for link in links(values, "require", version)),
        links(values, "replace", version),
        links(values, "provide", version),
        links(values, "conflict", version),
        extensions=extensions(values, "require"),
        offered=extensions(values, "provide", "replace"),
    )


def parse(content: bytes) -> Manifest:
    values = parse_json(content)
    name = text(values, "name")
    version = text(values, "version") or ""
    published = release(values, version)
    asked = [*published.requirements]
    asked += [
        Requirement(*link, Kind.DEVELOPMENT) for link in links(values, "require-dev", version)
    ]
    pinned = table(table(values, "config"), "platform").get("php")
    if isinstance(pinned, str):
        asked.append(Requirement("php", pinned, Kind.PLATFORM))
    for one in asked:
        if not RULES.is_constraint(one.constraint) and one.constraint != SELF:
            raise ReadError(f"asks for {one.name} {one.constraint}, which Composer does not accept")
    stability = (text(values, "minimum-stability") or "stable").lower()
    if stability not in STABILITIES:
        raise ReadError(f"has a minimum-stability that Composer does not know: {stability}")
    doubts = [
        f"it asks for the branch {one.constraint} of {one.name}, and only releases are looked at"
        for one in asked
        if asks_for_branch(one.constraint)
    ]
    if "merge-plugin" in table(values, "extra"):
        doubts.append("it merges other files into this one, and those are not looked at")
    return Manifest(
        file=FILE,
        ecosystem=ECOSYSTEM,
        name=name.lower() if name else None,
        release=Release(
            version,
            tuple(one for one in asked if not asks_for_branch(one.constraint)),
            published.replaces,
            published.provides,
            published.conflicts,
            extensions=published.extensions,
            offered=published.offered,
        ),
        lowest_stability=STABILITIES.index(stability),
        doubts=tuple(doubts),
        incomplete=any(asks_for_branch(one.constraint) and one.kind == Kind.NEEDS for one in asked),
    )
