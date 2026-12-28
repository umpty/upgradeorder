"""Plans random workspaces of uv, and asks the real uv whether it can lock them."""

import argparse
import json
import random
import sys
import tempfile
import threading
from collections import Counter
from pathlib import Path

from tests.prove.follow import Json, Published, git, make_plan, quiet
from tests.prove.python import FRAME, OTHERS, WISH, Index, externals, loosened, range_for, split

from upgradeorder.known import Known, save
from upgradeorder.model import Package
from upgradeorder.read.python import release

MEMBERS = ("part-a", "part-b", "part-c")
MINORS = range(12, 16)
type Needs = dict[str, list[str]]


def without_upper_limits(packages: Published) -> Published:
    """uv looks past an upper limit on Python when it locks. The plan does not, as pip does not."""
    for versions in packages.values():
        for values in versions.values():
            if "<" in values.get("requires-python", ""):
                del values["requires-python"]
    return packages


def needs(rng: random.Random) -> list[str]:
    found = [f"{rng.choice(FRAME)}{range_for(rng, 2)}"] if rng.random() < 0.6 else []
    limits = [">=1.0,<2", "~=1.0", ">=1.0"]
    return found + [f"{one}{rng.choice(limits)}" for one in rng.sample(OTHERS, rng.randint(0, 2))]


def write(place: Path, asked: Needs, python: str, settings: str = "") -> None:
    members = ", ".join(f'"{name}"' for name in asked)
    place.mkdir(exist_ok=True)
    (place / "pyproject.toml").write_text(f"{settings}[tool.uv.workspace]\nmembers = [{members}]\n")
    for name, lines in asked.items():
        (place / name).mkdir(exist_ok=True)
        listed = ", ".join(map(json.dumps, lines))
        (place / name / "pyproject.toml").write_text(
            f'[project]\nname = "{name}"\nversion = "0"\nrequires-python = "{python}"\n'
            f"dependencies = [{listed}]\n"
        )


def refusal(index: Index, asked: Needs, minor: int) -> str | None:
    """What uv says about the wished versions on Linux, for one version of Python."""
    limits = ", ".join(f'"{name}{WISH}"' for name in FRAME)
    settings = (
        f"[tool.uv]\nconstraint-dependencies = [{limits}]\n"
        "environments = [\"sys_platform == 'linux' and platform_machine == 'x86_64'\"]\n"
    )
    with tempfile.TemporaryDirectory() as directory:
        write(Path(directory), asked, f"==3.{minor}.*", settings)
        address = f"http://127.0.0.1:{index.server_port}/simple"
        command = ["uv", "lock", "--no-cache", "--quiet", "--index-url", address]
        result = quiet(command, Path(directory), {"UV_LOCKED": "0", "UV_FROZEN": "0"})
    return result.stderr if result.returncode else None


def changed(lines: list[str], changes: list[Json]) -> list[str]:
    new = []
    for line in lines:
        name, constraint = split(line)
        found = next((c for c in changes if (c["package"], c["from"]) == (name, constraint)), None)
        new.append(f"{name}{found['to']}" if found else line)
    return new


def packages_of(index: Index) -> dict[str, Package]:
    return {
        name: Package(
            name,
            {
                version: release(
                    {
                        "requires_python": values.get("requires-python"),
                        "requires_dist": [
                            *values.get("dependencies", []),
                            *(
                                f'{one} ; extra == "{extra}"'
                                for extra, more in values.get("extras", {}).items()
                                for one in more
                            ),
                        ],
                    },
                    version,
                )
                for version, values in versions.items()
            },
        )
        for name, versions in index.packages.items()
    }


def judge(index: Index, asked: Needs, plan: Json, counts: Counter[str]) -> str | None:
    steps = {one["repository"]: one for wave in plan["waves"] for one in wave["repositories"]}
    together = [steps.keys(), *({one["repository"] for one in plan[part]} for part in PARTS)]
    members = [{*MEMBERS} & {*part} for part in together]
    if sum(map(bool, members)) != 1:
        return f"the members do not go together: {members}"
    if members[0]:
        counts["goes"] += 1
        new = {name: changed(asked[name], steps[name]["changes"]) for name in MEMBERS}
        runtime = steps[MEMBERS[0]]["runtime"] or "3.12"
        return refusal(index, new, int(runtime.split(".")[1]))
    if members[2]:
        counts["held back"] += 1
        new = {name: [loosened(one) for one in lines] for name, lines in asked.items()}
        works = [minor for minor in MINORS if refusal(index, new, minor) is None]
        return f"it is not held back on Python 3.{works}" if works else None
    counts["not certain" if members[1] else "not affected"] += 1
    return None


PARTS = ("notCertain", "heldBack", "notAffected")


def main() -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--worlds", type=int, default=30)
    parser.add_argument("--seed", type=int, default=0)
    options = parser.parse_args()
    counts: Counter[str] = Counter()
    wrong = 0
    index = Index()
    threading.Thread(target=index.serve_forever, daemon=True).start()
    try:
        for seed in range(options.seed, options.seed + options.worlds):
            rng = random.Random(seed)  # noqa: S311 (repeatable, not secret)
            index.packages = without_upper_limits(externals(rng))
            asked = {name: needs(rng) for name in MEMBERS}
            with tempfile.TemporaryDirectory() as directory:
                place = Path(directory).resolve()
                write(place / "work", asked, ">=3.12")
                git(place / "work", "init", "-q", "-b", "main")
                git(place / "work", "add", ".")
                git(place / "work", "commit", "-q", "-m", "members")
                known = Known("today")
                known.packages["python"] = packages_of(index)
                save(known, place / "data.json")
                data = str(place / "data.json")
                options_ = [str(place / "work"), "--data", data, "--to", f"frame*:{WISH}"]
                said = judge(index, asked, make_plan(place, options_), counts)
            if said:
                wrong += 1
                print(f"world {seed}: {said}", flush=True)
    finally:
        index.shutdown()
        index.server_close()
    print(options.worlds, "worlds", dict(counts), wrong, "wrong")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
