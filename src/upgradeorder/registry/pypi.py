"""Packages of Python from PyPI. What a version asks for is one question for each version."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import quote

from upgradeorder.model import Package, Release
from upgradeorder.read.python import release
from upgradeorder.read.values import ReadError, items, table
from upgradeorder.registry.choice import choose
from upgradeorder.registry.web import Web, WebError
from upgradeorder.rules.python import PythonRules

ADDRESS = "https://pypi.org"
SIMPLE = "application/vnd.pypi.simple.v1+json"
NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*")
RULES = PythonRules()
MOST_TRIALS = 3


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
            files = items(answer, "files")
        except ReadError as error:
            raise WebError(f"the answer about {name} {error}") from error
        return Package(name, unread=without_old_trials(versions), raw=pythons(files))

    def choose(self, package: Package, versions: list[str]) -> list[str]:
        """Also the newest version for every range of Python, because older ones need those."""
        chosen = {*choose(versions, RULES.stability)}
        newest = {package.raw.get(one): one for one in versions if RULES.stability(one)}
        chosen |= {one for python, one in newest.items() if python is not None}
        chosen |= {one for one in versions if not RULES.stability(one)}
        return [one for one in versions if one in chosen]

    def needs(self, package: Package, version: str) -> Release | None:
        address = f"{self.address}/pypi/{quote(package.name)}/{quote(version)}/json"
        try:
            answer = self.web.get(address)
            if answer is None:
                return None
            info = table(answer, "info")
            found = release(info, version)
            return Release(version, found.requirements, deprecated=is_withdrawn(answer, info))
        except ReadError, WebError:
            return None


def without_old_trials(versions: list[str]) -> list[str]:
    """The versions in order. Of the unfinished ones the last that nothing finished came of."""
    ordered = RULES.ordered(versions)
    finished = {minor(one) for one in ordered if RULES.stability(one)}
    last = max((place for place, one in enumerate(ordered) if RULES.stability(one)), default=-1)
    trials: dict[tuple[str, ...], list[str]] = {}
    for place, one in enumerate(ordered):
        if not RULES.stability(one) and (place > last or minor(one) not in finished):
            trials.setdefault(minor(one) if place < last else (), []).append(one)
    kept = {one for some in trials.values() for one in some[-MOST_TRIALS:]}
    return [one for one in ordered if RULES.stability(one) or one in kept]


def minor(version: str) -> tuple[str, ...]:
    return tuple(re.findall(r"\d+", version.rsplit("!", maxsplit=1)[-1])[:2])


def pythons(files: list[object]) -> dict[str, object]:
    """For which Python each version is, as far as the names of the files tell the version."""
    found: dict[str, object] = {}
    for file in files:
        if isinstance(file, dict) and isinstance(asked := file.get("requires-python"), str):
            parts = str(file.get("filename")).split("-")
            if str(file.get("filename")).endswith(".whl") and len(parts) > 1:
                found[parts[1]] = asked
            else:
                bare = str(file.get("filename")).removesuffix(".tar.gz").removesuffix(".zip")
                found[bare.rsplit("-", 1)[-1]] = asked
    return found


def is_withdrawn(answer: Mapping[str, object], info: Mapping[str, object]) -> bool:
    files = [one for one in items(answer, "urls") if isinstance(one, dict)]
    return info.get("yanked") is True or not files
