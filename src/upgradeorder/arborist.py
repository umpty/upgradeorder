"""Puts packages in the directories where npm puts them, or tells where npm stops.

This follows lib/arborist/build-ideal-tree.js, place-dep.js, can-place-dep.js, node.js and
edge.js of @npmcli/arborist 9.9.4 (https://github.com/npm/cli) with --strict-peer-deps, for a
repository without a lock file. What it leaves out is named in the README. The original:

Copyright npm, Inc.

Permission to use, copy, modify, and/or distribute this software for any purpose with or without
fee is hereby granted, provided that the above copyright notice and this permission notice appear
in all copies.

THE SOFTWARE IS PROVIDED "AS IS" AND NPM DISCLAIMS ALL WARRANTIES WITH REGARD TO THIS SOFTWARE
INCLUDING ALL IMPLIED WARRANTIES OF MERCHANTABILITY AND FITNESS. IN NO EVENT SHALL NPM BE LIABLE
FOR ANY SPECIAL, DIRECT, INDIRECT, OR CONSEQUENTIAL DAMAGES OR ANY DAMAGES WHATSOEVER RESULTING
FROM LOSS OF USE, DATA OR PROFITS, WHETHER IN AN ACTION OF CONTRACT, NEGLIGENCE OR OTHER TORTIOUS
ACTION, ARISING OUT OF OR IN CONNECTION WITH THE USE OR PERFORMANCE OF THIS SOFTWARE.
"""

from collections import defaultdict
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from enum import Enum
from functools import lru_cache
from heapq import heappop, heappush

from upgradeorder.model import Kind, Release, Requirement

SIGNS = "_-,;:!?.'\"()[]{}@*/\\&#%`^+<=>|~$"
LAST = 1 << 20
MOST_NODES = 20_000


@lru_cache(maxsize=1 << 16)
def in_order(path: str) -> tuple[int, ...]:
    """Sorts as npm does: signs, then digits, then letters without looking at their case."""
    return tuple(SIGNS.index(sign) if sign in SIGNS else LAST + ord(sign.lower()) for sign in path)


class RefusedError(Exception):
    """npm stops, because of this requirement of this package, which another one brings."""

    def __init__(self, edge: Edge, entry: Edge | None = None) -> None:
        super().__init__(f"{edge.asker} asks for {edge.need.name} {edge.need.constraint}")
        self.need = edge.need
        self.package, self.version = edge.source.package, edge.source.version
        brings = entry.source.package if entry else ""
        self.through = brings if brings != self.package else ""
        self.edge = edge
        self.others: list[tuple[str, str, str]] = []


class UnclearError(Exception):
    """Something is not known, so nobody can tell what npm does."""


@dataclass(frozen=True)
class Shelf:
    """What can be installed. A pick is the version that npm takes, or none when there is none."""

    pick: Callable[[Requirement], str | None]
    fits: Callable[[Requirement, str], bool]
    release: Callable[[str, str], Release]
    place: Callable[[str, str], int]


@dataclass(frozen=True)
class Item:
    """A version of a package, on the shelf that it comes from."""

    shelf: Shelf
    package: str
    release: Release


class Edge:
    """A requirement of one node, and the node that it finds from there."""

    __slots__ = ("conflicted", "name", "need", "source", "to")

    def __init__(self, source: Node, need: Requirement) -> None:
        self.source = source
        self.need = need
        self.name = need.condition or need.name
        self.to: Node | None = None
        self.conflicted = False

    @property
    def peer(self) -> bool:
        return self.need.kind == Kind.PEER

    @property
    def asker(self) -> str:
        return f"{self.source.package} {self.source.version}".strip() or "the repository"

    @property
    def valid(self) -> bool:
        if self.to is None:
            return self.need.optional
        if self.peer and self.source is self.to.parent and not self.source.is_top:
            return False
        return self.to.suits(self)


class Grove:
    """One tree, with its nodes and edges by name."""

    __slots__ = ("edges", "nodes")

    def __init__(self) -> None:
        self.nodes: dict[str, dict[Node, None]] = defaultdict(dict)
        self.edges: dict[str, dict[Edge, None]] = defaultdict(dict)


class Node:
    """One package in one directory. A virtual one only stands for its original."""

    __slots__ = (
        "children",
        "edges_in",
        "edges_out",
        "grove",
        "is_link",
        "item",
        "name",
        "original",
        "package",
        "parent",
        "shelf",
        "version",
    )

    def __init__(
        self,
        item: Item,
        name: str,
        parent: Node | None = None,
        original: Node | None = None,
        *,
        is_link: bool = False,
    ) -> None:
        self.item = item
        self.shelf = item.shelf
        self.name = name
        self.package = item.package
        self.version = item.release.version
        self.original = original
        self.is_link = is_link
        self.parent: Node | None = None
        self.children: dict[str, Node] = {}
        self.edges_in: dict[Edge, None] = {}
        self.edges_out: dict[str, Edge] = {}
        self.grove = Grove()
        self.grove.nodes[name][self] = None
        if parent:
            self.move_to(parent)
        if is_link:
            return
        for need in in_npm_order(item.release.requirements):
            if (need.condition or need.name) in self.edges_out:
                self.drop(self.edges_out[need.condition or need.name])
            edge = Edge(self, need)
            self.edges_out[edge.name] = edge
            self.grove.edges[edge.name][edge] = None
            self.look_up(edge)

    def drop(self, edge: Edge) -> None:
        if edge.to:
            edge.to.edges_in.pop(edge, None)
        del self.edges_out[edge.name]
        self.grove.edges[edge.name].pop(edge, None)

    @property
    def is_top(self) -> bool:
        return self.parent is None

    @property
    def depth(self) -> int:
        return sum(1 for _ in self.ancestry()) - 1

    @property
    def path(self) -> tuple[int, ...]:
        return (*self.parent.path, *in_order(f"/node_modules/{self.name}")) if self.parent else ()

    def ancestry(self) -> Iterator[Node]:
        node: Node | None = self
        while node:
            yield node
            node = node.parent

    def is_below(self, other: Node) -> bool:
        return any(one is other for one in self.ancestry())

    def family(self) -> Iterator[Node]:
        yield self
        for child in tuple(self.children.values()):
            yield from child.family()

    def resolve(self, name: str) -> Node | None:
        for node in self.ancestry():
            if name in node.children:
                return node.children[name]
        return None

    @staticmethod
    def look_up(edge: Edge) -> None:
        found = edge.source.resolve(edge.name)
        if found is not edge.to:
            if edge.to:
                edge.to.edges_in.pop(edge, None)
            edge.to = found
            if found:
                found.edges_in[edge] = None

    def move_to(self, parent: Node) -> None:
        if self.parent is parent:
            return
        if self.parent:
            self.leave()
        if present := parent.children.get(self.name):
            present.leave()
        parent.children[self.name] = self
        self.parent = parent
        self.join(parent.grove)
        for edge in tuple(parent.grove.edges[self.name]):
            self.look_up(edge)

    def leave(self) -> None:
        """Takes the node and everything below it out of its tree."""
        if self.parent is None:
            return
        del self.parent.children[self.name]
        self.parent = None
        self.join(Grove())

    def join(self, grove: Grove) -> None:
        family = tuple(self.family())
        for node in family:
            node.grove.nodes[node.name].pop(node, None)
            for edge in node.edges_out.values():
                node.grove.edges[edge.name].pop(edge, None)
                grove.edges[edge.name][edge] = None
            grove.nodes[node.name][node] = None
            node.grove = grove
        for node in family:
            for edge in tuple(node.edges_in):
                if edge.source.grove is not grove:
                    self.look_up(edge)
            for edge in node.edges_out.values():
                self.look_up(edge)

    def suits(self, edge: Edge) -> bool:
        return (
            self.name == edge.name
            and self.package == edge.need.name
            and self.shelf.fits(edge.need, self.version)
        )

    def is_same(self, other: Node) -> bool:
        mine = (self.name, self.package, self.version, self.is_link, bool(self.name))
        return mine == (other.name, other.package, other.version, other.is_link, True)

    @property
    def order(self) -> int:
        return self.shelf.place(self.package, self.version)

    def can_replace(self, other: Node, ignored: Iterable[str] = ()) -> bool:
        if (self.name, self.package) != (other.name, other.package):
            return False
        ignored = set(ignored)
        own = only_for([other], lambda edge: edge.to is not other and edge.valid)
        return not any(
            edge.source not in own and not self.suits(edge)
            for edge in other.edges_in
            if other.is_top
            or edge.source.parent is not other.parent
            or not edge.peer
            or edge.source.name not in ignored
        )

    def can_go(self) -> bool:
        """Whether everyone who uses this copy would be fine with the one further up."""
        if self.parent is None or self.parent.parent is None:
            return False
        if not self.edges_in:
            return True
        other = self.parent.parent.resolve(self.name)
        if other is None:
            return False
        return other.is_same(self) or (other.can_replace(self) and other.order >= self.order)


def in_npm_order(needs: Iterable[Requirement]) -> list[Requirement]:
    """What is asked for twice counts as the last of these."""
    ranks = {Kind.PEER: 0, Kind.NEEDS: 2, Kind.DEVELOPMENT: 3}
    return sorted(
        (one for one in needs if one.kind in ranks),
        key=lambda one: 1 if one.kind == Kind.PEER and one.optional else ranks[one.kind],
    )


def only_for(nodes: Iterable[Node], follows: Callable[[Edge], bool]) -> dict[Node, None]:
    """These nodes and what they bring, without what anything else uses as well."""
    found = dict.fromkeys(nodes)
    waiting = list(found)
    for node in waiting:
        for edge in node.edges_out.values():
            if edge.to and edge.to not in found and follows(edge):
                found[edge.to] = None
                waiting.append(edge.to)
    changed = True
    while changed and found:
        changed = False
        for node in tuple(found):
            if any(edge.source not in found and follows(edge) for edge in node.edges_in):
                del found[node]
                changed = True
    return found


def others_than(
    node: Node, counts: Callable[[Edge], bool] = lambda _: True
) -> Callable[[Edge], bool]:
    """What does not lead to this node, as far as it counts."""
    return lambda edge: edge.to is not node and counts(edge)


def deepest(start: Node, name: str) -> Node:
    """The lowest directory where a package can go that is used from here."""
    for node in start.ancestry():
        edge = node.edges_out.get(name)
        if node.parent is None or edge is None or not edge.peer:
            return node
    raise AssertionError("every tree has a top")


def with_peers(start: Node) -> dict[Node, None]:
    """A package with the peers that it finds, and theirs."""
    found = {start: None}
    waiting = [start]
    for node in waiting:
        for edge in node.edges_out.values():
            if edge.peer and edge.to and edge.to not in found and edge.valid:
                found[edge.to] = None
                waiting.append(edge.to)
    return found


def entries(node: Node) -> dict[Edge, dict[Node, None]]:
    """The sets of peers that a package is in, by the requirement that brings each set."""
    group = {node: None}
    waiting = [node]
    for one in waiting:
        found = [edge.to for edge in one.edges_out.values() if edge.peer and edge.to and edge.valid]
        found += [edge.source for edge in one.edges_in if edge.peer and edge.valid]
        for other in found:
            if other not in group:
                group[other] = None
                waiting.append(other)
    sets = {}
    for one in group:
        for edge in one.edges_in:
            if edge.valid and (not edge.peer or edge.source.is_top):
                along = with_peers(one)
                if node in along:
                    sets[edge] = along
    return sets


class Answer(Enum):
    CONFLICT = "conflict"
    FREE = "free"
    REPLACE = "replace"
    KEEP = "keep"


class Check:
    """Whether a package can go to a directory, together with its peers. It changes nothing."""

    def __init__(
        self,
        dep: Node,
        target: Node,
        edge: Edge,
        parent: Check | None = None,
        path: tuple[Node, ...] = (),
    ) -> None:
        self.dep, self.target, self.edge, self.parent, self.path = dep, target, edge, parent, path
        self.peers: Answer | None = None
        self.checks: list[Check] = []
        self.answer = self.find()

    @property
    def lowest(self) -> Node:
        start = self.parent.lowest if self.parent else self.edge.source
        return deepest(start, self.edge.name)

    @property
    def entry(self) -> Edge:
        return self.parent.entry if self.parent else self.edge

    def find(self) -> Answer:
        name = self.edge.name
        current, asked = self.target.children.get(name), self.target.edges_out.get(name)
        if asked and asked.peer and not self.target.is_top:
            return Answer.CONFLICT
        if current:
            return self.beside(current)
        if asked and asked is not self.edge and not self.dep.suits(asked):
            return Answer.CONFLICT
        seen = self.target.resolve(name) if self.target is not self.entry.source else None
        if seen and any(
            edge.source.is_below(self.target) and edge.valid and not self.dep.suits(edge)
            for edge in seen.edges_in
        ):
            return Answer.CONFLICT
        return self.with_peers(Answer.FREE)

    def beside(self, current: Node) -> Answer:
        dep, edge = self.dep, self.edge
        suits = current.suits(edge)
        if dep.is_same(current) and (suits or not dep.suits(edge)):
            return Answer.KEEP
        is_better = dep.order >= current.order or (edge.peer and not suits)
        if (
            is_better
            and dep.can_replace(current)
            and self.with_peers(Answer.REPLACE) != Answer.CONFLICT
        ):
            return Answer.REPLACE
        if suits:
            return Answer.KEEP
        can_push = self.target is self.lowest and (
            self.others_can_move(current) if edge.peer else self.target is edge.source
        )
        return self.with_peers(Answer.REPLACE) if can_push else Answer.CONFLICT

    def others_can_move(self, current: Node) -> bool:
        """Whether every set of peers that uses this copy can be replaced or go deeper."""
        if self.dep.parent is None:
            raise RefusedError(self.edge)
        fresh = self.dep.parent.children
        for entry, along in entries(current).items():
            if entry is self.edge or entry is self.entry or entry.to is None:
                continue
            replacement = fresh.get(entry.to.name)
            if replacement:
                if replacement.can_replace(entry.to, fresh):
                    continue
            elif self.can_clobber(entry.to, fresh):
                continue
            for one in along:
                lowest = deepest(entry.source, one.name)
                if lowest is self.target or self.target.is_below(lowest):
                    return False
        return True

    def can_clobber(self, start: Node, fresh: dict[str, Node]) -> bool:
        found = {start: None}
        waiting = [start]
        for node in waiting:
            for edge in node.edges_out.values():
                if not edge.peer or not edge.valid:
                    continue
                replacement = fresh.get(edge.name)
                if replacement is None:
                    if edge.to and edge.to not in found:
                        found[edge.to] = None
                        waiting.append(edge.to)
                elif not replacement.suits(edge):
                    return False
        return True

    def in_the_way(self) -> Edge:
        """The requirement that does not fit, of the package itself or of one of its peers."""
        stops = next((one for one in self.checks if one.answer == Answer.CONFLICT), None)
        return stops.in_the_way() if stops else self.edge

    def with_peers(self, answer: Answer) -> Answer:
        if self.peers is None:
            path = (*self.path, self.dep)
            self.checks = [
                Check(
                    edge.to,
                    deepest(self.target, edge.to.name),
                    edge,
                    self,
                    path,
                )
                for edge in self.dep.edges_out.values()
                if edge.peer and edge.to and edge.to not in path
            ]
            stops = any(check.answer == Answer.CONFLICT for check in self.checks)
            self.peers = Answer.CONFLICT if stops else answer
        return self.peers


@dataclass
class Placing:
    """Puts a package as high as it can go, then its peers, and cleans up after that."""

    dep: Node
    edge: Edge
    parent: Placing | None = None
    check: Check | None = None
    placed: Node | None = None
    children: list[Placing] = field(default_factory=list)
    again: dict[Node, None] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.edge.to and self.edge.valid:
            return
        for target in self.start().ancestry():
            asked = target.edges_out.get(self.edge.name)
            if not target.is_top and asked and asked.peer:
                continue
            check = Check(self.dep, target, self.edge, self.parent.check if self.parent else None)
            if check.answer == Answer.CONFLICT:
                if self.check is None:
                    raise RefusedError(check.in_the_way(), self.edge)
                break
            self.check = check
        if self.check is None:
            raise AssertionError("the top always gives an answer")
        target = self.check.target
        if self.check.answer == Answer.KEEP:
            if self.edge.peer and not self.edge.valid:
                self.edge.conflicted = True
            clean(target)
            return
        dep = self.dep
        if any(one.is_same(dep) for one in target.ancestry()):
            self.placed = Node(dep.item, dep.name, target, is_link=True)
            return
        self.put(target)

    def start(self) -> Node:
        return deepest(self.parent.start() if self.parent else self.edge.source, self.edge.name)

    def put(self, target: Node) -> None:
        dep, name = self.dep, self.edge.name
        fresh = dep.parent  # npm itself stops with a fault when it looks there and this is gone
        self.placed = placed = Node(dep.item, dep.name)
        if old := target.children.get(name):
            self.replace(old, target)
        else:
            placed.move_to(target)
        if self.edge.peer and not placed.suits(self.edge):
            self.edge.conflicted = True
        if self.edge.valid and self.edge.to and self.edge.to is not placed:
            clean(self.edge.to, deeper=False)
        for node in tuple(placed.grove.nodes[name]):
            if node.grove is placed.grove and node.is_below(target) and not node.is_top:
                clean(node, deeper=False)
                if node.grove is placed.grove:
                    for child in tuple(node.children.values()):
                        clean(child, deeper=False)
        for edge in tuple(placed.edges_out.values()):
            if edge.valid or not edge.peer or edge.conflicted:
                continue
            if fresh is None:
                raise RefusedError(edge)
            peer = fresh.children.get(edge.name)
            if peer and peer.suits(edge):
                self.children.append(Placing(peer, edge, self))

    def replace(self, old: Node, target: Node) -> None:
        placed = self.placed
        if placed is None:
            raise AssertionError("nothing was placed")
        orphans: dict[Node, None] = {}
        for name, edge in old.edges_out.items():
            if name not in placed.edges_out and edge.to:
                orphans |= only_for([edge.to], others_than(edge.to))
        moved: dict[Node, None] = {}
        for edge in old.edges_in:
            if (
                placed.suits(edge)
                or not edge.peer
                or edge.source.parent is not target
                or edge.conflicted
            ):
                continue
            for entry in entries(edge.source):
                node = entry.to
                if node and deepest(node, node.name) is not target and not entry.source.is_top:
                    moved |= only_for([node], others_than(node, lambda one: not one.conflicted))
                else:
                    edge.conflicted = True
        for child in tuple(old.children.values()):
            child.move_to(placed)
        old.leave()
        placed.move_to(target)
        useless = {one.to: None for one in placed.edges_out.values() if one.to and not one.valid}
        for node in orphans:
            useless |= only_for([node], others_than(node, lambda one: one.valid))
        for node in only_for(
            useless,
            lambda one: one.source is not placed and one.to is not placed and one.valid,
        ):
            node.leave()
        for node in moved:
            self.again |= {edge.source: None for edge in node.edges_in}
            node.leave()


def clean(node: Node, *, deeper: bool = True) -> None:
    """Removes copies that nobody needs next to the ones further up."""
    if node.can_go():
        for one in only_for([node], lambda edge: edge.to is not node and edge.valid):
            one.leave()
    elif deeper:
        for child in sorted(node.children.values(), key=lambda one: one.path):
            clean(child)


class Builder:
    """Walks through the tree by depth and then by name, and installs what is missing."""

    def __init__(self, shelf: Shelf, needs: Iterable[Requirement]) -> None:
        self.shelf = shelf
        self.top = Node(Item(shelf, "", Release("", tuple(needs))), "")
        self.waiting: list[tuple[int, tuple[int, ...], int, Node]] = []
        self.seen: set[Node] = set()
        self.virtual: dict[Node, Node] = {}
        self.sources: dict[Node, Node] = {}
        self.count = 0
        self.pushed = 0

    def build(self) -> Node:
        try:
            return self.follow()
        except RefusedError as error:
            error.others = self.counterparts(error)
            raise
        except RecursionError as error:
            raise UnclearError("its peers go round, and npm may never finish") from error

    def counterparts(self, error: RefusedError) -> list[tuple[str, str, str]]:
        """What else in the tree asks for the same package, with the version that it found."""
        return [
            (edge.source.package, edge.source.version, edge.need.constraint)
            for node in self.top.family()
            for edge in node.edges_out.values()
            if edge.name == error.edge.name
            and edge.source.package != error.package
            and edge.to
            and not edge.need.optional
            and not edge.source.is_top
        ]

    def follow(self) -> Node:
        self.queue(self.top)
        while self.waiting:
            node = heappop(self.waiting)[-1]
            if node not in self.seen and node.grove is self.top.grove:
                self.seen.add(node)
                self.fill(node)
        for node in self.top.family():
            for edge in node.edges_out.values():
                if not edge.valid:
                    raise RefusedError(edge)
        return self.top

    def queue(self, node: Node) -> None:
        self.pushed += 1
        self.seen.discard(node)
        heappush(self.waiting, (node.depth, node.path, self.pushed, node))

    def fill(self, node: Node) -> None:
        tasks = []
        for edge in tuple(node.edges_out.values()):
            if edge.valid or edge.conflicted:
                continue
            around = self.stand_in(self.sources.get(node, node) if edge.peer else node, reuse=True)
            known = around.edges_out.get(edge.name)
            dep = known.to if known and known.valid else None
            if dep and not dep.suits(edge):
                dep = None
            if dep is None and edge.need.optional:
                dep = self.find_near(node.parent or node, edge)
            if dep is None:
                dep = self.make(edge, around if edge.peer else None, None, {node})
            tasks.append((edge, dep))
        for edge, dep in sorted(tasks, key=lambda one: in_order(one[0].name)):
            waiting = [Placing(dep, edge)]
            while waiting:
                one = waiting.pop(0)
                self.look_after(one)
                waiting = one.children + waiting

    def look_after(self, placing: Placing) -> None:
        """Everyone for whom something changed comes up again."""
        placed, check = placing.placed, placing.check
        if placed is None or check is None:
            return
        for edge in placed.edges_in:
            if edge is not placing.edge and not edge.valid and not edge.conflicted:
                self.queue(edge.source)
        self.queue(placed)
        for node in placing.again:
            self.queue(node)

    def find_near(self, start: Node, edge: Edge) -> Node | None:
        waiting = list(start.children.values())
        for node in waiting:
            if node.suits(edge):
                return node
            waiting += node.children.values()
        return None

    def stand_in(self, node: Node, *, reuse: bool = False) -> Node:
        """An empty tree with the same requirements, to see which peers go together."""
        if not reuse or node not in self.virtual:
            self.virtual[node] = Node(node.item, node.name, original=node)
        return self.virtual[node]

    def take(self, edge: Edge, parent: Node) -> Node:
        self.count += 1
        if self.count > MOST_NODES:
            raise UnclearError("npm would install too many copies to look at")
        version = self.shelf.pick(edge.need)
        if version is None:
            raise RefusedError(edge)
        release = self.shelf.release(edge.need.name, version)
        return Node(Item(self.shelf, edge.need.name, release), edge.name, parent)

    def make(
        self, edge: Edge, parent: Node | None, other: Edge | None, required: set[Node]
    ) -> Node:
        """Takes a version for a requirement, preferably one that suits the other as well."""
        parent = parent or self.stand_in(edge.source)
        node = self.take(edge, parent)
        if other and not other.valid and self.shelf.pick(other.need) is not None:
            second = self.take(other, parent)
            node = second if edge.valid else node
        node.move_to(parent)
        if (edge.source in required and not is_optional(edge)) or (
            other and other.source in required and not is_optional(other)
        ):
            required.add(node)
        if parent.original:
            self.sources[node] = parent.original
        self.add_peers(node, required)
        return node

    def add_peers(self, node: Node, required: set[Node]) -> None:
        peers = [one for one in node.edges_out.values() if one.peer and not (one.valid and one.to)]
        for edge in sorted(peers, key=lambda one: in_order(one.name)):
            if node.parent is None:
                return
            if edge.valid and edge.to:
                continue
            around = node.parent.edges_out.get(edge.name)
            if edge.to:
                if self.make(edge, None, None, required).can_replace(edge.to):
                    self.make(edge, node.parent, None, required)
                elif edge.source in required:
                    raise RefusedError(edge)
            elif around is None:
                if not edge.need.optional or is_in_the_way(node.parent.original, edge):
                    self.make(edge, node.parent, None, required)
            else:
                dep = self.make(around, node.parent, edge, required)
                if edge.valid:
                    continue
                if dep in required and edge.source.parent:
                    raise RefusedError(edge)
                edge.conflicted = True


def is_in_the_way(original: Node | None, edge: Edge) -> bool:
    """Whether an optional peer meets a version in the real tree that it does not go with."""
    present = original.resolve(edge.name) if original else None
    return present is not None and not present.suits(edge)


def is_optional(edge: Edge) -> bool:
    return edge.peer and edge.need.optional


type Told = Node | RefusedError | UnclearError


def versions(top: Node) -> dict[tuple[str, ...], str]:
    """Every copy with its version, by the names on the way to it."""
    return {
        tuple(reversed([one.name for one in node.ancestry() if one.parent])): node.version
        for node in top.family()
        if node.parent
    }
