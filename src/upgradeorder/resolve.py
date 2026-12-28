"""Tells whether one repository can be installed, with which versions, or what is in the way."""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace

from upgradeorder.arborist import Builder, Node, RefusedError, Told, UnclearError
from upgradeorder.model import BESIDE, Kind, Release, Requirement, without_extra
from upgradeorder.nested import Tree, coming, pick, refusals, shelf_of
from upgradeorder.solver import ABSENT, Fact, Relation, Rule, Solver, TooHardError, bits
from upgradeorder.universe import UNKNOWN, Universe

ROOT = ""
MOST_REFUSALS = 30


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
    trials: bool = False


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
    leaves_out = {universe.rules.runtime}
    asked = {need.name for need in question.requirements} | leaves_out
    settled = set(asked)
    found: list[Installed] = []
    refused_by_npm = 0

    def review(chosen: dict[str, str]) -> list[Rule]:
        if unasked := chosen.keys() - reached(universe, chosen, asked):
            return [only_when_asked(universe, name, unasked) for name in sorted(unasked)]
        nonlocal refused_by_npm
        real = installed_by_npm(universe, question, chosen)
        if isinstance(real, Installed):
            found[:] = [real]
            return []
        tree = Tree(universe, question.released, chosen)
        tree.build(chosen.keys() - leaves_out)
        refused = refusals(tree, guess=question.guess)
        if not refused and question.guess and isinstance(real, UnclearError):
            guessed = installed_nested(tree, question, chosen.keys() - leaves_out)
            if not (guessed.guessed or guessed.doubts):
                guessed = replace(guessed, doubts=(str(real),))
            found[:] = [guessed]
            return []
        if not refused:
            refused_by_npm += 1
            if refused_by_npm > MOST_REFUSALS:
                raise TooHardError
            refused = [only_this(universe, chosen, chosen.keys() - leaves_out, real)]
        mentioned = {universe.names[index] for rule in refused for index, _ in rule.terms}
        new = mentioned - settled
        settled.update(new)
        return [only_when_asked(universe, name, {name}) for name in sorted(new)] + refused

    answer: Installed | Stuck = Stuck(())
    for more in (own_picks(universe, question), []):
        settled.clear()
        settled.update(asked)
        chosen = search(universe, question, first_rules(universe, question) + more, review)
        if not isinstance(chosen, Stuck):
            return found[0]
        answer = chosen
    return answer


def only_this(
    universe: Universe,
    chosen: dict[str, str],
    names: Iterable[str],
    why: RefusedError | UnclearError,
) -> Rule:
    """npm stops at this combination, and nothing tells which others that is true for."""
    entries = [(universe.entries[name], chosen[name]) for name in names]
    terms = sorted((entry.index, entry.bit(version)) for entry, version in entries)
    if isinstance(why, UnclearError):
        return Rule(tuple(terms), Fact(ROOT, "", "", str(why), Relation.NOT_KNOWN))
    fact = Fact(why.package, why.version, why.need.name, why.need.constraint, through=why.through)
    rule = Rule(tuple(terms), fact)
    other = other_half(universe, chosen, why)
    if other:
        return Rule(tuple(terms), None, causes=(rule, Rule(tuple(terms), other)))
    return rule


def other_half(universe: Universe, chosen: dict[str, str], why: RefusedError) -> Fact | None:
    """Another package in the set that asks for something that cannot go with what is refused."""
    wanted = universe.mask(why.need.name, why.need.constraint)
    asked = [*why.others]
    for name, version in sorted(chosen.items()):
        release = universe.entries[name].releases.get(version)
        if name != why.package and release:
            asked += [
                (name, version, need.constraint)
                for need in release.requirements
                if need.name == why.need.name and not need.optional and need.kind != Kind.ENGINE
            ]
    for name, version, constraint in asked:
        if not universe.mask(why.need.name, constraint) & wanted:
            return Fact(name, version, why.need.name, constraint)
    return None


def installed_by_npm(
    universe: Universe, question: Question, chosen: dict[str, str]
) -> Installed | RefusedError | UnclearError:
    """What npm installs when it is asked for the wish and for what it does not take by itself."""
    names = sorted(chosen.keys() - {universe.rules.runtime})
    asked = {need.name for need in question.requirements}
    needs, held = [], []
    for place, need in enumerate(question.requirements):
        name = need.name
        if name not in names or chosen[name] == UNKNOWN:
            continue
        constraint = question.targets.get(name, need.constraint)
        if need.constraint == BESIDE:
            constraint = BESIDE
        elif place in question.raised and not fits(universe, name, constraint, chosen[name]):
            constraint = universe.rules.raised(constraint, chosen[name], pinned=False)
        one = replace(need, constraint=constraint)
        taken = pick(universe, one, question.released)
        if taken != chosen[name] and constraint != BESIDE:
            held.append((name, chosen[name], taken or chosen[name]))
            one = replace(one, constraint=chosen[name])
        needs.append(one)
    if len(needs) < len(asked & set(names)):
        return UnclearError("something that it asks for is not known")
    needs += [
        Requirement(name, question.targets[name], Kind.DEVELOPMENT)
        for name in names
        if name in question.targets and name not in asked
    ]
    answer = install(universe, question.released, tuple(needs))
    if isinstance(answer, RefusedError):
        others = held_peers(universe, question, chosen, asked | question.targets.keys())
        if others:
            pins = [Requirement(name, at, Kind.DEVELOPMENT) for name, at, _ in others]
            answer = install(universe, question.released, (*needs, *pins))
            held += others
    if not isinstance(answer, Node):
        return answer
    top = {name: node.version for name, node in answer.children.items()}
    versions = {name: top[name] for name in names if name in top}
    versions |= {name: chosen[name] for name in chosen.keys() & {universe.rules.runtime}}
    copies = {(node.package, node.version) for node in answer.family() if node.parent}
    return Installed(
        versions, (), held=tuple(sorted(dict.fromkeys(held))), below=tuple(sorted(copies))
    )


def held_peers(
    universe: Universe, question: Question, chosen: dict[str, str], known: Iterable[str]
) -> list[tuple[str, str, str]]:
    """The peers at the top that npm does not take in these versions by itself."""
    found: dict[str, str] = {}
    for name, version in chosen.items():
        release = universe.entries[name].releases.get(version)
        for need in release.requirements if release else ():
            if need.kind == Kind.PEER and need.name in chosen and need.name not in known:
                taken = pick(universe, need, question.released) or chosen[need.name]
                found.setdefault(need.name, taken)
    return [(name, chosen[name], one) for name, one in found.items() if one != chosen[name]]


def install(universe: Universe, released: frozenset[str], needs: tuple[Requirement, ...]) -> Told:
    """The answer for the same question is kept, as long as the releases in it stay the same."""
    known = universe.installs.setdefault(needs, [])
    for used, answer in known:
        if all(coming(universe, released, name) == one for name, one in used.items()):
            return answer
    seen: dict[str, Release | None] = {}
    result: Told
    try:
        result = Builder(shelf_of(universe, released, seen), needs).build()
    except (RefusedError, UnclearError) as error:
        result = error.with_traceback(None)
    known.append((seen, result))
    return result


def fits(universe: Universe, name: str, constraint: str, version: str) -> bool:
    return bool(universe.mask(name, constraint) & universe.entries[name].bit(version))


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


def installed_nested(tree: Tree, question: Question, names: set[str]) -> Installed:
    universe, chosen = tree.universe, tree.chosen
    below = tree.findings
    taken = picks(universe, question)
    for name in names:
        release = universe.entries[name].releases.get(chosen[name])
        for need in release.requirements if release else ():
            if need.kind == Kind.PEER and need.name in names and need.name not in taken:
                taken[need.name] = pick(universe, need, question.released) or chosen[need.name]
    unknown = {name for name in names if chosen[name] not in universe.entries[name].releases}
    doubts = [one.fact for one in below.problems if not one.certain]
    unknown |= {one.needs for one in doubts if one.needs}
    return Installed(
        chosen,
        tuple(sorted(unknown)),
        held=tuple(
            (name, chosen[name], other)
            for name, other in sorted(taken.items())
            if name in chosen and other != chosen[name]
        ),
        doubts=tuple(dict.fromkeys(one.constraint for one in doubts if not one.needs)),
        below=tuple(sorted(below.versions)),
    )


def resolve_flat(universe: Universe, question: Question) -> Installed | Stuck:
    """A stand-in for another package only counts when Composer comes across it by its name."""

    known: dict[str, int] = {}

    def review(chosen: dict[str, str]) -> list[Rule]:
        if chosen.keys() <= asked_by_chosen(universe, question, chosen):
            return []
        if not known:
            known.update(loaded(universe, question))
        return not_loaded(universe, question, chosen, known)

    chosen = search(universe, question, first_rules(universe, question), review)
    if isinstance(chosen, Stuck):
        return chosen
    guessed = (
        name
        for name, version in chosen.items()
        if version == UNKNOWN or version in universe.entries[name].unread
    )
    return Installed(chosen, tuple(sorted(guessed)))


def search(
    universe: Universe,
    question: Question,
    rules: list[Rule],
    review: Callable[[dict[str, str]], list[Rule]],
) -> dict[str, str] | Stuck:
    own = universe.entries[question.name]
    solver = Solver(
        lambda index, place: (
            []
            if index == own.index and not universe.rules.nested
            else universe.expand(index, place)
        ),
        lambda solution: review(named(universe, solution)),
    )
    raised = {
        question.requirements[place].name: question.requirements[place].constraint
        for place in question.raised
    }
    for name, entry in universe.entries.items():
        runtime = name == universe.rules.runtime
        now = universe.mask(name, raised[name]) if name in raised else -1
        if universe.rules.falls_back:
            now &= universe.finished(name)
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
    return named(universe, result)


def named(universe: Universe, solution: dict[int, int]) -> dict[str, str]:
    return {
        universe.names[index]: universe.entries[universe.names[index]].versions[place - 1]
        for index, place in solution.items()
    }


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
            and without_extra(name) not in question.released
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
        extra = (
            above(universe, requirement, trials=question.trials)
            if place in question.raised
            else None
        )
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


def above(universe: Universe, requirement: Requirement, *, trials: bool = False) -> int:
    """The versions that are newer than everything the requirement allows."""
    allowed = universe.mask(requirement.name, requirement.constraint)
    entry = universe.entries[requirement.name]
    best = max(entry.stabilities, default=0)
    finished = sum(
        1 << place
        for place, stability in enumerate(entry.stabilities, 1)
        if stability == best or trials
    )
    if allowed:
        return finished & ~((1 << allowed.bit_length()) - 1)
    return sum(
        1 << place
        for place, version in enumerate(entry.versions, 1)
        if finished >> place & 1 and universe.is_later(requirement.constraint, version)
    )


def asked_by_chosen(universe: Universe, question: Question, chosen: dict[str, str]) -> set[str]:
    asked = {need.name for need in question.requirements}
    asked |= {question.name, universe.rules.runtime}
    for name, version in chosen.items():
        release = universe.entries[name].releases.get(version)
        if release and name != question.name:
            asked |= universe.brought(release)
    return asked


def loaded(universe: Universe, question: Question) -> dict[str, int]:
    """The versions that Composer looks at: what the repository allows, and what any of those asks.

    So a package can stand in for another one because a version that is not installed mentions it.
    What the repository asks for itself is only looked at in the versions that it allows.
    """
    own = {need.name for need in question.requirements}
    found: dict[str, int] = {}
    waiting = []
    for place, need in enumerate(question.requirements):
        later = above(universe, need, trials=question.trials) if place in question.raised else 0
        waiting.append((need.name, universe.mask(need.name, need.constraint) | later))
    while waiting:
        name, asked = waiting.pop()
        entry = universe.entries[name]
        if name not in question.released:
            asked &= ~universe.planned_bit(name)
        new = asked & start(universe, question, name) & ~ABSENT & ~found.get(name, 0)
        found[name] = found.get(name, 0) | new
        for place in bits(new):
            release = entry.releases.get(entry.versions[place - 1])
            waiting += [
                (need.name, universe.mask(need.name, need.constraint))
                for need in (release.requirements if release else ())
                if need.name not in own
            ]
    return found


def not_loaded(
    universe: Universe, question: Question, chosen: dict[str, str], known: dict[str, int]
) -> list[Rule]:
    rules = []
    for name in sorted(chosen.keys() - {question.name, universe.rules.runtime}):
        entry = universe.entries[name]
        others = entry.present & ~known.get(name, 0)
        if entry.bit(chosen[name]) & others:
            fact = Fact(ROOT, "", name, "", Relation.NOT_ASKED)
            rules.append(Rule(((entry.index, others),), fact))
    return rules
