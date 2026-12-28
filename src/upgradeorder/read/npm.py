"""Reads package.json, and nothing that it points at."""

import re
from collections.abc import Mapping
from dataclasses import replace

from upgradeorder.model import BESIDE, OVERRIDDEN, Kind, Manifest, Release, Requirement
from upgradeorder.read import pnpm
from upgradeorder.read.values import ReadError, items, parse_json, table, text, texts
from upgradeorder.rules.npm import NpmRules

FILE = "package.json"
ECOSYSTEM = "npm"
RULES = NpmRules()
ALIAS = re.compile(r"npm:((?:@[^/@\s]+/)?[^/@\s]+)(?:@(.+))?")
NOT_RELEASED = re.compile(r"(?:workspace|file|link|portal):.*")
OVERRIDES = ("overrides", "resolutions")


def is_range(constraint: str) -> bool:
    return RULES.is_constraint(constraint) or constraint == "latest"


def needs(values: Mapping[str, object], part: str) -> dict[str, str]:
    """An optional dependency is written twice by the registry, and may be missing."""
    left_out = texts(values, "optionalDependencies") if part == "dependencies" else {}
    return {name: one for name, one in texts(values, part).items() if name not in left_out}


def requirements(values: Mapping[str, object]) -> list[Requirement]:
    """What a published version asks of the ones who install it. What it carries along is there."""
    carried = values.get("bundleDependencies", values.get("bundledDependencies"))
    found = [
        Requirement(name, one)
        for name, one in needs(values, "dependencies").items()
        if carried is not True and not (isinstance(carried, list) and name in carried)
    ]
    optional = {
        name
        for name, meta in table(values, "peerDependenciesMeta").items()
        if isinstance(meta, dict) and meta.get("optional") is True
    }
    found += [
        Requirement(name, one, Kind.PEER, optional=name in optional)
        for name, one in texts(values, "peerDependencies").items()
    ]
    engines = values.get("engines")
    if isinstance(engines, dict) and isinstance(node := engines.get("node"), str):
        found.append(Requirement("node", node, Kind.ENGINE))
    return [real_name(one) for one in found]


def real_name(one: Requirement) -> Requirement:
    """A package under another name is still that package, and does not stand in the way."""
    if alias := ALIAS.fullmatch(one.constraint):
        return Requirement(alias[1], alias[2] or "*", one.kind, one.optional, condition=one.name)
    if one.constraint == "latest":
        return Requirement(one.name, "*", one.kind, one.optional)
    return one


def release(values: Mapping[str, object], version: str) -> Release:
    asked = []
    for one in requirements(values):
        if one.kind == Kind.PEER and one.condition:
            # Under another name it is not in the way of the package itself.
            if not one.optional:
                asked.append(replace(one, kind=Kind.NEEDS))
        elif one.kind != Kind.ENGINE or is_range(one.constraint):
            asked.append(one)
    return Release(version, tuple(asked), deprecated=bool(values.get("deprecated")))


def with_catalogs(
    values: Mapping[str, object], shared: pnpm.Workspace
) -> tuple[Mapping[str, object], set[tuple[str, str]]]:
    """The file with the versions of the catalogs of pnpm filled in, and for which names."""
    filled: dict[str, object] = dict(values)
    found: set[tuple[str, str]] = set()
    for part in ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies"):
        given = texts(values, part)
        for name, one in given.items():
            if one.startswith(pnpm.CATALOG) and (version := shared.version(name, one)):
                given[name] = version
                found.add((name, version))
        filled[part] = given
    return filled, found


def parse(content: bytes, beside: bytes = b"") -> Manifest:
    """With pnpm-workspace.yaml beside it, as far as that says something about versions."""
    shared = pnpm.parse(beside) if beside else pnpm.Workspace()
    values, shared_names = with_catalogs(parse_json(content), shared)
    asked = requirements(values)
    asked += [
        real_name(Requirement(name, one, Kind.DEVELOPMENT))
        for name, one in texts(values, "devDependencies").items()
    ]
    asked += [
        real_name(Requirement(name, one))
        for name, one in texts(values, "optionalDependencies").items()
    ]
    kept: list[Requirement] = []
    doubts: list[str] = []
    incomplete = False
    for given in asked:
        is_shared = (given.name, given.constraint) in shared_names
        one = replace(given, file=pnpm.FILE) if is_shared else given
        if one.condition:
            doubts.append(f"it uses {one.name} under the name {one.condition}")
            incomplete = incomplete or one.kind != Kind.DEVELOPMENT
        elif NOT_RELEASED.fullmatch(one.constraint):
            kept.append(Requirement(one.name, BESIDE, one.kind))
        elif is_range(one.constraint):
            kept.append(one)
        elif one.kind != Kind.ENGINE:
            doubts.append(f"it takes {one.name} from {one.constraint}, which is not a version")
            incomplete = incomplete or one.kind != Kind.DEVELOPMENT
    if has_overrides(values) or shared.overrides:
        doubts.append(OVERRIDDEN)
    return Manifest(
        file=FILE,
        ecosystem=ECOSYSTEM,
        name=text(values, "name") or None,
        release=Release(text(values, "version") or "", tuple(kept)),
        lowest_stability=0,
        doubts=tuple(doubts),
        incomplete=incomplete,
    )


def has_overrides(values: Mapping[str, object]) -> bool:
    settings = table(values, "pnpm")
    return any(values.get(part) for part in OVERRIDES) or bool(settings.get("overrides"))


def workspaces(content: bytes) -> list[str]:
    """The patterns of directories with more packages in the same repository."""
    values = parse_json(content)
    found = values.get("workspaces")
    if isinstance(found, dict):
        found = found.get("packages")
    if found is None:
        return []
    listed = items({"workspaces": found}, "workspaces")
    patterns = [one for one in listed if isinstance(one, str)]
    if len(patterns) != len(listed):
        raise ReadError("has a value in workspaces that is not text")
    return patterns
