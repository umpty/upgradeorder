"""Tells whether one repository can be installed, with which versions, or what is in the way."""

from collections.abc import Mapping
from dataclasses import dataclass, field

from upgradeorder.model import BESIDE, Kind, Requirement
from upgradeorder.nested import Findings, Inspector, pick, refusals
from upgradeorder.solver import ABSENT, Fact, Relation, Rule, Solver, TooHardError
from upgradeorder.universe import UNKNOWN, Universe

ROOT = ""
MOST_TURNS = 200


@dataclass(frozen=True)
class Question:
    """One repository, what it asks for, and what is allowed to be installed."""

    name: str
    requirements: tuple[Requirement, ...]
    released: frozenset[str]
    targets: Mapping[str, str] = field(default_factory=dict)
    lowest_stability: int = 0
    stabilities: Mapping[str, int] = field(default_factory=dict)
    raised: frozenset[int] = frozenset()
    pinned: bool = False
    guess: bool = False


@dataclass(frozen=True)
class Installed:
    versions: dict[str, str]
    guessed: tuple[str, ...]
    held: tuple[tuple[str, str, str], ...] = ()
    doubts: tuple[str, ...] = ()
    below: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class Stuck:
    facts: tuple[Fact, ...]
    too_hard: bool = False


def resolve(universe: Universe, question: Question) -> Installed | Stuck:
    universe.ensure(requirement.name for requirement in question.requirements)
    if universe.rules.nested:
        return resolve_nested(universe, question)
    return resolve_flat(universe, question)


def resolve_nested(universe: Universe, question: Question) -> Installed | Stuck:
    """First with the versions that npm takes by itself, and then with any other."""
    leaves_out = {question.name, universe.rules.runtime}
    answer: Installed | Stuck = Stuck(())
    for more in (own_picks(universe, question), []):
        rules = first_rules(universe, question) + more
        asked = {need.name for need in question.requirements} | leaves_out
        settled = set(asked)
        for _ in range(MOST_TURNS):
            chosen = search(universe, question, rules)
            if isinstance(chosen, Stuck):
                answer = chosen
                break
            if unasked := chosen.keys() - reached(universe, chosen, asked):
                rules += [only_when_asked(universe, name, unasked) for name in sorted(unasked)]
                continue
            inspector = Inspector(universe, question.released, chosen)
            names = chosen.keys() - leaves_out
            refused = refusals(inspector, names, guess=question.guess)
            if not refused:
                return installed_nested(inspector, question, chosen, names)
            rules += refused
            named = {universe.names[index] for rule in refused for index, _ in rule.terms}
            rules += [only_when_asked(universe, name, {name}) for name in sorted(named - settled)]
            settled |= named
        else:
            answer = Stuck((), too_hard=True)
    return answer


def reached(universe: Universe, chosen: dict[str, str], asked: set[str]) -> set[str]:
    """What is at the top because the repository or a peer of something at the top asks for it."""
    found: set[str] = set()
    waiting = list(asked & chosen.keys())
    while waiting:
        name = waiting.pop()
        if name in found:
            continue
        found.add(name)
        release = universe.entries[name].releases.get(chosen[name])
        if release:
            waiting += universe.brought(release) & chosen.keys()
    return found


def only_when_asked(universe: Universe, name: str, group: set[str]) -> Rule:
    """npm puts nothing at the top by itself, also not packages that only ask for each other."""
    terms = {universe.entries[name].index: universe.entries[name].present}
    for index, versions in universe.askers(name).items():
        if universe.names[index] not in group:
            asker = universe.entries[universe.names[index]]
            terms[index] = (asker.present | ABSENT) & ~versions
    return Rule(tuple(sorted(terms.items())))


def own_picks(universe: Universe, question: Question) -> list[Rule]:
    rules = []
    for name, version in picks(universe, question).items():
        entry = universe.entries[name]
        others = (entry.present | ABSENT) & ~entry.bit(version)
        fact = Fact(ROOT, "", name, version, Relation.WISH)
        rules.append(Rule(((entry.index, others),), fact))
    return rules


def picks(universe: Universe, question: Question) -> dict[str, str]:
    """The version of every direct dependency that npm takes by itself."""
    found = {}
    for need in question.requirements:
        taken = pick(universe, need, question.released)
        if taken and need.name != universe.rules.runtime and need.constraint != BESIDE:
            found[need.name] = taken
    return found


def installed_nested(
    inspector: Inspector, question: Question, chosen: dict[str, str], names: set[str]
) -> Installed:
    universe = inspector.universe
    below = Findings()
    for name in names:
        if chosen[name] in universe.entries[name].releases:
            below.add(inspector.inspect(name, chosen[name], (inspector.top,)))
    taken = picks(universe, question)
    for name in names:
        release = universe.entries[name].releases.get(chosen[name])
        for need in release.requirements if release else ():
            if need.kind == Kind.PEER and need.name in names and need.name not in taken:
                taken[need.name] = pick(universe, need, question.released) or chosen[need.name]
    unknown = {name for name in names if chosen[name] not in universe.entries[name].releases}
    unknown |= below.unknown
    return Installed(
        chosen,
        tuple(sorted(unknown)),
        held=tuple(
            (name, chosen[name], other)
            for name, other in sorted(taken.items())
            if name in chosen and other != chosen[name]
        ),
        doubts=tuple(dict.fromkeys(below.doubtful)),
        below=tuple(sorted(below.versions)),
    )


def resolve_flat(universe: Universe, question: Question) -> Installed | Stuck:
    """A stand-in for another package only counts when something asks for it by name.

    Composer looks at packages that are asked for, and never adds one because it would fit.
    """
    rules = first_rules(universe, question)
    while True:
        chosen = search(universe, question, rules)
        if isinstance(chosen, Stuck):
            return chosen
        unasked = find_unasked(universe, question, chosen)
        if not unasked:
            guessed = (
                name
                for name, version in chosen.items()
                if version == UNKNOWN or version in universe.entries[name].unread
            )
            return Installed(chosen, tuple(sorted(guessed)))
        rules += [asked_rule(universe, name) for name in unasked]


def search(universe: Universe, question: Question, rules: list[Rule]) -> dict[str, str] | Stuck:
    own = universe.entries[question.name]
    solver = Solver(
        lambda index, place: (
            []
            if index == own.index and not universe.rules.nested
            else universe.expand(index, place)
        )
    )
    raised = {
        question.requirements[place].name: question.requirements[place].constraint
        for place in question.raised
    }
    for name, entry in universe.entries.items():
        runtime = name == universe.rules.runtime
        now = universe.mask(name, raised[name]) if name in raised else -1
        solver.add_variable(
            start(universe, question, name), preferred=0 if runtime else now, first=runtime
        )
        if entry.index != len(solver.domains) - 1:
            raise AssertionError("the packages are out of order")
    try:
        result = solver.solve(rules)
    except TooHardError:
        return Stuck((), too_hard=True)
    if isinstance(result, Rule):
        return Stuck(tuple(result.facts()))
    return {
        universe.names[index]: universe.entries[universe.names[index]].versions[place - 1]
        for index, place in result.items()
    }


def asked_rule(universe: Universe, name: str) -> Rule:
    entry = universe.entries[name]
    terms = {entry.index: entry.present}
    for other, versions in universe.askers(name).items():
        if other != entry.index:
            asker = universe.entries[universe.names[other]]
            terms[other] = (asker.present | ABSENT) & ~versions
    fact = Fact(ROOT, "", name, "", Relation.NOT_ASKED)
    return Rule(tuple(sorted(terms.items())), fact)


def start(universe: Universe, question: Question, name: str) -> int:
    """The versions of a package that may be looked at in this repository."""
    lowest = question.stabilities.get(name, question.lowest_stability)
    if name != universe.rules.runtime:
        return universe.start(name, lowest, guess=question.guess)
    entry = universe.entries[name]
    allowed = universe.start(name, 0, guess=False)
    if not question.pinned:
        for pin in universe.pins:
            allowed &= ~entry.bit(pin)
    return allowed


def first_rules(universe: Universe, question: Question) -> list[Rule]:
    rules = []
    for name, entry in universe.entries.items():
        if (
            entry.planned
            and name not in question.released
            and (name != question.name or universe.rules.nested)
        ):
            fact = Fact(name, entry.planned, name, "", Relation.NOT_RELEASED)
            rules.append(Rule(((entry.index, entry.bit(entry.planned)),), fact))
    for name, constraint in question.targets.items():
        entry = universe.entries[name]
        refused = entry.present & ~universe.mask(name, constraint)
        if refused:
            fact = Fact(ROOT, "", name, constraint, Relation.WISH)
            rules.append(Rule(((entry.index, refused),), fact))
    for place, requirement in enumerate(question.requirements):
        fact = Fact(ROOT, "", requirement.name, requirement.constraint, own=place)
        extra = above(universe, requirement) if place in question.raised else None
        if rule := universe.needs({}, requirement, fact, extra):
            rules.append(rule)
    own = universe.entries[question.name]
    if own.planned is None:
        raise AssertionError(f"{question.name} is not a repository")
    if universe.rules.nested:
        return rules
    itself = own.bit(own.planned)
    fact = Fact(ROOT, "", question.name, "", Relation.ITSELF)
    rules.append(Rule(((own.index, (own.present | ABSENT) & ~itself),), fact))
    rules += universe.refusals(question.name, itself.bit_length() - 1)
    return rules


def above(universe: Universe, requirement: Requirement) -> int:
    """The versions that are newer than everything the requirement allows."""
    allowed = universe.mask(requirement.name, requirement.constraint)
    entry = universe.entries[requirement.name]
    best = max(entry.stabilities, default=0)
    finished = sum(
        1 << place for place, stability in enumerate(entry.stabilities, 1) if stability == best
    )
    if allowed:
        return finished & ~((1 << allowed.bit_length()) - 1)
    return sum(
        1 << place
        for place, version in enumerate(entry.versions, 1)
        if finished >> place & 1 and universe.is_later(requirement.constraint, version)
    )


def find_unasked(universe: Universe, question: Question, chosen: dict[str, str]) -> tuple[str, ...]:
    asked = {requirement.name for requirement in question.requirements}
    asked |= {question.name, universe.rules.runtime}
    for name, version in chosen.items():
        release = universe.entries[name].releases.get(version)
        if release and name != question.name:
            asked.update(one.name for one in release.requirements if not one.optional)
    return tuple(sorted(chosen.keys() - asked))
