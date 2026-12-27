"""Measures the budgets of the brief on made up repositories of a realistic size."""

import importlib
import json
import random
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from tests.work import SCRIPT, Work

REPOSITORIES = 50
PACKAGES = 300
VERSIONS = 30
RUNS = 5


def seconds(arguments: list[str]) -> float:
    started = time.perf_counter()
    subprocess.run([SCRIPT, *arguments], check=False, capture_output=True)
    return time.perf_counter() - started


def peak_of_children() -> int | None:
    """In megabytes. Windows does not tell it."""
    try:
        resource = importlib.import_module("resource")
    except ImportError:
        return None
    peak: int = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    return round(peak / (1 << 20 if sys.platform == "darwin" else 1 << 10))


def fill(work: Work) -> None:
    rng = random.Random(1)  # noqa: S311 (repeatable, not secret)
    names = [f"other/package{place}" for place in range(PACKAGES)]
    versions = {f"7.{minor}.0": {"require": {"php": ">=8.2"}} for minor in range(5)}
    versions |= {f"8.{minor}.0": {"require": {"php": ">=8.4"}} for minor in range(3)}
    work.package("frame/core", versions)
    for place, name in enumerate(names):
        below = rng.sample(names[:place], min(place, rng.randint(0, 5)))
        releases = {}
        for number in range(VERSIONS):
            major, minor = number // 10 + 1, number % 10
            frame = "^7.0 || ^8.0" if major == 3 and rng.random() < 0.9 else "^7.0"
            needs = {other: f">={rng.randint(1, major)}.0" for other in below}
            releases[f"{major}.{minor}.0"] = {"require": {"frame/core": frame, **needs}}
        work.package(name, releases)
    for place in range(REPOSITORIES):
        own = [f"acme/part{other}" for other in range(place)]
        needs = dict.fromkeys(rng.sample(names, 12), "^2.0 || ^3.0")
        needs |= dict.fromkeys(rng.sample(own, min(place, 3)), "^1.0")
        work.composer(f"acme/part{place}", {"frame/core": "^7.0", **needs}, "1.0.0")


def main() -> None:
    starts = [seconds(["--version"]) for _ in range(RUNS * 4)]
    with tempfile.TemporaryDirectory() as directory:
        work = Work(Path(directory))
        fill(work)
        answer = work.answer()
        plan = answer["plans"][0]
        arguments = ["plan", str(work.top), "--data", str(work.data), "--to", "frame/*:^8.0"]
        plans = [seconds(arguments) for _ in range(RUNS)]
        size = work.data.stat().st_size
    peak = peak_of_children()
    print(
        json.dumps(
            {
                "startMedianMs": round(statistics.median(starts) * 1000),
                "planMedianSeconds": round(statistics.median(plans), 2),
                "planSpreadSeconds": [round(min(plans), 2), round(max(plans), 2)],
                "peakMegabytes": peak,
                "dataMegabytes": round(size / 1_000_000, 1),
                "waves": [len(wave["repositories"]) for wave in plan["waves"]],
                "heldBack": len(plan["heldBack"]),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
