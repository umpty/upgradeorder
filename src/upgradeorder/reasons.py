"""Picks from a proof that nothing works the parts that a person needs."""

from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass

from upgradeorder.plan import Blocked
from upgradeorder.solver import Fact, Relation

TELLING = {Relation.NEEDS, Relation.CONFLICTS, Relation.REPLACES}


@dataclass(frozen=True)
class Reason:
    """A version of a package that asks for something that does not go with the wish."""

    package: str
    version: str
    newest: bool
    relation: Relation
    needs: str
    constraint: str
    through: tuple[str, ...]


def reasons(blocked: Blocked) -> list[Reason]:
    """The requirements that shut the wish out, otherwise everything that the proof used."""
    newest: dict[tuple[str, str], Fact] = {}
    for fact in blocked.facts:
        key = (fact.package, fact.needs)
        if fact.package and (key not in newest or is_later(fact, newest[key], blocked)):
            newest[key] = fact
    about_wish = [fact for fact in newest.values() if fact in blocked.against]
    others = [fact for fact in blocked.facts if fact.relation in TELLING]
    shown = about_wish or [fact for fact in newest.values() if fact.relation in TELLING] or others
    paths = routes(blocked.facts)
    own = blocked.repository.manifest.name
    return [
        Reason(
            fact.package if fact.package != own else "",
            fact.versions if fact.package != own else "",
            blocked.newest.get(fact.package) == fact.versions,
            fact.relation,
            fact.needs,
            fact.constraint,
            route(fact, paths),
        )
        for fact in shown
    ]


def route(fact: Fact, paths: dict[str, tuple[str, ...]]) -> tuple[str, ...]:
    if fact.through:
        return (*paths.get(fact.through, ()), fact.through)
    return paths.get(fact.package, ())


def is_later(first: Fact, second: Fact, blocked: Blocked) -> bool:
    order = blocked.orders.get(first.package, ())
    return order.index(first.versions) > order.index(second.versions)


def routes(facts: Iterable[Fact]) -> dict[str, tuple[str, ...]]:
    """For every package the packages that lead to it from the repository."""
    asked: dict[str, list[str]] = {}
    for fact in facts:
        asked.setdefault(fact.package, []).append(fact.needs)
    paths: dict[str, tuple[str, ...]] = {"": ()}
    waiting = deque([""])
    while waiting:
        name = waiting.popleft()
        for other in asked.get(name, ()):
            if other not in paths:
                paths[other] = (*paths[name], name) if name else ()
                waiting.append(other)
    return paths
