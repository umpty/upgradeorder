"""All known versions of all packages of one package manager, as rules for the solver."""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from upgradeorder.model import BESIDE, Kind, Package, Release, Requirement
from upgradeorder.rules.base import RuleError, Rules
from upgradeorder.solver import ABSENT, Fact, Rule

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
    stabilities: list[int] = field(default_factory=list)
    shared: dict[tuple[str, object], int] = field(default_factory=dict)
    asked: set[str] | None = None
    deprecated: int | None = None
    alike: dict[tuple[Requirement, ...], int] = field(default_factory=dict)

    @property
    def present(self) -> int:
        return (1 << (len(self.versions) + 1)) - 2

    def bit(self, version: str) -> int:
        return 1 << (self.versions.index(version) + 1)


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
        self.not_understood: set[str] = set()
        self.starts: dict[tuple[str, int, bool], int] = {}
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
        for name in sorted(self.mentioned() - self.entries.keys()):
            self.add_entry(Package(name, known=False), None)
        for name, entry in self.entries.items():
            for release in entry.releases.values():
                self.index_stand_ins(name, release)

    def add_entry(self, package: Package, planned: Release | None) -> None:
        releases = dict(package.releases)
        if planned:
            releases[planned.version] = planned
        versions = self.rules.ordered(releases)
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
        entry = self.entries[name]
        if entry.asked is None:
            entry.asked = {
                one.name for release in entry.releases.values() for one in release.requirements
            }
        return entry.asked

    def askers(self, name: str) -> dict[int, int]:
        """The versions of other packages that ask for a package by its name."""
        found = {}
        for entry in self.entries.values():
            asking = 0
            for version, release in entry.releases.items():
                if any(one.name == name and not one.optional for one in release.requirements):
                    asking |= entry.bit(version)
            if asking:
                found[entry.index] = asking
        return found

    def index_stand_ins(self, name: str, release: Release) -> None:
        for other, constraint in (*release.replaces, *release.provides):
            if other != name:
                self.stand_ins[other].setdefault(name, []).append((release.version, constraint))

    def ensure(self, names: Iterable[str]) -> None:
        """Makes names of a repository known that no package mentions."""
        for name in names:
            if name not in self.entries:
                self.add_entry(Package(name, known=False), None)

    def plan_release(self, name: str, release: Release) -> None:
        """Sets what the planned version of a repository of our own asks for."""
        entry = self.entries[name]
        if entry.planned is None:
            raise AssertionError(f"{name} has no planned version")
        entry.releases[entry.planned] = release
        self.expansions.pop((entry.index, entry.versions.index(entry.planned) + 1), None)

    def start(self, name: str, lowest: int, *, guess: bool) -> int:
        """The versions of a package that are finished enough to be looked at, and absent."""
        key = (name, lowest, guess)
        if key not in self.starts:
            entry = self.entries[name]
            allowed = ABSENT
            for place, version in enumerate(entry.versions, 1):
                if (
                    guess
                    if version == UNKNOWN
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
                for place, version in enumerate(entry.versions, 1):
                    if version == UNKNOWN or self.rules.allows(constraint, version):
                        allowed |= 1 << place
            except RuleError:
                self.not_understood.add(f"{name} {constraint}")
                allowed = entry.bit(UNKNOWN) if UNKNOWN in entry.versions else 0
            self.masks[key] = allowed
        return self.masks[key]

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
        return Rule(tuple(sorted(combined.items())), fact)

    def expand(self, index: int, place: int) -> list[Rule]:
        """Everything that one version of a package asks for."""
        key = (index, place)
        if key not in self.expansions:
            self.expansions[key] = list(self.expansion(self.names[index], place))
        return self.expansions[key]

    def expansion(self, name: str, place: int) -> Iterable[Rule]:
        entry = self.entries[name]
        release = entry.releases.get(entry.versions[place - 1])
        if release is None:
            return
        if not entry.shared:
            self.group_versions(entry)
        for requirement in release.requirements:
            if self.rules.nested and requirement.kind == Kind.NEEDS:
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
        said = "replaced" if constraint is None else f"not {constraint}"
        fact = Fact(name, self.describe(entry, versions), other, said)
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
