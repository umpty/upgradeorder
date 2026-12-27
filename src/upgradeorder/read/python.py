"""Reads what Python projects ask for, as far as it is written down and not made by code."""

import ast
import re
import tomllib
from collections.abc import Container, Iterable, Mapping
from configparser import ConfigParser
from configparser import Error as ConfigError
from dataclasses import replace
from pathlib import PurePosixPath

from packaging.requirements import InvalidRequirement
from packaging.requirements import Requirement as Written

from upgradeorder.model import (
    BESIDE,
    OVERRIDDEN,
    Kind,
    Manifest,
    Release,
    Requirement,
    without_extra,
)
from upgradeorder.read.values import NothingHereError, ReadError, items, table, text
from upgradeorder.rules.base import RuleError
from upgradeorder.rules.python import PythonRules, parse_marker

ECOSYSTEM = "python"
RULES = PythonRules()
REQUIREMENTS = "requirements.txt"
SETUP_NEEDS = {"install_requires", "extras_require", "python_requires", "requires"}
HARMLESS = re.compile(
    r"-e\s+\.(?:\[[^]]*\])?/?$|(?:-i|-f|--(?:extra-)?index-url|--find-links|--trusted-host"
    r"|--no-index|--no-binary|--only-binary|--prefer-binary|--require-hashes|--use-feature)\b"
    r"|-e\s+file:\.$|\.$"
)
OPTIONS = re.compile(r"\s--(?:hash|config-settings|global-option)[=\s].*")


def normal(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


class Collected:
    """The requirements that were found, and why some cannot be used."""

    def __init__(self) -> None:
        self.requirements: list[Requirement] = []
        self.doubts: list[str] = []
        self.incomplete = False

    def add(self, line: str, kind: Kind = Kind.NEEDS, extra: str = "", *, file: str = "") -> None:
        try:
            one = Written(line)
        except InvalidRequirement as error:
            raise ReadError(f"asks for {line!r}, which is not a requirement") from error
        if one.url:
            self.elsewhere(f"it takes {one.name} from {one.url}, which is not a version", kind)
            return
        condition = str(one.marker) if one.marker else ""
        need = Requirement(
            one.name, str(one.specifier), kind, condition=condition, extra=extra, file=file
        )
        self.include(need, one.extras)

    def elsewhere(self, doubt: str, kind: Kind) -> None:
        """Something that is needed and that has no version to look at."""
        self.doubts.append(doubt)
        self.incomplete = self.incomplete or kind != Kind.DEVELOPMENT

    def include(self, need: Requirement, extras: Iterable[str] = ()) -> None:
        if not RULES.is_constraint(need.constraint):
            raise ReadError(f"asks for {need.name} {need.constraint}, which is not a version")
        if need.condition:
            try:
                parse_marker(need.condition)
            except RuleError as error:
                raise ReadError(f"asks for {need.name} when {error}") from error
        plain = normal(need.name)
        for full in (plain, *(f"{plain}[{normal(one)}]" for one in sorted(extras))):
            self.requirements.append(replace(need, name=full))

    def link(self, name: str) -> None:
        """A package in the same workspace is used as it is there, whatever its version."""
        self.requirements = [
            replace(one, constraint=BESIDE) if without_extra(one.name) == name else one
            for one in self.requirements
        ]

    def manifest(self, file: str, name: str | None, version: str) -> Manifest:
        return Manifest(
            file=file,
            ecosystem=ECOSYSTEM,
            name=normal(name) if name else None,
            release=Release(version, tuple(dict.fromkeys(self.requirements))),
            lowest_stability=0,
            doubts=tuple(self.doubts),
            incomplete=self.incomplete,
        )


def strings(values: Mapping[str, object], name: str) -> list[str]:
    found = items(values, name)
    kept = [one for one in found if isinstance(one, str)]
    if len(kept) != len(found):
        raise ReadError(f"has a value in {name} that is not text")
    return kept


def parse_pyproject(content: bytes) -> Manifest:
    try:
        values = tomllib.loads(content.decode("utf-8-sig"))
    except UnicodeDecodeError as error:
        raise ReadError("is not UTF-8") from error
    except (ValueError, RecursionError) as error:
        raise ReadError(f"is not TOML: {error}") from error
    tool = table(values, "tool")
    project, poetry = table(values, "project"), table(tool, "poetry")
    groups, uv = table(values, "dependency-groups"), table(tool, "uv")
    if not (project or poetry or groups or uv.get("dev-dependencies")):
        raise NothingHereError
    found = Collected()
    if project:
        read_project(project, found)
    if poetry:
        read_poetry(poetry, found, dependencies=not project.get("dependencies"))
    read_groups(groups, found)
    read_groups(table(table(tool, "pdm"), "dev-dependencies"), found)
    read_environments(table(table(tool, "hatch"), "envs"), found)
    for line in strings(uv, "dev-dependencies"):
        found.add(line, Kind.DEVELOPMENT)
    sources = table(uv, "sources")
    for name in sources:
        source = sources[name]
        if isinstance(source, dict) and source.get("workspace") is True:
            found.link(normal(name))
        else:
            found.doubts.append(f"it takes {normal(name)} from another place than the registry")
    if uv.get("override-dependencies") or uv.get("constraint-dependencies"):
        found.doubts.append(OVERRIDDEN)
    if uv.get("conflicts"):
        found.doubts.append("it says that parts of it do not go together, which is not looked at")
    version = text(project, "version") or text(poetry, "version") or ""
    return found.manifest("pyproject.toml", text(project, "name") or text(poetry, "name"), version)


def read_project(project: Mapping[str, object], found: Collected) -> None:
    dynamic = set(strings(project, "dynamic"))
    for part in ("dependencies", "optional-dependencies", "requires-python"):
        if part in dynamic:
            raise ReadError(f"has {part} that are made by code, and code does not run")
    if python := text(project, "requires-python"):
        found.include(Requirement("python", python))
    for line in strings(project, "dependencies"):
        found.add(line)
    optional = table(project, "optional-dependencies")
    for extra in optional:
        for line in strings(optional, extra):
            found.add(line, Kind.EXTRA, normal(extra))


def read_groups(groups: Mapping[str, object], found: Collected) -> None:
    for group in groups:
        for one in items(groups, group):
            if isinstance(one, str):
                found.add(one, Kind.DEVELOPMENT)
            elif not (isinstance(one, dict) and "include-group" in one):
                raise ReadError(f"has a value in {group} that is not a requirement")


def read_environments(environments: Mapping[str, object], found: Collected) -> None:
    """The tools that Hatch installs. Each environment is one by itself."""
    for name in environments:
        for part in ("dependencies", "extra-dependencies"):
            for line in strings(table(environments, name), part):
                if "{" not in line:
                    found.add(line, Kind.DEVELOPMENT, file=f"pyproject.toml, environment {name}")


def read_poetry(poetry: Mapping[str, object], found: Collected, *, dependencies: bool) -> None:
    if dependencies:
        optional = {
            normal(name): normal(extra)
            for extra in table(poetry, "extras")
            for name in strings(table(poetry, "extras"), extra)
        }
        read_poetry_part(table(poetry, "dependencies"), found, Kind.NEEDS, optional)
    read_poetry_part(table(poetry, "dev-dependencies"), found, Kind.DEVELOPMENT, {})
    groups = table(poetry, "group")
    for group in groups:
        part = table(table(groups, group), "dependencies")
        read_poetry_part(part, found, Kind.DEVELOPMENT, {})


def read_poetry_part(
    part: Mapping[str, object], found: Collected, kind: Kind, optional: Mapping[str, str]
) -> None:
    for name in part:
        written = part[name]
        for one in written if isinstance(written, list) else [written]:
            values = {"version": one} if isinstance(one, str) else one
            if not isinstance(values, dict):
                raise ReadError(f"asks for {name} in a way that is not understood")
            constraint = text(values, "version")
            if constraint is None:
                found.elsewhere(f"it takes {name} from another place than the registry", kind)
                continue
            condition = text(values, "markers") or ""
            if python := text(values, "python"):
                condition = " and ".join(
                    filter(None, (f"({condition})" if condition else "", python_marker(python)))
                )
            extra = optional.get(normal(name), "") if values.get("optional") is True else ""
            needed = Kind.EXTRA if extra else kind
            need = Requirement(name, constraint, needed, condition=condition, extra=extra)
            found.include(need, strings(values, "extras"))


def python_marker(constraint: str) -> str:
    """The marker for a range of Python versions that Poetry writes as a constraint."""
    groups = RULES.specifiers(constraint)
    return (
        " or ".join(
            "("
            + " and ".join(
                f'python_full_version {operator} "{version}"' for operator, version in group
            )
            + ")"
            for group in groups
            if group
        )
        or 'python_version >= "2"'
    )


def parse_setup_cfg(content: bytes) -> Manifest:
    parser = ConfigParser(interpolation=None, strict=False)
    try:
        parser.read_string(content.decode("utf-8-sig"))
    except (UnicodeDecodeError, ConfigError) as error:
        raise ReadError("is not a file with settings") from error
    if not parser.has_section("metadata") or not parser.has_section("options"):
        raise NothingHereError
    found = Collected()
    if python := parser.get("options", "python_requires", fallback=""):
        found.include(Requirement("python", python.strip()))
    for line in setting_lines(parser.get("options", "install_requires", fallback="")):
        found.add(line)
    if parser.has_section("options.extras_require"):
        for extra, lines in parser.items("options.extras_require"):
            for line in setting_lines(lines):
                found.add(line, Kind.EXTRA, normal(extra))
    version = parser.get("metadata", "version", fallback="")
    name = parser.get("metadata", "name", fallback="")
    return found.manifest("setup.cfg", name, version if RULES.readable(version) else "")


def setting_lines(value: str) -> list[str]:
    lines = [line.split(" #")[0].strip() for line in value.splitlines()]
    found = [line for line in lines if line and not line.startswith("#")]
    if any(line.startswith(("file:", "attr:")) for line in found):
        raise ReadError("has requirements that are in another file")
    return found


def parse_requirements(
    content: bytes, file: str = "requirements.txt", beside: Container[str] = ()
) -> Manifest:
    """A list for pip. Other lists are read when they are beside it, and else named."""
    try:
        lines = re.sub(r"\\\r?\n", " ", content.decode("utf-8-sig")).splitlines()
    except UnicodeDecodeError as error:
        raise ReadError("is not UTF-8") from error
    found = Collected()
    for raw in lines:
        line = re.sub(r"(^|\s)#.*$", "", raw).strip()
        if not line:
            continue
        if HARMLESS.match(line):
            continue
        if other := re.match(r"(?:-r|--requirement)[=\s]*(\S+)", line):
            asked = PurePosixPath(file).parent / other[1]
            if asked.as_posix() in beside:
                continue
        if line.startswith("-"):
            found.doubts.append(f"{file} has the line {line}, which was not followed")
            continue
        if re.match(r"[.~/\\]|\w+://|git\+", line):
            found.doubts.append(f"it takes a package from {line}, which is not a version")
            continue
        kind, where = (Kind.NEEDS, "") if file == REQUIREMENTS else (Kind.DEVELOPMENT, file)
        found.add(OPTIONS.sub("", line), kind, file=where)
    return found.manifest(REQUIREMENTS, None, "")


def setup_adds(content: bytes) -> bool:
    """Whether setup.py says more than that there is a setup.cfg. It is read and does not run."""
    try:
        tree = ast.parse(content)
    except SyntaxError, ValueError, RecursionError, MemoryError:
        return True
    calls = [
        node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
        and (getattr(node.func, "id", "") or getattr(node.func, "attr", "")) == "setup"
    ]
    given = [word.arg for call in calls for word in call.keywords]
    return not calls or any(one is None or one in SETUP_NEEDS for one in given)


def release(info: Mapping[str, object], version: str) -> Release:
    """What a published version asks for, from the metadata of PyPI."""
    found = Collected()
    if python := (text(info, "requires_python") or "").strip():
        found.include(Requirement("python", python))
    for line in strings(info, "requires_dist"):
        one = Written(line) if is_requirement(line) else None
        if one is None:
            raise ReadError(f"asks for {line!r}, which is not a requirement")
        for extra in extras_of(one):
            found.add(line, Kind.EXTRA if extra else Kind.NEEDS, extra)
    return Release(version, tuple(dict.fromkeys(found.requirements)))


def is_requirement(line: str) -> bool:
    try:
        Written(line)
    except InvalidRequirement:
        return False
    return True


def extras_of(one: Written) -> list[str]:
    """The extras for which a requirement counts, and nothing when it always does."""
    names = re.findall(r"""extra\s*==\s*["']([^"']+)["']""", str(one.marker or ""))
    return [normal(name) for name in dict.fromkeys(names)] or [""]


def workspaces(content: bytes) -> list[str]:
    """The patterns of directories with more packages in the same repository."""
    try:
        values = tomllib.loads(content.decode("utf-8-sig"))
    except (ValueError, RecursionError) as error:
        raise ReadError("is not TOML") from error
    found = table(table(table(values, "tool"), "uv"), "workspace")
    left_out = [f"!{pattern}" for pattern in strings(found, "exclude")]
    return [*strings(found, "members"), *left_out]
