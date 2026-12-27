"""What npm installs below a package.

Every package gets its own copy of what it depends on when that is needed, so its dependencies
cannot be in the way of others. A peer is shared with the one that installs the package. npm does
not search: it takes the newest version that fits, and stops when the peers of that do not fit.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field

from upgradeorder.model import Kind, Release, Requirement
from upgradeorder.rules.base import RuleError
from upgradeorder.solver import ABSENT, Fact, Rule
from upgradeorder.universe import UNKNOWN, Universe


@dataclass
class Findings:
    """What is wrong below one package. Without problems it can be installed."""

    impossible: list[Fact] = field(default_factory=list)
    doubtful: list[str] = field(default_factory=list)
    unknown: set[str] = field(default_factory=set)
    shared: set[str] = field(default_factory=set)
    versions: set[tuple[str, str]] = field(default_factory=set)

    def add(self, other: Findings) -> None:
        self.impossible += other.impossible
        self.doubtful += other.doubtful
        self.unknown |= other.unknown
        self.versions |= other.versions


@dataclass
class Below:
    """The directory that belongs to one version of a package."""

    name: str
    version: str
    release: Release
    shared: Mapping[str, str]
    own: dict[str, str] = field(default_factory=dict)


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
    """Looks below the packages of one repository, with the releases that exist by then."""

    def __init__(self, universe: Universe, released: frozenset[str]) -> None:
        self.universe = universe
        self.released = released
        self.seen: dict[tuple[str, str, tuple[tuple[str, str], ...]], Findings] = {}

    def inspect(self, name: str, version: str, around: Mapping[str, str]) -> Findings:
        """What is wrong below a package that is installed next to the packages around it."""
        release = self.universe.entries[name].releases.get(version)
        if release is None:
            return Findings(unknown={name})
        peers = {one.name for one in release.requirements if one.kind == Kind.PEER}
        shared = {peer: around[peer] for peer in sorted(peers) if peer in around}
        key = (name, version, tuple(shared.items()))
        if key in self.seen:
            return self.seen[key]
        findings = self.seen[key] = Findings(versions={(name, version)}, shared=peers)
        below = Below(name, version, release, shared)
        for need in release.requirements:
            if need.kind == Kind.NEEDS:
                self.take(name, version, need, below, findings)
        self.join_peers(below, findings)
        for other, taken in below.own.items():
            findings.add(self.inspect(other, taken, shared | below.own))
        return findings

    def take(
        self, name: str, version: str, need: Requirement, below: Below, findings: Findings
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
            below.own[need.name] = taken

    def join_peers(self, below: Below, findings: Findings) -> None:
        """Everything in one directory has to agree about the peers."""
        waiting = list(below.own)
        while waiting:
            asker = waiting.pop()
            version = below.own[asker]
            for peer in self.universe.entries[asker].releases[version].requirements:
                if peer.kind != Kind.PEER:
                    continue
                present = below.own.get(peer.name) or below.shared.get(peer.name)
                if present is not None:
                    if not self.fits(peer, present):
                        self.disagree(below, asker, peer, present, findings)
                elif not peer.optional:
                    self.take(asker, version, peer, below, findings)
                    if peer.name in below.own:
                        waiting.append(peer.name)

    def disagree(
        self, below: Below, asker: str, peer: Requirement, present: str, findings: Findings
    ) -> None:
        version = below.own[asker]
        if peer.name in below.shared or not self.could_fit(peer, below.release):
            findings.impossible.append(
                Fact(asker, version, peer.name, peer.constraint, through=below.name)
            )
            return
        findings.doubtful.append(
            f"{below.name} {below.version} brings {asker} {version}, which asks for "
            f"{peer.name} {peer.constraint} and gets {present}"
        )

    def fits(self, need: Requirement, version: str) -> bool:
        try:
            return version == UNKNOWN or self.universe.rules.allows(need.constraint, version)
        except RuleError:
            return False

    def could_fit(self, peer: Requirement, release: Release) -> bool:
        """Tells whether another version than the newest would do for both."""
        allowed = self.universe.mask(peer.name, peer.constraint)
        for need in release.requirements:
            if need.name == peer.name:
                allowed &= self.universe.mask(need.name, need.constraint)
        return allowed != 0


def refusals(
    inspector: Inspector, chosen: Mapping[str, str], names: set[str], *, guess: bool
) -> list[Rule]:
    """The combinations of versions that npm cannot install below one of them."""
    universe = inspector.universe
    rules = []
    for name in sorted(names & chosen.keys()):
        version = chosen[name]
        if version == UNKNOWN:
            continue
        findings = inspector.inspect(name, version, chosen)
        if not findings.impossible and (guess or not (findings.doubtful or findings.unknown)):
            continue
        entry = universe.entries[name]
        terms = {entry.index: universe.same_needs(name, version)}
        for peer in findings.shared:
            other = universe.entries[peer]
            if peer != name:
                terms[other.index] = other.bit(chosen[peer]) if peer in chosen else ABSENT
        fact = Fact(name, version, "", "")
        if findings.impossible:
            fact = findings.impossible[0]
        elif findings.unknown:
            fact = Fact(name, version, min(findings.unknown), "no data")
        elif findings.doubtful:
            fact = Fact(name, version, "", findings.doubtful[0])
        rules.append(Rule(tuple(sorted(terms.items())), fact))
    return rules
