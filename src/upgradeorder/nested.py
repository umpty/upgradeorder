"""What npm installs below the packages of one repository.

Every package gets its own copy of what it depends on when that is needed, so its dependencies
cannot be in the way of others. A peer is shared with the one that installs the package. npm does
not search: it takes the newest version that fits, and stops when the peers of that do not fit.
It walks through the tree by depth and then by name, and puts a package as close to the top as it
can. So what comes first decides where the rest can go.
"""

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from heapq import heappop, heappush

from upgradeorder.arborist import Shelf, UnclearError, in_order
from upgradeorder.model import BESIDE, Kind, Release, Requirement
from upgradeorder.peers import PeerSet
from upgradeorder.solver import ABSENT, Fact, Relation, Rule
from upgradeorder.universe import UNKNOWN, Universe

EXACTLY = "exactly "
SAME = "same needs as "
LIFTED = "lifted "
MOST_COPIES = 20_000
MOST_RULES = 12


@dataclass(frozen=True)
class Test:
    """A question about a package at the top, with its answer. Without a constraint it is absent."""

    name: str
    constraint: str | None = None
    fits: bool = False


type Why = frozenset[Test]
NO_REASON: Why = frozenset()


@dataclass(frozen=True)
class Problem:
    """Something that is wrong as long as the answers to these questions stay the same."""

    fact: Fact
    why: Why
    source: str

    @property
    def certain(self) -> bool:
        return self.fact.relation != Relation.NOT_KNOWN


@dataclass
class Copy:
    """One version in one directory, why it is there and who uses it."""

    version: str
    why: Why
    users: list[Requirement] = field(default_factory=list)


@dataclass(eq=False)
class Directory:
    """The packages next to each other below one package, and why some were not needed there."""

    path: tuple[int, ...]
    owner: Release
    copies: dict[str, Copy] = field(default_factory=dict)
    skipped: dict[str, Why] = field(default_factory=dict)
    replaced: set[str] = field(default_factory=set)
    askers: dict[str, set[str]] = field(default_factory=lambda: defaultdict(set))

    def reason(self, name: str) -> Why:
        copy = self.copies.get(name)
        return copy.why if copy else self.skipped.get(name, NO_REASON)


type Place = tuple[Directory, ...]


@dataclass(frozen=True)
class Node:
    """A package in its place, and the package at the top that brought it."""

    name: str
    release: Release
    place: Place
    copy: Copy
    source: str


@dataclass
class Findings:
    """What is wrong in the tree, and every version in it."""

    problems: dict[Problem, None] = field(default_factory=dict)
    versions: set[tuple[str, str]] = field(default_factory=set)


def coming(universe: Universe, released: frozenset[str], name: str) -> Release | None:
    """What the planned release of a repository of our own asks for, when it is there by then."""
    entry = universe.entries[name]
    return entry.releases[entry.planned] if entry.planned and name in released else None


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


def shelf_of(
    universe: Universe, released: frozenset[str], used: dict[str, Release | None] | None = None
) -> Shelf:
    """What npm can choose from, with the releases by then. Tells which of our own were used."""

    def take(need: Requirement) -> str | None:
        universe.ensure([need.name])
        if used is not None and need.name not in used:
            used[need.name] = coming(universe, released, need.name)
        if not universe.rules.is_constraint(need.constraint) and need.constraint != BESIDE:
            raise UnclearError(f"{need.name} comes from {need.constraint}")
        taken = pick(universe, need, released)
        if taken == UNKNOWN:
            raise UnclearError(f"{need.name} is not known")
        return taken

    def fits(need: Requirement, version: str) -> bool:
        entry = universe.entries[need.name]
        return bool(universe.mask(need.name, need.constraint) & entry.bit(version))

    def release(name: str, version: str) -> Release:
        found = universe.entries[name].releases.get(version)
        if found is None:
            raise UnclearError(f"{name} {version} is not known")
        return found

    def place(name: str, version: str) -> int:
        return universe.entries[name].bit(version)

    return Shelf(take, fits, release, place)


class Tree:
    """Everything that npm puts below the versions at the top, with the releases by then."""

    def __init__(
        self, universe: Universe, released: frozenset[str], chosen: dict[str, str]
    ) -> None:
        self.universe = universe
        self.released = released
        self.chosen = chosen
        self.top = Directory(in_order("node_modules/"), Release(""))
        self.top.copies = {name: Copy(one, NO_REASON) for name, one in chosen.items()}
        self.findings = Findings()
        self.waiting: list[tuple[int, tuple[int, ...], int, Node]] = []
        self.nodes: list[Node] = []
        self.names: set[str] = set()
        self.count = 0

    def build(self, names: Iterable[str]) -> Findings:
        for name in names:
            release = self.universe.entries[name].releases.get(self.chosen[name])
            if release:
                same = Test(name, f"{SAME}{release.version}", fits=True)
                copy = Copy(release.version, frozenset({same}))
                self.add(Node(name, release, (self.top,), copy, name))
        while self.waiting:
            node = heappop(self.waiting)[-1]
            if self.count > MOST_COPIES:
                self.note(node, not_known(text="npm would install too many copies to look at"))
                break
            if self.is_still_there(node):
                self.fill(node)
        self.names = {name for name, _ in self.findings.versions}
        for node in self.nodes:
            if self.is_still_there(node):
                self.look_again(node)
                self.look_beside(node)
        return self.findings

    def is_still_there(self, node: Node) -> bool:
        """Another version can have taken its place since."""
        there = node.place[-1].copies.get(node.name)
        return there is not None and there.version == node.release.version

    def look_again(self, node: Node) -> None:
        """What came later can be in sight of a package that it does not go with."""
        for peer in self.peers(node.name, node.release.version):
            present, why = self.look(peer.name, node.place, peer.constraint)
            if present and not self.fits(peer, present.version):
                text = (
                    f"{node.name} {node.release.version} asks for {peer.name} {peer.constraint} "
                    f"and could end up next to {present.version}"
                )
                self.note(node, not_known(text=text), why)

    def add(self, node: Node) -> None:
        self.count += 1
        self.nodes.append(node)
        for peer in self.peers(node.name, node.release.version):
            node.place[-1].askers[peer.name].add(node.name)
        self.findings.versions.add((node.name, node.release.version))
        path = node.place[-1].path + in_order(node.name)
        heappush(self.waiting, (len(node.place), path, self.count, node))

    def note(self, node: Node, fact: Fact, why: Why = NO_REASON) -> None:
        self.findings.problems[Problem(fact, node.copy.why | why, node.source)] = None

    def fill(self, node: Node) -> None:
        """Installs what a package needs, one by one: each goes up with its peers first."""
        path = node.place[-1].path + in_order(f"{node.name}/node_modules/")
        own = Directory(path, node.release)
        needs = [one for one in node.release.requirements if one.kind == Kind.NEEDS]
        for need in sorted(needs, key=lambda one: in_order(one.name)):
            before = dict(own.copies)
            self.join(node, own, need)
            if own.copies.get(need.name) is before.get(need.name):
                continue
            seen_by = [
                other
                for other, copy in own.copies.items()
                if any(one.name == need.name for one in self.peers(other, copy.version))
            ]
            self.join_peers(node, own, [*seen_by, need.name])
            fresh = [name for name, copy in own.copies.items() if before.get(name) is not copy]
            for name in sorted(fresh, key=in_order):
                self.lift(node, own, name)

    def lift(self, node: Node, own: Directory, name: str) -> None:
        """Puts a package as high as possible, where another copy of it can be already."""
        copy = own.copies[name]
        release = self.universe.entries[name].releases.get(copy.version)
        if release is None:
            self.note(node, not_known(name), copy.why)
            return
        higher, why = self.highest(name, release, (*node.place, own))
        self.check_optional(node, higher, name, release, copy.why | why)
        lifted = Copy(copy.version, copy.why | why | node.copy.why, copy.users)
        if len(higher) == 1:
            lifted.why |= {Test(name, f"{LIFTED}{copy.version}")}
        present = higher[-1].copies.get(name)
        if higher[-1] is not own:
            del own.copies[name]
            own.skipped[name] = lifted.why
            if present and present.version == copy.version:
                present.users += copy.users
                return
            lifted.users += present.users if present else []
        higher[-1].copies[name] = lifted
        self.add(Node(name, release, higher, lifted, node.source))

    def check_optional(
        self, node: Node, place: Place, name: str, release: Release, why: Why
    ) -> None:
        """An optional peer that does not fit is only in the way where a package ends up."""
        for peer in self.peers(name, release.version):
            present, seen = self.look(peer.name, place, peer.constraint)
            if peer.optional and present and not self.fits(peer, present.version):
                fact = Fact(name, release.version, peer.name, peer.constraint, through=node.name)
                self.note(node, fact, why | seen)

    def join(self, node: Node, own: Directory, need: Requirement) -> None:
        """What fits and can be seen from here is not installed once more."""
        why = NO_REASON
        if not need.condition and self.universe.rules.is_constraint(need.constraint):
            present, why = self.look(need.name, (*node.place, own), need.constraint)
            if present and self.fits(need, present.version):
                if need.name not in own.copies:
                    own.skipped[need.name] = why
                present.users.append(need)
                return
        self.take(node, own, (node.name, node.release.version), need, why)

    def highest(self, name: str, release: Release, place: Place) -> tuple[Place, Why]:
        """The place where npm puts a package, going up until something is in the way."""
        found, reasons = place, NO_REASON
        for length in range(len(place) - 1, 0, -1):
            fits, why = self.can_be_in(name, release, place, length, frozenset())
            if not fits:
                return found, reasons | why
            found, reasons = place[:length], reasons | why
        return found, reasons

    def can_be_in(
        self, name: str, release: Release, place: Place, length: int, along: frozenset[str]
    ) -> tuple[bool, Why]:
        """Whether a package can go to a place, together with the peers that it sees now."""
        higher = place[:length]
        fits, why = self.is_free(name, release.version, higher)
        if not fits:
            return False, why
        for peer in release.requirements:
            if peer.kind != Kind.PEER or peer.name in along:
                continue
            present, seen = self.look(peer.name, higher, peer.constraint)
            if present:
                start, _ = self.look(peer.name, place, peer.constraint)
                passes = peer.optional and start and start.version == present.version
                if not (passes or self.fits(peer, present.version)):
                    return False, seen
                why |= seen
                continue
            beside, _ = self.look(peer.name, place, peer.constraint)
            other = self.universe.entries[peer.name].releases.get(beside.version if beside else "")
            if other:
                fits, more = self.can_be_in(peer.name, other, place, length, along | {name})
                if not fits:
                    return False, seen | more
                why |= more
            why |= seen
        return True, why

    def is_free(self, name: str, version: str, higher: Place) -> tuple[bool, Why]:
        """Whether the last directory has room for this version."""
        directory = higher[-1]
        present, why = self.look(name, higher[-1:], f"{EXACTLY}{version}")
        if present:
            return present.version == version or self.gives_way(name, present, version), why
        for need in directory.owner.requirements:
            if need.name == name and (need.kind == Kind.PEER or not self.fits(need, version)):
                return False, why
        fits, more = self.suits_others(name, version, directory)
        return fits, why | more

    def look_beside(self, node: Node) -> None:
        """npm can try a package first beside others that contradict each other about it, and stop.

        That the package ended up lower here is no proof that it does so there.
        """
        directory = node.place[-1]
        for peer in self.peers(node.name, node.release.version):
            others = directory.askers.get(peer.name, set())
            if peer.name in directory.copies or peer.name not in self.names:
                continue
            for other in sorted(others & directory.copies.keys()):
                for one in self.peers(other, directory.copies[other].version):
                    both = self.universe.mask(peer.name, peer.constraint)
                    if one.name == peer.name and not both & self.universe.mask(
                        one.name, one.constraint
                    ):
                        text = (
                            f"{node.name} {node.release.version} and {other} do not agree about "
                            f"{peer.name}, and npm can put them next to it"
                        )
                        why = directory.reason(other)
                        if other in self.chosen and directory is self.top:
                            version = directory.copies[other].version
                            why |= {Test(other, f"{SAME}{version}", fits=True)}
                        self.note(node, not_known(text=text), why)

    def suits_others(self, name: str, version: str, directory: Directory) -> tuple[bool, Why]:
        """Whether nothing in a directory has a peer that this would not fit.

        When those contradict each other npm can stop, and the last look over the tree tells.
        """
        together, fits, why = -1, True, NO_REASON
        for other in sorted(directory.askers.get(name, ())):
            copy = directory.copies[other]
            for peer in self.peers(other, copy.version):
                if peer.name == name:
                    together &= self.universe.mask(name, peer.constraint)
                    fits = fits and self.fits(peer, version)
                    same = frozenset({Test(other, f"{SAME}{copy.version}", fits=True)})
                    why |= same if other in self.chosen else copy.why
        return fits or not together, why

    def gives_way(self, name: str, present: Copy, version: str) -> bool:
        """An older copy that npm chose itself is replaced when everyone who uses it agrees."""
        entry = self.universe.entries[name]
        return (self.top.copies.get(name) is not present or name not in self.chosen) and (
            present.version in entry.versions
            and entry.bit(version) > entry.bit(present.version)
            and all(self.fits(need, version) for need in present.users)
        )

    def look(self, name: str, place: Place, constraint: str) -> tuple[Copy | None, Why]:
        """The copy that a package sees, and on what that depends."""
        why = NO_REASON
        for directory in reversed(place):
            copy = directory.copies.get(name)
            if directory is not self.top or (copy and name not in self.chosen):
                why |= directory.reason(name)
            elif copy is None:
                why |= {Test(name)}
            else:
                exact = copy.version == constraint.removeprefix(EXACTLY)
                fits = exact if EXACTLY in constraint else self.allowed(name, constraint, copy)
                why |= {Test(name, constraint, fits)}
            if copy:
                return copy, why
        return None, why

    def take(
        self, node: Node, own: Directory, asker: tuple[str, str], need: Requirement, why: Why
    ) -> None:
        if not self.universe.rules.is_constraint(need.constraint):
            text = f"{' '.join(asker)} takes {need.name} from {need.constraint}"
            self.note(node, not_known(text=text), why)
            return
        taken = pick(self.universe, need, self.released)
        if taken is None:
            self.note(node, Fact(*asker, need.name, need.constraint), why)
        elif taken == UNKNOWN:
            self.note(node, not_known(need.name), why)
        elif not need.condition:
            own.copies[need.name] = Copy(taken, why, [need])
            if need.kind == Kind.NEEDS:
                self.check_peers(node, need, why)

    def check_peers(self, node: Node, need: Requirement, why: Why) -> None:
        """What npm finds out about the peers before it looks for a place."""

        def take(one: Requirement) -> str | None:
            taken = pick(self.universe, one, self.released)
            return None if taken == UNKNOWN else taken

        def is_in_the_way(peer: Requirement) -> bool:
            present, _ = self.look(peer.name, node.place, peer.constraint)
            return present is not None and not self.fits(peer, present.version)

        def releases(name: str, version: str) -> Release | None:
            return self.universe.entries[name].releases.get(version)

        peers = PeerSet(node.name, node.release, releases, take, self.fits, is_in_the_way)
        if fact := peers.conflict(need):
            self.note(node, fact, why)
            return
        for shared in node.release.requirements:
            taken = peers.chosen.get(shared.name)
            if shared.kind != Kind.PEER or not taken:
                continue
            for name, version in peers.chosen.items():
                for peer in self.peers(name, version):
                    if peer.name == shared.name:
                        self.check_shared(node, (name, version), peer, taken, why)

    def check_shared(
        self, node: Node, asker: tuple[str, str], peer: Requirement, taken: str, why: Why
    ) -> None:
        """A peer that is shared with the parent cannot get another copy for what is below."""
        present, seen = self.look(peer.name, node.place, peer.constraint)
        if (
            present
            and present.version != taken
            and not self.fits(peer, present.version)
            and not self.gives_way(peer.name, present, taken)
        ):
            fact = Fact(*asker, peer.name, peer.constraint, through=node.name)
            self.note(node, fact, why | seen)

    def join_peers(self, node: Node, own: Directory, waiting: list[str]) -> None:
        """Everything in one directory has to agree about the peers."""
        while waiting:
            asker = waiting.pop()
            copy = own.copies[asker]
            for peer in self.peers(asker, copy.version):
                present, why = self.look(peer.name, (*node.place, own), peer.constraint)
                why |= copy.why
                if present and self.fits(peer, present.version):
                    present.users.append(peer)
                elif present or not peer.optional:
                    waiting += self.settle(node, own, asker, peer, why)

    def settle(
        self, node: Node, own: Directory, asker: str, peer: Requirement, why: Why
    ) -> list[str]:
        """Puts a copy of a peer beside the one that asks for it, when all others there agree.

        The answer is what has to be looked at again because it sees another version now.
        """
        name, present = peer.name, own.copies.get(peer.name)
        taken = pick(self.universe, peer, self.released)
        if taken in {None, UNKNOWN} or not self.universe.rules.is_constraint(peer.constraint):
            if not peer.optional:
                self.take(node, own, (asker, own.copies[asker].version), peer, why)
            return []
        direct = [one for one in node.release.requirements if one.name == name]
        beside = [
            (other, one)
            for other, copy in own.copies.items()
            for one in self.peers(other, copy.version)
            if one.name == name
        ]
        shared = any(one.kind == Kind.PEER for one in direct) and self.is_above(name, node.place)
        everyone = [*direct, *(one for _, one in beside)]
        choices = [taken, *(pick(self.universe, one, self.released) for one in direct)]
        taken = next((one for one in choices if self.agree(everyone, one)), None)
        if not shared and name not in own.replaced and taken:
            if present:
                own.replaced.add(name)
            before = present.why if present else NO_REASON
            own.copies[name] = Copy(taken, why | before, everyone)
            return [name, *(other for other, _ in beside if other != asker)]
        if peer.optional:
            return []
        for other, _ in beside:
            why |= own.reason(other)
        together = self.universe.mask(name, peer.constraint)
        for one in everyone:
            together &= self.universe.mask(name, one.constraint)
        version = own.copies[asker].version
        if shared or not together:
            fact = Fact(asker, version, name, peer.constraint, through=node.name)
        else:
            fact = not_known(
                text=f"{node.name} {node.release.version} brings {asker} {version}, which asks "
                f"for {name} {peer.constraint} next to others that take another version"
            )
        self.note(node, fact, why)
        return []

    def agree(self, everyone: Iterable[Requirement], version: str | None) -> bool:
        return all(self.fits(one, version) for one in everyone)

    def is_above(self, name: str, place: Place) -> bool:
        return any(name in directory.copies for directory in place)

    def peers(self, name: str, version: str) -> list[Requirement]:
        release = self.universe.entries[name].releases.get(version)
        return [one for one in release.requirements if one.kind == Kind.PEER] if release else []

    def fits(self, need: Requirement, version: str | None) -> bool:
        entry = self.universe.entries[need.name]
        allowed = self.universe.mask(need.name, need.constraint)
        return version is not None and bool(allowed & entry.bit(version))

    def allowed(self, name: str, constraint: str, copy: Copy) -> bool:
        return self.fits(Requirement(name, constraint), copy.version)


def not_known(name: str = "", text: str = "") -> Fact:
    return Fact("", "", name, text, Relation.NOT_KNOWN)


def refusals(tree: Tree, *, guess: bool) -> list[Rule]:
    """The combinations of versions at the top that npm cannot install."""
    problems = list(tree.findings.problems)
    serious = [one for one in problems if one.certain] or ([] if guess else problems)
    several: dict[str, int] = defaultdict(int)
    for name, _ in tree.findings.versions:
        several[name] += 1
    shortest = sorted(serious, key=lambda one: len(one.why))[:MOST_RULES]
    return [refusal(tree, one, several) for one in shortest]


def refusal(tree: Tree, problem: Problem, several: dict[str, int]) -> Rule:
    """The rule against every combination for which the same questions have the same answers.

    Where npm lifted something of which there is another version, the order decided as well.
    """
    universe = tree.universe
    terms: dict[int, int] = {}
    by_order = False
    for test in problem.why:
        entry = universe.entries[test.name]
        if test.constraint is None:
            alike = ABSENT
        elif test.constraint.startswith(LIFTED):
            by_order = by_order or several[test.name] > 1
            continue
        elif test.constraint.startswith(SAME):
            alike = universe.same_needs(test.name, test.constraint.removeprefix(SAME))
        else:
            fitting = matching(universe, test.name, test.constraint)
            alike = fitting if test.fits else entry.present & ~fitting
        terms[entry.index] = terms.get(entry.index, -1) & alike
    fact = problem.fact
    if not problem.certain:
        fact = replace(fact, package=problem.source, versions=tree.chosen[problem.source])
    rule = Rule(tuple(sorted(terms.items())), replace(fact, by_order=by_order))
    if other := counterpart(tree, fact):
        return Rule(rule.terms, None, causes=(rule, Rule(rule.terms, other)))
    return rule


def counterpart(tree: Tree, fact: Fact) -> Fact | None:
    """Another package of the tree that asks for what cannot go with what this one asks for."""
    if fact.relation != Relation.NEEDS or not fact.package:
        return None
    universe = tree.universe
    wanted = universe.mask(fact.needs, fact.constraint)
    for name, version in sorted(tree.findings.versions):
        release = universe.entries[name].releases.get(version)
        if name == fact.package or release is None:
            continue
        for need in release.requirements:
            asks = need.name == fact.needs and not need.optional and need.kind != Kind.ENGINE
            if asks and not universe.mask(need.name, need.constraint) & wanted:
                return Fact(name, version, need.name, need.constraint)
    return None


def matching(universe: Universe, name: str, constraint: str) -> int:
    if not constraint.startswith(EXACTLY):
        return universe.mask(name, constraint)
    entry, only = universe.entries[name], constraint.removeprefix(EXACTLY)
    return entry.bit(only) if only in entry.versions else 0
