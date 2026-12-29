"""Compares every directory that the program says npm fills with what the real npm does."""

import argparse
import json
import random
import subprocess
import sys
import tempfile
from collections import Counter
from contextlib import closing
from pathlib import Path

from tests.prove.follow import Json
from tests.prove.npm import RULES, NpmWorld

from upgradeorder.arborist import Builder, RefusedError, UnclearError, versions
from upgradeorder.model import Kind, Package, Requirement
from upgradeorder.nested import shelf_of
from upgradeorder.read.npm import release
from upgradeorder.universe import Universe

NAMES = ["core", "@core/dom", "a", "b", "c", "d", "@x/e"]
RANGES = ["^{0}.0.0", "^{0}.0.0", "~{0}.0.0", ">={0}.0.0", "{0}.x", "^{0}.0.0 || ^{1}.0.0", "*"]
ASKS = 6
LIMIT = 0.01


def some_range(rng: random.Random) -> str:
    major = rng.randint(1, 3)
    return rng.choice(RANGES).format(major, major + 1)


def packages(rng: random.Random) -> dict[str, dict[str, Json]]:
    names = NAMES[: rng.randint(3, len(NAMES))]
    crowded = rng.choice([0.4, 0.7, 1.0])
    found: dict[str, dict[str, Json]] = {}
    for name in names:
        found[name] = {}
        for major in range(1, 4):
            for minor in range(rng.choice([1, 1, 2])):
                values: Json = {}
                for other in rng.sample(names, rng.randint(0, 3)):
                    if other == name or rng.random() > crowded:
                        continue
                    if rng.random() < 0.35:
                        values.setdefault("dependencies", {})[other] = some_range(rng)
                        continue
                    values.setdefault("peerDependencies", {})[other] = some_range(rng)
                    if rng.random() < 0.4:
                        meta = values.setdefault("peerDependenciesMeta", {})
                        meta[other] = {"optional": True}
                found[name][f"{major}.{minor}.0"] = values
    return found


def described(top: dict[tuple[str, ...], str]) -> dict[str, str]:
    return {"/".join(f"node_modules/{name}" for name in names): one for names, one in top.items()}


def expected(published: dict[str, dict[str, Json]], asked: Json) -> dict[str, str] | str | None:
    known = [
        Package(
            name,
            {version: release(values, version) for version, values in found.items()},
            latest=RULES.ordered(found)[-1],
        )
        for name, found in published.items()
    ]
    universe = Universe(RULES, known, {})
    needs = [
        Requirement(name, one, kind)
        for part, kind in PARTS.items()
        for name, one in asked.get(part, {}).items()
    ]
    try:
        return described(versions(Builder(shelf_of(universe, frozenset()), needs).build()))
    except RefusedError as refused:
        return str(refused)
    except UnclearError:
        return None


PARTS = {"peerDependencies": Kind.PEER, "dependencies": Kind.NEEDS}


def main() -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--worlds", type=int, default=30)
    parser.add_argument("--seed", type=int, default=0)
    options = parser.parse_args()
    counts: Counter[str] = Counter()
    for seed in range(options.seed, options.seed + options.worlds):
        rng = random.Random(seed)  # noqa: S311 (repeatable, not secret)
        with (
            tempfile.TemporaryDirectory() as directory,
            closing(NpmWorld(seed, Path(directory).resolve())) as world,
        ):
            published = packages(rng)
            world.registry.packages = published
            for number in range(ASKS):
                asked: Json = {"name": "@acme/shop"}
                for name in rng.sample(list(published), rng.randint(1, len(published))):
                    part = "peerDependencies" if rng.random() < 0.15 else "dependencies"
                    asked.setdefault(part, {})[name] = some_range(rng)
                found = expected(published, asked)
                try:
                    said = world.install(asked)
                except subprocess.TimeoutExpired:
                    counts["npm did not finish"] += 1
                    said = "npm did not finish"
                real: dict[str, str] | None = None
                if said is None:
                    file = world.directory / "try" / "package-lock.json"
                    content = json.loads(file.read_text())["packages"]
                    real = {
                        place: one["version"]
                        for place, one in content.items()
                        if place and "version" in one
                    }
                if found is None:
                    counts["not followed"] += 1
                    continue
                counts["installed" if real is not None else "refused"] += 1
                if (None if isinstance(found, str) else found) != real:
                    counts["different"] += 1
                    print(f"world {seed} request {number}: {json.dumps(asked)}", flush=True)
                    print("  here:", found)
                    print("  npm: ", said and said[:300] if real is None else real)
    print(options.worlds, "worlds", dict(counts))
    followed = counts["installed"] + counts["refused"]
    return 1 if counts["different"] > LIMIT * followed else 0


if __name__ == "__main__":
    sys.exit(main())
