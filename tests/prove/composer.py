"""Follows random plans with the real Composer: what can go installs, and what waits does not."""

import json
import random
import re
import sys
from collections.abc import Iterator
from pathlib import Path

from tests.prove.follow import Json, Published, copied, git, main, quiet

from upgradeorder.known import Known, save
from upgradeorder.model import Package
from upgradeorder.read.composer import release

FRAME = ["frame/core", "frame/http"]
OTHERS = ["other/pdf", "other/mail", "other/cache", "other/auth"]
LOCALS = ["acme/log", "acme/user", "acme/auth", "acme/shop", "acme/api", "acme/site"]
PHPS = ["8.1.99", "8.2.99", "8.3.99", "8.4.99", "8.5.99"]
WISH = "^3.0"
UPDATE = [
    "update",
    "--no-install",
    "--no-scripts",
    "--no-plugins",
    "--no-audit",
    "--no-interaction",
    "--no-ansi",
    "--no-cache",
]
LINKS = ("require", "conflict", "provide", "replace")


def caret(rng: random.Random, majors: list[int]) -> str:
    major = rng.choice(majors)
    return rng.choice([f"^{major}.0", f"^{major}.0", f"^{major}.1", f"~{major}.0", f"{major}.*"])


def externals(rng: random.Random) -> dict[str, dict[str, Json]]:
    """Packages of others, of which later versions mostly allow a later framework."""
    found: dict[str, dict[str, Json]] = {}
    for name in FRAME:
        found[name] = {}
        for major in (2, 3):
            for minor in (0, 1):
                require = {"php": f">=8.{major + rng.choice([-1, 0, 0, 1])}"}
                if name == "frame/http" and rng.random() < 0.7:
                    require["frame/core"] = rng.choice(
                        [f"^{major}.0", f"^{major - 1}.0 || ^{major}.0"]
                    )
                found[name][f"{major}.{minor}.0"] = {"require": require}
    for name in OTHERS:
        found[name] = {}
        for major in range(1, rng.randint(2, 4)):
            for minor in range(rng.randint(1, 3)):
                values: Json = {"require": {}}
                if rng.random() < 0.8:
                    newest = 2 if rng.random() < (0.6 if major == 1 else 0.15) else 3
                    either = f"^2.0 || ^{newest}.0" if rng.random() < 0.5 else f"^{newest}.0"
                    values["require"][rng.choice(FRAME)] = either
                if rng.random() < 0.3:
                    values["require"][rng.choice([one for one in OTHERS if one != name])] = caret(
                        rng, [1, 2]
                    )
                if rng.random() < 0.15:
                    values["conflict"] = {rng.choice(FRAME): rng.choice([">=3.1", "<2.1", "3.0.*"])}
                if rng.random() < 0.15:
                    values["provide"] = {"virtual/log": rng.choice(["1.0", "1.0 || 2.0"])}
                if rng.random() < 0.08:
                    values["replace"] = {
                        rng.choice([one for one in OTHERS if one != name]): "self.version"
                    }
                found[name][f"{major}.{minor}.0"] = values
    return found


def local(rng: random.Random, name: str) -> Json:
    values: Json = {"name": name, "require": {}, "require-dev": {}}
    if rng.random() < 0.7:
        values["require"][rng.choice(FRAME)] = rng.choice(
            ["^2.0", "^2.0", "^2.1", "^2.0 || ^3.0", ">=2.0"]
        )
    for other in rng.sample(OTHERS, rng.randint(0, 2)):
        values["require"][other] = caret(rng, [1, 1, 2])
    for other in rng.sample([one for one in LOCALS if one != name], rng.choice([0, 1, 1, 2])):
        part = "require-dev" if rng.random() < 0.2 else "require"
        values[part][other] = rng.choice(["^1.0", "^1.0", "~1.0", "~1.1.0", "^1.1", "*"])
    if rng.random() < 0.3:
        values["require"]["php"] = rng.choice(["^8.1", ">=8.2", "~8.2.0 || ~8.3.0"])
    if rng.random() < 0.15:
        values["config"] = {"platform": {"php": rng.choice(["8.2.10", "8.3.4"])}}
    if rng.random() < 0.1:
        values["require"]["virtual/log"] = "^1.0"
        values["require"]["other/mail"] = "*"
    if rng.random() < 0.1:
        values["conflict"] = {rng.choice([*FRAME, *OTHERS]): rng.choice([">=3.1", "<1.1"])}
    return values


def write(directory: Path, values: Json) -> None:
    text = {key: value for key, value in values.items() if value != {}}
    (directory / "composer.json").write_text(json.dumps(text, indent=2))


class ComposerWorld:
    def __init__(self, seed: int, directory: Path) -> None:
        rng = random.Random(seed)  # noqa: S311 (repeatable, not secret)
        self.runtimes = PHPS
        self.wished = dict.fromkeys(FRAME, WISH)
        self.directory = directory
        self.packages = externals(rng)
        self.files: dict[str, Json] = {}
        self.published: dict[str, dict[str, Json]] = {}
        for name in LOCALS[: rng.randint(3, len(LOCALS))]:
            self.make_local(rng, name)
        for values in self.files.values():
            for part in ("require", "require-dev"):
                for other in LOCALS:
                    if other not in self.files:
                        values.get(part, {}).pop(other, None)

    def surprise(self, _name: str, _values: Json, _released: Published, _step: Json) -> None:
        """The wish is all that Composer finds here, as with the option in the README."""

    def close(self) -> None:
        """Composer reads its packages from a file, so nothing was started."""

    def make_local(self, rng: random.Random, name: str) -> None:
        values = local(rng, name)
        for other in LOCALS:
            if other not in self.files and other > name and rng.random() < 0.3:
                values["require"].pop(other, None)
        self.files[name] = values
        self.published[name] = {}
        old = json.loads(json.dumps(values))
        if rng.random() < 0.3 and "frame/core" in old["require"]:
            old["require"]["frame/core"] = "^2.0"
        for version in ["1.0.0", "1.1.0"][: rng.randint(1, 2)]:
            self.published[name][version] = (
                old if version == "1.0.0" or rng.random() < 0.5 else values
            )

    def write(self) -> list[str]:
        for name, values in self.files.items():
            place = self.directory / "work" / name.replace("/", "-")
            place.mkdir(parents=True)
            git(place, "init", "-q", "-b", "main")
            for version, old in self.published[name].items():
                write(place, old)
                git(place, "add", ".")
                git(place, "commit", "-q", "--allow-empty", "-m", version)
                git(place, "tag", f"v{version}")
            write(place, values)
        known = Known("today")
        known.packages["composer"] = {
            name: Package(
                name, {version: release(values, version) for version, values in versions.items()}
            )
            for name, versions in self.packages.items()
        }
        data = self.directory / "data.json"
        save(known, data)
        return [str(self.directory / "work"), "--data", str(data), "--to", f"frame/*:{WISH}"]

    def refusal(self, name: str, values: Json, released: Published, step: Json) -> str | None:
        place = self.directory / "try"
        place.mkdir(exist_ok=True)
        (place / "composer.lock").unlink(missing_ok=True)
        packages: Json = {}
        for source in (self.packages, self.published, released):
            for package, versions in source.items():
                for number, content in versions.items():
                    unwished = package in FRAME and not number.startswith("3.")
                    if package != name and not unwished:
                        packages.setdefault(package, {})[number] = {
                            **{part: content[part] for part in LINKS if content.get(part)},
                            "name": package,
                            "version": number,
                            "type": "metapackage",
                        }
        (place / "packages.json").write_text(json.dumps({"packages": packages}))
        runtime = step["runtime"] or PHPS[-1]
        full = next((one for one in PHPS if one.startswith(runtime)), runtime)
        settings = {
            "config": {"platform": {"php": full}},
            "repositories": [{"type": "composer", "url": place.as_uri()}, {"packagist.org": False}],
        }
        write(place, values | settings)
        result = quiet(
            ["composer", *UPDATE],
            place,
            {
                "COMPOSER_ROOT_VERSION": step["rootVersion"] or "1.2.0",
                "COMPOSER_HOME": str(place),
                "COMPOSER_ALLOW_SUPERUSER": "1",
            },
        )
        return result.stdout + result.stderr if result.returncode else None

    def edited(self, values: Json, changes: list[Json]) -> Json:
        new = copied(values)
        for change in changes:
            if change["kind"] == "platform":
                new["config"]["platform"][change["package"]] = change["to"]
                continue
            part = "require-dev" if change["kind"] == "development" else "require"
            if new[part][change["package"]] != change["from"]:
                raise SystemExit(f"the plan changes something that is not there: {change}")
            new[part][change["package"]] = change["to"]
        return new

    def possible(self, name: str, _released: Published) -> Iterator[Json]:
        """Everything that is allowed today, and everything that is newer."""
        new = copied(self.files[name])
        for part in ("require", "require-dev"):
            for other, constraint in new.get(part, {}).items():
                if other in FRAME:
                    new[part][other] = f"{constraint} || {WISH}"
                elif other in OTHERS and (lowest := re.search(r"\d+(\.\d+)?", constraint)):
                    new[part][other] = f"{constraint} || >={lowest[0]}"
                elif other in LOCALS:
                    new[part][other] = f"{constraint} || >=1.2"
                elif other == "php":
                    new[part][other] = "*"
        yield new


if __name__ == "__main__":
    sys.exit(main(ComposerWorld))
