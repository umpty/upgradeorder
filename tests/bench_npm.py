"""Measures what playing the order with npm adds, for 10, 50 and 200 repositories."""

import random
import sys
import tempfile
import time
from pathlib import Path

from tests.work import Work

SIZES = (10, 50, 200)
PACKAGES = 40
WISH = "frame:^19.0.0"


def fill(work: Work, repositories: int) -> None:
    rng = random.Random(1)  # noqa: S311 (repeatable, not secret)
    work.npm_package("frame", {"18.3.0": {}, "19.0.0": {}, "19.2.0": {}})
    names = [f"package{place}" for place in range(PACKAGES)]
    for place, name in enumerate(names):
        releases = {}
        for minor in range(3):
            wide = "^18.0.0 || ^19.0.0" if minor == 2 else "^18.0.0"
            releases[f"1.{minor}.0"] = {"peerDependencies": {"frame": wide}}
        if place:
            releases["1.2.0"]["dependencies"] = {names[rng.randrange(place)]: "^1.0.0"}
        work.npm_package(name, releases)
    for place in range(repositories):
        needs = dict.fromkeys(rng.sample(names, 6), "^1.0.0")
        own = {f"@acme/r{other}": "^1.0.0" for other in rng.sample(range(place), min(place, 3))}
        work.npm(
            f"@acme/r{place}", {"dependencies": {"frame": "^18.0.0", **needs, **own}}, "v1.0.0"
        )


def main() -> None:
    for size in [int(one) for one in sys.argv[1:]] or SIZES:
        with tempfile.TemporaryDirectory() as directory:
            work = Work(Path(directory))
            fill(work, size)
            started = time.perf_counter()
            work.plan(to=WISH)
            without = time.perf_counter() - started
            started = time.perf_counter()
            result = work.plan(to=WISH, check=True)
            full = time.perf_counter() - started
            print(
                f"{size} repositories: {without:.1f} s without the check, {full:.1f} s with it "
                f"(exit code {result.returncode})",
                flush=True,
            )


if __name__ == "__main__":
    main()
