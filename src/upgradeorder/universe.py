"""All known versions of all packages of one package manager, as rules for the solver."""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from functools import cached_property

from upgradeorder.arborist import Told
from upgradeorder.model import BESIDE, Kind, Package, Release, Requirement, without_extra
from upgradeorder.rules.base import RuleError, Rules
from upgradeorder.solver import ABSENT, Fact, Relation, Rule

UNKNOWN = "?"


@dataclass
class Entry:
    """A package with its versions in order. Version 1 is the oldest, bit 0 is absent."""

    index: int
    versions: list[str]
    releases: dict[str, Release]
    known: bool
    planned: str | None
    latest: str | None = None
    places: dict[str, int] = field(default_factory=dict)
    unread: set[str] = field(default_factory=set)
    extras: list[str] = field(default_factory=list)
    stabilities: list[int] = field(default_factory=list)
    shared: dict[tuple[str, object], int] = field(default_factory=dict)
    asked: set[str] | None = None
    deprecated: int | None = None
    alike: dict[tuple[Requirement, ...], int] = field(default_factory=dict)

    @property
    def present(self) -> int:
        return (1 << (len(self.versions) + 1)) - 2

    def bit(self, version: str) -> int:
        if len(self.places) != len(self.versions):
            self.places = {one: place for place, one in enumerate(self.versions, 1)}
        return 1 << self.places[version]


class Universe:
    def __init__(
        self,
        rules: Rules,
        packages: Iterable[Package],
        planned: dict[str, Release],
        pins: Iterable[str] = (),
        *,
        uses_runtime: bool = True,
    ) -> None:
        self.rules = rules
        self.uses_runtime = uses_runtime
        self.entries: dict[str, Entry] = {}
        self.names: list[str] = []
        self.masks: dict[tuple[str, str], int] = {}
        self.expansions: dict[tuple[int, int], list[Rule]] = {}
        self.stand_ins: dict[str, dict[str, list[tuple[str, str]]]] = defaultdict(dict)
        self.stand_in_cache: dict[tuple[str, str | None, bool], dict[int, int]] = {}
        self.asking: dict[str, dict[int, int]] | None = None
        self.not_understood: set[str] = set()
        self.conditions: dict[tuple[str, str], int] = {}
        self.starts: dict[tuple[str, int, bool], int] = {}
        self.installs: dict[
            tuple[Requirement, ...], list[tuple[dict[str, Release | None], Told]]
        ] = {}
        self.pins = {*rules.pins, *pins} - set(rules.runtimes)
        self.add_entry(
            Package(rules.runtime, {text: Release(text) for text in (*rules.runtimes, *self.pins)}),
            None,
        )
        given = {package.name: package for package in packages}
        for name in planned.keys() - given.keys():
            given[name] = Package(name)
        for name in sorted(given):
            self.add_entry(given[name], planned.get(name))
        self.ensure(sorted(self.mentioned()))
        for name, entry in self.entries.items():
            for release in entry.releases.values():
                self.index_stand_ins(name, release)

    def add_entry(self, package: Package, planned: Release | None) -> None:
        releases = dict(package.releases)
        if planned:
            releases[planned.version] = planned
        versions = self.rules.ordered([*releases, *package.unread])
        if not package.known:
            versions.append(UNKNOWN)
        entry = Entry(
            len(self.names),
            versions,
            releases,
            package.known,
            planned.version if planned else None,
            package.latest,
        )
        entry.unread = set(package.unread)
        entry.stabilities = [
            self.rules.stability(version) if version != UNKNOWN else 0 for version in versions
        ]
        self.names.append(package.name)
        self.entries[package.name] = entry

    def mentioned(self) -> set[str]:
        return {
            requirement.name
            for entry in self.entries.values()
            for release in entry.releases.values()
            for requirement in release.requirements
        }

    def asked_by(self, name: str) -> set[str]:
        """The names that any version of a package asks for."""
        if without_extra(name) != name:
            return {without_extra(name)}
        entry = self.entries[name]
        if entry.asked is None:
            entry.asked = {
                one.name for release in entry.releases.values() for one in release.requirements
            }
        return entry.asked

    def askers(self, name: str) -> dict[int, int]:
        """The versions of other packages that bring a package to where they are themselves."""
        if self.asking is None:
            self.asking = defaultdict(dict)
            for entry in self.entries.values():
                for version, release in entry.releases.items():
                    for other in self.brought(release) if version != entry.planned else ():
                        known = self.asking[other]
                        known[entry.index] = known.get(entry.index, 0) | entry.bit(version)
        found = dict(self.asking.get(name, {}))
        for entry in self.entries.values():
            planned = entry.releases.get(entry.planned) if entry.planned else None
            if planned and name in self.brought(planned):
                found[entry.index] = found.get(entry.index, 0) | entry.bit(planned.version)
        return found

    def brought(self, release: Release) -> set[str]:
        return {
            one.name
            for one in release.requirements
            if not one.optional and (one.kind == Kind.PEER or not self.rules.nested)
        }

    def index_stand_ins(self, name: str, release: Release) -> None:
        for other, constraint in (*release.replaces, *release.provides):
            if other != name:
                self.stand_ins[other].setdefault(name, []).append((release.version, constraint))

    def ensure(self, names: Iterable[str]) -> None:
        """Makes names known that are asked for. An extra is a package of its own here."""
        for name in names:
            if name in self.entries:
                continue
            base = without_extra(name)
            self.ensure([base] if base != name else [])
            if base == name:
                self.add_entry(Package(name, known=False), None)
                continue
            real = self.entries[base]
            self.entries[name] = replace(
                real, index=len(self.names), releases={}, shared={}, asked=None, alike={}
            )
            self.names.append(name)
            real.extras.append(name)

    def plan_release(self, name: str, release: Release) -> None:
        """Sets what the planned version of a repository of our own asks for."""
        entry = self.entries[name]
        if entry.planned is None:
            raise AssertionError(f"{name} has no planned version")
        entry.releases[entry.planned] = release
        place = entry.versions.index(entry.planned) + 1
        for one in (name, *entry.extras):
            self.expansions.pop((self.entries[one].index, place), None)

    def start(self, name: str, lowest: int, *, guess: bool) -> int:
        """The versions of a package that are finished enough to be looked at, and absent."""
        key = (name, lowest, guess)
        if key not in self.starts:
            entry = self.entries[name]
            allowed = ABSENT
            for place, version in enumerate(entry.versions, 1):
                if (
                    guess
                    if version == UNKNOWN or version in entry.unread
                    else entry.stabilities[place - 1] >= lowest or version == entry.planned
                ):
                    allowed |= 1 << place
            self.starts[key] = allowed
        return self.starts[key]

    def mask(self, name: str, constraint: str) -> int:
        """The versions of a package that a constraint allows."""
        key = (name, constraint)
        if key not in self.masks:
            if constraint == BESIDE:
                return self.planned_bit(name)
            entry = self.entries[name]
            allowed = 0
            try:
                allowed = self.fitting(entry, constraint)
            except RuleError:
                self.not_understood.add(f"{name} {constraint}")
                allowed = entry.bit(UNKNOWN) if UNKNOWN in entry.versions else 0
            self.masks[key] = allowed
        return self.masks[key]

    def fitting(self, entry: Entry, constraint: str) -> int:
        """An unfinished version counts when there is nothing else, and for uv as a last resort."""
        unfinished = self.rules.falls_back or not any(entry.stabilities)
        allowed = 0
        for place, version in enumerate(entry.versions, 1):
            release = entry.releases.get(version)
            withdrawn = release and release.deprecated and not self.rules.nested
            if version == UNKNOWN or (
                self.rules.allows(constraint, version, unfinished=unfinished)
                and (not withdrawn or constraint == f"=={version}")
            ):
                allowed |= 1 << place
        return allowed

    def runtimes_for(self, requirement: Requirement) -> int:
        """The versions of the language for which a requirement counts."""
        key = (requirement.condition, requirement.extra)
        if key not in self.conditions:
            entry = self.entries[self.rules.runtime]
            found = 0
            for place, version in enumerate(entry.versions, 1):
                try:
                    counts = self.rules.applies(requirement.condition, version, requirement.extra)
                except RuleError:
                    self.not_understood.add(requirement.condition)
                    counts = True
                if counts:
                    found |= 1 << place
            self.conditions[key] = found
        return self.conditions[key]

    @cached_property
    def has_trials(self) -> bool:
        """Whether an unfinished version can be the only one that works."""
        return self.rules.falls_back and any(
            0 in entry.stabilities and any(entry.stabilities) and entry.known
            for entry in self.entries.values()
        )

    def finished(self, name: str) -> int:
        """The versions that are tried first."""
        stabilities = self.entries[name].stabilities
        best = max(stabilities, default=0)
        return sum(1 << place for place, one in enumerate(stabilities, 1) if one == best)

    def planned_bit(self, name: str) -> int:
        entry = self.entries[name]
        return entry.bit(entry.planned) if entry.planned else 0

    def deprecated(self, name: str) -> int:
        entry = self.entries[name]
        if entry.deprecated is None:
            entry.deprecated = sum(
                entry.bit(version) for version, one in entry.releases.items() if one.deprecated
            )
        return entry.deprecated

    def same_needs(self, name: str, version: str) -> int:
        """All versions of a package that ask for the same in every way."""
        entry = self.entries[name]
        if version == entry.planned:
            return entry.bit(version)
        if not entry.alike:
            for place, one in enumerate(entry.versions, 1):
                if one != entry.planned and (release := entry.releases.get(one)):
                    needs = release.requirements
                    entry.alike[needs] = entry.alike.get(needs, 0) | 1 << place
        return entry.alike[entry.releases[version].requirements]

    def stand_in_masks(
        self, name: str, constraint: str | None, *, later: bool = False
    ) -> dict[int, int]:
        """The versions of other packages that replace or provide a package."""
        if name not in self.stand_ins:
            return {}
        key = (name, constraint, later)
        if key not in self.stand_in_cache:
            self.stand_in_cache[key] = self.find_stand_ins(name, constraint, later=later)
        return self.stand_in_cache[key]

    def find_stand_ins(self, name: str, constraint: str | None, *, later: bool) -> dict[int, int]:
        found = {}
        for other, pairs in self.stand_ins.get(name, {}).items():
            entry = self.entries[other]
            allowed = 0
            for version, offered in pairs:
                if (
                    constraint is None
                    or self.overlap(offered, constraint)
                    or (later and self.is_later(constraint, offered))
                ):
                    allowed |= entry.bit(version)
            if allowed:
                found[entry.index] = allowed
        return found

    def is_later(self, constraint: str, offered: str) -> bool:
        return self.rules.readable(offered) and self.rules.is_later(constraint, offered)

    def overlap(self, first: str, second: str) -> bool:
        try:
            if self.rules.readable(first):
                return self.rules.allows(second, first)
            return self.rules.overlaps(first, second)
        except RuleError:
            return False

    def offer(self, name: str, versions: Mapping[str, str]) -> str | None:
        """The version of a package that another one among these stands in for."""
        for other, pairs in self.stand_ins.get(name, {}).items():
            for version, offered in pairs:
                if versions.get(other) == version:
                    return offered
        return None

    def needs(
        self,
        terms: dict[int, int],
        requirement: Requirement,
        fact: Fact,
        extra: int | None = None,
    ) -> Rule | None:
        """The rule that the packages in terms ask for a version of another package.

        With extra versions the requirement can still change, so a later stand-in will do.
        """
        if requirement.name == self.rules.runtime and not self.uses_runtime:
            return None
        entry = self.entries[requirement.name]
        allowed = self.mask(requirement.name, requirement.constraint) | (extra or 0)
        everything = entry.present | ABSENT
        refused = everything & ~allowed
        if requirement.optional:
            refused &= ~ABSENT
        if not refused:
            return None
        combined = dict(terms)
        if requirement.condition:
            runtime = self.entries[self.rules.runtime]
            counts = self.runtimes_for(requirement)
            if not counts:
                return None
            if counts != runtime.present:
                combined[runtime.index] = combined.get(runtime.index, -1) & counts
        combined[entry.index] = combined.get(entry.index, everything) & refused
        if not requirement.optional:
            stand_ins = self.stand_in_masks(
                requirement.name, requirement.constraint, later=extra is not None
            )
            for other, versions in stand_ins.items():
                left = (self.entries[self.names[other]].present | ABSENT) & ~versions
                combined[other] = combined.get(other, -1) & left
        if not all(combined.values()):
            return None
        return Rule(tuple(sorted(combined.items())), fact, first=entry.index)

    def expand(self, index: int, place: int) -> list[Rule]:
        """Everything that one version of a package asks for."""
        key = (index, place)
        if key not in self.expansions:
            self.expansions[key] = list(self.expansion(self.names[index], place))
        return self.expansions[key]

    def expansion_of_extra(self, name: str, place: int) -> Iterable[Rule]:
        """An extra comes with its package in the same version, and with what it adds."""
        entry, base = self.entries[name], self.entries[without_extra(name)]
        here = 1 << place
        version = entry.versions[place - 1]
        fact = Fact(name, version, without_extra(name), f"=={version}")
        yield Rule(
            tuple(sorted(((entry.index, here), (base.index, (base.present | ABSENT) & ~here)))),
            fact,
        )
        release = base.releases.get(version)
        for one in release.requirements if release else ():
            if f"{without_extra(name)}[{one.extra}]" == name:
                fact = Fact(name, version, one.name, one.constraint)
                if rule := self.needs({entry.index: here}, one, fact):
                    yield rule

    def expansion(self, name: str, place: int) -> Iterable[Rule]:
        if without_extra(name) != name:
            yield from self.expansion_of_extra(name, place)
            return
        entry = self.entries[name]
        release = entry.releases.get(entry.versions[place - 1])
        if release is None:
            return
        if not entry.shared:
            self.group_versions(entry)
        for requirement in release.requirements:
            if requirement.extra or (self.rules.nested and requirement.kind == Kind.NEEDS):
                continue
            versions = self.sharing(entry, place, ("needs", requirement))
            fact = Fact(
                name, self.describe(entry, versions), requirement.name, requirement.constraint
            )
            if rule := self.needs({entry.index: versions}, requirement, fact):
                yield rule
        yield from self.refusals(name, place)

    def refusals(self, name: str, place: int) -> Iterable[Rule]:
        """What one version of a package does not go together with."""
        entry = self.entries[name]
        release = entry.releases.get(entry.versions[place - 1])
        if release is None:
            return
        if not entry.shared:
            self.group_versions(entry)
        for other, constraint in release.conflicts:
            versions = self.sharing(entry, place, ("conflicts", (other, constraint)))
            yield from self.exclusions(entry, versions, other, constraint)
        for other, constraint in release.replaces:
            versions = self.sharing(entry, place, ("replaces", (other, constraint)))
            yield from self.exclusions(entry, versions, other, None)

    def exclusions(
        self, entry: Entry, versions: int, other: str, constraint: str | None
    ) -> Iterable[Rule]:
        name = self.names[entry.index]
        relation = Relation.REPLACES if constraint is None else Relation.CONFLICTS
        fact = Fact(name, self.describe(entry, versions), other, constraint or "", relation)
        refused = {
            index: mask
            for index, mask in self.stand_in_masks(other, constraint).items()
            if index != entry.index
        }
        if other in self.entries and other != name:
            target = self.entries[other]
            mask = target.present if constraint is None else self.mask(other, constraint)
            if UNKNOWN in target.versions and constraint is not None:
                mask &= ~target.bit(UNKNOWN)
            if mask:
                refused[target.index] = mask
        for index, mask in refused.items():
            yield Rule(tuple(sorted(((entry.index, versions), (index, mask)))), fact)

    def group_versions(self, entry: Entry) -> None:
        for place, version in enumerate(entry.versions, 1):
            release = entry.releases.get(version)
            if release is None or version == entry.planned:
                continue
            asked: list[tuple[str, object]] = [("needs", one) for one in release.requirements]
            asked += [("conflicts", one) for one in release.conflicts]
            asked += [("replaces", one) for one in release.replaces]
            for one in asked:
                entry.shared[one] = entry.shared.get(one, 0) | 1 << place

    def sharing(self, entry: Entry, place: int, asked: tuple[str, object]) -> int:
        """All versions of a package that ask for exactly the same."""
        if entry.versions[place - 1] == entry.planned:
            return 1 << place
        return entry.shared[asked]

    def describe(self, entry: Entry, versions: int) -> str:
        """The newest version among these, and whether it is the newest that is known."""
        return entry.versions[versions.bit_length() - 2]

    def newest(self, name: str) -> str | None:
        entry = self.entries.get(name)
        if not entry:
            return None
        released = [
            version for version in entry.versions if version not in {UNKNOWN, entry.planned}
        ]
        best = max((self.rules.stability(version) for version in released), default=0)
        finished = [version for version in released if self.rules.stability(version) == best]
        return finished[-1] if finished else None
