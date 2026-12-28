"""What is known about repositories, packages and wishes."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path

BESIDE = "beside:"
OVERRIDDEN = "it overrides versions of dependencies, and that is not looked at"


class Kind(StrEnum):
    NEEDS = "require"
    DEVELOPMENT = "development"
    PEER = "peer"
    PLATFORM = "platform"
    ENGINE = "engine"
    EXTRA = "extra"


def without_extra(name: str) -> str:
    return name.split("[", 1)[0]


@dataclass(frozen=True)
class Requirement:
    """What is asked for. The file is given when it is not the one that names the package."""

    name: str
    constraint: str
    kind: Kind = Kind.NEEDS
    optional: bool = False
    condition: str = ""
    extra: str = ""
    file: str = ""


@dataclass(frozen=True)
class Release:
    """One version of a package with everything it asks for."""

    version: str
    requirements: tuple[Requirement, ...] = ()
    replaces: tuple[tuple[str, str], ...] = ()
    provides: tuple[tuple[str, str], ...] = ()
    conflicts: tuple[tuple[str, str], ...] = ()
    deprecated: bool = False
    extensions: tuple[str, ...] = ()
    offered: tuple[str, ...] = ()


@dataclass(frozen=True)
class Source:
    """Another place than the registry, and the names or patterns that come from there.

    With a trouble the place is not known, because of a file that was not understood.
    """

    names: tuple[str, ...]
    address: str
    trouble: str = ""


@dataclass(frozen=True)
class Manifest:
    """What one file of a repository says about a package.

    It is incomplete when the ones who install it need something that could not be used here.
    """

    file: str
    ecosystem: str
    name: str | None
    release: Release
    lowest_stability: int
    doubts: tuple[str, ...] = ()
    incomplete: bool = False
    sources: tuple[Source, ...] = ()

    def with_requirements(self, requirements: tuple[Requirement, ...]) -> Manifest:
        return replace(self, release=replace(self.release, requirements=requirements))


@dataclass(frozen=True)
class Repository:
    name: str
    path: Path
    manifest: Manifest
    released: tuple[Release, ...] = ()
    unread: tuple[str, ...] = ()
    latest: str | None = None
    branch: str | None = None
    changed: int | None = None
    notes: tuple[str, ...] = ()
    workspace: Path | None = None
    catalog: Path | None = None


@dataclass(frozen=True)
class Wish:
    pattern: str
    constraint: str

    def __str__(self) -> str:
        return f"{self.pattern}:{self.constraint}"


@dataclass
class Package:
    """All known versions of one package. Without them nothing is known about it."""

    name: str
    releases: dict[str, Release] = field(default_factory=dict)
    known: bool = True
    latest: str | None = None
    unread: list[str] = field(default_factory=list)
    deprecated: set[str] = field(default_factory=set)
    raw: Mapping[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class Problem:
    """Something that was found and could not be read."""

    where: str
    what: str


def newest(package: Package, order: list[str], fits: Callable[[str], bool]) -> str | None:
    """The version that npm takes of all versions in order, when it has to fit."""
    latest = package.latest
    if latest in order and latest not in package.deprecated and fits(latest):
        return latest
    withdrawn = None
    for version in reversed(order):
        if fits(version):
            if version not in package.deprecated:
                return version
            withdrawn = withdrawn or version
    return withdrawn
