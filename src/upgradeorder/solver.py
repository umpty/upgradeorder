"""Finds one version for every package so that all rules hold, or the rules that make it impossible.

Every package is a variable that takes one of its versions or is absent. A set of versions is an
integer with one bit for each version, and bit 0 for absent. A rule is a combination of such sets
that may not occur. New rules are learned from every dead end, so the search is complete: when it
finds nothing there is nothing.
"""

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from enum import StrEnum

ABSENT = 1


class Relation(StrEnum):
    """What a rule is about."""

    NEEDS = "needs"
    CONFLICTS = "conflicts"
    REPLACES = "replaces"
    NOT_RELEASED = "not released"
    WISH = "wish"
    ITSELF = "itself"
    NOT_KNOWN = "not known"
    NOT_ASKED = "not asked"


@dataclass(frozen=True)
class Fact:
    """The reason of a rule in words: these versions of a package ask for something."""

    package: str
    versions: str
    needs: str
    constraint: str
    relation: Relation = Relation.NEEDS
    own: int | None = None
    through: str = ""
    by_order: bool = False


@dataclass(eq=False)
class Rule:
    terms: tuple[tuple[int, int], ...]
    fact: Fact | None = None
    causes: tuple[Rule, Rule] | None = None
    first: int | None = None

    def facts(self) -> list[Fact]:
        found: dict[Fact, None] = {}
        seen: set[int] = set()
        waiting = [self]
        while waiting:
            rule = waiting.pop()
            if id(rule) in seen:
                continue
            seen.add(id(rule))
            if rule.fact:
                found[rule.fact] = None
            if rule.causes:
                waiting.extend(rule.causes)
        return list(found)


@dataclass
class Assignment:
    variable: int
    domain: int
    level: int
    reason: Rule | None


class TooHardError(Exception):
    """The search took more steps than allowed."""


@dataclass
class Solver:
    """Variables are added with their number of versions, rules as sets that may not meet.

    A solution is reviewed before it counts, and the rules that it breaks are taken into account.
    """

    expand: Callable[[int, int], Iterable[Rule]]
    review: Callable[[dict[int, int]], Iterable[Rule]] = lambda _solution: ()
    limit: int = 200_000
    reviews: int = 1_000
    domains: list[int] = field(default_factory=list)
    preferred: list[int] = field(default_factory=list)
    history: list[list[int]] = field(default_factory=list)
    initial: list[int] = field(default_factory=list)
    rules: list[list[Rule]] = field(default_factory=list)
    trail: list[Assignment] = field(default_factory=list)
    everything: dict[Rule, list[int]] = field(default_factory=dict)
    settled: int = 0
    active: dict[tuple[int, int], int] = field(default_factory=dict)
    open: dict[int, None] = field(default_factory=dict)
    first: list[int] = field(default_factory=list)
    level: int = 0
    steps: int = 0

    def add_variable(self, domain: int, *, preferred: int = -1, first: bool = False) -> int:
        """Adds a package that can take the versions of the domain.

        The newest of the preferred versions is tried first, and after those the oldest one.
        """
        self.domains.append(domain)
        self.initial.append(self.domains[-1])
        self.preferred.append(preferred)
        if first:
            self.first.append(len(self.domains) - 1)
        self.history.append([])
        self.rules.append([])
        return len(self.domains) - 1

    def add_rule(self, rule: Rule) -> None:
        if rule in self.everything:
            return
        watched = sorted(rule.terms, key=lambda term: self.satisfier(*term), reverse=True)[:2]
        self.everything[rule] = [variable for variable, _ in watched]
        for variable in self.everything[rule]:
            self.rules[variable].append(rule)

    def solve(self, rules: Iterable[Rule]) -> dict[int, int] | Rule:
        """The chosen version of each present variable, counted from 1, or the broken rule."""
        conflict = self.introduce(rules)
        while True:
            while conflict:
                learned, possible = self.learn(conflict)
                if not possible:
                    return learned
                conflict = self.apply(learned)
            conflict = self.settle()
            if conflict:
                continue
            choice = self.next_required() or self.next_alternative()
            if choice:
                conflict = self.choose(*choice)
                continue
            if not self.reviews:
                raise TooHardError
            self.reviews -= 1
            solution = self.solution()
            broken = list(self.review(solution))
            if not broken:
                return solution
            conflict = self.introduce(broken)

    def choose(self, variable: int, allowed: int) -> Rule | None:
        self.level += 1
        preferred = allowed & self.preferred[variable]
        picked = 1 << (preferred.bit_length() - 1) if preferred else allowed & -allowed
        self.assign(variable, picked, None)
        return self.propagate(variable)

    def settle(self) -> Rule | None:
        """Adds the rules of every version that is now certain, until nothing changes."""
        while self.settled < len(self.trail):
            assigned = self.trail[self.settled]
            domain = self.domains[assigned.variable]
            key = (assigned.variable, domain)
            certain = domain != ABSENT and not domain & (domain - 1)
            if certain and key not in self.active:
                rules = self.expand(assigned.variable, domain.bit_length() - 1)
                if conflict := self.introduce(rules):
                    return conflict
                self.active[key] = self.level
            self.settled += 1
        return None

    def introduce(self, rules: Iterable[Rule]) -> Rule | None:
        fresh = list(rules)
        for rule in fresh:
            self.add_rule(rule)
        for rule in fresh:
            if conflict := self.apply(rule):
                return conflict
        return None

    def apply(self, rule: Rule) -> Rule | None:
        variable = self.check(rule)
        if variable is None:
            return None
        return rule if variable < 0 else self.propagate(variable)

    def check(self, rule: Rule) -> int | None:
        """Narrows the one open variable of a rule. A negative answer means that it is broken."""
        open_variable = -1
        open_versions = 0
        for variable, versions in rule.terms:
            domain = self.domains[variable]
            if not domain & versions:
                return None
            if domain & ~versions:
                if open_variable >= 0:
                    return None
                open_variable, open_versions = variable, versions
        if open_variable >= 0:
            self.assign(open_variable, self.domains[open_variable] & ~open_versions, rule)
        return open_variable

    def assign(self, variable: int, domain: int, reason: Rule | None) -> None:
        self.set_domain(variable, domain)
        self.history[variable].append(len(self.trail))
        self.trail.append(Assignment(variable, domain, self.level, reason))

    def set_domain(self, variable: int, domain: int) -> None:
        """Keeps track of the packages that are needed in a version that is still to be chosen."""
        self.domains[variable] = domain
        if domain & ABSENT or not domain & (domain - 1):
            self.open.pop(variable, None)
        else:
            self.open[variable] = None

    def propagate(self, variable: int) -> Rule | None:
        waiting = [variable]
        while waiting:
            self.steps += 1
            if self.steps > self.limit:
                raise TooHardError
            variable = waiting.pop()
            rules, self.rules[variable] = self.rules[variable], []
            for place, rule in enumerate(rules):
                if self.watches_another(rule, variable):
                    continue
                self.rules[variable].append(rule)
                changed = self.check(rule)
                if changed is None:
                    continue
                if changed < 0:
                    self.rules[variable] += rules[place + 1 :]
                    return rule
                waiting.append(changed)
        return None

    def watches_another(self, rule: Rule, variable: int) -> bool:
        """A rule only matters when all but one of its terms hold, so two of them are watched.

        When a watched term holds, another one that does not hold yet takes its place.
        """
        watched = self.everything[rule]
        for other, versions in rule.terms:
            if other in watched:
                if other == variable and self.domains[other] & ~versions:
                    return False
            elif self.domains[other] & ~versions:
                watched[watched.index(variable)] = other
                self.rules[other].append(rule)
                return True
        return False

    def next_required(self) -> tuple[int, int] | None:
        """The package that was needed first, after the ones that everything depends on."""
        if not self.open:
            return None
        variable = next((one for one in self.first if one in self.open), next(iter(self.open)))
        return variable, self.domains[variable]

    def next_alternative(self) -> tuple[int, int] | None:
        """A rule that breaks when every open package stays absent needs one of them."""
        return next(
            (choice for rule in self.everything if (choice := self.alternative(rule))), None
        )

    def alternative(self, rule: Rule) -> tuple[int, int] | None:
        choice = None
        for variable, versions in rule.terms:
            domain = self.domains[variable]
            if not (domain & ABSENT or domain) & versions:
                return None
            if domain & ~versions and (choice is None or variable == rule.first):
                choice = (variable, domain & ~versions)
        return choice

    def solution(self) -> dict[int, int]:
        return {
            variable: domain.bit_length() - 1
            for variable, domain in enumerate(self.domains)
            if not domain & ABSENT
        }

    def satisfier(self, variable: int, versions: int) -> int:
        """The first moment at which the variable was inside these versions, if there was one."""
        if not self.initial[variable] & ~versions:
            return -1
        return next(
            (
                moment
                for moment in self.history[variable]
                if not self.trail[moment].domain & ~versions
            ),
            len(self.trail),
        )

    def learn(self, conflict: Rule) -> tuple[Rule, bool]:
        """Goes back to where the conflict was avoidable, or tells that it never was."""
        while True:
            moments = [
                (self.satisfier(variable, versions), variable, versions)
                for variable, versions in conflict.terms
            ]
            last, variable, _ = max(moments, default=(-1, -1, 0))
            if last < 0 or self.trail[last].level == 0:
                return self.ground(conflict), False
            earlier = max(
                (
                    self.trail[moment].level
                    for moment, name, _ in moments
                    if name != variable and moment >= 0
                ),
                default=0,
            )
            assigned = self.trail[last]
            if assigned.reason is None or earlier < assigned.level:
                self.go_back(earlier)
                self.add_rule(conflict)
                return conflict, True
            conflict = combined(conflict, assigned.reason, variable)

    def ground(self, conflict: Rule) -> Rule:
        """Combines the rules that led to a conflict that no choice took part in."""
        while True:
            last, variable = max(
                ((self.satisfier(*term), term[0]) for term in conflict.terms), default=(-1, -1)
            )
            if last < 0:
                return conflict
            reason = self.trail[last].reason
            if reason is None:
                raise AssertionError("a choice took part in a conflict without choices")
            conflict = combined(conflict, reason, variable)

    def go_back(self, level: int) -> None:
        while self.trail and self.trail[-1].level > level:
            variable = self.trail.pop().variable
            moments = self.history[variable]
            moments.pop()
            before = self.trail[moments[-1]].domain if moments else self.initial[variable]
            self.set_domain(variable, before)
        self.level = level
        self.settled = 0
        self.active = {key: since for key, since in self.active.items() if since <= level}


def combined(first: Rule, second: Rule, variable: int) -> Rule:
    """The rule that follows from two rules that meet in one variable."""
    terms = dict(first.terms)
    for name, versions in second.terms:
        if name == variable:
            terms[name] |= versions
        else:
            terms[name] = terms.get(name, -1) & versions
    return Rule(tuple(sorted(terms.items())), causes=(first, second))


def bits(domain: int) -> Iterator[int]:
    while domain:
        lowest = domain & -domain
        yield lowest.bit_length() - 1
        domain ^= lowest
