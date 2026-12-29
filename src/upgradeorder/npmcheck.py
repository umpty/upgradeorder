"""Plays a plan with the npm of the user, against a registry of its own on this machine.

The registry only serves what the program knows: the packages that were fetched, the releases of
the repositories that were read, and the releases of the plan as far as the step has come. Nothing
is published, no script runs, only a lock file is made in a temporary directory, and no repository
of the user is touched.
"""

import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import threading
from collections.abc import Iterable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING, Self, override

from upgradeorder.clean import clean
from upgradeorder.model import BESIDE, Kind, Release, Requirement
from upgradeorder.rules.npm import NpmRules

if TYPE_CHECKING:
    from upgradeorder.attempt import Possible
    from upgradeorder.plan import Planner

ENVIRONMENT = "UPGRADEORDER_NPM"
TIME_LIMIT = 90
JOBS = min(8, os.cpu_count() or 2)
INSTALL = [
    "install",
    "--package-lock-only",
    "--ignore-scripts",
    "--strict-peer-deps",
    "--no-audit",
    "--no-fund",
    "--loglevel=error",
]
RULES = NpmRules()
SHOWN = 300
Json = dict[str, object]


class NotCheckedError(Exception):
    """The order cannot be checked with npm, and the reason."""


def find_npm() -> str:
    """The npm to play with, or the reason that there is none."""
    wanted = os.environ.get(ENVIRONMENT) or "npm"
    found = shutil.which(wanted)
    if found is None:
        raise NotCheckedError("npm is not on this machine")
    try:
        done = subprocess.run(
            [found, "--version"], capture_output=True, timeout=30, check=False, text=True
        )
    except (OSError, subprocess.SubprocessError) as error:
        raise NotCheckedError(f"npm cannot be started: {type(error).__name__}") from error
    if done.returncode:
        raise NotCheckedError("npm does not answer to --version")
    return found


def manifest_of(release: Release) -> Json:
    """What a registry says about a version."""
    found: dict[str, dict[str, str]] = {"dependencies": {}, "peerDependencies": {}}
    optional: dict[str, dict[str, bool]] = {}
    engines: dict[str, str] = {}
    for one in release.requirements:
        constraint = "*" if one.constraint == BESIDE else one.constraint
        name = one.condition or one.name
        if one.condition:
            constraint = f"npm:{one.name}@{constraint}"
        if one.kind == Kind.PEER:
            found["peerDependencies"][name] = constraint
            if one.optional:
                optional[name] = {"optional": True}
        elif one.kind == Kind.ENGINE:
            engines[one.name] = constraint
        elif one.kind == Kind.NEEDS:
            found["dependencies"][name] = constraint
    result: Json = {**found}
    if optional:
        result["peerDependenciesMeta"] = optional
    if engines:
        result["engines"] = engines
    return result


def distribution(name: str, version: str) -> Json:
    """npm takes two packages for the same when their checksums are."""
    digest = hashlib.sha512(f"{name}@{version}".encode()).digest()
    integrity = f"sha512-{base64.b64encode(digest).decode()}"
    return {"tarball": f"http://127.0.0.1/{name}/{version}.tgz", "integrity": integrity}


class Registry(ThreadingHTTPServer):
    """Serves for every stage the releases that are out there at that stage."""

    daemon_threads = True

    def __init__(self, packages: Mapping[str, Mapping[str, Release]], own: Mapping[str, str]):
        super().__init__(("127.0.0.1", 0), Answers)
        self.packages = packages
        self.own = own
        self.stages: dict[str, frozenset[str]] = {}

    def packument(self, stage: str, name: str) -> Json | None:
        released = self.stages.get(stage)
        versions = self.packages.get(name)
        if released is None or not versions:
            return None
        planned = self.own.get(name)
        shown = {
            number: release
            for number, release in versions.items()
            if number != planned or name in released
        }
        if not shown:
            return None
        described = {
            number: manifest_of(release)
            | {"name": name, "version": number, "dist": distribution(name, number)}
            for number, release in shown.items()
        }
        return {
            "name": name,
            "dist-tags": {"latest": RULES.ordered(shown)[-1]},
            "versions": described,
        }


class Answers(BaseHTTPRequestHandler):
    server: Registry

    def do_GET(self) -> None:
        stage, _, name = self.path.lstrip("/").partition("/")
        found = self.server.packument(stage, name.replace("%2f", "/").replace("%2F", "/"))
        content = json.dumps(found).encode() if found else b"{}"
        self.send_response(200 if found else 404)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    @override
    def log_message(self, format: str, *args: object) -> None:
        pass


def file_of(requirements: Iterable[Requirement]) -> Json:
    """The package.json for a repository with what it asks for."""
    parts: dict[str, dict[str, str]] = {
        "dependencies": {},
        "devDependencies": {},
        "peerDependencies": {},
    }
    optional: dict[str, dict[str, bool]] = {}
    for one in requirements:
        name = one.condition or one.name
        constraint = f"npm:{one.name}@{one.constraint}" if one.condition else one.constraint
        if one.kind == Kind.NEEDS:
            parts["dependencies"][name] = constraint
        elif one.kind == Kind.DEVELOPMENT:
            parts["devDependencies"][name] = constraint
        elif one.kind == Kind.PEER:
            parts["peerDependencies"][name] = constraint
            if one.optional:
                optional[name] = {"optional": True}
    return {
        "name": "upgradeorder-check",
        "version": "1.0.0",
        "private": True,
        **{part: values for part, values in parts.items() if values},
        **({"peerDependenciesMeta": optional} if optional else {}),
    }


def reason_of(text: str) -> str:
    """What npm says, in a few words."""
    lines = [
        re.sub(r"^npm (?:error|ERR!) ?", "", line).strip()
        for line in text.splitlines()
        if line.startswith(("npm error", "npm ERR!"))
    ]
    wanted = [line for line in lines if line and not line.startswith(("A complete log", "code "))]
    first = text.strip().splitlines()[:1]
    said = " / ".join(wanted[:4]) or (first[0] if first else "")
    return clean(said)[:SHOWN] or "npm refused"


@dataclass
class Findings:
    """What the check found that the model did not: what stops installing, and which release."""

    later: dict[str, frozenset[str]] = field(default_factory=dict)
    victims: dict[str, frozenset[str]] = field(default_factory=dict)
    stuck: dict[str, str] = field(default_factory=dict)
    held: dict[str, tuple[frozenset[str], str]] = field(default_factory=dict)
    cleared: set[str] = field(default_factory=set)

    @property
    def is_empty(self) -> bool:
        return not (self.later or self.victims or self.stuck or self.held or self.cleared)


type Call = tuple[str, str, frozenset[str]]


class Check:
    """One run of a plan with npm, against one registry."""

    def __init__(self, planner: Planner, npm: str) -> None:
        self.planner = planner
        self.npm = npm
        universe = planner.universe
        packages = {
            name: dict(entry.releases)
            for name, entry in universe.entries.items()
            if name != planner.rules.runtime
        }
        own = {name: planner.numbers[name] for name in planner.repositories}
        self.registry = Registry(packages, own)
        self.directory = Path(tempfile.mkdtemp(prefix="upgradeorder-"))
        self.requirements: dict[str, tuple[Requirement, ...]] = {}
        self.known: dict[Call, str | None] = {}
        self.lock = threading.Lock()

    def __enter__(self) -> Self:
        threading.Thread(target=self.registry.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_: object) -> None:
        self.registry.shutdown()
        self.registry.server_close()
        shutil.rmtree(self.directory, ignore_errors=True)

    def stage(self, released: frozenset[str]) -> str:
        name = hashlib.sha256("\0".join(sorted(released)).encode()).hexdigest()[:16]
        self.registry.stages[name] = released
        return name

    def run_npm(
        self, arguments: list[str], place: Path, stage: str
    ) -> subprocess.CompletedProcess[str]:
        address = f"http://127.0.0.1:{self.registry.server_port}/{stage}/"
        environment = {
            key: value
            for key, value in os.environ.items()
            if not key.lower().startswith(("npm_config_", "http_proxy", "https_proxy", "all_proxy"))
        } | {
            "HOME": str(place),
            "npm_config_userconfig": str(place / "none"),
            "npm_config_globalconfig": str(place / "none-global"),
            "npm_config_update_notifier": "false",
            "NO_PROXY": "127.0.0.1",
            "no_proxy": "127.0.0.1",
        }
        try:
            return subprocess.run(
                [
                    self.npm,
                    *arguments,
                    "--registry",
                    address,
                    "--cache",
                    str(self.directory / "cache"),
                ],
                cwd=place,
                env=environment,
                capture_output=True,
                text=True,
                timeout=TIME_LIMIT,
                check=False,
            )
        except subprocess.TimeoutExpired as error:
            raise NotCheckedError("npm did not finish in time") from error
        except OSError as error:
            raise NotCheckedError(f"npm cannot be run: {type(error).__name__}") from error

    def install(self, name: str, released: frozenset[str]) -> str | None:
        """None when npm installs it, and otherwise what npm says."""
        asked = self.requirements[name]
        key = (name, json.dumps(file_of(asked), sort_keys=True), released)
        with self.lock:
            if key in self.known:
                return self.known[key]
        place = Path(tempfile.mkdtemp(dir=self.directory))
        (place / "package.json").write_text(key[1], encoding="utf-8")
        stage = self.stage(released)
        done = self.run_npm(INSTALL, place, stage)
        said = None if done.returncode == 0 else reason_of(done.stdout + done.stderr)
        if said is None:
            listed = self.run_npm(["ls", "--all", "--package-lock-only"], place, stage)
            said = None if listed.returncode == 0 else reason_of(listed.stdout + listed.stderr)
        shutil.rmtree(place, ignore_errors=True)
        with self.lock:
            self.known[key] = said
        return said

    def with_requirements(self, name: str, requirements: tuple[Requirement, ...]) -> str:
        """Gives the requirements of one state of a repository a label, so that calls can differ."""
        label = f"{name}\0{hash(requirements)}"
        self.requirements[label] = requirements
        return label

    def many(self, calls: list[tuple[str, frozenset[str]]]) -> list[str | None]:
        with ThreadPoolExecutor(JOBS) as pool:
            return list(pool.map(lambda call: self.install(*call), calls))

    def run(self) -> tuple[Findings, set[str]]:
        """Plays the plan. The second answer is the repositories that could not be played."""
        planner = self.planner
        skipped: set[str] = set()
        self.waves = [
            [planner.key(move.repository) for move in wave if move.release]
            for wave in planner.plan.waves
        ]
        self.everything = frozenset(name for names in self.waves for name in names)
        self.changed: dict[str, str] = {}
        self.plain: dict[str, str] = {}
        for name in planner.repositories:
            asked = planner.requirements[name]
            if any(one.constraint == BESIDE for one in asked):
                skipped.add(name)
                continue
            self.plain[name] = self.with_requirements(name, asked)
        for name, (result, _) in planner.turns.items():
            if name in self.plain:
                asked = self.as_asked(result)
                self.changed[name] = self.with_requirements(name + "\0changed", asked)
        found = Findings()
        said = self.many([(label, frozenset()) for label in self.plain.values()])
        self.today = dict(zip(self.plain, said, strict=True))
        self.play_steps(found)
        self.play_the_rest(found)
        return found, skipped

    def as_asked(self, result: Possible) -> tuple[Requirement, ...]:
        """What the user then does: the wished version is asked for, and what is held is pinned."""
        targets = self.planner.goal.targets
        installed = result.installed
        pinned = {name: at for name, at, _ in installed.held}
        found = []
        for one in result.requirements:
            if one.name in pinned:
                found.append(replace(one, constraint=pinned[one.name]))
            elif one.name in targets and one.name in installed.versions:
                found.append(replace(one, constraint=targets[one.name]))
            else:
                found.append(one)
        named = {one.name for one in found}
        found += [
            Requirement(name, at, Kind.DEVELOPMENT)
            for name, at in pinned.items()
            if name not in named
        ]
        return tuple(found)

    def culprits(
        self, label: str, base: frozenset[str], candidates: list[str], own: str
    ) -> frozenset[str]:
        said = self.many([(label, (base | {one}) - {own}) for one in candidates])
        found = frozenset(one for one, text in zip(candidates, said, strict=True) if text)
        return found or frozenset(candidates)

    def before(self, place: int) -> frozenset[str]:
        return frozenset(one for names in self.waves[:place] for one in names)

    def play_steps(self, found: Findings) -> None:
        planner = self.planner
        calls: list[tuple[str, frozenset[str]]] = []
        index: list[tuple[str, str, int]] = []
        for place, wave in enumerate(planner.plan.waves):
            reached = (self.before(place) | frozenset(self.waves[place])) - frozenset()
            for move in wave:
                name = planner.key(move.repository)
                if name not in self.changed:
                    continue
                calls.append((self.changed[name], planner.turns[name][1] - {name}))
                index.append(("turn", name, place))
                calls.append((self.changed[name], self.everything - {name}))
                index.append(("last", name, place))
                if self.today.get(name) is None:
                    calls.append((self.plain[name], reached - {name}))
                    index.append(("victim", name, place))
        said = self.many(calls)
        for (kind, name, place), text in zip(index, said, strict=True):
            if text is None:
                continue
            if kind == "turn":
                found.stuck[name] = text
            elif kind == "last":
                at_turn = planner.turns[name][1]
                others = sorted(self.everything - at_turn - {name})
                found.later[name] = self.culprits(self.changed[name], at_turn, others, name)
            else:
                reached = (self.before(place) | frozenset(self.waves[place])) - {name}
                found.victims[name] = self.culprits(
                    self.plain[name], frozenset(), sorted(reached), name
                )

    def play_the_rest(self, found: Findings) -> None:
        planner = self.planner
        shown = {planner.key(one) for one in planner.plan.unaffected}
        shown |= {planner.key(one.repository) for one in planner.plan.blocked}
        names = [
            name
            for name in sorted(shown)
            if name in self.plain and name not in self.changed and self.today.get(name) is None
        ]
        claimed = {
            planner.key(one.repository)
            for one in planner.plan.blocked
            if one.broken_later and not one.npm_says
        }
        said = self.many([(self.plain[name], self.everything - {name}) for name in names])
        for name, text in zip(names, said, strict=True):
            if text is None and name in claimed:
                found.cleared.add(name)
            elif text is not None and not planner.npm_broken.get(name, (None, ""))[1]:
                reached = sorted(self.everything - {name})
                culprits = self.culprits(self.plain[name], frozenset(), reached, name)
                found.held[name] = (culprits, text)
