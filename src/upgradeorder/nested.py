"""What npm installs below a package.

Every package gets its own copy of what it depends on when that is needed, so its dependencies
cannot be in the way of others. A peer is shared with the one that installs the package. npm does
not search: it takes the newest version that fits, and stops when the peers of that do not fit.
"""

from dataclasses import dataclass, field

from upgradeorder.model import Kind, Release, Requirement
from upgradeorder.solver import ABSENT, Fact, Relation, Rule
from upgradeorder.universe import UNKNOWN, Universe


@dataclass(frozen=True)
class Test:
    """A question about a package at the top on which an answer depends."""

    name: str
    constraint: str
    fits: bool


@dataclass
class Findings:
    """What is wrong below one package. Without problems it can be installed."""

    impossible: list[Fact] = field(default_factory=list)
    doubtful: list[str] = field(default_factory=list)
    unknown: set[str] = field(default_factory=set)
    tests: set[Test] = field(default_factory=set)
    absent: set[str] = field(default_factory=set)
    versions: set[tuple[str, str]] = field(default_factory=set)

    def add(self, other: Findings) -> None:
        self.impossible += other.impossible
        self.doubtful += other.doubtful
        self.unknown |= other.unknown
        self.tests |= other.tests
        self.absent |= other.absent
        self.versions |= other.versions


type Directory = dict[str, str]
type Place = tuple[Directory, ...]


EXACTLY = "exactly "


def pick(universe: Universe, need: Requirement, released: frozenset[str]) -> str | None:
    """The version that npm takes by itself."""
    entry = universe.entries[need.name]
    allowed = universe.mask(need.name, need.constraint)
    if need.name not in released:
        allowed &= ~universe.planned_bit(need.name)
    if not allowed:
        return None
    good = allowed & ~universe.deprecated(need.name)
    if entry.latest in entry.releases and good & entry.bit(entry.latest):
        return entry.latest
    return entry.versions[(good or allowed).bit_length() - 2]


class Inspector:
    """Looks below the packages of one repository, with the releases that exist by then.

    A place is a row of directories, from the top down to the one that a package is in. npm puts a
    package as close to the top as its name and its direct peers allow, and then looks there for
    the peers of what is below it.
    """

    def __init__(self, universe: Universe, released: frozenset[str], top: Directory) -> None:
        self.universe = universe
        self.released = released
        self.top = top
        self.seen: dict[tuple[str, str, tuple[frozenset[tuple[str, str]], ...]], Findings] = {}

    def inspect(self, name: str, version: str, place: Place) -> Findings:
        """What is wrong below a package when it is installed in the last directory of a place."""
        release = self.universe.entries[name].releases.get(version)
        if release is None:
            return Findings(unknown={name})
        key = (name, version, tuple(frozenset(one.items()) for one in place[1:]))
        if key in self.seen:
            return self.seen[key]
        findings = self.seen[key] = Findings(versions={(name, version)})
        own: Directory = {}
        for need in release.requirements:
            if need.kind == Kind.NEEDS and not self.is_there(need, place, findings):
                self.take(name, version, need, own, findings)
        self.join_peers(name, release, own, place, findings)
        for other, taken in tuple(own.items()):
            higher = self.highest(other, taken, (*place, own), findings)
            below = self.inspect(other, taken, higher)
            findings.add(below)
        return findings

    def is_there(self, need: Requirement, place: Place, findings: Findings) -> bool:
        """What fits and can be seen from here is not installed once more."""
        if need.condition or not self.universe.rules.is_constraint(need.constraint):
            return False
        present = self.look(need.name, place, need.constraint, findings)
        return present is not None and self.fits(need, present)

    def highest(self, name: str, version: str, place: Place, findings: Findings) -> Place:
        """The place where npm puts a package, going up until something is in the way."""
        release = self.universe.entries[name].releases.get(version)
        peers = [one for one in release.requirements if one.kind == Kind.PEER] if release else []
        found = place
        for length in range(len(place) - 1, 0, -1):
            higher = place[:length]
            taken = self.look(name, higher[-1:], f"{EXACTLY}{version}", findings)
            if taken not in {None, version}:
                break
            if not all(
                self.fits(peer, self.look(peer.name, higher, peer.constraint, findings))
                for peer in peers
            ):
                break
            found = higher
        return found

    def look(self, name: str, place: Place, constraint: str, findings: Findings) -> str | None:
        """The version that a package sees, and a note when that was one at the top."""
        for directory in reversed(place):
            if name in directory:
                version = directory[name]
                if directory is self.top:
                    fits = (
                        version == constraint.removeprefix(EXACTLY)
                        if constraint.startswith(EXACTLY)
                        else self.allowed(name, constraint, version)
                    )
                    findings.tests.add(Test(name, constraint, fits))
                return version
        if self.top in place:
            findings.absent.add(name)
        return None

    def take(
        self, name: str, version: str, need: Requirement, own: Directory, findings: Findings
    ) -> None:
        if not self.universe.rules.is_constraint(need.constraint):
            findings.doubtful.append(f"{name} {version} takes {need.name} from {need.constraint}")
            return
        taken = pick(self.universe, need, self.released)
        if taken is None:
            findings.impossible.append(Fact(name, version, need.name, need.constraint))
        elif taken == UNKNOWN:
            findings.unknown.add(need.name)
        elif not need.condition:
            own[need.name] = taken

    def join_peers(
        self, name: str, release: Release, own: Directory, place: Place, findings: Findings
    ) -> None:
        """Everything in one directory has to agree about the peers."""
        waiting = list(own)
        while waiting:
            asker = waiting.pop()
            version = own[asker]
            asked = self.universe.entries[asker].releases.get(version)
            if asked is None:
                findings.unknown.add(asker)
                continue
            for peer in asked.requirements:
                if peer.kind != Kind.PEER:
                    continue
                present = own.get(peer.name) or self.look(
                    peer.name, place, peer.constraint, findings
                )
                if present is not None and self.fits(peer, present):
                    continue
                if present is None or not self.is_bound(peer.name, own, release):
                    if not peer.optional:
                        self.take(asker, version, peer, own, findings)
                        waiting += [peer.name] if peer.name in own else []
                    continue
                parent = Fact(name, release.version, asker, version)
                self.disagree(parent, release, peer, own, findings)

    def is_bound(self, name: str, own: Directory, release: Release) -> bool:
        """Another copy can be put beside it, unless this package shares it with its parent."""
        return name in own or any(
            one.name == name and one.kind == Kind.PEER for one in release.requirements
        )

    def disagree(
        self, parent: Fact, release: Release, peer: Requirement, own: Directory, findings: Findings
    ) -> None:
        name, asker = parent.package, parent.needs
        fact = Fact(asker, own[asker], peer.name, peer.constraint, through=name)
        allowed = self.universe.mask(peer.name, peer.constraint)
        for need in release.requirements:
            if need.name == peer.name:
                allowed &= self.universe.mask(need.name, need.constraint)
        if not allowed or peer.name not in own:
            findings.impossible.append(fact)
            return
        findings.doubtful.append(
            f"{name} {release.version} brings {asker} {own[asker]}, which asks for "
            f"{peer.name} {peer.constraint} and gets {own[peer.name]}"
        )

    def fits(self, need: Requirement, version: str | None) -> bool:
        return version is None or self.allowed(need.name, need.constraint, version)

    def allowed(self, name: str, constraint: str, version: str) -> bool:
        entry = self.universe.entries[name]
        return bool(self.universe.mask(name, constraint) & entry.bit(version))


def refusals(inspector: Inspector, names: set[str], *, guess: bool) -> list[Rule]:
    """The combinations of versions that npm cannot install below one of them."""
    top, entries = inspector.top, inspector.universe.entries
    rules = []
    for name in sorted(names & top.keys()):
        if top[name] not in entries[name].releases:
            continue
        findings = inspector.inspect(name, top[name], (top,))
        if findings.impossible:
            fact = findings.impossible[0]
        elif not guess and findings.unknown:
            fact = Fact(name, top[name], min(findings.unknown), "", Relation.NOT_KNOWN)
        elif not guess and findings.doubtful:
            fact = Fact(name, top[name], "", findings.doubtful[0], Relation.NOT_KNOWN)
        else:
            continue
        rules.append(refusal(inspector, name, findings, fact))
    return rules


def refusal(inspector: Inspector, name: str, findings: Findings, fact: Fact) -> Rule:
    """The rule against every combination for which the same questions have the same answers."""
    universe, top = inspector.universe, inspector.top
    terms = {universe.entries[name].index: universe.same_needs(name, top[name])}
    for test in findings.tests:
        entry = universe.entries[test.name]
        if test.constraint.startswith(EXACTLY):
            version = test.constraint.removeprefix(EXACTLY)
            fitting = entry.bit(version) if version in entry.versions else 0
        else:
            fitting = universe.mask(test.name, test.constraint)
        alike = fitting if test.fits else entry.present & ~fitting
        terms[entry.index] = terms.get(entry.index, -1) & alike
    for one in findings.absent - top.keys():
        terms[universe.entries[one].index] = ABSENT
    return Rule(tuple(sorted(terms.items())), fact)
