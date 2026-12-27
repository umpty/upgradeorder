"""What is known about repositories, packages and wishes."""

from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path


class Kind(StrEnum):
    NEEDS = "require"
    DEVELOPMENT = "development"
    PEER = "peer"
    PLATFORM = "platform"


@dataclass(frozen=True)
class Requirement:
    name: str
    constraint: str
    kind: Kind = Kind.NEEDS
    optional: bool = False
    condition: str = ""


@dataclass(frozen=True)
class Release:
    """One version of a package with everything it asks for."""

    version: str
    requirements: tuple[Requirement, ...] = ()
    replaces: tuple[tuple[str, str], ...] = ()
    provides: tuple[tuple[str, str], ...] = ()
    conflicts: tuple[tuple[str, str], ...] = ()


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


@dataclass(frozen=True)
class Problem:
    """Something that was found and could not be read."""

    where: str
    what: str
