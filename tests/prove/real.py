"""Follows a plan for clones of real Composer repositories, with the packages of Packagist."""

import argparse
import json
import re
import sys
import tempfile
from pathlib import Path

from tests.prove.follow import Json, copied, make_plan, quiet

SETTINGS = {"COMPOSER_ALLOW_SUPERUSER": "1"}
UPDATE = "update --dry-run --no-scripts --no-plugins --no-audit --no-interaction --no-ansi"


def published(values: Json, version: str) -> Json:
    parts = ("name", "type", "require", "conflict", "replace", "provide", "autoload")
    return {part: values[part] for part in parts if part in values} | {
        "version": version,
        "dist": {"type": "zip", "url": "https://example.invalid/none.zip"},
    }


def edited(values: Json, changes: list[Json]) -> Json:
    new = copied(values)
    for change in changes:
        if change["kind"] == "platform":
            new["config"]["platform"][change["package"]] = change["to"]
            continue
        part = new["require-dev" if change["kind"] == "development" else "require"]
        name = next(one for one in part if one.lower() == change["package"])
        part[name] = change["to"]
    return new


def install(values: Json, released: list[Json], step: Json, targets: dict[str, str]) -> str | None:
    """What Composer says when it cannot install this, with the wished versions only."""
    new = copied(values)
    new["repositories"] = [{"type": "package", "package": one} for one in released]
    new.setdefault("config", {})["platform"] = {"php": f"{step['runtime']}.99"}
    new["config"].pop("allow-plugins", None)
    options = [f"--with={name}:{version}" for name, version in targets.items()]
    with tempfile.TemporaryDirectory() as directory:
        place = Path(directory)
        (place / "composer.json").write_text(json.dumps(new))
        version = step["rootVersion"] or "99.0.0"
        result = quiet(
            ["composer", *UPDATE.split(), "--ignore-platform-req=ext-*", *options],
            place,
            SETTINGS | {"COMPOSER_ROOT_VERSION": version},
        )
    return result.stdout + result.stderr if result.returncode else None


def loosened(values: Json, targets: set[str], wish: str) -> Json:
    """Any later version of everything, with the wish for the packages that it is about."""
    new = copied(values)
    for part in ("require", "require-dev"):
        for name, constraint in new.get(part, {}).items():
            if name.lower() in targets:
                new[part][name] = wish
            elif "/" in name and (lowest := re.search(r"\d+(\.\d+)*", constraint)):
                new[part][name] = f">={lowest[0]}"
    return new


def main() -> int:
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("directory", type=Path)
    parser.add_argument("data", type=Path)
    parser.add_argument("wish")
    options = parser.parse_args()
    place = options.directory.resolve()
    arguments = [str(place), "--data", str(options.data.resolve()), "--to", options.wish]
    plan = make_plan(place, [*arguments, "--only", "composer"])
    wish = options.wish.split(":", 1)[1]
    released: list[Json] = []
    wrong = 0
    for wave in plan["waves"]:
        steps = {
            one["repository"]: edited(
                json.loads((Path(one["path"]) / "composer.json").read_text()), one["changes"]
            )
            for one in wave["repositories"]
        }
        fresh = [
            published(steps[one["repository"]], one["release"])
            for one in wave["repositories"]
            if one["release"]
        ]
        for one in wave["repositories"]:
            name = one["repository"]
            group = [other for other in fresh if other["name"] in one["togetherWith"]]
            targets = {
                target: wish
                for target in plan["targets"]
                if target in one["versions"] and re.fullmatch(r"[^/]+/[^/]+", target)
            }
            said = install(steps[name], released + group, one, targets)
            wrong += said is not None
            print(f"wave {wave['wave']} {name}: {'refused' if said else 'installs'}", flush=True)
            if said:
                print(said[:3000])
        released += fresh
    for one in plan["heldBack"]:
        reasons = [f"{why['package']} {why['version']}" for why in one["reasons"]]
        print(f"held back {one['repository']}: {', '.join(reasons)} {one['waitsFor']}")
        values = json.loads((Path(one["path"]) / "composer.json").read_text())
        for php in ("8.2", "8.4", "8.6"):
            said = install(
                loosened(values, set(plan["targets"]), wish),
                released,
                {"runtime": php, "rootVersion": None},
                {target: wish for target in plan["targets"] if "/" in target},
            )
            wrong += said is None
            print(f"  on PHP {php}: {'refused' if said else 'INSTALLS'}", flush=True)
    print(f"{len(plan['notCertain'])} not certain, {wrong} wrong")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
