"""Versions and specifiers of Python, and the constraints that Poetry adds to them."""

import re
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cache

from packaging.markers import InvalidMarker, Marker, UndefinedEnvironmentName
from packaging.specifiers import InvalidSpecifier, SpecifierSet
from packaging.version import InvalidVersion, Version

from upgradeorder.rules.base import RuleError, check_length

NEWEST = ".99"
MINORS = ("2.7", *(f"3.{minor}" for minor in range(6, 16)))
CARET = re.compile(r"\^\s*(.+)")
TILDE = re.compile(r"~(?!=)\s*(.+)")
BARE = re.compile(r"v?[0-9].*")
POETRY = re.compile(r"\|\||\^|~(?!=)|^\s*v?[0-9*]")
SYSTEMS = {
    "macOS": {
        "sys_platform": "darwin",
        "platform_system": "Darwin",
        "platform_machine": "arm64",
    },
    "Windows": {
        "os_name": "nt",
        "sys_platform": "win32",
        "platform_system": "Windows",
        "platform_machine": "AMD64",
    },
    "Linux on ARM": {"platform_machine": "aarch64"},
    "PyPy": {"platform_python_implementation": "PyPy", "implementation_name": "pypy"},
}
LINUX = {
    "os_name": "posix",
    "sys_platform": "linux",
    "platform_system": "Linux",
    "platform_machine": "x86_64",
    "platform_python_implementation": "CPython",
    "implementation_name": "cpython",
}


@cache
def parse_version(text: str) -> Version:
    check_length(text)
    try:
        return Version(text)
    except InvalidVersion as error:
        raise RuleError(f"{text} is not a version") from error


@dataclass(frozen=True)
class Constraint:
    groups: tuple[SpecifierSet, ...]

    def allows(self, version: Version, *, unfinished: bool) -> bool:
        return any(
            (unfinished or not version.is_prerelease or group.prereleases)
            and group.contains(version, prereleases=True)
            for group in self.groups
        )


@cache
def parse_constraint(text: str) -> Constraint:
    check_length(text)
    groups = []
    for alternative in text.split("||"):
        parts = [plain(part.strip()) for part in alternative.split(",") if part.strip()]
        if not parts and text.strip():
            raise RuleError(f"{text!r} is not a constraint")
        try:
            groups.append(SpecifierSet(",".join(filter(None, parts))))
        except InvalidSpecifier as error:
            raise RuleError(f"{text!r} is not a constraint") from error
    return Constraint(tuple(groups))


def plain(part: str) -> str:
    """The specifier for a part, which can be written the way of Poetry."""
    if part == "*":
        return ""
    if match := CARET.fullmatch(part):
        numbers = given_numbers(match[1])
        position = next((place for place, one in enumerate(numbers) if one), len(numbers) - 1)
        return f">={match[1]},<{raised(numbers, position)}"
    if match := TILDE.fullmatch(part):
        numbers = given_numbers(match[1])
        return f">={match[1]},<{raised(numbers, min(1, len(numbers) - 1))}"
    return f"=={part}" if BARE.fullmatch(part) else part


def given_numbers(text: str) -> tuple[int, ...]:
    return parse_version(text).release


def raised(numbers: tuple[int, ...], position: int) -> str:
    return ".".join(map(str, (*numbers[:position], numbers[position] + 1)))


def upper_ends(text: str) -> list[str]:
    """What keeps later versions out in a specifier without alternatives."""
    ends = []
    for one in parse_constraint(text).groups[0]:
        bare = one.version.removesuffix(".*")
        numbers = given_numbers(bare)
        if one.operator in {"<", "<="}:
            ends.append(str(one))
        elif one.operator == "~=":
            ends.append(f"<{raised(numbers, max(0, len(numbers) - 2))}")
        elif one.operator in {"==", "==="}:
            whole = one.version.endswith(".*")
            ends.append(f"<{raised(numbers, len(numbers) - 1)}" if whole else f"<={bare}")
    return sorted(ends)


def lower_ends(text: str) -> list[str]:
    """What keeps earlier versions out, and the versions that are left out by name."""
    ends = []
    for one in parse_constraint(text).groups[0]:
        if one.operator in {">", ">=", "!="}:
            ends.append(str(one))
        elif one.operator in {"~=", "==", "==="}:
            ends.append(f">={one.version.removesuffix('.*')}")
    return sorted(ends, key=lambda end: (end.startswith("!="), end))


@cache
def parse_marker(text: str) -> Marker:
    try:
        return Marker(text)
    except InvalidMarker as error:
        raise RuleError(f"{text!r} is not a marker") from error


class PythonRules:
    ecosystem = "python"
    runtime = "python"
    runtimes = tuple(f"{minor}{NEWEST}" for minor in MINORS)
    pins: tuple[str, ...] = ()
    nested = False
    falls_back = True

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

    def specifiers(self, constraint: str) -> list[list[tuple[str, str]]]:
        """The parts of a constraint, for each alternative."""
        groups = parse_constraint(constraint).groups
        return [sorted((one.operator, one.version) for one in group) for group in groups]

    def ordered(self, versions: Iterable[str]) -> list[str]:
        return sorted(filter(self.readable, versions), key=parse_version)

    def stability(self, version: str) -> int:
        return 0 if parse_version(version).is_prerelease else 1

    def stability_flag(self, constraint: str) -> int | None:  # noqa: ARG002 (the range decides)
        return None

    def allows(self, constraint: str, version: str, *, unfinished: bool = False) -> bool:
        return parse_constraint(constraint).allows(parse_version(version), unfinished=unfinished)

    def applies(
        self, condition: str, runtime: str, extra: str, system: dict[str, str] = LINUX
    ) -> bool:
        numbers = runtime.split(".")
        environment = (
            LINUX
            | system
            | {
                "python_version": ".".join(numbers[:2]),
                "python_full_version": runtime,
                "implementation_version": runtime,
                "platform_release": "",
                "platform_version": "",
                "extra": extra,
            }
        )
        try:
            return parse_marker(condition).evaluate(environment)
        except (UndefinedEnvironmentName, InvalidVersion) as error:
            raise RuleError(f"{condition!r} cannot be evaluated") from error

    def overlaps(self, first: str, second: str) -> bool:
        raise NotImplementedError(f"no Python package stands in for another: {first}, {second}")

    def is_later(self, constraint: str, version: str) -> bool:
        groups = parse_constraint(constraint).groups
        points = [
            Version(one.version.removesuffix(".*"))
            for group in groups
            for one in group
            if one.operator in {">", ">=", "~=", "==", "==="}
        ]
        return all(parse_version(version) > point for point in points)

    def next_release(self, version: str) -> str:
        parsed = parse_version(version)
        major, minor, patch = (*parsed.release, 0, 0)[:3]
        if parsed.is_prerelease:
            return f"{major}.{minor}.{patch}"
        if major:
            return f"{major}.{minor + 1}.0"
        return f"0.{minor}.{patch + 1}"

    def widened(self, old: str, new: str) -> str:
        """There is no "or" in a specifier, so the upper end moves up."""
        if POETRY.search(old):
            return f"{old} || {new}"
        if "||" in new:
            new = new.rsplit("||", maxsplit=1)[-1].strip()
        left_out = {end for end in lower_ends(old) if end.startswith("!=")}
        stays = [
            end
            for end in lower_ends(old)
            if end not in left_out
            or not parse_constraint(new).allows(
                Version(end[2:].removesuffix(".*")), unfinished=True
            )
        ]
        return ",".join([*stays, *upper_ends(new)])

    def from_version(self, version: str) -> str:
        numbers = (*parse_version(version).release, 0, 0)[:3]
        if self.label(version) != version:
            return f"=={self.label(version)}.*"
        position = next((place for place, one in enumerate(numbers) if one), 2)
        return f">={version},<{raised(numbers, position)}"

    def raised(self, old: str, version: str, *, pinned: bool) -> str:
        return version if pinned else self.widened(old, self.from_version(version))

    def label(self, runtime: str) -> str:
        return runtime.removesuffix(NEWEST)

    def wish(self, constraint: str) -> str:
        if not re.fullmatch(r"\d+(\.\d+)?", constraint):
            return constraint
        return f">={constraint},<{int(constraint.split('.', maxsplit=1)[0]) + 1}"

    def only_on(self, condition: str, runtime: str) -> tuple[str, ...]:
        if self.applies(condition, runtime, ""):
            return ()
        return tuple(
            name for name, system in SYSTEMS.items() if self.applies(condition, runtime, "", system)
        )

    def runtime_wish(self, constraint: str) -> str:
        return f"=={constraint}.*" if re.fullmatch(r"\d+(\.\d+)?", constraint) else constraint
