"""Collects everything that repositories can need from the registries."""

from collections import defaultdict
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from typing import Protocol

from upgradeorder.model import Package, Repository, Requirement
from upgradeorder.registry.web import WebError
from upgradeorder.rules.base import RuleError, Rules

AT_ONCE = 8
MOST_PACKAGES = 20_000
NOT_THERE = "not there"
NO_RELEASES = "without releases"


class Registry(Protocol):
    @property
    def ecosystem(self) -> str: ...

    @property
    def address(self) -> str: ...

    def is_askable(self, name: str) -> bool:
        """Tells whether the registry can have a package with this name."""

    def fetch(self, name: str) -> Package | None:
        """All versions of a package, or nothing when the registry does not have it."""


@dataclass
class Names:
    """Which names leave this machine, and which stay here and why."""

    asked: list[str] = field(default_factory=list)
    kept: dict[str, str] = field(default_factory=dict)


def owner(name: str) -> str | None:
    return name.split("/", 1)[0] if "/" in name else None


def choose_names(
    repositories: Iterable[Repository],
    registry: Registry,
    include: Iterable[str] = (),
    exclude: Iterable[str] = (),
) -> Names:
    """A name with the owner of a repository of our own is taken to be private until told."""
    include, exclude = tuple(include), tuple(exclude)
    mine = [one for one in repositories if one.manifest.ecosystem == registry.ecosystem]
    local = {one.manifest.name for one in mine if one.manifest.name}
    owners = {owner(name) for name in local} - {None}
    names = Names()
    wanted = {need.name for one in mine for need in one.manifest.release.requirements}
    wanted |= {
        need.name for one in mine for release in one.released for need in release.requirements
    }
    for name in sorted(wanted - local):
        if not registry.is_askable(name):
            continue
        if any(fnmatchcase(name, pattern) for pattern in exclude):
            names.kept[name] = "excluded"
        elif owner(name) in owners and not any(fnmatchcase(name, one) for one in include):
            names.kept[name] = "same owner as a repository here"
        else:
            names.asked.append(name)
    return names


@dataclass
class Collector:
    """Follows requirements, and only those of versions that something can ask for."""

    registry: Registry
    rules: Rules
    local: frozenset[str]
    kept: frozenset[str]
    tell: Callable[[int, int], None] = lambda _done, _waiting: None
    packages: dict[str, Package] = field(default_factory=dict)
    missing: dict[str, str] = field(default_factory=dict)
    order: dict[str, list[str]] = field(default_factory=dict)
    lowest: dict[str, int] = field(default_factory=dict)
    early: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    seen: set[Requirement] = field(default_factory=set)

    def collect(self, needs: Iterable[Requirement]) -> None:
        waiting = self.follow(needs)
        with ThreadPoolExecutor(AT_ONCE) as pool:
            while waiting:
                batch = sorted(waiting)
                if len(self.packages) + len(batch) > MOST_PACKAGES:
                    raise WebError(f"this needs more than {MOST_PACKAGES} packages")
                further: list[Requirement] = []
                answers = pool.map(self.ask, batch)
                for done, (name, answer) in enumerate(zip(batch, answers, strict=True), 1):
                    self.tell(len(self.packages) + len(self.missing), len(batch) - done)
                    if isinstance(answer, str):
                        self.missing[name] = answer
                        continue
                    self.order[name] = self.rules.ordered(answer.releases)
                    if not self.order[name]:
                        self.missing[name] = NO_RELEASES
                        continue
                    self.packages[name] = answer
                    self.lowest[name] = len(self.order[name])
                    for constraint in self.early.pop(name, ()):
                        further += self.lower(name, constraint)
                waiting = self.follow(further)
        for name, package in self.packages.items():
            kept = self.order[name][self.lowest[name] :]
            package.releases = {version: package.releases[version] for version in kept}

    def ask(self, name: str) -> Package | str:
        try:
            return self.registry.fetch(name) or NOT_THERE
        except WebError as error:
            return str(error)

    def follow(self, needs: Iterable[Requirement]) -> set[str]:
        """The names that have to be asked for these requirements."""
        found = set()
        waiting = list(needs)
        while waiting:
            need = waiting.pop()
            if need in self.seen or need.name in self.local | self.kept:
                continue
            self.seen.add(need)
            if need.name in self.packages:
                waiting += self.lower(need.name, need.constraint)
            elif need.name not in self.missing and self.registry.is_askable(need.name):
                self.early[need.name].add(need.constraint)
                found.add(need.name)
        return found

    def lower(self, name: str, constraint: str) -> list[Requirement]:
        """The requirements of versions that were too old to matter until now."""
        order = self.order[name]
        place = next(
            (place for place, version in enumerate(order) if self.allows(constraint, version)), 0
        )
        before = self.lowest[name]
        if place >= before:
            return []
        self.lowest[name] = place
        releases = self.packages[name].releases
        return [need for version in order[place:before] for need in releases[version].requirements]

    def allows(self, constraint: str, version: str) -> bool:
        try:
            return self.rules.allows(constraint, version)
        except RuleError:
            return False


def own_needs(repositories: Iterable[Repository], ecosystem: str) -> list[Requirement]:
    return [
        need
        for one in repositories
        if one.manifest.ecosystem == ecosystem
        for need in (
            *one.manifest.release.requirements,
            *(need for release in one.released for need in release.requirements),
        )
    ]


def collect(
    repositories: list[Repository],
    registry: Registry,
    rules: Rules,
    names: Names,
    tell: Callable[[int, int], None],
) -> Collector:
    ecosystem = registry.ecosystem
    local = {one.manifest.name for one in repositories if one.manifest.ecosystem == ecosystem}
    collector = Collector(
        registry,
        rules,
        frozenset(name for name in local if name),
        frozenset(names.kept),
        tell,
    )
    collector.collect(own_needs(repositories, ecosystem))
    return collector
