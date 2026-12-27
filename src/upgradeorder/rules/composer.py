"""Versions and constraints of Composer, by the documentation of getcomposer.org."""

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import cache, cached_property, total_ordering

from upgradeorder.rules.base import RuleError, check_length

STABILITIES = ("dev", "alpha", "beta", "rc", "stable")
STABLE = STABILITIES.index("stable")
PATCH = STABLE + 1
SPELLINGS = {
    "a": 1,
    "alpha": 1,
    "b": 2,
    "beta": 2,
    "rc": 3,
    "": STABLE,
    "stable": STABLE,
    "p": PATCH,
    "pl": PATCH,
    "patch": PATCH,
}
WILD = 9999999
NEWEST_PATCH = ".99"
PHP_MINORS = (
    *("5.6", "7.0", "7.1", "7.2", "7.3", "7.4"),
    *("8.0", "8.1", "8.2", "8.3", "8.4", "8.5", "8.6"),
)
PARTS = 4

MODIFIER = r"(?:[._-]?(?:(stable|beta|b|rc|alpha|a|patch|pl|p)((?:[.-]?[0-9]++)*+)?)?([.-]?dev)?)"
NUMBERS = r"v?([0-9]{1,8})(?:\.([0-9]{1,18}))?(?:\.([0-9]{1,18}))?(?:\.([0-9]{1,18}))?"
CLASSIC = re.compile(rf"{NUMBERS}{MODIFIER}")
SPECIFIC = re.compile(rf"{NUMBERS}((?:\.[x*])*){MODIFIER}")
DATED = re.compile(
    rf"v?([0-9]{{4}}(?:[.:-]?[0-9]{{2}}){{1,6}}(?:[.:-]?[0-9]{{1,3}}){{0,2}}){MODIFIER}"
)
BRANCH = re.compile(r"v?([0-9]+)(?:\.([0-9]+|[x*]))?(?:\.([0-9]+|[x*]))?(?:\.([0-9]+|[x*]))?-dev")
ANYTHING = re.compile(r"v?[x*](?:\.[x*])*")
WILDCARD = re.compile(r"v?([0-9]+)(?:\.([0-9]+))?(?:\.([0-9]+))?(?:\.[x*])+")
COMPARISON = re.compile(r"(<>|!=|>=|<=|==|=|>|<)?\s*(\S.*)")
HYPHEN = re.compile(r"(\S+)\s+-\s+(\S+)")
OR = re.compile(r"\s*\|\|?\s*")
AND = re.compile(r"(?<![=><,\s])\s*(?<!-)[,\s](?!-)\s*(?![,\s]|$)")
VERSION_TEXT = re.compile(
    r"dev-[^\s,|]+|v?[0-9]+(?:\.[0-9]+)*(?:-?(?:alpha|beta|rc|patch|dev|[abp])[.0-9]*)*"
)
BRANCH_ONLY = re.compile(r"(?:^|[\s,=])dev-[^\s,|]+|^v?[0-9.x*]+-dev(?:#\S*)?$")
ALIAS = re.compile(r"\s+as\s+\S+$")
STABILITY_FLAG = re.compile(r"(.*?)@(stable|rc|beta|alpha|dev)$", re.IGNORECASE)
ENDING = re.compile(rf"{MODIFIER}(?:\+.*)?$")
DASHED = re.compile(rf"-{MODIFIER}$")


@total_ordering
@dataclass(frozen=True)
class Version:
    numbers: tuple[int, ...]
    stability: int = STABLE
    counter: tuple[int, ...] = ()
    unfinished: bool = False
    branch: str = ""

    @cached_property
    def key(self) -> tuple[tuple[int, ...], int, tuple[int, ...], bool]:
        return (self.numbers, self.stability, self.counter, not self.unfinished)

    @property
    def lowest_stability(self) -> int:
        return 0 if self.unfinished or self.branch else min(self.stability, STABLE)

    def __lt__(self, other: Version) -> bool:
        return self.key < other.key


def lowest(numbers: tuple[int, ...]) -> Version:
    """The version just below every release of these numbers."""
    return Version(padded(numbers), 0)


def padded(numbers: tuple[int, ...]) -> tuple[int, ...]:
    return numbers + (0,) * (PARTS - len(numbers))


def raised(numbers: tuple[int, ...], position: int) -> Version:
    return lowest((*numbers[: position - 1], numbers[position - 1] + 1))


@cache
def parse_version(text: str) -> Version:
    check_length(text)
    raw = text.strip()
    if raw.lower().startswith("dev-"):
        return Version((), 0, branch=raw[4:])
    lowered = raw.lower().split("+")[0]
    if raw in {"master", "trunk", "default"}:
        return Version((), 0, branch=raw)
    if match := CLASSIC.fullmatch(lowered):
        numbers = padded(tuple(int(part) for part in match.groups()[:PARTS] if part is not None))
        return with_modifier(numbers, *match.groups()[PARTS:])
    if match := DATED.fullmatch(lowered):
        numbers = tuple(int(part) for part in re.split(r"\D", match[1]))
        return with_modifier(numbers, *match.groups()[1:])
    if branch := BRANCH.fullmatch(lowered):
        return Version(numbered_branch([part for part in branch.groups() if part is not None]), 0)
    raise RuleError(f"{raw} is not a version")


def numbered_branch(given: list[str]) -> tuple[int, ...]:
    numbers = [WILD if part in "x*" else int(part) for part in given]
    return tuple(numbers + [WILD] * (PARTS - len(numbers)))


def with_modifier(
    numbers: tuple[int, ...], word: str | None, counter: str | None, unfinished: str | None
) -> Version:
    stability = SPELLINGS[word or ""]
    if stability == STABLE:
        return Version(numbers, 0 if unfinished else STABLE)
    counted = tuple(int(part) for part in re.findall(r"[0-9]+", counter or ""))
    return Version(numbers, stability, counted, unfinished=unfinished is not None)


type Test = Callable[[Version], bool]


@dataclass(frozen=True)
class Constraint:
    text: str
    groups: tuple[tuple[Test, ...], ...]

    def allows(self, version: Version) -> bool:
        return any(all(test(version) for test in group) for group in self.groups)


@cache
def parse_constraint(text: str) -> Constraint:
    check_length(text)
    groups = []
    for alternative in OR.split(text.strip()):
        if not alternative:
            raise RuleError(f"{text!r} is not a constraint")
        parts = AND.split(ALIAS.sub("", alternative))
        groups.append(tuple(test for part in parts for test in single_tests(part)))
    return Constraint(text, tuple(groups))


def stability_flag(text: str) -> int | None:
    """The lowest stability that a requirement of a root package lets in by itself."""
    parts = [ALIAS.sub("", part) for either in OR.split(text.strip()) for part in AND.split(either)]
    explicit = [match[2] for part in parts if (match := STABILITY_FLAG.fullmatch(part.lower()))]
    if explicit:
        return min(STABILITIES.index(name) for name in explicit)
    lowest = min((modifier_stability(part) for part in parts if "@" not in part), default=STABLE)
    return lowest if lowest < STABLE else None


def modifier_stability(text: str) -> int:
    lowered = text.lower().split("#")[0]
    match = ENDING.search(lowered)
    if lowered.startswith("dev-") or lowered.endswith("-dev") or (match and match[3]):
        return 0
    return min(SPELLINGS[(match and match[1]) or ""], STABLE)


def single_tests(text: str) -> list[Test]:
    raw = text.strip()
    forced = STABLE
    if (flagged := STABILITY_FLAG.fullmatch(raw.lower())) and not re.search(r"\s", raw):
        forced = STABILITIES.index(flagged[2])
        raw = raw[: len(flagged[1])] or "*"
    if "dev-" in raw or ".x-dev" in raw:
        raw = raw.split("#")[0]
    lowered = raw.lower()
    if ANYTHING.fullmatch(lowered):
        return [] if lowered in {"*", "x"} else [lambda version: not version.branch]
    if hyphen := HYPHEN.fullmatch(raw):
        return hyphen_tests(hyphen[1], hyphen[2])
    if lowered.startswith("~"):
        return tilde_tests(lowered[1:])
    if lowered.startswith("^"):
        return caret_tests(lowered[1:])
    if wildcard := WILDCARD.fullmatch(lowered):
        return wildcard_tests(tuple(int(part) for part in wildcard.groups() if part is not None))
    return comparison_tests(raw, forced)


def between(low: Version, high: Version) -> list[Test]:
    return [lambda version: not version.branch and low <= version < high]


def lower_end(text: str) -> tuple[Version, tuple[int, ...]]:
    match = SPECIFIC.fullmatch(text.split("+", maxsplit=1)[0])
    if not match:
        raise RuleError(f"{text} is not a version")
    given = tuple(int(part) for part in match.groups()[:PARTS] if part is not None)
    word, counter, unfinished = match.groups()[PARTS + 1 :]
    if match[PARTS + 1]:
        return lowest(given), (*given, 0)
    if word is None and unfinished is None:
        return lowest(given), given
    return with_modifier(padded(given), word, counter, unfinished), given


def tilde_tests(text: str) -> list[Test]:
    low, given = lower_end(text)
    return between(low, raised(given, max(1, len(given) - 1)))


def caret_tests(text: str) -> list[Test]:
    low, given = lower_end(text)
    position = next((place for place, part in enumerate(given[:3], 1) if part), min(len(given), 3))
    return between(low, raised(given, position))


def wildcard_tests(given: tuple[int, ...]) -> list[Test]:
    return between(lowest(given), raised(given, len(given)))


def hyphen_tests(low: str, high: str) -> list[Test]:
    start, _ = lower_end(low.lower())
    end, given = lower_end(high.lower())
    exact = len(given) >= PARTS - 1 or end != lowest(given) or high.lower().endswith("dev")
    last = parse_version(high) if exact else raised(given, len(given))
    if exact:
        return [lambda version: not version.branch and start <= version <= last]
    return between(start, last)


def comparison_tests(raw: str, forced: int) -> list[Test]:
    match = COMPARISON.fullmatch(raw)
    if not match:
        raise RuleError(f"{raw!r} is not a constraint")
    operator = match[1] or "="
    version = parse_version(STABILITY_FLAG.sub(r"\1", match[2]))
    if version.branch:
        return branch_tests(operator, version)
    if operator not in {"=", "=="} and forced != STABLE and version.stability == STABLE:
        version = Version(version.numbers, forced)
    elif operator in {"<", ">="} and not DASHED.search(match[2].lower()):
        finished = version.stability == STABLE
        version = Version(
            version.numbers,
            0 if finished else version.stability,
            version.counter,
            unfinished=not finished,
        )
    comparisons: dict[str, Test] = {
        "=": lambda other: other == version,
        "==": lambda other: other == version,
        "!=": lambda other: other != version,
        "<>": lambda other: other != version,
        "<": lambda other: not other.branch and other < version,
        "<=": lambda other: not other.branch and other <= version,
        ">": lambda other: not other.branch and other > version,
        ">=": lambda other: not other.branch and other >= version,
    }
    return [comparisons[operator]]


def branch_tests(operator: str, branch: Version) -> list[Test]:
    if operator in {"=", "=="}:
        return [lambda other: other == branch]
    if operator in {"!=", "<>"}:
        return [lambda other: other != branch]
    return [lambda _: False]


def asks_for_branch(text: str) -> bool:
    """Tells whether only a branch will do, such as dev-main or 2.x-dev."""
    return all(BRANCH_ONLY.search(ALIAS.sub("", part)) for part in OR.split(text.strip().lower()))


def endpoints(text: str) -> list[Version]:
    """Points of which one lies in every range that a constraint can form with another."""
    points = [Version((0, 0, 0, 0), 0)]
    for found in VERSION_TEXT.findall(text.lower()):
        try:
            version = parse_version(found)
        except RuleError:
            continue
        points += [version, lowest(version.numbers), Version((*version.numbers, 1))]
        if version.branch:
            points.pop()
    return points


class ComposerRules:
    ecosystem = "composer"
    runtime = "php"
    runtimes = tuple(f"{minor}{NEWEST_PATCH}" for minor in PHP_MINORS)
    nested = False
    falls_back = False
    pins = tuple(f"{minor}.0" for minor in PHP_MINORS)

    def readable(self, version: str) -> bool:
        try:
            return not parse_version(version).branch
        except RuleError:
            return False

    def is_constraint(self, text: str) -> bool:
        try:
            parse_constraint(text)
        except RuleError:
            return False
        return True

    def ordered(self, versions: Iterable[str]) -> list[str]:
        return sorted(filter(self.readable, versions), key=parse_version)

    def stability(self, version: str) -> int:
        return parse_version(version).lowest_stability

    def stability_flag(self, constraint: str) -> int | None:
        return stability_flag(constraint)

    def allows(self, constraint: str, version: str, *, unfinished: bool = False) -> bool:  # noqa: ARG002
        return parse_constraint(constraint).allows(parse_version(version))

    def applies(self, condition: str, runtime: str, extra: str) -> bool:
        raise NotImplementedError(f"Composer has no conditions: {condition} {runtime} {extra}")

    def overlaps(self, first: str, second: str) -> bool:
        both = (parse_constraint(first), parse_constraint(second))
        return any(
            all(constraint.allows(point) for constraint in both)
            for point in (*endpoints(first), *endpoints(second))
        )

    def is_later(self, constraint: str, version: str) -> bool:
        parsed = parse_constraint(constraint)
        points = [point for point in endpoints(constraint) if parsed.allows(point)]
        return all(parse_version(version) > point for point in points)

    def next_release(self, version: str) -> str:
        parsed = parse_version(version)
        major, minor, patch = parsed.numbers[:3]
        if parsed.stability < STABLE:
            return f"{major}.{minor}.{patch}"
        if major:
            return f"{major}.{minor + 1}.0"
        return f"0.{minor}.{patch + 1}"

    def widened(self, old: str, new: str) -> str:
        return f"{old} || {new}"

    def from_version(self, version: str) -> str:
        parsed = parse_version(version)
        if parsed.stability < STABLE:
            return f"^{version.removeprefix('v')}"
        major, minor, patch = parsed.numbers[:3]
        if version.endswith(NEWEST_PATCH):
            patch = 0
        return f"^{major}.{minor}.{patch}" if patch or not major else f"^{major}.{minor}"

    def raised(self, old: str, version: str, *, pinned: bool) -> str:
        return version if pinned else self.widened(old, self.from_version(version))

    def label(self, runtime: str) -> str:
        return runtime.removesuffix(NEWEST_PATCH)

    def wish(self, constraint: str) -> str:
        if not re.fullmatch(r"\d+(\.\d+)?", constraint):
            return constraint
        return f"^{constraint}" if "." in constraint else f"^{constraint}.0"

    def only_on(self, condition: str, runtime: str) -> tuple[str, ...]:  # noqa: ARG002 (has none)
        return ()

    def runtime_wish(self, constraint: str) -> str:
        return f"{constraint}.*" if re.fullmatch(r"\d+(\.\d+)?", constraint) else constraint
