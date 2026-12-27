"""Finds the smallest change with which one repository can be installed with the wish."""

from collections.abc import Mapping
from dataclasses import dataclass, field, replace

from upgradeorder.model import Kind, Requirement
from upgradeorder.resolve import Installed, Question, Stuck, resolve
from upgradeorder.solver import Fact, Relation
from upgradeorder.universe import Universe


@dataclass(frozen=True)
class Edit:
    """A requirement of a repository that has to change."""

    requirement: Requirement
    constraint: str
    wished: bool
    place: int


@dataclass(frozen=True)
class Possible:
    """A repository that can be installed with the wish after these edits."""

    edits: tuple[Edit, ...]
    requirements: tuple[Requirement, ...]
    installed: Installed


@dataclass(frozen=True)
class Impossible:
    facts: tuple[Fact, ...]
    too_hard: bool = False

    @property
    def waits_for(self) -> frozenset[str]:
        return frozenset(
            fact.package for fact in self.facts if fact.relation == Relation.NOT_RELEASED
        )


@dataclass(frozen=True)
class Goal:
    """The wished versions of every package that the wish is about."""

    targets: Mapping[str, str] = field(default_factory=dict)
    stabilities: Mapping[str, int] = field(default_factory=dict)


@dataclass(frozen=True)
class Subject:
    """A repository with what it asks for and what is wished for it."""

    universe: Universe
    name: str
    requirements: tuple[Requirement, ...]
    lowest_stability: int
    goal: Goal

    def question(
        self, requirements: tuple[Requirement, ...], released: frozenset[str], *, guess: bool
    ) -> Question:
        stabilities = dict(self.goal.stabilities)
        for one in requirements:
            flag = self.universe.rules.stability_flag(one.constraint)
            if flag is not None:
                stabilities[one.name] = min(flag, stabilities.get(one.name, flag))
        return Question(
            name=self.name,
            requirements=requirements,
            released=released - {self.name} if self.universe.rules.nested else released,
            targets=self.goal.targets,
            lowest_stability=self.lowest_stability,
            stabilities=stabilities,
            pinned=any(one.kind == Kind.PLATFORM for one in requirements),
            guess=guess,
        )


def wished_edits(
    universe: Universe, requirements: tuple[Requirement, ...], goal: Goal
) -> dict[int, str]:
    """The requirements that shut the wished versions out, with what they have to become."""
    edits = {}
    for place, one in enumerate(requirements):
        wish = goal.targets.get(one.name)
        if wish is None:
            continue
        universe.ensure([one.name])
        wanted = universe.mask(one.name, wish)
        if universe.mask(one.name, one.constraint) & wanted:
            continue
        if one.kind == Kind.PLATFORM:
            versions = universe.entries[one.name].versions
            lowest = versions[(wanted & -wanted).bit_length() - 2]
            edits[place] = universe.rules.raised(one.constraint, lowest, pinned=True)
        else:
            edits[place] = universe.rules.widened(one.constraint, wish)
    return edits


def attempt(
    subject: Subject, released: frozenset[str], *, guess: bool = False
) -> Possible | Impossible:
    """With finished versions, and where they are a last resort with the others as well."""
    answer = attempt_with(subject, released, guess=guess, trials=False)
    if isinstance(answer, Possible) or answer.too_hard or not subject.universe.has_trials:
        return answer
    further = attempt_with(subject, released, guess=guess, trials=True)
    return further if isinstance(further, Possible) else answer


def attempt_with(
    subject: Subject, released: frozenset[str], *, guess: bool, trials: bool
) -> Possible | Impossible:
    universe, requirements = subject.universe, subject.requirements
    wished = wished_edits(universe, requirements, subject.goal)
    asked = applied(requirements, wished)
    base = replace(subject.question(asked, released, guess=guess), trials=trials)
    raised: frozenset[int] = frozenset()
    result = resolve(universe, base)
    if isinstance(result, Stuck):
        most = frozenset(place for place, one in enumerate(asked) if one.name != subject.name)
        hopeless = resolve(universe, replace(base, raised=most))
        if isinstance(hopeless, Stuck):
            return Impossible(hopeless.facts, hopeless.too_hard)
    while isinstance(result, Stuck):
        in_the_way = {fact.own for fact in result.facts if fact.own is not None}
        more = (
            frozenset(place for place in in_the_way if asked[place].name != subject.name) - raised
        )
        if result.too_hard or not more:
            return Impossible(result.facts, result.too_hard)
        raised |= more
        result = resolve(universe, replace(base, raised=raised))
    raised -= {place for place in raised if fits_today(universe, asked[place], result.versions)}
    result = resolve(universe, replace(base, raised=raised))
    if isinstance(result, Stuck):
        return Impossible(result.facts, too_hard=True)
    for place in sorted(raised, reverse=True):
        smaller = resolve(universe, replace(base, raised=raised - {place}))
        if isinstance(smaller, Installed):
            raised -= {place}
            result = smaller
    needed = {place: raised_constraint(universe, asked[place], result.versions) for place in raised}
    final = applied(asked, needed)
    if needed:
        confirmed = resolve(universe, subject.question(final, released, guess=guess))
        if isinstance(confirmed, Stuck):
            return Impossible(confirmed.facts, too_hard=True)
        result = confirmed
    return Possible(
        tuple(
            Edit(requirements[place], final[place].constraint, place in wished, place)
            for place in sorted(wished.keys() | needed.keys())
        ),
        final,
        result,
    )


def fits_today(universe: Universe, need: Requirement, versions: Mapping[str, str]) -> bool:
    entry = universe.entries[need.name]
    found = versions.get(need.name)
    if found is None:
        return False
    return bool(universe.mask(need.name, need.constraint) & entry.bit(found))


def raised_constraint(universe: Universe, need: Requirement, versions: Mapping[str, str]) -> str:
    """The constraint that lets the found version in, or that of the package that replaces it."""
    rules = universe.rules
    if need.name in versions:
        return rules.raised(need.constraint, versions[need.name], pinned=need.kind == Kind.PLATFORM)
    offered = universe.offer(need.name, versions)
    if offered is None:
        raise AssertionError(f"nothing was found for {need.name}")
    if rules.readable(offered):
        offered = rules.from_version(offered)
    return rules.widened(need.constraint, offered)


def applied(
    requirements: tuple[Requirement, ...], edits: Mapping[int, str]
) -> tuple[Requirement, ...]:
    return tuple(
        replace(one, constraint=edits[place]) if place in edits else one
        for place, one in enumerate(requirements)
    )
