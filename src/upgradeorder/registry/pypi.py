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

    def choose(self, versions: list[str]) -> list[str]:
        return choose(versions, RULES.stability)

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


def is_withdrawn(answer: Mapping[str, object], info: Mapping[str, object]) -> bool:
    files = [one for one in items(answer, "urls") if isinstance(one, dict)]
    return info.get("yanked") is True or not files
