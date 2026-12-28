from collections.abc import Iterable
from typing import Protocol

LONGEST = 2000


class RuleError(ValueError):
    """A version or a constraint that the package manager would refuse as well."""


def check_length(text: str) -> None:
    """Keeps a hostile text from taking hours."""
    if len(text) > LONGEST:
        raise RuleError(f"{text[:40]}... is longer than {LONGEST} characters")


class Rules(Protocol):
    """What the versions of one package manager mean."""

    ecosystem: str
    runtime: str
    runtimes: tuple[str, ...]
    pins: tuple[str, ...]
    nested: bool
    falls_back: bool
    """Whether an unfinished version is taken when the finished ones do not work out."""

    def readable(self, version: str) -> bool:
        """Tells whether the package manager accepts this as a version."""

    def is_constraint(self, text: str) -> bool:
        """Tells whether the package manager accepts this as a constraint."""

    def ordered(self, versions: Iterable[str]) -> list[str]:
        """The readable versions, oldest first."""

    def stability(self, version: str) -> int:
        """How finished a version is. A higher number is more finished."""

    def stability_flag(self, constraint: str) -> int | None:
        """The least finished versions that a requirement lets in by itself."""

    def allows(self, constraint: str, version: str, *, unfinished: bool = False) -> bool:
        """Raises RuleError when one of them is not readable. Unfinished versions can be let in."""

    def applies(self, condition: str, runtime: str, extra: str) -> bool:
        """Tells whether a requirement with a condition counts for a version of the language."""

    def overlaps(self, first: str, second: str) -> bool:
        """Tells whether some version is allowed by both constraints."""

    def is_later(self, constraint: str, version: str) -> bool:
        """Tells whether a version comes after everything that a constraint starts from."""

    def next_release(self, version: str) -> str:
        """The number of a release that adds support for something and breaks nothing."""

    def widened(self, old: str, new: str) -> str:
        """A constraint that allows what both allow."""

    def from_version(self, version: str) -> str:
        """A constraint for this version and the later ones that break nothing."""

    def raised(self, old: str, version: str, *, pinned: bool) -> str:
        """The change of a constraint that lets a version in. A pinned one becomes the version."""

    def label(self, runtime: str) -> str:
        """The name of a version of the language for people."""

    def wish(self, constraint: str) -> str:
        """A wish such as 8 for a package, which means every 8 and not only 8.0.0."""

    def only_on(self, condition: str, runtime: str) -> tuple[str, ...]:
        """The systems for which a condition holds, when it does not hold for the usual one."""

    def runtime_wish(self, constraint: str) -> str:
        """A wish such as 8.4 for a language, which means every 8.4."""
