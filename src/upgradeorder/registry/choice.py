"""Which versions to look at when there are more than can be looked at."""

from collections.abc import Callable

MOST_VERSIONS = 24
NEWEST_VERSIONS = 8


def choose(versions: list[str], stability: Callable[[str], int]) -> list[str]:
    """The newest ones, and then the newest of every minor version. They are given in order."""
    finished = [one for one in versions if stability(one)] or versions
    if len(finished) <= MOST_VERSIONS:
        return finished
    chosen = set(finished[-NEWEST_VERSIONS:])
    series: set[tuple[str, ...]] = set()
    for version in reversed(finished):
        minor = tuple(version.split(".")[:2])
        if minor not in series and len(chosen) < MOST_VERSIONS:
            series.add(minor)
            chosen.add(version)
    return [version for version in finished if version in chosen]
