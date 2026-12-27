"""Packages of npm from its registry."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import quote

from upgradeorder.model import Package
from upgradeorder.read.npm import release
from upgradeorder.read.values import ReadError, table, texts
from upgradeorder.registry.web import Web, WebError
from upgradeorder.rules.npm import NpmRules

ADDRESS = "https://registry.npmjs.org"
SHORT = "application/vnd.npm.install-v1+json"
NAME = re.compile(r"(?:@[A-Za-z0-9._~-]{1,214}/)?[A-Za-z0-9_~-][A-Za-z0-9._~-]{0,213}")
RULES = NpmRules()


@dataclass(frozen=True)
class NpmRegistry:
    web: Web
    address: str = ADDRESS
    ecosystem: str = "npm"

    def is_askable(self, name: str) -> bool:
        return NAME.fullmatch(name) is not None and name != "node"

    def complete(self, package: Package, versions: list[str]) -> list[str]:
        return [version for version in versions if version in package.releases]

    def fetch(self, name: str) -> Package | None:
        answer = self.web.get(f"{self.address}/{quote(name, safe='@')}", SHORT)
        if answer is None:
            return None
        try:
            package = Package(name, latest=texts(answer, "dist-tags").get("latest"))
            for number, values in table(answer, "versions").items():
                if RULES.readable(number) and isinstance(values, Mapping):
                    package.releases[number] = release(values, number)
        except ReadError as error:
            raise WebError(f"the answer about {name} {error}") from error
        return package
