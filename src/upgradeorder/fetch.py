"""Collects everything that repositories can need from the registries."""

from collections import defaultdict
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from typing import Protocol

from upgradeorder.model import Kind, Package, Repository, Requirement, newest
from upgradeorder.registry.web import WebError
from upgradeorder.rules.base import RuleError, Rules
from upgradeorder.universe import without_extra

AT_ONCE = 16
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

    def complete(self, package: Package, versions: list[str]) -> list[str]:
        """Finds out what these versions need, and returns the ones for which that is known."""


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
    rules: Rules,
    include: Iterable[str] = (),
    exclude: Iterable[str] = (),
) -> Names:
    """A name with the owner of a repository of our own is taken to be private until told."""
    include, exclude = tuple(include), tuple(exclude)
    mine = [one for one in repositories if one.manifest.ecosystem == registry.ecosystem]
    local = {one.manifest.name for one in mine if one.manifest.name}
    owners = {owner(name) for name in local} - {None}
    names = Names()
    wanted = {without_extra(need.name) for need in own_needs(mine, rules)}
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


@dataclass(frozen=True)
class Question:
    """A requirement, and whether every version for it matters or only the one that npm takes."""

    need: Requirement
    all_versions: bool


@dataclass
class Collector:
    """Follows requirements, and only those of versions that something can ask for."""

    registry: Registry
    rules: Rules
    left_out: frozenset[str]
    tell: Callable[[int, int], None] = lambda _done, _waiting: None
    packages: dict[str, Package] = field(default_factory=dict)
    missing: dict[str, str] = field(default_factory=dict)
    order: dict[str, list[str]] = field(default_factory=dict)
    lowest: dict[str, int] = field(default_factory=dict)
    taken: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))
    early: dict[str, set[Question]] = field(default_factory=lambda: defaultdict(set))
    seen: set[Question] = field(default_factory=set)

    def collect(self, needs: Iterable[Requirement]) -> None:
        waiting = self.follow(Question(need, all_versions=True) for need in needs)
        with ThreadPoolExecutor(AT_ONCE) as pool:
            while waiting:
                batch = sorted(waiting)
                if len(self.packages) + len(batch) > MOST_PACKAGES:
                    raise WebError(f"this needs more than {MOST_PACKAGES} packages")
                further: list[Question] = []
                answers = pool.map(self.ask, batch)
                for done, (name, answer) in enumerate(zip(batch, answers, strict=True), 1):
                    self.tell(len(self.packages) + len(self.missing), len(batch) - done)
                    if self.take_in(name, answer):
                        for question in self.early.pop(name, ()):
                            further += self.further(question)
                waiting = self.follow(further)
        for name, package in self.packages.items():
            kept = {*self.order[name][self.lowest[name] :], *self.taken[name]}
            package.releases = {
                version: package.releases[version]
                for version in self.order[name]
                if version in kept and version in package.releases
            }
            package.unread = [
                version
                for version in package.unread
                if version in kept and version not in package.deprecated
            ]

    def ask(self, name: str) -> Package | str:
        try:
            return self.registry.fetch(name) or NOT_THERE
        except WebError as error:
            return str(error)

    def take_in(self, name: str, answer: Package | str) -> bool:
        if isinstance(answer, str):
            self.missing[name] = answer
            return False
        order = self.rules.ordered([*answer.releases, *answer.unread])
        if not order:
            self.missing[name] = NO_RELEASES
            return False
        self.packages[name] = answer
        self.order[name] = order
        self.lowest[name] = len(order)
        return True

    def follow(self, questions: Iterable[Question]) -> set[str]:
        """The names that have to be asked for these requirements."""
        found = set()
        waiting = list(questions)
        while waiting:
            question = waiting.pop()
            name = without_extra(question.need.name)
            if question in self.seen or name in self.left_out:
                continue
            self.seen.add(question)
            if name in self.packages:
                waiting += self.further(question)
            elif name not in self.missing and self.registry.is_askable(name):
                self.early[name].add(question)
                found.add(name)
        return found

    def further(self, question: Question) -> list[Question]:
        name, constraint = without_extra(question.need.name), question.need.constraint
        if question.all_versions:
            return self.lower(name, constraint)
        package = self.packages[name]
        version = newest(
            package, self.order[name], lambda version: fits(self.rules, constraint, version)
        )
        if version is None or version in self.taken[name]:
            return []
        self.taken[name].add(version)
        if not self.registry.complete(package, [version]):
            return []
        needs = package.releases[version].requirements
        return [Question(need, all_versions=False) for need in needs]

    def lower(self, name: str, constraint: str) -> list[Question]:
        """The requirements of versions that were too old to matter until now."""
        order = self.order[name]
        place = next(
            (place for place, version in enumerate(order) if fits(self.rules, constraint, version)),
            0,
        )
        before = self.lowest[name]
        if place >= before:
            return []
        self.lowest[name] = place
        package = self.packages[name]
        known = self.registry.complete(package, order[place:before])
        return [
            Question(need, all_versions=not self.rules.nested or need.kind == Kind.PEER)
            for version in known
            for need in package.releases[version].requirements
        ]


def own_needs(repositories: list[Repository], rules: Rules) -> list[Requirement]:
    """What our own files ask for, and those of our releases that something here can ask for."""
    releases = {
        one.manifest.name: {release.version: release for release in one.released}
        for one in repositories
        if one.manifest.name
    }
    found: dict[Requirement, None] = {}
    seen: set[tuple[str, str]] = set()
    waiting = [need for one in repositories for need in one.manifest.release.requirements]
    for one in repositories:
        last = releases.get(one.manifest.name or "", {}).get(one.latest or "")
        waiting += last.requirements if last else ()
    while waiting:
        need = waiting.pop()
        if need in found:
            continue
        found[need] = None
        name = without_extra(need.name)
        for version, release in releases.get(name, {}).items():
            if (name, version) not in seen and fits(rules, need.constraint, version):
                seen.add((name, version))
                waiting += release.requirements
    return list(found)


def fits(rules: Rules, constraint: str, version: str) -> bool:
    try:
        return rules.allows(constraint, version)
    except RuleError:
        return False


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
        frozenset(name for name in local if name) | frozenset(names.kept),
        tell,
    )
    mine = [one for one in repositories if one.manifest.ecosystem == ecosystem]
    collector.collect(own_needs(mine, rules))
    return collector
