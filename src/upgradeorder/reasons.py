"""Picks from a proof that nothing works the parts that a person needs."""

from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass

from upgradeorder.plan import Blocked
from upgradeorder.solver import Fact, Relation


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
    """What is in the way, with the packages that lead to it."""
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
        for fact in blocked.telling
    ]


def route(fact: Fact, paths: dict[str, tuple[str, ...]]) -> tuple[str, ...]:
    if fact.through:
        return (*paths.get(fact.through, ()), fact.through)
    return paths.get(fact.package, ())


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
