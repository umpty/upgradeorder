"""The file with what is known about packages of others, and when that was."""

import json
import os
import sys
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from upgradeorder.model import Kind, Package, Release, Requirement
from upgradeorder.read.values import ReadError, items, parse_json, table, text, texts

FORMAT = 2
LARGEST = 512 * 1024 * 1024


@dataclass
class Known:
    """Packages by package manager. The ones that a registry does not have are missing.

    The kept ones were not asked about because they can be private. The options are the ones with
    which the same question can be asked again.
    """

    date: str
    packages: dict[str, dict[str, Package]] = field(default_factory=dict)
    missing: dict[str, dict[str, str]] = field(default_factory=dict)
    kept: dict[str, dict[str, str]] = field(default_factory=dict)
    options: list[str] = field(default_factory=list)


def default_file(environment: Mapping[str, str]) -> Path:
    home = Path.home()
    if given := environment.get("XDG_CACHE_HOME"):
        base = Path(given)
    elif sys.platform == "win32":
        base = Path(environment.get("LOCALAPPDATA") or home / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = home / "Library" / "Caches"
    else:
        base = home / ".cache"
    return base / "upgradeorder" / "packages.json"


def now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%d %H:%M UTC")


def packed(package: Package) -> dict[str, object]:
    """Versions that ask for the same are written together, to keep the file small."""
    groups: dict[str, tuple[list[str], dict[str, object]]] = {}
    for version, release in package.releases.items():
        content: dict[str, object] = {}
        if release.requirements:
            content["requires"] = [
                [one.name, one.constraint, str(one.kind), one.optional, one.condition, one.extra]
                for one in release.requirements
            ]
        for part in ("replaces", "provides", "conflicts"):
            if links := getattr(release, part):
                content[part] = dict(links)
        for part in ("extensions", "offered"):
            if names := getattr(release, part):
                content[part] = list(names)
        if release.deprecated:
            content["deprecated"] = True
        key = json.dumps(content)
        groups.setdefault(key, ([], content))[0].append(version)
    releases = [{"versions": versions, **content} for versions, content in groups.values()]
    return {"latest": package.latest, "releases": releases, "unread": package.unread}


def unpacked(name: str, values: Mapping[str, object]) -> Package:
    releases = {}
    for group in items(values, "releases"):
        if not isinstance(group, dict):
            raise ReadError("holds something else than versions")
        replaces, provides, conflicts = (
            tuple(texts(group, part).items()) for part in ("replaces", "provides", "conflicts")
        )
        extensions, offered = (
            tuple(one for one in items(group, part) if isinstance(one, str))
            for part in ("extensions", "offered")
        )
        requirements = tuple(map(requirement, items(group, "requires")))
        for version in items(group, "versions"):
            if not isinstance(version, str):
                raise ReadError("holds a version that is not text")
            old = group.get("deprecated") is True
            releases[version] = Release(
                version, requirements, replaces, provides, conflicts, old, extensions, offered
            )
    unread = [one for one in items(values, "unread") if isinstance(one, str)]
    return Package(name, releases, latest=text(values, "latest"), unread=unread)


def requirement(fields: object) -> Requirement:
    match fields:
        case [
            str(name),
            str(constraint),
            str(kind),
            bool(optional),
            str(condition),
            str(extra),
        ] if kind in set(Kind):
            return Requirement(name, constraint, Kind(kind), optional, condition, extra)
    raise ReadError("holds a requirement that is not complete")


def save(known: Known, file: Path) -> None:
    """Writes beside the file and renames, so that a stopped run leaves the old one whole."""
    content = {
        "format": FORMAT,
        "date": known.date,
        "packages": {
            ecosystem: {name: packed(package) for name, package in sorted(packages.items())}
            for ecosystem, packages in known.packages.items()
        },
        "missing": known.missing,
        "kept": known.kept,
        "options": known.options,
    }
    file.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=file.parent, prefix=f".{file.name}-")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(content, stream, separators=(",", ":"))
            stream.flush()
            os.fsync(stream.fileno())
        Path(temporary).replace(file)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def load(file: Path) -> Known:
    try:
        if file.stat().st_size > LARGEST:
            raise ReadError(f"is larger than {LARGEST // 1024 // 1024} MB")
        values = parse_json(file.read_bytes())
    except OSError as error:
        raise ReadError(error.strerror or "cannot be read") from error
    if values.get("format") != FORMAT:
        raise ReadError("was not made by this version of upgradeorder: run fetch again")
    known = Known(text(values, "date") or "an unknown date")
    for ecosystem in table(values, "packages"):
        packages = table(table(values, "packages"), ecosystem)
        known.packages[ecosystem] = {
            name: unpacked(name, table(packages, name)) for name in packages
        }
    for part, found in (("missing", known.missing), ("kept", known.kept)):
        for ecosystem in table(values, part):
            found[ecosystem] = texts(table(values, part), ecosystem)
    known.options = [one for one in items(values, "options") if isinstance(one, str)]
    return known
