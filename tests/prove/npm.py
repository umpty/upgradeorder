"""Follows random plans with the real npm, against a registry on this machine."""

import base64
import hashlib
import json
import os
import random
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import islice, product
from pathlib import Path
from typing import override

from tests.prove.follow import Json, Published, copied, git, main, quiet

from upgradeorder.known import Known, save
from upgradeorder.model import Package
from upgradeorder.read.npm import release
from upgradeorder.rules.npm import NpmRules

FRAME = ["frame", "@frame/dom"]
OTHERS = ["table", "chart", "form", "@other/icons", "@other/hooks"]
LOCALS = ["@acme/ui", "@acme/form", "@acme/shop", "@acme/icons", "@acme/site", "@acme/admin"]
WISH = "^3.0.0"
RULES = NpmRules()
MOST = 150


class Registry(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Answers)
        self.packages: dict[str, dict[str, Json]] = {}


class Answers(BaseHTTPRequestHandler):
    server: Registry

    def do_GET(self) -> None:
        name = self.path.lstrip("/").replace("%2f", "/")
        versions = self.server.packages.get(name)
        content = b"{}"
        if versions:
            newest = RULES.ordered(versions)[-1]
            described = {
                number: values
                | {
                    "name": name,
                    "version": number,
                    "dist": distribution(name, number),
                }
                for number, values in versions.items()
            }
            content = json.dumps(
                {"name": name, "dist-tags": {"latest": newest}, "versions": described}
            ).encode()
        self.send_response(200 if versions else 404)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    @override
    def log_message(self, format: str, *args: object) -> None:
        pass


def distribution(name: str, version: str) -> Json:
    """npm takes two packages for the same when their checksums are."""
    digest = hashlib.sha512(f"{name}@{version}".encode()).digest()
    integrity = f"sha512-{base64.b64encode(digest).decode()}"
    return {"tarball": f"http://127.0.0.1/{name}/{version}.tgz", "integrity": integrity}


def caret(rng: random.Random, majors: list[int]) -> str:
    major = rng.choice(majors)
    return rng.choice(
        [f"^{major}.0.0", f"^{major}.0.0", f"^{major}.1.0", f"~{major}.0.0", f"{major}.x"]
    )


def frame_range(rng: random.Random, newest: int) -> str:
    return rng.choice([f"^2.0.0 || ^{newest}.0.0", f"^{newest}.0.0", f">=2 <{newest + 1}"])


def externals(rng: random.Random) -> dict[str, dict[str, Json]]:
    found: dict[str, dict[str, Json]] = {"frame": {}, "@frame/dom": {}}
    for major in (2, 3):
        for minor in (0, 1):
            found["frame"][f"{major}.{minor}.0"] = {}
            found["@frame/dom"][f"{major}.{minor}.0"] = {
                "peerDependencies": {"frame": f"^{major}.{minor}.0"}
            }
    for name in OTHERS:
        found[name] = {}
        for major in range(1, rng.randint(2, 4)):
            for minor in range(rng.randint(1, 3)):
                values: Json = {}
                if rng.random() < 0.75:
                    newest = 2 if rng.random() < (0.6 if major == 1 else 0.15) else 3
                    values["peerDependencies"] = {"frame": frame_range(rng, newest)}
                    if rng.random() < 0.2:
                        values["peerDependencies"]["@frame/dom"] = frame_range(rng, newest)
                    if rng.random() < 0.2:
                        values["peerDependenciesMeta"] = {"frame": {"optional": True}}
                elif rng.random() < 0.3:
                    values["dependencies"] = {"frame": rng.choice(["^2.0.0", "^3.0.0"])}
                if rng.random() < 0.35:
                    other = rng.choice([one for one in OTHERS if one != name])
                    part = "peerDependencies" if rng.random() < 0.3 else "dependencies"
                    values.setdefault(part, {})[other] = caret(rng, [1, 1, 2])
                found[name][f"{major}.{minor}.0"] = values
    return found


def local(rng: random.Random, name: str) -> Json:
    values: Json = {"name": name, "dependencies": {}, "devDependencies": {}, "peerDependencies": {}}
    if rng.random() < 0.75:
        part = rng.choice(["dependencies", "peerDependencies"])
        values[part]["frame"] = rng.choice(["^2.0.0", "^2.0.0", "^2.0.0 || ^3.0.0", ">=2"])
        if rng.random() < 0.4:
            values[part]["@frame/dom"] = "^2.0.0"
    for other in rng.sample(OTHERS, rng.randint(0, 2)):
        values[rng.choice(["dependencies", "dependencies", "devDependencies"])][other] = caret(
            rng, [1, 1, 2]
        )
    for other in rng.sample([one for one in LOCALS if one != name], rng.choice([0, 1, 1, 2])):
        part = "devDependencies" if rng.random() < 0.2 else "dependencies"
        values[part][other] = rng.choice(["^1.0.0", "^1.0.0", "~1.0.0", "~1.1.0", "^1.1.0", "*"])
    return values


RANGES = ["^{0}.0.0", "~{0}.0.0", ">={0}.0.0", "{0}.x", "^{0}.0.0 || ^{1}.0.0"]


def loose(rng: random.Random, majors: tuple[int, ...]) -> str:
    major = rng.choice(majors)
    return rng.choice(RANGES).format(major, major + 1)


def tangled(rng: random.Random) -> dict[str, dict[str, Json]]:
    """Few packages that ask for each other in every way, with peers that contradict each other."""
    found: dict[str, dict[str, Json]] = {"frame": copied(MAJORS)}
    for name in OTHERS[: rng.randint(2, 4)]:
        found[name] = {}
        for major in range(1, rng.randint(2, 4)):
            values: Json = {}
            for other in ("frame", *(one for one in found if one not in {"frame", name})):
                if rng.random() < (0.85 if other == "frame" else 0.4):
                    is_peer = rng.random() < 0.75
                    part = "peerDependencies" if is_peer else "dependencies"
                    majors = (2, 2, 3) if other == "frame" else (1, 1, 2)
                    values.setdefault(part, {})[other] = loose(rng, majors)
                    if is_peer and rng.random() < 0.4:
                        values.setdefault("peerDependenciesMeta", {})[other] = {"optional": True}
            found[name][f"{major}.0.0"] = values
    return found


def tangled_local(rng: random.Random, name: str, others: list[str]) -> Json:
    values: Json = {"name": name, "dependencies": {}, "devDependencies": {}, "peerDependencies": {}}
    if rng.random() < 0.6:
        part = rng.choice(["dependencies", "dependencies", "peerDependencies"])
        values[part]["frame"] = rng.choice(["^2.0.0", "^2.0.0", "2.x", ">=2.0.0"])
    for other in rng.sample(others, rng.randint(0, min(3, len(others)))):
        part = "devDependencies" if rng.random() < 0.2 else "dependencies"
        values[part][other] = loose(rng, (1, 1, 2))
    for other in rng.sample([one for one in LOCALS if one != name], rng.choice([0, 1, 2, 3])):
        part = "devDependencies" if rng.random() < 0.2 else "dependencies"
        values[part][other] = rng.choice(["^1.0.0", "1.x", ">=1.0.0"])
    return values


def write(directory: Path, values: Json) -> None:
    text = {key: value for key, value in values.items() if value != {}}
    (directory / "package.json").write_text(json.dumps(text, indent=2))


def peers(**names: str) -> Json:
    return {"peerDependencies": names}


def partly(*optional: str, **names: str) -> Json:
    return peers(**names) | {
        "peerDependenciesMeta": {name: {"optional": True} for name in optional}
    }


def needs(**names: str) -> Json:
    return {"dependencies": names}


MAJORS: dict[str, Json] = {"2.0.0": {}, "2.1.0": {}, "3.0.0": {}, "3.1.0": {}}
OLD, NEW = peers(frame="^2.0.0"), peers(frame="^3.0.0")
MAYBE_OLD, MAYBE_NEW = partly("frame", frame="^2.0.0"), partly("frame", frame="^3.0.0")
CASES: list[tuple[dict[str, dict[str, Json]], dict[str, str]]] = [
    ({"two": {"1.0.0": needs(frame="~2.0.0", c="~1.0.0")}, "c": {"1.0.0": OLD}}, {"two": "*"}),
    (
        {
            "icons": {"2.0.0": MAYBE_NEW},
            "hooks": {"1.0.0": MAYBE_OLD},
            "two": {"1.0.0": needs(frame="^2.0.0")},
        },
        {"icons": "*", "hooks": "*", "two": "*"},
    ),
    (
        {"icons": {"2.0.0": MAYBE_NEW}, "ui": {"1.0.0": needs(frame="^2.0.0", icons="*")}},
        {"ui": "*"},
    ),
    ({"icons": {"2.0.0": NEW}, "ui": {"1.0.0": needs(frame="^2.0.0", icons="*")}}, {"ui": "*"}),
    (
        {
            "icons": {"1.0.0": {}, "2.0.0": peers(chart="^1.0.0")},
            "chart": {"1.0.0": {}, "1.2.0": peers(icons="^1.0.0")},
            "form": {"1.0.0": needs(icons="~2.0.0")},
        },
        {"chart": "1.0.0", "form": "*"},
    ),
    (
        {
            "chart": {"1.0.0": {}, "1.2.0": MAYBE_OLD},
            "table": {"1.0.0": peers(chart="^1.0.0")},
            "hooks": {"1.0.0": peers(frame=">=2") | needs(table="*")},
        },
        {"chart": "~1.0.0", "hooks": "*"},
    ),
    (
        {
            "icons": {"1.0.0": NEW, "2.0.0": {}},
            "table": {"1.0.0": OLD},
            "site": {"1.0.0": needs(frame=">=2", icons="^1.0.0", table="*")},
        },
        {"icons": "^2.0.0", "site": "*"},
    ),
    (
        {
            "b": {"1.0.0": OLD},
            "d": {"3.0.0": MAYBE_NEW},
            "r0": {"1.0.0": needs(frame=">=2.0.0", b="^1.0.0", d=">=1.0.0")},
        },
        {"r0": "^1.0.0"},
    ),
]


def family() -> tuple[dict[str, dict[str, Json]], dict[str, Json]]:
    """A family of packages with peers that go round, in which npm stopped at a ready step."""
    others: dict[str, dict[str, Json]] = {
        "a": {"1.0.0": peers(frame=">=2.0.0"), "2.0.0": NEW},
        "b": {
            "1.0.0": needs(frame=">=2.0.0") | peers(a=">=2.0.0"),
            "2.0.0": needs(frame="~3.0.0") | partly("a", a="~1.0.0"),
            "3.0.0": NEW,
        },
        "c": {
            "1.0.0": peers(frame=">=2.0.0", b="^2.0.0"),
            "2.0.0": partly("frame", frame="^2.0.0", b="~1.0.0"),
            "3.0.0": MAYBE_OLD,
        },
        "d": {"1.0.0": partly("frame", frame="2.x", b="^1.0.0"), "2.0.0": peers(frame="~2.0.0")},
    }
    files = {
        "@acme/r0": needs(frame=">=2.0.0"),
        "@acme/r1": needs(a="^1.0.0") | {"devDependencies": {"b": "~1.0.0"}},
        "@acme/r2": {"devDependencies": {"@acme/r0": "^1.0.0"}},
        "@acme/r5": {"dependencies": {"d": ">=1.0.0", "c": "^0.0.0 || ^1.0.0"}},
        "@acme/r6": {"dependencies": {"c": "^1.0.0", "b": "^1.0.0"}},
    }
    files["@acme/r1"]["dependencies"]["@acme/r6"] = "1.x"
    files["@acme/r5"]["dependencies"]["@acme/r1"] = "^1.0.0"
    files["@acme/r6"]["dependencies"] |= {
        "@acme/r1": "1.x",
        "@acme/r2": ">=1.0.0",
        "@acme/r5": "1.x",
    }
    return others, files


class NpmWorld:
    def __init__(self, seed: int, directory: Path) -> None:
        self.runtimes = [""]
        self.wished = dict.fromkeys(FRAME, WISH)
        rng = random.Random(seed)  # noqa: S311 (repeatable, not secret)
        self.directory = directory
        self.registry = Registry()
        threading.Thread(target=self.registry.serve_forever, daemon=True).start()
        is_tangled = seed % 2 == 1
        self.packages = tangled(rng) if is_tangled else externals(rng)
        self.files: dict[str, Json] = {}
        self.published: Published = {}
        if seed == -len(CASES) - 1:
            others, files = family()
            self.packages = {"frame": MAJORS, **others}
            for name, content in files.items():
                empty: Json = {"dependencies": {}, "devDependencies": {}, "peerDependencies": {}}
                self.files[name] = {"name": name} | empty | content
                self.published[name] = {"1.0.0": self.files[name]}
            return
        if seed < 0:
            others, asked = CASES[seed]
            self.packages = {"frame": MAJORS, **others}
            values: Json = {"name": "@acme/shop", "devDependencies": {}, "peerDependencies": {}}
            self.files["@acme/shop"] = values | needs(frame="^2.0.0", **asked)
            self.published["@acme/shop"] = {}
            return
        names = LOCALS[: rng.randint(3, len(LOCALS))]
        for name in names:
            strangers = [one for one in self.packages if one != "frame"]
            values = tangled_local(rng, name, strangers) if is_tangled else local(rng, name)
            for part in ("dependencies", "devDependencies"):
                for other in LOCALS:
                    stranger = other not in names or (other > name and rng.random() < 0.3)
                    if stranger:
                        values[part].pop(other, None)
            self.files[name] = values
            old = copied(values)
            if rng.random() < 0.3 and "frame" in old["dependencies"]:
                old["dependencies"]["frame"] = "^2.0.0"
            versions = ["1.0.0", "1.1.0"][: rng.randint(1, 2)]
            self.published[name] = {
                version: values if version == "1.1.0" and rng.random() < 0.5 else old
                for version in versions
            }

    def close(self) -> None:
        self.registry.shutdown()
        self.registry.server_close()

    def write(self) -> list[str]:
        for name, values in self.files.items():
            place = self.directory / "work" / name.split("/")[1]
            place.mkdir(parents=True)
            git(place, "init", "-q", "-b", "main")
            for version, old in self.published[name].items():
                write(place, old | {"version": version})
                git(place, "add", ".")
                git(place, "commit", "-q", "-m", version)
                git(place, "tag", f"v{version}")
            write(place, values)
        known = Known("today")
        known.packages["npm"] = {
            name: Package(
                name,
                {version: release(values, version) for version, values in versions.items()},
                latest=RULES.ordered(versions)[-1],
            )
            for name, versions in self.packages.items()
        }
        data = self.directory / "data.json"
        save(known, data)
        wish = f"*frame*:{WISH}"
        return [str(self.directory / "work"), "--data", str(data), "--to", wish]

    def surprise(self, _name: str, values: Json, _released: Published, step: Json) -> str | None:
        """With the wider range of the plan npm can take another version than the wished one."""
        asked = copied(values)
        for held in step["holds"]:
            part = next((one for one in PARTS if held["package"] in asked[one]), "devDependencies")
            asked[part][held["package"]] = held["at"]
        told = {(one["package"], one["at"]) for one in step["canStayBehind"]}
        if said := self.install(asked):
            return None if told else f"with its own range npm says {said}"
        content = json.loads((self.directory / "try" / "package-lock.json").read_text())
        for name in FRAME:
            taken = content["packages"].get(f"node_modules/{name}", {}).get("version")
            is_wished = not taken or RULES.allows(WISH, taken)
            if name in step["versions"] and not is_wished and (name, taken) not in told:
                return f"npm quietly takes {name} {taken}"
        return None

    def refusal(self, _name: str, values: Json, released: Published, step: Json) -> str | None:
        self.registry.packages = {}
        for source in (self.packages, self.published, released):
            for package, versions in source.items():
                visible = {
                    number: {
                        part: one for part, one in content.items() if part != "devDependencies"
                    }
                    for number, content in versions.items()
                }
                self.registry.packages.setdefault(package, {}).update(visible)
        asked = copied(values)
        wished = set(FRAME) & step["versions"].keys()
        for held in step.get("holds", []):
            wished.discard(held["package"])
            part = next(
                (one for one in PARTS if held["package"] in asked.get(one, {})), "devDependencies"
            )
            asked.setdefault(part, {})[held["package"]] = held["at"]
        for one in wished:
            for part in PARTS:
                constraint = asked[part].get(one, WISH)
                if not any(RULES.allows(constraint, version) for version in ("3.0.0", "3.1.0")):
                    return f"{one} {constraint} shuts the wish out"
            part = next((part for part in PARTS if one in asked[part]), "devDependencies")
            asked[part][one] = WISH
        return self.install(asked)

    def install(self, asked: Json) -> str | None:
        place = self.directory / "try"
        place.mkdir(exist_ok=True)
        (place / "package-lock.json").unlink(missing_ok=True)
        write(place, asked)
        address = f"http://127.0.0.1:{self.registry.server_port}/"
        result = quiet(
            [
                NPM,
                *INSTALL.split(),
                "--registry",
                address,
                "--cache",
                str(self.directory / "cache"),
            ],
            place,
            {"npm_config_userconfig": str(place / "none"), "npm_config_update_notifier": "false"},
        )
        if result.returncode:
            return result.stdout + result.stderr
        # npm can say that it is done and leave out what did not fit.
        listed = quiet([NPM, "ls", "--all", "--package-lock-only"], place)
        return listed.stdout + listed.stderr if listed.returncode else None

    def possible(self, name: str, released: Published) -> Iterator[Json]:
        """npm does not search, so every combination of direct dependencies is tried."""
        values = self.files[name]
        choices = []
        for part in PARTS:
            for other, constraint in values[part].items():
                if other in FRAME:
                    continue
                known = {**self.packages.get(other, {}), **self.published.get(other, {})}
                versions = RULES.ordered([*known, *released.get(other, {})])
                fitting = [
                    place for place, one in enumerate(versions) if RULES.allows(constraint, one)
                ]
                later = versions[max(fitting) + 1 :] if fitting else []
                allowed = [versions[place] for place in fitting] + later
                choices.append([(part, other, version) for version in reversed(allowed)])
        for combination in islice(product(*choices), MOST):
            new = copied(values)
            for part in PARTS:
                for frame in new[part].keys() & set(FRAME):
                    new[part][frame] = WISH
            for part, other, version in combination:
                new[part][other] = version
            yield new

    def edited(self, values: Json, changes: list[Json]) -> Json:
        new = copied(values)
        for change in changes:
            part = SECTION[change["kind"]]
            if new[part][change["package"]] != change["from"]:
                raise SystemExit(f"the plan changes something that is not there: {change}")
            new[part][change["package"]] = change["to"]
        return new


NPM = os.environ.get("PROVE_NPM", "npm")
INSTALL = (
    "install --package-lock-only --ignore-scripts --strict-peer-deps"
    " --no-audit --no-fund --loglevel=error"
)
PARTS = ("dependencies", "devDependencies", "peerDependencies")
SECTION = {"require": "dependencies", "development": "devDependencies", "peer": "peerDependencies"}

if __name__ == "__main__":
    sys.exit(main(NpmWorld, len(CASES) + 1))
