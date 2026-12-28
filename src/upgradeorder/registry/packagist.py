"""Packages of Composer from Packagist."""

import re
from collections.abc import Mapping
from dataclasses import dataclass
from urllib.parse import quote

from upgradeorder.model import Package, Release
from upgradeorder.read.composer import is_platform, release
from upgradeorder.read.values import ReadError, items, table, text
from upgradeorder.registry.web import Web, WebError
from upgradeorder.rules.composer import ComposerRules

ADDRESS = "https://repo.packagist.org"
PART = r"[a-z0-9]++(?:(?:[_.]|-{1,2})[a-z0-9]++)*+"
NAME = re.compile(rf"{PART}/{PART}")
RULES = ComposerRules()


@dataclass(frozen=True)
class Packagist:
    web: Web
    address: str = ADDRESS
    ecosystem: str = "composer"

    def is_askable(self, name: str) -> bool:
        return NAME.fullmatch(name) is not None and not is_platform(name)

    def fetch(self, name: str) -> Package | None:
        answer = self.web.get(f"{self.address}/p2/{quote(name)}.json")
        if answer is None:
            return None
        try:
            versions = items(table(answer, "packages"), name)
            package = Package(name)
            for values in expanded(versions):
                number = (text(values, "version") or "").removeprefix("v")
                if RULES.readable(number):
                    package.releases[number] = release(values, number)
        except ReadError as error:
            raise WebError(f"the answer about {name} {error}") from error
        return package

    def choose(self, _package: Package, versions: list[str]) -> list[str]:
        return versions

    def needs(self, package: Package, version: str) -> Release | None:
        return package.releases.get(version)


def expanded(versions: list[object]) -> list[Mapping[str, object]]:
    """Packagist writes only what differs from the version before."""
    found: list[Mapping[str, object]] = []
    current: dict[str, object] = {}
    for difference in versions:
        if not isinstance(difference, dict):
            raise ReadError("holds a version that is not an object")
        current = {
            key: value for key, value in (current | difference).items() if value != "__unset"
        }
        found.append(current)
    return found
