"""Compares the rules of upgradeorder with the ones inside the real package managers."""

import argparse
import json
import random
import shutil
import subprocess
import sys
import tempfile
from collections import Counter
from collections.abc import Callable
from pathlib import Path

from upgradeorder.rules import composer, npm
from upgradeorder.rules.base import RuleError

HERE = Path(__file__).parent


def composer_version(rng: random.Random) -> str:
    numbers = ".".join(str(rng.choice([0, 0, 1, 1, 2, 3, 7, 10])) for _ in range(rng.randint(1, 4)))
    suffix = rng.choice(
        [""] * 8
        + [
            "-beta",
            "-beta2",
            "-RC1",
            "RC1",
            "-alpha.3",
            "-dev",
            "-p1",
            "-stable",
            "-b1",
            "-beta1-dev",
        ]
    )
    return rng.choice(["", "", "", "v"]) + numbers + suffix


def composer_part(rng: random.Random) -> str:  # noqa: PLR0911 (one line for each kind)
    kind = rng.random()
    version = composer_version(rng)
    short = version.split("-")[0].removesuffix("RC1")
    if kind < 0.25:
        return "^" + version
    if kind < 0.45:
        return "~" + version
    if kind < 0.55 and short.count(".") < 3:
        return short + rng.choice([".*", ".x", ".*.*", ".x-dev"])
    if kind < 0.6:
        return rng.choice(["*", "x", "dev-main", "dev-other", "*@dev", "@beta"])
    if kind < 0.9:
        operator = rng.choice([">", ">=", "<", "<=", "!=", "=", "==", "<>", ""])
        if "-p" in version:
            return operator + version
        return (
            operator
            + rng.choice(["", "", " "])
            + version
            + rng.choice([""] * 6 + ["@beta", "@dev"])
        )
    ends = sorted([version, composer_version(rng)], key=composer.parse_version)
    return " - ".join(ends)


def composer_constraint(rng: random.Random) -> str:
    text = composer_part(rng)
    for _ in range(rng.choice([0, 0, 1, 1, 2])):
        text += rng.choice([" ", ", ", ",", " || ", "||", "|", " | "]) + composer_part(rng)
    return text


def composer_answer(constraint: str, version: str, _: str) -> str:
    try:
        parsed_version = composer.parse_version(version)
    except RuleError:
        return "no version"
    try:
        parsed = composer.parse_constraint(constraint)
    except RuleError:
        return "no constraint"
    return "yes" if parsed.allows(parsed_version) else "no"


def npm_version(rng: random.Random) -> str:
    numbers = ".".join(str(rng.choice([0, 0, 1, 1, 2, 3, 7, 10])) for _ in range(3))
    suffix = [""] * 6 + ["-beta", "-beta.2", "-rc.1", "-alpha.3", "-0", "-1", "+build.5", "-x-y.7"]
    return numbers + rng.choice(suffix)


def npm_part(rng: random.Random) -> str:
    kind = rng.random()
    version = npm_version(rng)
    short = ".".join(version.split("-")[0].split("+")[0].split(".")[: rng.randint(1, 3)])
    either = rng.choice([version, short, short + rng.choice([".x", ".*"])])
    if kind < 0.05:
        return rng.choice(["*", "", "x", "X.x"])
    if kind < 0.9:
        operator = rng.choice(["^", "^", "~", "~>", ">", ">=", "<", "<=", "=", "", "v"])
        return operator + rng.choice(["", "", " "]) + either
    return f"{either} - {rng.choice([npm_version(rng), short])}"


def npm_constraint(rng: random.Random) -> str:
    if rng.random() < 0.02:
        return rng.choice(["latest", "^", "~", ">", "=", ">*", "<x"])
    text = npm_part(rng)
    for _ in range(rng.choice([0, 0, 1, 1, 2])):
        text += rng.choice([" ", "  ", " || ", "||"]) + npm_part(rng)
    return text


def npm_answer(constraint: str, version: str, _: str) -> str:
    try:
        parsed_version = npm.parse_version(version)
    except RuleError:
        return "no version"
    try:
        parsed = npm.parse_constraint(constraint)
    except RuleError:
        return "no constraint"
    return "yes" if parsed.allows(parsed_version) else "no"


def npm_command() -> list[str]:
    root = subprocess.run(["npm", "root", "-g"], capture_output=True, text=True, check=True)
    return ["node", str(HERE / "npm_semver.js"), f"{root.stdout.strip()}/npm"]


def composer_command(directory: Path) -> list[str]:
    found = shutil.which("composer")
    if not found:
        raise SystemExit("composer is not installed")
    archive = directory / "composer.phar"
    shutil.copy(Path(found).resolve(), archive)
    return ["php", str(HERE / "composer_semver.php"), str(archive)]


def compare(
    cases: list[tuple[str, str, str]],
    command: list[str],
    answer: Callable[[str, str, str], str],
) -> int:
    lines = "".join(json.dumps(case) + "\n" for case in cases)
    result = subprocess.run(command, input=lines, capture_output=True, text=True, check=True)
    truth = result.stdout.splitlines()
    if len(truth) != len(cases):
        raise SystemExit(f"{len(cases)} questions and {len(truth)} answers\n{result.stderr}")
    print(len(cases), "cases", dict(Counter(truth)))
    wrong = 0
    for case, expected in zip(cases, truth, strict=True):
        if (given := answer(*case)) != expected:
            wrong += 1
            if wrong <= 30:
                print(f"  {case[0]!r} on {case[1]!r}: real {expected}, upgradeorder {given}")
    print(wrong, "differences")
    return wrong


def main() -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--cases", type=int, default=100_000)
    parser.add_argument("--seed", type=int, default=1)
    options = parser.parse_args()
    rng = random.Random(options.seed)  # noqa: S311 (repeatable, not secret)
    wrong = 0
    with tempfile.TemporaryDirectory() as directory:
        composers = [
            (composer_constraint(rng), composer_version(rng), "") for _ in range(options.cases)
        ]
        print("composer")
        wrong += compare(composers, composer_command(Path(directory)), composer_answer)
    print("npm")
    npms = [(npm_constraint(rng), npm_version(rng), "") for _ in range(options.cases)]
    wrong += compare(npms, npm_command(), npm_answer)
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
