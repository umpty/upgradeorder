"""Collects everything that repositories can need from the registries."""

from collections import defaultdict
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from functools import partial
from typing import Protocol

from upgradeorder.model import (
    Kind,
    Package,
    Release,
    Repository,
    Requirement,
    newest,
    without_extra,
)
from upgradeorder.read.sources import EVERYTHING, OWN_NAMES, covers, host
from upgradeorder.registry.web import WebError
from upgradeorder.rules.base import RuleError, Rules

AT_ONCE = 32
MOST_PACKAGES = 20_000
NOT_THERE = "not there"
NO_RELEASES = "without releases"
ELSEWHERE = "declared to come from "
EXCLUDED = "excluded"
SAME_OWNER = "same owner as a repository here"


class Registry(Protocol):
    @property
    def ecosystem(self) -> str: ...

    @property
    def address(self) -> str: ...

    def is_askable(self, name: str) -> bool:
        """Tells whether the registry can have a package with this name."""

    def fetch(self, name: str) -> Package | None:
        """All versions of a package, or nothing when the registry does not have it."""

    def choose(self, package: Package, versions: list[str]) -> list[str]:
        """The versions to look at, when there are more than can be looked at."""

    def needs(self, package: Package, version: str) -> Release | None:
        """What a version needs, when that can be found out."""


@dataclass
class Names:
    """Which names leave this machine, and which stay here and why."""

    asked: list[str] = field(default_factory=list)
    kept: dict[str, str] = field(default_factory=dict)
    beside: dict[str, str] = field(default_factory=dict)

    def can_be_asked(self) -> dict[str, str]:
        return {name: why for name, why in self.kept.items() if why != EXCLUDED}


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
    elsewhere, names.beside = places_of(mine, registry, rules)
    for name in sorted(wanted - local):
        if not registry.is_askable(name):
            continue
        if any(fnmatchcase(name, pattern) for pattern in exclude):
            names.kept[name] = EXCLUDED
        elif owner(name) in owners and not any(fnmatchcase(name, one) for one in include):
            names.kept[name] = SAME_OWNER
        elif name in elsewhere and not any(fnmatchcase(name, one) for one in include):
            names.kept[name] = elsewhere[name]
        else:
            names.asked.append(name)
    return names


def places_of(
    mine: list[Repository], registry: Registry, rules: Rules
) -> tuple[dict[str, str], dict[str, str]]:
    """The names that a repository takes from another place than this registry, and why.

    A place for certain names counts for everybody. One that can have anything counts for the
    repository that says so, unless another repository asks the registry for the same name. A file
    that was not understood counts for all names of its repository. Then the names that are used
    next to a place of which the names are known.
    """
    here = host(registry.address)
    wanted = {without_extra(need.name) for need in own_needs(mine, rules)}
    certain: dict[str, str] = {}
    anything: dict[str, str] = {}
    ordinary: set[str] = set()
    beside: dict[str, str] = {}
    for one in mine:
        troubles = [source.trouble for source in one.manifest.sources if source.trouble]
        places = [
            source
            for source in one.manifest.sources
            if not source.trouble and host(source.address) != here
        ]
        broad = next((source.address for source in places if source.names == EVERYTHING), None)
        names = {without_extra(need.name) for need in own_needs([one], rules)}
        if troubles:
            certain |= dict.fromkeys(names, troubles[0])
        elif broad is None:
            ordinary |= names
        else:
            anything |= dict.fromkeys(names, f"{ELSEWHERE}{broad}")
        for source in places:
            if host(source.address) in OWN_NAMES:
                beside |= dict.fromkeys(names, source.address)
            if source.names != EVERYTHING:
                fitting = {name for name in wanted if covers(source.names, name)}
                certain |= dict.fromkeys(fitting, f"{ELSEWHERE}{source.address}")
    return {name: why for name, why in anything.items() if name not in ordinary} | certain, beside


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
    seen: set[Question] = field(default_factory=set)
    read: dict[tuple[str, str], bool] = field(default_factory=dict)
    extras: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))

    def collect(self, needs: Iterable[Requirement]) -> None:
        """In rounds: first the names that are new, then what the versions of all of them need."""
        questions = {Question(need, all_versions=True) for need in needs}
        with ThreadPoolExecutor(AT_ONCE) as pool:
            while questions:
                self.seen |= questions
                self.ask_names(pool, {without_extra(one.need.name) for one in questions})
                further = self.further_extras(questions)
                further |= self.read_needs(pool, self.wanted(questions))
                questions = further - self.seen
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
                if version in kept
                and version not in package.releases
                and version not in package.deprecated
            ]

    def ask_names(self, pool: ThreadPoolExecutor, names: set[str]) -> None:
        done = self.packages.keys() | self.missing.keys() | self.left_out
        new = sorted(name for name in names - done if self.registry.is_askable(name))
        if len(self.packages) + len(new) > MOST_PACKAGES:
            raise WebError(f"this needs more than {MOST_PACKAGES} packages")
        for number, (name, answer) in enumerate(zip(new, pool.map(self.ask, new), strict=True), 1):
            self.take_in(name, answer)
            self.tell(len(self.packages) + len(self.missing), len(new) - number)

    def ask(self, name: str) -> Package | str:
        try:
            return self.registry.fetch(name) or NOT_THERE
        except WebError as error:
            return str(error)

    def take_in(self, name: str, answer: Package | str) -> None:
        if isinstance(answer, str):
            self.missing[name] = answer
            return
        order = self.rules.ordered([*answer.releases, *answer.unread])
        if not order:
            self.missing[name] = NO_RELEASES
            return
        self.packages[name] = answer
        self.order[name] = order
        self.lowest[name] = len(order)

    def wanted(self, questions: Iterable[Question]) -> dict[tuple[str, str], bool]:
        """The versions of which the needs are new, and whether all versions for those matter."""
        lowest: dict[str, int] = {}
        found: dict[tuple[str, str], bool] = {}
        for question in questions:
            name, constraint = without_extra(question.need.name), question.need.constraint
            if name not in self.packages:
                continue
            if question.all_versions:
                place = self.first(name, constraint)
                lowest[name] = min(place, lowest.get(name, self.lowest[name]))
            version = newest(
                self.packages[name], self.order[name], partial(fits, self.rules, constraint)
            )
            if version is not None and not self.read.get((name, version), False):
                self.taken[name].add(version)
                found[name, version] = question.all_versions or found.get((name, version), False)
        for name, place in lowest.items():
            new = self.order[name][place : self.lowest[name]]
            for version in self.registry.choose(self.packages[name], new):
                if not self.read.get((name, version), False):
                    found[name, version] = True
            self.lowest[name] = place
        return found

    def first(self, name: str, constraint: str) -> int:
        """The place of the oldest version that something asks for."""
        return next(
            (
                place
                for place, version in enumerate(self.order[name])
                if fits(self.rules, constraint, version)
            ),
            0,
        )

    def read_needs(
        self, pool: ThreadPoolExecutor, wanted: dict[tuple[str, str], bool]
    ) -> set[Question]:
        found = set()
        packages = [self.packages[name] for name, _ in wanted]
        answers = pool.map(self.registry.needs, packages, [version for _, version in wanted])
        for (name, version), release in zip(wanted, answers, strict=True):
            self.read[name, version] = wanted[name, version]
            if release is None:
                continue
            self.packages[name].releases[version] = release
            found |= self.needs_of(name, version, {"", *self.extras[name]})
        return found

    def further_extras(self, questions: Iterable[Question]) -> set[Question]:
        """What an extra adds to the versions that were read before anything asked for it."""
        asked = {
            one.need.name for one in questions if without_extra(one.need.name) != one.need.name
        }
        found = set()
        for name in asked:
            base, extra = without_extra(name), name[len(without_extra(name)) + 1 : -1]
            if extra not in self.extras[base]:
                self.extras[base].add(extra)
                for other, version in tuple(self.read):
                    if other == base and version in self.packages[base].releases:
                        found |= self.needs_of(base, version, {extra})
        return found

    def needs_of(self, name: str, version: str, extras: set[str]) -> set[Question]:
        follow_all = self.read[name, version]
        return {
            Question(need, follow_all and (not self.rules.nested or need.kind == Kind.PEER))
            for need in self.packages[name].releases[version].requirements
            if need.extra in extras
        }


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
