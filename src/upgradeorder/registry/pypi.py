"""Packages of Python from PyPI. What a version asks for is one question for each version."""

import re
from collections.abc import Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from urllib.parse import quote

from upgradeorder.model import Package, Release
from upgradeorder.read.python import release
from upgradeorder.read.values import ReadError, items, table
from upgradeorder.registry.web import Web, WebError
from upgradeorder.rules.python import PythonRules

ADDRESS = "https://pypi.org"
SIMPLE = "application/vnd.pypi.simple.v1+json"
NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
AT_ONCE = 16
MOST_VERSIONS = 24
NEWEST_VERSIONS = 8
RULES = PythonRules()


@dataclass(frozen=True)
class PyPI:
    web: Web
    address: str = ADDRESS
    ecosystem: str = "python"

    def is_askable(self, name: str) -> bool:
        return NAME.fullmatch(name) is not None and name != "python"

    def fetch(self, name: str) -> Package | None:
        answer = self.web.get(f"{self.address}/simple/{quote(name)}/", SIMPLE)
        if answer is None:
            return None
        try:
            versions = [one for one in items(answer, "versions") if isinstance(one, str)]
        except ReadError as error:
            raise WebError(f"the answer about {name} {error}") from error
        return Package(name, unread=RULES.ordered(versions))

    def complete(self, package: Package, versions: list[str]) -> list[str]:
        """Asks what these versions need, or the ones that matter most when there are many."""
        chosen = [one for one in choose(versions) if one not in package.releases]
        with ThreadPoolExecutor(AT_ONCE) as pool:
            found = list(pool.map(lambda version: self.needs(package.name, version), chosen))
        for version, one in zip(chosen, found, strict=True):
            if one:
                package.releases[version] = one
        package.unread = [one for one in package.unread if one not in package.releases]
        return [version for version in chosen if version in package.releases]

    def needs(self, name: str, version: str) -> Release | None:
        address = f"{self.address}/pypi/{quote(name)}/{quote(version)}/json"
        try:
            answer = self.web.get(address)
            if answer is None:
                return None
            info = table(answer, "info")
            found = release(info, version)
        except ReadError, WebError:
            return None
        return Release(version, found.requirements, deprecated=is_withdrawn(answer, info))


def is_withdrawn(answer: Mapping[str, object], info: Mapping[str, object]) -> bool:
    files = [one for one in items(answer, "urls") if isinstance(one, dict)]
    return info.get("yanked") is True or not files


def choose(versions: Iterable[str]) -> list[str]:
    """The newest ones, and then the newest of every minor version."""
    finished = [one for one in versions if RULES.stability(one)] or list(versions)
    if len(finished) <= MOST_VERSIONS:
        return finished
    chosen = dict.fromkeys(reversed(finished[-NEWEST_VERSIONS:]))
    series: set[tuple[str, ...]] = set()
    for version in reversed(finished):
        minor = tuple(version.split(".")[:2])
        if minor not in series and len(chosen) < MOST_VERSIONS:
            series.add(minor)
            chosen[version] = None
    return [version for version in finished if version in chosen]
