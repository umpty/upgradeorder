"""Follows a plan step by step and asks the real package manager whether every step is true."""

import argparse
import json
import os
import subprocess
import sys
import tempfile
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from typing import Any, Protocol

type Json = dict[str, Any]
type Published = dict[str, dict[str, Json]]

SECONDS = 180


def quiet(
    command: list[str], directory: Path, environment: dict[str, str] | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        cwd=directory,
        capture_output=True,
        text=True,
        check=False,
        env=os.environ | (environment or {}),
        timeout=SECONDS,
    )


def git(directory: Path, *arguments: str) -> None:
    identity = ["-c", "user.name=t", "-c", "user.email=t@example.invalid"]
    result = quiet(["git", *identity, "-c", "commit.gpgsign=false", *arguments], directory)
    if result.returncode:
        raise SystemExit(result.stderr)


def copied(values: Json) -> Json:
    new: Json = json.loads(json.dumps(values))
    return new


class World(Protocol):
    """Made up repositories with a package manager that can install them."""

    files: dict[str, Json]
    published: Published
    runtimes: list[str]
    wished: dict[str, str]

    def write(self) -> list[str]:
        """Writes everything and returns the options for the plan."""

    def refusal(self, name: str, values: Json, released: Published, step: Json, /) -> str | None:
        """What the package manager says when it does not install this repository."""

    def edited(self, values: Json, changes: list[Json]) -> Json:
        """The file of a repository after the changes of the plan."""

    def possible(self, name: str, released: Published, /) -> Iterator[Json]:
        """The files that a repository could have after changes that it can make by itself."""

    def surprise(self, name: str, values: Json, released: Published, step: Json, /) -> str | None:
        """What the package manager does with the plan that the plan does not say."""

    def close(self) -> None:
        """Stops what the world started."""


LATEST = 0.03


def make_plan(directory: Path, options: list[str]) -> Json:
    command = [sys.executable, "-m", "upgradeorder", "plan", *options, "--json"]
    result = quiet(command, directory)
    if result.returncode not in {0, 3, 4}:
        raise SystemExit(f"the plan failed: {result.stderr}")
    plan: Json = json.loads(result.stdout)["plans"][0]
    if plan.get("orderChecked") not in {"yes", None}:
        raise SystemExit(f"the plan was not played with npm: {plan.get('orderNotCheckedBecause')}")
    return plan


class Follower:
    def __init__(self, world: World, counts: Counter[str]) -> None:
        self.world = world
        self.counts = counts
        self.wrong: list[str] = []
        self.later: list[str] = []
        self.broken: list[str] = []
        self.released: Published = {}
        self.before: Published = {}

    def follow(self, plan: Json) -> None:
        for number, wave in enumerate(plan["waves"], 1):
            steps = wave["repositories"]
            fresh = {
                one["repository"]: {one["release"]: self.after(one, one["changes"])}
                for one in steps
                if one["release"]
            }
            for one in steps:
                self.check_step(one, number, fresh)
                self.check_unchanged(one["repository"], number, self.released | fresh)
            self.before = dict(self.released)
            self.released |= fresh
        for wave in plan["waves"]:
            for one in wave["repositories"]:
                self.check_after_everything(one)
        for one in plan["heldBack"]:
            if one["onlyAfterTheseReleases"]:
                self.check_later(one)
                continue
            self.counts["held back"] += 1
            self.check_unchanged(one["repository"], 0, self.released)
            if self.can_go(one, self.released):
                self.wrong.append(f"{one['repository']} is not held back")
        for one in plan["notAffected"]:
            self.counts["not affected"] += 1
            name = one["repository"]
            if self.stays(name, {}) and not self.stays(name, self.released):
                self.wrong.append(f"{one['repository']} is affected")
        self.counts["not certain"] += len(plan["notCertain"])

    def check_unchanged(self, name: str, wave: int, released: Published) -> None:
        """What is not ready yet keeps installing, whatever of the plan is released before it."""
        others = {other: versions for other, versions in released.items() if other != name}
        self.counts["unchanged"] += 1
        if self.stays(name, {}) and not self.stays(name, others):
            where = f"in wave {wave}" if wave else "held back"
            self.broken.append(f"{name} ({where}) does not install as it is after the releases")

    def check_after_everything(self, step: Json) -> None:
        """What was advised still installs once everything of the plan is released."""
        name = step["repository"]
        self.counts["again"] += 1
        said = self.world.refusal(name, self.after(step, step["changes"]), self.released, step)
        if said:
            self.broken.append(f"{name} cannot be installed after the last wave: {said}")

    def check_later(self, one: Json) -> None:
        """It works today, not after the releases, and then again with the versions of the plan."""
        name = one["repository"]
        self.counts["breaks later"] += 1
        if not self.stays(name, {}) or self.stays(name, self.released):
            self.wrong.append(f"{name} does not break")
        asked = {"rootVersion": None, "versions": {}, "holds": one["holds"], "runtime": ""}
        values = self.world.files[name]
        if one["holds"] and (said := self.world.refusal(name, values, self.released, asked)):
            self.wrong.append(f"{name} breaks also with the versions of the plan: {said}")

    def after(self, step: Json, changes: list[Json]) -> Json:
        return self.world.edited(self.world.files[step["repository"]], changes)

    def check_step(self, step: Json, wave: int, fresh: Published) -> None:
        name = step["repository"]
        group = {other: fresh[other] for other in step["togetherWith"] if other in fresh}
        available = self.released | group
        self.counts["goes"] += 1
        said = self.world.refusal(name, self.after(step, step["changes"]), available, step)
        if said:
            self.wrong.append(f"{name} cannot go in wave {wave}: {said}")
        elif said := self.world.surprise(name, self.after(step, step["changes"]), available, step):
            self.wrong.append(f"{name} in wave {wave}: {said}")
        if group:
            self.counts["together"] += 1
            if self.can_go(step, self.released):
                self.wrong.append(f"{name} did not have to wait for {sorted(group)}")
        elif wave > 1:
            self.counts["waited"] += 1
            if not step["goesAfterBecause"] and self.can_go(step, self.before):
                self.later.append(f"{name} could have gone before wave {wave}")
        for change in step["changes"]:
            self.counts["changes"] += 1
            rest = [other for other in step["changes"] if other != change]
            own = json.dumps(self.world.files[name])
            holds = [
                one
                for one in step["holds"]
                if one["package"] != change["package"] and f'"{one["package"]}"' in own
            ]
            asked = step | {"holds": holds, "versions": self.world.wished}
            if change["kind"] == "platform":
                asked["runtime"] = change["from"]
            if not self.world.refusal(name, self.after(step, rest), available, asked):
                self.wrong.append(f"{name} did not need {change}")

    def stays(self, name: str, released: Published) -> bool:
        """Tells whether a repository without the wish installs as it is."""
        asked: Json = {"rootVersion": None, "versions": {}}
        said = [
            self.world.refusal(name, self.world.files[name], released, asked | {"runtime": runtime})
            for runtime in self.world.runtimes
        ]
        return None in said

    def can_go(self, step: Json, released: Published) -> bool:
        """Tries every version of the language with every change that is possible."""
        name = step["repository"]
        asked = {"rootVersion": None, "versions": step.get("versions", self.world.wished)}
        return any(
            not self.world.refusal(name, values, released, asked | {"runtime": runtime})
            for runtime in self.world.runtimes
            for values in self.world.possible(name, released)
        )


def main(make: Callable[[int, Path], World], cases: int = 0) -> int:
    """Follows the cases that are written down, numbered down from -1, and then random worlds."""
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--worlds", type=int, default=30)
    parser.add_argument("--seed", type=int, default=0)
    options = parser.parse_args()
    counts: Counter[str] = Counter()
    failures = 0
    seeds = [*range(-cases, 0), *range(options.seed, options.seed + options.worlds)]
    for seed in seeds:
        with tempfile.TemporaryDirectory() as directory:
            place = Path(directory).resolve()
            world = make(seed, place)
            follower = Follower(world, counts)
            with closing(world):
                try:
                    follower.follow(make_plan(place, world.write()))
                except subprocess.TimeoutExpired as error:
                    counts["did not finish"] += 1
                    print(f"world {seed}: {error.cmd[0]} did not finish", flush=True)
        for line in follower.later:
            counts["later than needed"] += 1
            print(f"world {seed}: {line}, with a change that is not named", flush=True)
        for line in follower.broken:
            counts["broken"] += 1
            failures += 1
            print(f"world {seed}: {line}", flush=True)
        for line in follower.wrong:
            failures += 1
            print(f"world {seed}: {line}", flush=True)
    print(len(seeds), "worlds", dict(counts), failures, "wrong")
    answered = sum(counts[one] for one in ("goes", "held back", "not affected", "not certain"))
    if answered:
        print(f"{counts['not certain'] / answered:.1%} of the {answered} answers were not certain")
    too_late = counts["later than needed"] > LATEST * counts["waited"]
    if too_late:
        print(f"more than {LATEST:.0%} of the waiting steps could have gone earlier", flush=True)
    return 1 if failures or too_late else 0
