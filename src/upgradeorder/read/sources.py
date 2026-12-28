"""Finds the names that a repository takes from another place than the public registry.

Such a name can be private, and a package with the same name on the registry is another one. The
places are only named here: nothing asks them.
"""

import re
import tomllib
from collections.abc import Iterable, Iterator, Mapping
from pathlib import Path
from urllib.parse import urlsplit

from upgradeorder.model import Source
from upgradeorder.read.composer import FILE as COMPOSER_FILE
from upgradeorder.read.pnpm import parse_yaml
from upgradeorder.read.python import normal
from upgradeorder.read.values import ReadError, parse_json, read_file

EVERYTHING = ("*",)
PUBLIC = {
    "composer": {"packagist.org", "repo.packagist.org"},
    "npm": {"registry.npmjs.org", "registry.yarnpkg.com"},
    "python": {"pypi.org", "files.pythonhosted.org"},
}
INDEX_OPTION = re.compile(r"\s*(?:-i|--index-url|--extra-index-url|-f|--find-links)[=\s]\s*(\S+)")


def host(address: str) -> str:
    try:
        return (urlsplit(address).hostname or "").lower()
    except ValueError:
        return ""


def declared(ecosystem: str, places: Iterable[Path]) -> tuple[Source, ...]:
    """What the files in these directories say, without the registry that everybody uses."""
    found: dict[Source, None] = {}
    for place in places:
        for source in READERS[ecosystem](place):
            if source.names and host(source.address) not in PUBLIC[ecosystem]:
                found[source] = None
    return tuple(found)


def content(file: Path) -> bytes:
    try:
        return read_file(file) if file.exists() else b""
    except ReadError:
        return b""


def mapping(value: object) -> Mapping[str, object]:
    return value if isinstance(value, dict) else {}


def listed(value: object) -> list[object]:
    return value if isinstance(value, list) else []


def of_text(value: object) -> str:
    return value if isinstance(value, str) else ""


def composer_sources(place: Path) -> Iterator[Source]:
    try:
        values = parse_json(content(place / COMPOSER_FILE))
    except ReadError:
        return
    given = values.get("repositories")
    entries = list(given.values()) if isinstance(given, dict) else listed(given)
    asked = {*mapping(values.get("require")), *mapping(values.get("require-dev"))}
    for entry in map(mapping, entries):
        kind, address = of_text(entry.get("type")), of_text(entry.get("url"))
        only = tuple(one.lower() for one in listed(entry.get("only")) if isinstance(one, str))
        if kind == "package":
            packages = entry.get("package")
            for one in listed(packages) or [packages]:
                yield Source((of_text(mapping(one).get("name")).lower(),), "composer.json")
        elif kind == "path":
            yield Source(only or tuple(names_below(place, address)), address)
        elif kind == "composer":
            yield Source(only or EVERYTHING, address)
        elif kind:
            yield Source(only or guessed(address, asked), address)


def names_below(place: Path, pattern: str) -> Iterator[str]:
    """The names in directories that Composer links to. Only composer.json is read there."""
    if not pattern or Path(pattern).is_absolute() or pattern.count("..") > 1:
        return
    base, rest = (place.parent, pattern[3:]) if pattern.startswith("../") else (place, pattern)
    if ".." in rest or not rest.strip("./"):
        return
    for directory in sorted(base.glob(rest))[:1000]:
        try:
            name = parse_json(content(directory / COMPOSER_FILE)).get("name")
        except ReadError:
            continue
        if isinstance(name, str):
            yield name.lower()


def guessed(address: str, asked: Iterable[str]) -> tuple[str, ...]:
    """A repository holds one package, and its address mostly ends with the name of that."""
    last = re.split(r"[/:]", address.removesuffix("/").removesuffix(".git"))[-1].lower()
    fitting = tuple(sorted(one.lower() for one in asked if one.lower().split("/")[-1] == last))
    return fitting or EVERYTHING


def npm_sources(place: Path) -> Iterator[Source]:
    text = content(place / ".npmrc").decode(errors="replace")
    for line in text.splitlines():
        name, mark, value = (part.strip() for part in line.partition("="))
        if mark and name.startswith("@") and name.endswith(":registry"):
            yield Source((f"{name.removesuffix(':registry')}/*",), value.strip("\"'"))
        elif mark and name == "registry":
            yield Source(EVERYTHING, value.strip("\"'"))
    try:
        values = parse_yaml(content(place / ".yarnrc.yml"))
    except ReadError:
        return
    if address := of_text(values.get("npmRegistryServer")):
        yield Source(EVERYTHING, address)
    for scope, settings in mapping(values.get("npmScopes")).items():
        if address := of_text(mapping(settings).get("npmRegistryServer")):
            yield Source((f"@{scope}/*",), address)


def python_sources(place: Path) -> Iterator[Source]:
    for name in ("pyproject.toml", "uv.toml"):
        try:
            values = tomllib.loads(content(place / name).decode(errors="replace"))
        except ValueError, RecursionError:
            continue
        tool = mapping(values.get("tool"))
        uv = values if name == "uv.toml" else mapping(tool.get("uv"))
        yield from uv_sources(uv)
        yield from poetry_sources(mapping(tool.get("poetry")))
    for file in sorted({*place.glob("*requirements*.txt"), *place.glob("requirements/*.txt")}):
        for line in content(file).decode(errors="replace").splitlines():
            if match := INDEX_OPTION.match(line):
                yield Source(EVERYTHING, match[1])
            elif match := re.match(r"\s*([\w.-]+)\s*(?:\[[^]]*\])?\s*@\s*(\S+)", line):
                yield Source((normal(match[1]),), match[2])


def uv_sources(uv: Mapping[str, object]) -> Iterator[Source]:
    addresses: dict[str, str] = {}
    for index in map(mapping, listed(uv.get("index"))):
        address = of_text(index.get("url"))
        addresses[of_text(index.get("name"))] = address
        if index.get("explicit") is not True:
            yield Source(EVERYTHING, address)
    for part in ("index-url", "extra-index-url", "find-links"):
        written = uv.get(part)
        for one in listed(written) or [written]:
            if isinstance(one, str):
                yield Source(EVERYTHING, one)
    for name, given in mapping(uv.get("sources")).items():
        for source in map(mapping, listed(given) or [given]):
            if source.get("workspace") is True:
                continue
            label = of_text(source.get("index"))
            address = addresses.get(label) or next(
                (of_text(source.get(part)) for part in ("git", "url", "path") if part in source),
                label,
            )
            yield Source((normal(name),), address)


def poetry_sources(poetry: Mapping[str, object]) -> Iterator[Source]:
    addresses: dict[str, str] = {}
    for source in map(mapping, listed(poetry.get("source"))):
        name, address = of_text(source.get("name")), of_text(source.get("url"))
        addresses[name] = address or ("https://pypi.org" if name.lower() == "pypi" else name)
        if source.get("priority") != "explicit":
            yield Source(EVERYTHING, addresses[name])
    parts = [poetry.get("dependencies"), poetry.get("dev-dependencies")]
    parts += [mapping(group).get("dependencies") for group in mapping(poetry.get("group")).values()]
    for part in map(mapping, parts):
        for package, written in part.items():
            for one in map(mapping, listed(written) or [written]):
                if source_name := of_text(one.get("source")):
                    yield Source((normal(package),), addresses.get(source_name, source_name))
                for kind in ("git", "url", "path"):
                    if kind in one:
                        yield Source((normal(package),), of_text(one.get(kind)))


READERS = {"composer": composer_sources, "npm": npm_sources, "python": python_sources}
