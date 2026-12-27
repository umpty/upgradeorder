"""Packages of npm from its registry."""

import re
from dataclasses import dataclass
from urllib.parse import quote

from upgradeorder.model import Package
from upgradeorder.read.npm import release
from upgradeorder.read.values import ReadError, table, texts
from upgradeorder.registry.choice import choose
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
        """Reads what these versions need. With many of them only the ones that matter most."""
        chosen = choose(versions, RULES.stability)
        for version in chosen:
            values = package.raw.get(version)
            if version not in package.releases and isinstance(values, dict):
                try:
                    package.releases[version] = release(values, version)
                except ReadError:
                    continue
        package.unread = [one for one in package.unread if one not in package.releases]
        return [version for version in chosen if version in package.releases]

    def fetch(self, name: str) -> Package | None:
        answer = self.web.get(f"{self.address}/{quote(name, safe='@')}", SHORT)
        if answer is None:
            return None
        try:
            versions = table(answer, "versions")
            latest = texts(answer, "dist-tags").get("latest")
        except ReadError as error:
            raise WebError(f"the answer about {name} {error}") from error
        return Package(
            name,
            latest=latest,
            unread=RULES.ordered(versions),
            deprecated={
                number
                for number, values in versions.items()
                if isinstance(values, dict) and values.get("deprecated")
            },
            raw=versions,
        )
