"""Follows random plans with the real uv, against an index on this machine."""

import json
import random
import sys
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import override

from tests.prove.follow import Json, Published, copied, git, main, quiet

from upgradeorder.known import Known, save
from upgradeorder.model import Package
from upgradeorder.read.python import release

FRAME = ["frame", "frame-rest"]
OTHERS = ["tables", "charts", "forms", "tasks", "cache"]
LOCALS = ["acme-log", "acme-user", "acme-auth", "acme-shop", "acme-api", "acme-site"]
PYTHONS = [f"3.{minor}.99" for minor in range(9, 16)]
WISH = ">=3.0,<4"
OPERATORS = (">=2.0,<3", ">=2.0,<3.0", "~=2.0", ">=2.1,<3", "==2.*", ">=2.0", ">=2.0,<4")


class Index(ThreadingHTTPServer):
    """Serves names, versions and metadata. uv needs no more to find a solution."""

    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Answers)
        self.packages: Published = {}


class Answers(BaseHTTPRequestHandler):
    server: Index

    def do_GET(self) -> None:
        parts = self.path.strip("/").split("/")
        kind = "application/vnd.pypi.simple.v1+json"
        content = None
        if parts[0] == "simple" and parts[1] in self.server.packages:
            content = json.dumps(listing(parts[1], self.server.packages[parts[1]])).encode()
        elif parts[0] == "files":
            name, version = parts[1], parts[2]
            content = metadata(name, version, self.server.packages[name][version]).encode()
            kind = "text/plain"
        self.send_response(404 if content is None else 200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(content or b"")))
        self.end_headers()
        self.wfile.write(content or b"")

    @override
    def log_message(self, format: str, *args: object) -> None:
        pass


def listing(name: str, versions: dict[str, Json]) -> Json:
    files = []
    for version, values in versions.items():
        file = f"{name.replace('-', '_')}-{version}-py3-none-any.whl"
        described = {"filename": file, "url": f"/files/{name}/{version}/{file}", "hashes": {}}
        python = values.get("requires-python")
        files.append(described | {"requires-python": python, "core-metadata": True})
    meta = {"api-version": "1.1"}
    return {"meta": meta, "name": name, "versions": list(versions), "files": files}


def metadata(name: str, version: str, values: Json) -> str:
    lines = ["Metadata-Version: 2.1", f"Name: {name}", f"Version: {version}"]
    if python := values.get("requires-python"):
        lines.append(f"Requires-Python: {python}")
    lines += [f"Requires-Dist: {one}" for one in wheel_needs(values)]
    lines += [f"Provides-Extra: {extra}" for extra in values.get("extras", {})]
    return "\n".join(lines) + "\n"


def wheel_needs(values: Json) -> list[str]:
    needs = list(values.get("dependencies", []))
    for extra, more in values.get("extras", {}).items():
        needs += [f'{one} ; extra == "{extra}"' for one in more]
    return needs


def range_for(rng: random.Random, newest: int) -> str:
    return rng.choice([f">=2.0,<{newest + 1}", f">={newest}.0,<{newest + 1}", f"~={newest}.0"])


def externals(rng: random.Random) -> Published:
    found: Published = {"frame": {}, "frame-rest": {}}
    for major in (2, 3):
        for minor in (0, 1):
            python = f">=3.{major * 2 + 4 + rng.choice([-1, 0, 0, 1])}"
            found["frame"][f"{major}.{minor}.0"] = {"requires-python": python}
            needs = [f"frame{rng.choice([f'>={major}.0,<{major + 1}', f'>={major}.0'])}"]
            found["frame-rest"][f"{major}.{minor}.0"] = {"dependencies": needs}
    for name in OTHERS:
        found[name] = {}
        for major in range(1, rng.randint(2, 4)):
            for minor in range(rng.randint(1, 3)):
                values: Json = {"dependencies": []}
                newest = 2 if rng.random() < (0.6 if major == 1 else 0.15) else 3
                if rng.random() < 0.75:
                    marker = rng.choice(
                        [""] * 4 + [' ; python_version < "3.11"', ' ; sys_platform == "win32"']
                    )
                    values["dependencies"].append(
                        f"{rng.choice(FRAME)}{range_for(rng, newest)}{marker}"
                    )
                if rng.random() < 0.3:
                    other = rng.choice([one for one in OTHERS if one != name])
                    values["dependencies"].append(f"{other}>={rng.choice([1, 1, 2])}.0")
                if rng.random() < 0.3:
                    values["extras"] = {"fast": [f"frame{range_for(rng, newest)}"]}
                if rng.random() < 0.15:
                    values["requires-python"] = rng.choice([">=3.10", "<3.13", ">=3.9,<3.12"])
                trial = "rc1" if rng.random() < 0.08 else ""
                found[name][f"{major}.{minor}.0{trial}"] = values
    return found


def local(rng: random.Random, name: str, names: list[str]) -> Json:
    needs: list[str] = []
    tools: list[str] = []
    if rng.random() < 0.7:
        needs.append(f"{rng.choice(FRAME)}{rng.choice(OPERATORS)}")
    for other in rng.sample(OTHERS, rng.randint(0, 2)):
        extra = "[fast]" if rng.random() < 0.3 else ""
        needs.append(f"{other}{extra}{rng.choice(['>=1.0,<2', '~=1.0', '>=1.0', '>=2.0,<3'])}")
    for other in rng.sample([one for one in LOCALS if one != name], rng.choice([0, 1, 1, 2])):
        if other in names and not (other > name and rng.random() < 0.3):
            part = tools if rng.random() < 0.2 else needs
            part.append(f"{other}{rng.choice(['>=1.0,<2', '>=1.0,<2', '~=1.0.0', '>=1.1', ''])}")
    values: Json = {"dependencies": needs, "tools": tools}
    if rng.random() < 0.3:
        values["requires-python"] = rng.choice([">=3.9", ">=3.10,<3.13", ">=3.11"])
    return values


def write(directory: Path, name: str, values: Json) -> None:
    lines = ["[project]", f"name = {json.dumps(name)}", 'dynamic = ["version"]']
    if python := values.get("requires-python"):
        lines.append(f"requires-python = {json.dumps(python)}")
    lines.append(f"dependencies = {json.dumps(values['dependencies'])}")
    lines += ["[dependency-groups]", f"dev = {json.dumps(values['tools'])}"]
    (directory / "pyproject.toml").write_text("\n".join(lines) + "\n")


class PythonWorld:
    def __init__(self, seed: int, directory: Path) -> None:
        rng = random.Random(seed)  # noqa: S311 (repeatable, not secret)
        self.runtimes = PYTHONS
        self.wished = dict.fromkeys(FRAME, WISH)
        self.directory = directory
        self.index = Index()
        threading.Thread(target=self.index.serve_forever, daemon=True).start()
        self.packages = externals(rng)
        self.files: dict[str, Json] = {}
        self.published: Published = {}
        names = LOCALS[: rng.randint(3, len(LOCALS))]
        for name in names:
            values = local(rng, name, names)
            self.files[name] = values
            versions = ["1.0.0", "1.1.0"][: rng.randint(1, 2)]
            self.published[name] = dict.fromkeys(versions, values)

    def surprise(self, _name: str, _values: Json, _released: Published, _step: Json) -> None:
        """The wish is given to uv as a limit, as the README tells to do."""

    def close(self) -> None:
        self.index.shutdown()
        self.index.server_close()

    def write(self) -> list[str]:
        for name, values in self.files.items():
            place = self.directory / "work" / name
            place.mkdir(parents=True)
            git(place, "init", "-q", "-b", "main")
            for version, old in self.published[name].items():
                write(place, name, old)
                git(place, "add", ".")
                git(place, "commit", "-q", "--allow-empty", "-m", version)
                git(place, "tag", f"v{version}")
            write(place, name, values)
        known = Known("today")
        known.packages["python"] = {
            name: Package(
                name,
                {
                    version: release(
                        {
                            "requires_python": values.get("requires-python"),
                            "requires_dist": wheel_needs(values),
                        },
                        version,
                    )
                    for version, values in versions.items()
                },
            )
            for name, versions in self.packages.items()
        }
        data = self.directory / "data.json"
        save(known, data)
        return [str(self.directory / "work"), "--data", str(data), "--to", f"frame*:{WISH}"]

    def refusal(self, name: str, values: Json, released: Published, step: Json) -> str | None:
        wanted = step["runtime"] or PYTHONS[-1]
        runtime = next((one for one in PYTHONS if one.startswith(f"{wanted}.")), wanted)
        packages: Published = {}
        for source in (self.packages, self.published, released):
            for package, versions in source.items():
                packages.setdefault(package, {}).update(versions)
        packages[name] = {step.get("release") or "1.2.0": values}
        self.index.packages = packages
        asked = self.directory / "asked.in"
        asked.write_text("\n".join([name, *values["dependencies"], *values["tools"]]) + "\n")
        limits = self.directory / "limits.txt"
        limits.write_text("\n".join(f"{one}{WISH}" for one in FRAME) + "\n")
        result = quiet(
            [
                *("uv", *COMPILE.split(), "--python-version", runtime),
                *("--index-url", f"http://127.0.0.1:{self.index.server_port}/simple"),
                *("--constraints", str(limits), str(asked)),
            ],
            self.directory,
        )
        return result.stderr if result.returncode else None

    def possible(self, name: str, _released: Published) -> Iterator[Json]:
        new = copied(self.files[name])
        new.pop("requires-python", None)
        for part in ("dependencies", "tools"):
            new[part] = [loosened(one) for one in new[part]]
        yield new

    def edited(self, values: Json, changes: list[Json]) -> Json:
        new = copied(values)
        for change in changes:
            if change["package"] == "python":
                new["requires-python"] = change["to"]
                continue
            part = "tools" if change["kind"] == "development" else "dependencies"
            places = [
                place
                for place, one in enumerate(new[part])
                if (split(one)[0].split("[")[0], split(one)[1])
                == (change["package"], change["from"])
            ]
            if not places:
                raise SystemExit(f"the plan changes something that is not there: {change}")
            for place in places:
                new[part][place] = f"{split(new[part][place])[0]}{change['to']}"
        return new


def split(line: str) -> tuple[str, str]:
    """The name and the constraint, sorted in the way in which the plan writes it."""
    end = next((place for place, sign in enumerate(line) if sign in "<>=~!"), len(line))
    return line[:end], ",".join(sorted(line[end:].split(","))) if line[end:] else ""


def loosened(line: str) -> str:
    """Every version from the oldest that is allowed today."""
    name, constraint = split(line)
    parts = [one for one in constraint.split(",") if one]
    lowest = next((one for one in parts if one[:2] in {">=", "~=", "=="}), "")
    return f"{name}>={lowest[2:].removesuffix('.*')}" if lowest else name


COMPILE = "pip compile --no-config --no-build --no-cache --no-header --quiet"

if __name__ == "__main__":
    sys.exit(main(PythonWorld))
