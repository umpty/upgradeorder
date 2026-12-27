"""What is known about repositories, packages and wishes."""

from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path

BESIDE = "beside:"


class Kind(StrEnum):
    NEEDS = "require"
    DEVELOPMENT = "development"
    PEER = "peer"
    PLATFORM = "platform"
    ENGINE = "engine"
    EXTRA = "extra"


@dataclass(frozen=True)
class Requirement:
    name: str
    constraint: str
    kind: Kind = Kind.NEEDS
    optional: bool = False
    condition: str = ""
    extra: str = ""


@dataclass(frozen=True)
class Release:
    """One version of a package with everything it asks for."""

    version: str
    requirements: tuple[Requirement, ...] = ()
    replaces: tuple[tuple[str, str], ...] = ()
    provides: tuple[tuple[str, str], ...] = ()
    conflicts: tuple[tuple[str, str], ...] = ()
    deprecated: bool = False


@dataclass(frozen=True)
class Manifest:
    """What one file of a repository says about a package."""

    file: str
    ecosystem: str
    name: str | None
    release: Release
    lowest_stability: int
    doubts: tuple[str, ...] = ()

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


@dataclass(frozen=True)
class Problem:
    """Something that was found and could not be read."""

    where: str
    what: str


def newest(package: Package, fitting: list[str]) -> str | None:
    """The version that npm takes from the ones that fit, which are in order."""
    good = [version for version in fitting if not package.releases[version].deprecated]
    if package.latest in good:
        return package.latest
    best = good or fitting
    return best[-1] if best else None
