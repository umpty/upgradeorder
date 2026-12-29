"""Versions and ranges of npm, by the documentation of node-semver."""

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import cache, cached_property, total_ordering

from upgradeorder.rules.base import RuleError, check_length

LARGEST = 9007199254740991
PARTS = 3
NEWEST = ".99.99"

IDENTIFIERS = r"[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*"
FULL = re.compile(
    rf"[v=\s]*(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)(?:-({IDENTIFIERS}))?(?:\+{IDENTIFIERS})?"
)
NUMBER = r"(0|[1-9][0-9]*|[xX*])"
PARTIAL = rf"[v=\s]*{NUMBER}(?:\.{NUMBER}(?:\.{NUMBER}(?:-({IDENTIFIERS}))?(?:\+{IDENTIFIERS})?)?)?"
SIMPLE = re.compile(rf"(\^|~>?|>=|<=|>|<|=)?\s*(?:{PARTIAL})?")
HYPHEN = re.compile(rf"\s*({PARTIAL})\s+-\s+({PARTIAL})\s*")
WORD = re.compile(r"[A-Za-z][A-Za-z0-9._-]*")
OPERATOR_SPACE = re.compile(r"(\^|~>?|>=|<=|>|<|=)\s+")
PARTIAL_ONLY = re.compile(PARTIAL)


@total_ordering
@dataclass(frozen=True)
class Version:
    numbers: tuple[int, int, int]
    prerelease: tuple[int | str, ...] = ()

    @cached_property
    def key(self) -> tuple[tuple[int, int, int], bool, tuple[tuple[bool, int, str], ...]]:
        parts = tuple(
            (False, part, "") if isinstance(part, int) else (True, 0, part)
            for part in self.prerelease
        )
        return (self.numbers, not self.prerelease, parts)

    def __lt__(self, other: Version) -> bool:
        return self.key < other.key


def identifiers(text: str | None) -> tuple[int | str, ...]:
    if not text:
        return ()
    parts = text.split(".")
    if any(part.isdigit() and part != "0" and part.startswith("0") for part in parts):
        raise RuleError(f"{text} has a number with a leading zero")
    return tuple(int(part) if part.isdigit() else part for part in parts)


@cache
def parse_version(text: str) -> Version:
    check_length(text)
    match = FULL.fullmatch(text.strip())
    if not match:
        raise RuleError(f"{text} is not a version")
    numbers = (int(match[1]), int(match[2]), int(match[3]))
    if max(numbers) > LARGEST:
        raise RuleError(f"{text} has a number that is too large")
    return Version(numbers, identifiers(match[4]))


@dataclass(frozen=True)
class Comparator:
    test: Callable[[Version], bool]
    anchor: Version | None = None
    is_any: bool = False


@dataclass(frozen=True)
class Constraint:
    text: str
    groups: tuple[tuple[Comparator, ...], ...]

    def allows(self, version: Version) -> bool:
        return any(group_allows(group, version) for group in self.groups)


def group_allows(group: tuple[Comparator, ...], version: Version) -> bool:
    if not all(comparator.test(version) for comparator in group):
        return False
    return not version.prerelease or any(
        comparator.anchor
        and comparator.anchor.prerelease
        and comparator.anchor.numbers == version.numbers
        for comparator in group
    )


@cache
def parse_constraint(text: str) -> Constraint:
    check_length(text)
    groups: list[tuple[Comparator, ...]] = []
    for alternative in text.split("||"):
        if hyphen := HYPHEN.fullmatch(alternative):
            groups.append(tuple(hyphen_comparators(hyphen[1], hyphen[6])))
            continue
        parts = OPERATOR_SPACE.sub(r"\1", alternative).split() or [""]
        found: list[Comparator] = []
        words = 0
        for part in parts:
            try:
                found += simple_comparators(part)
            except RuleError:
                if not WORD.fullmatch(part):
                    raise
                words += 1
        if words and words == len(parts):
            continue
        groups.append(tuple(found))
    if not groups:
        raise RuleError(f"{text!r} is not a range")
    groups = [tuple(one for one in group if not one.is_any) for group in groups]
    if () in groups:
        groups = [()]
    return Constraint(text, tuple(groups))


def at_least(version: Version) -> Comparator:
    """Everything is at least 0.0.0 for npm, also the versions that come before it."""
    if version == Version((0, 0, 0)):
        return Comparator(lambda _: True, version, is_any=not version.prerelease)
    return Comparator(lambda other: other >= version, version)


def below(version: Version) -> Comparator:
    return Comparator(lambda other: other < version, version)


def first_prerelease(*numbers: int) -> Version:
    """The version below every release and prerelease of these numbers."""
    major, minor, patch = (*numbers, 0, 0)[:PARTS]
    return Version((major, minor, patch), (0,))


def split(text: str) -> tuple[list[int], tuple[int | str, ...]]:
    """The numbers before the first wildcard, and the prerelease when all are given."""
    match = PARTIAL_ONLY.fullmatch(text)
    if not match:
        raise RuleError(f"{text} is not a version")
    numbers: list[int] = []
    for part in match.groups()[:PARTS]:
        if part is None or part in "xX*":
            break
        numbers.append(int(part))
    if any(number > LARGEST for number in numbers):
        raise RuleError(f"{text} has a number that is too large")
    return numbers, identifiers(match[PARTS + 1]) if len(numbers) == PARTS else ()


def filled(numbers: list[int]) -> tuple[int, int, int]:
    major, minor, patch = (*numbers, 0, 0, 0)[:PARTS]
    return (major, minor, patch)


def hyphen_comparators(low: str, high: str) -> list[Comparator]:
    comparators = []
    numbers, prerelease = split(low)
    if numbers:
        comparators.append(at_least(Version(filled(numbers), prerelease)))
    numbers, prerelease = split(high)
    if len(numbers) == PARTS:
        last = Version(filled(numbers), prerelease)
        comparators.append(Comparator(lambda other: other <= last, last))
    elif numbers:
        comparators.append(below(raised(numbers, len(numbers))))
    return comparators


def raised(numbers: list[int], position: int) -> Version:
    return first_prerelease(*numbers[: position - 1], numbers[position - 1] + 1)


def simple_comparators(text: str) -> list[Comparator]:
    match = SIMPLE.fullmatch(text)
    if not match or text == match[1]:
        raise RuleError(f"{text!r} is not a range")
    operator = match[1] or ""
    rest = text[len(operator) :].strip()
    numbers, prerelease = split(rest) if rest else ([], ())
    if not numbers:
        return [Comparator(lambda _: False)] if operator in {"<", ">"} else []
    low = Version(filled(numbers), prerelease)
    if operator == "^":
        position = next(
            (place for place, part in enumerate(numbers, 1) if part), min(len(numbers), PARTS)
        )
        return [at_least(low), below(raised(numbers, position))]
    if operator in {"~", "~>"}:
        return [at_least(low), below(raised(numbers, min(len(numbers), 2)))]
    if len(numbers) < PARTS:
        return partial_comparators(operator, numbers, low)
    tests: dict[str, Callable[[Version], bool]] = {
        "": lambda other: other == low,
        "=": lambda other: other == low,
        ">": lambda other: other > low,
        ">=": at_least(low).test,
        "<": lambda other: other < low,
        "<=": lambda other: other <= low,
    }
    return [at_least(low) if operator == ">=" else Comparator(tests[operator], low)]


def partial_comparators(operator: str, numbers: list[int], low: Version) -> list[Comparator]:
    after = raised(numbers, len(numbers))
    if operator == ">":
        return [at_least(Version(after.numbers))]
    if operator == ">=":
        return [at_least(low)]
    if operator == "<":
        return [below(Version(low.numbers, (0,)))]
    if operator == "<=":
        return [below(after)]
    return [at_least(low), below(after)]


class NpmRules:
    ecosystem = "npm"
    runtime = "node"
    runtimes = tuple(f"{major}{NEWEST}" for major in range(10, 27))
    pins: tuple[str, ...] = ()
    nested = True
    falls_back = False

    def readable(self, version: str) -> bool:
        try:
            parse_version(version)
        except RuleError:
            return False
        return True

    def is_constraint(self, text: str) -> bool:
        try:
            parse_constraint(text)
        except RuleError:
            return False
        return True

    def ordered(self, versions: Iterable[str]) -> list[str]:
        return sorted(filter(self.readable, versions), key=parse_version)

    def stability(self, version: str) -> int:
        return 0 if parse_version(version).prerelease else 1

    def stability_flag(self, constraint: str) -> int | None:  # noqa: ARG002 (the range decides)
        return None

    def allows(self, constraint: str, version: str, *, unfinished: bool = False) -> bool:  # noqa: ARG002
        return parse_constraint(constraint).allows(parse_version(version))

    def applies(self, condition: str, runtime: str, extra: str) -> bool:
        raise NotImplementedError(f"npm has no conditions: {condition} {runtime} {extra}")

    def overlaps(self, first: str, second: str) -> bool:
        raise NotImplementedError(f"npm has no packages that stand in: {first}, {second}")

    def is_later(self, constraint: str, version: str) -> bool:
        parsed = parse_constraint(constraint)
        anchors = [one.anchor for group in parsed.groups for one in group if one.anchor]
        points = [point for point in anchors if parsed.allows(point)]
        return all(parse_version(version) > point for point in points)

    def next_release(self, version: str) -> str:
        parsed = parse_version(version)
        major, minor, patch = parsed.numbers
        if parsed.prerelease:
            return f"{major}.{minor}.{patch}"
        if major:
            return f"{major}.{minor + 1}.0"
        return f"0.{minor}.{patch + 1}"

    def widened(self, old: str, new: str) -> str:
        return f"{old} || {new}"

    def from_version(self, version: str) -> str:
        return f"^{self.label(version)}"

    def raised(self, old: str, version: str, *, pinned: bool) -> str:
        return version if pinned else self.widened(old, self.from_version(version))

    def label(self, runtime: str) -> str:
        return runtime.removesuffix(NEWEST)

    def wish(self, constraint: str) -> str:
        return constraint

    def only_on(self, condition: str, runtime: str) -> tuple[str, ...]:  # noqa: ARG002 (has none)
        return ()

    def runtime_wish(self, constraint: str) -> str:
        return constraint
