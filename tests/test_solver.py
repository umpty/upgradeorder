import itertools
import random
from functools import partial

import pytest

from upgradeorder.solver import ABSENT, Rule, Solver, TooHardError


def brute_force(sizes: list[int], rules: list[Rule]) -> bool:
    return any(
        all(
            any(
                not (1 << value) & dict(rule.terms)[name]
                for name, value in enumerate(values)
                if name in dict(rule.terms)
            )
            for rule in rules
        )
        for values in itertools.product(*(range(size + 1) for size in sizes))
    )


def holds(rules: list[Rule], chosen: dict[int, int]) -> bool:
    return all(
        any(not (1 << chosen.get(name, 0)) & versions for name, versions in rule.terms)
        for rule in rules
    )


def origins(rule: Rule) -> list[Rule]:
    if not rule.causes:
        return [rule]
    return [origin for cause in rule.causes for origin in origins(cause)]


def rules_of(lazy: dict[tuple[int, int], list[Rule]], name: int, value: int) -> list[Rule]:
    return lazy.get((name, value), [])


def random_rules(rng: random.Random, sizes: list[int]) -> list[Rule]:
    rules = []
    for _ in range(rng.randint(1, 18)):
        names = rng.sample(range(len(sizes)), rng.randint(1, min(3, len(sizes))))
        terms = tuple((name, rng.randrange(1, 1 << (sizes[name] + 1))) for name in sorted(names))
        rules.append(Rule(terms))
    return rules


@pytest.mark.parametrize("seed", range(20))
def test_agrees_with_trying_everything(seed: int) -> None:
    rng = random.Random(seed)  # noqa: S311 (repeatable, not secret)
    for _ in range(150):
        sizes = [rng.randint(1, 3) for _ in range(rng.randint(2, 6))]
        rules = random_rules(rng, sizes)
        lazy: dict[tuple[int, int], list[Rule]] = {}
        first = []
        for rule in rules:
            name, versions = rule.terms[0]
            if versions & ABSENT or rng.random() < 0.3:
                first.append(rule)
                continue
            for value in range(1, sizes[name] + 1):
                if versions >> value & 1:
                    lazy.setdefault((name, value), []).append(rule)
        solver = Solver(partial(rules_of, lazy))
        for size in sizes:
            solver.add_variable((1 << (size + 1)) - 1, preferred=rng.choice([-1, 0, 0b10]))
        result = solver.solve(first)
        possible = brute_force(sizes, rules)
        if isinstance(result, Rule):
            assert not possible
            assert not brute_force(sizes, origins(result))
        else:
            assert holds(rules, result)


def test_stops_when_the_search_is_too_long() -> None:
    solver = Solver(lambda _name, _value: [], limit=1)
    names = [solver.add_variable(0b111) for _ in range(5)]
    with pytest.raises(TooHardError):
        solver.solve([Rule(((name, ABSENT),)) for name in names])


@pytest.mark.parametrize("seed", range(20))
def test_rules_that_only_a_review_knows_count_as_well(seed: int) -> None:
    """Whatever comes back later, the answer is that of all rules together."""
    rng = random.Random(seed)  # noqa: S311 (repeatable, not secret)
    for _ in range(150):
        sizes = [rng.randint(1, 3) for _ in range(rng.randint(2, 6))]
        rules = random_rules(rng, sizes)
        first = [rule for rule in rules if rng.random() < 0.4]

        def review(solution: dict[int, int], rules: list[Rule] = rules) -> list[Rule]:
            return [rule for rule in rules if not holds([rule], solution)][:2]

        solver = Solver(lambda _name, _value: [], review)
        for size in sizes:
            solver.add_variable((1 << (size + 1)) - 1, preferred=rng.choice([-1, 0, 0b10]))
        result = solver.solve(first)
        if isinstance(result, Rule):
            assert not brute_force(sizes, origins(result))
        else:
            assert holds(rules, result)


def test_stops_when_nothing_passes_the_review() -> None:
    rule = Rule(((0, 0b10),))
    solver = Solver(lambda _name, _value: [], lambda _solution: [rule], reviews=0)
    solver.add_variable(0b11)
    with pytest.raises(TooHardError):
        solver.solve([])
