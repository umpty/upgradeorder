"""Makes small repositories and runs the installed program on them."""

import json
import os
import subprocess
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from upgradeorder.known import Known, save
from upgradeorder.model import Package
from upgradeorder.read import npm
from upgradeorder.read.composer import release

SCRIPT = Path(sys.executable).with_name("upgradeorder")

type Json = dict[str, Any]


def git(directory: Path, *arguments: str) -> None:
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    subprocess.run(
        ["git", *identity, "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *arguments],
        cwd=directory,
        check=True,
        capture_output=True,
    )


class Work:
    """A directory with clones, and what is known about packages of others."""

    def __init__(self, directory: Path) -> None:
        self.top = directory / "work"
        self.top.mkdir()
        self.data = directory / "packages.json"
        self.known = Known("2026-12-27 10:00 UTC")

    def write(self, name: str, values: Mapping[str, object], file: str = "composer.json") -> Path:
        place = self.top / name
        place.mkdir(parents=True, exist_ok=True)
        (place / file).write_text(json.dumps(values), encoding="utf-8")
        return place

    def clone(self, name: str, *versions: tuple[str, Mapping[str, object]]) -> Path:
        """A clone with one commit and one tag for each version. The files stay as the last."""
        place = self.top / name
        for number, (version, values) in enumerate(versions):
            self.write(name, values)
            if number == 0:
                git(place, "init", "-q", "-b", "main")
            git(place, "add", ".")
            git(place, "commit", "-q", "--allow-empty", "-m", "change")
            if version:
                git(place, "tag", version)
        return place

    def composer(
        self, name: str, require: Mapping[str, str], *versions: str, **more: object
    ) -> Path:
        """A clone of a Composer package that never changed what it asks for."""
        values = {"name": name, "require": require, **more}
        return self.clone(
            name.replace("/", "-"), *((version, values) for version in versions or [""])
        )

    def package(self, name: str, versions: Mapping[str, Mapping[str, object]]) -> None:
        """A package of somebody else on the registry."""
        releases = {version: release(values, version) for version, values in versions.items()}
        self.known.packages.setdefault("composer", {})[name] = Package(name, releases)

    def npm(self, name: str, values: Mapping[str, object], *versions: str) -> Path:
        """A clone of an npm package that never changed what it asks for."""
        place = self.top / name.replace("/", "-")
        for number, version in enumerate(versions or [""]):
            self.write(place.name, {"name": name, **values}, "package.json")
            if number == 0:
                git(place, "init", "-q", "-b", "main")
            git(place, "add", ".")
            git(place, "commit", "-q", "--allow-empty", "-m", "change")
            if version:
                git(place, "tag", version)
        return place

    def npm_package(self, name: str, versions: Mapping[str, Mapping[str, object]]) -> None:
        releases = {version: npm.release(values, version) for version, values in versions.items()}
        self.known.packages.setdefault("npm", {})[name] = Package(name, releases)

    def frame(self) -> None:
        self.package(
            "frame/core",
            {
                "7.0.0": {"require": {"php": ">=8.2"}},
                "7.4.0": {"require": {"php": ">=8.2"}},
                "8.0.0": {"require": {"php": ">=8.4"}},
            },
        )

    def run(
        self, *arguments: str | Path, environment: Mapping[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [SCRIPT, *map(str, arguments)],
            check=False,
            capture_output=True,
            encoding="utf-8",
            stdin=subprocess.DEVNULL,
            env=os.environ | {"PYTHONIOENCODING": "utf-8"} | dict(environment or {}),
        )

    def plan(self, *arguments: str, to: str = "frame/*:^8.0") -> subprocess.CompletedProcess[str]:
        save(self.known, self.data)
        return self.run("plan", self.top, "--data", self.data, "--to", to, *arguments)

    def answer(self, *arguments: str, to: str = "frame/*:^8.0") -> Json:
        result = self.plan("--json", *arguments, to=to)
        assert result.returncode in {0, 3}, result.stderr
        document: Json = json.loads(result.stdout)
        return document

    def waves(self, *arguments: str, to: str = "frame/*:^8.0") -> list[list[str]]:
        plan = self.answer(*arguments, to=to)["plans"][0]
        return [[one["repository"] for one in wave["repositories"]] for wave in plan["waves"]]
