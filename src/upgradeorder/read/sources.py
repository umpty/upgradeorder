"""Finds the names that a repository takes from another place than the public registry.

Such a name can be private, and a package with the same name on the registry is another one. The
places are only named here: nothing asks them. A file that can name places and is not understood
keeps every name of its repository here.
"""

import json
import re
import tomllib
from collections.abc import Callable, Iterable, Iterator, Mapping
from fnmatch import fnmatchcase
from pathlib import Path
from urllib.parse import urlsplit

from upgradeorder.model import Source
from upgradeorder.read import lists
from upgradeorder.read.composer import FILE as COMPOSER_FILE
from upgradeorder.read.pnpm import FILE as PNPM_FILE
from upgradeorder.read.pnpm import parse_yaml
from upgradeorder.read.python import normal
from upgradeorder.read.values import ReadError, is_there, items, parse_json, read_file, table, text

EVERYTHING = ("*",)
PUBLIC = {
    "composer": {"packagist.org", "repo.packagist.org"},
    "npm": {"registry.npmjs.org", "registry.yarnpkg.com"},
    "python": {"pypi.org", "files.pythonhosted.org"},
}
OWN_NAMES = {
    "nova.laravel.com": ("laravel/nova", "laravel/nova-*"),
    "packages.drupal.org": ("drupal/*", "!drupal/core", "!drupal/core-*"),
    "download.pytorch.org": ("torch", "torch[a-z]*", "torch-*", "pytorch-*"),
}
NOT_SUPPORTED = "is not supported, and can name another place"


def host(address: str) -> str:
    try:
        return (urlsplit(address).hostname or "").lower()
    except ValueError:
        return ""


def covers(names: tuple[str, ...], name: str) -> bool:
    """Whether a name is among these patterns, and not among the ones that are left out."""
    return any(fnmatchcase(name, one) for one in names) and not any(
        fnmatchcase(name, one[1:]) for one in names if one.startswith("!")
    )


def declared(ecosystem: str, places: Iterable[Path]) -> tuple[Source, ...]:
    """What the files in these directories say, without the registry that everybody uses."""
    found: dict[Source, None] = {}
    for place in places:
        for file, reader in READERS[ecosystem]:
            try:
                sources = list(reader(place, file)) if is_there(place / file) else []
            except (ReadError, OSError, ValueError, RecursionError) as error:
                why = str(error) if isinstance(error, ReadError) else "cannot be read"
                sources = [Source(EVERYTHING, "", f"{file} {why}")]
            for source in sources:
                if source.trouble:
                    found[source] = None
                elif source.names and host(source.address) not in PUBLIC[ecosystem]:
                    own = OWN_NAMES.get(host(source.address), source.names)
                    is_broad = source.names == EVERYTHING
                    found[Source(own if is_broad else source.names, source.address)] = None
    return tuple(found)


def mapping(value: object) -> Mapping[str, object]:
    return value if isinstance(value, dict) else {}


def listed(value: object) -> list[object]:
    return value if isinstance(value, list) else []


def of_text(value: object) -> str:
    return value if isinstance(value, str) else ""


def toml(content: bytes) -> Mapping[str, object]:
    try:
        return tomllib.loads(content.decode("utf-8-sig"))
    except UnicodeDecodeError as error:
        raise ReadError("is not UTF-8") from error
    except (ValueError, RecursionError) as error:
        raise ReadError("is not TOML") from error


def plain(content: bytes) -> str:
    try:
        found = content.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        raise ReadError("is not UTF-8") from error
    if "\0" in found:
        raise ReadError("is not text")
    return found


def composer_sources(place: Path, file: str) -> Iterator[Source]:
    values = parse_json(read_file(place / file))
    given = values.get("repositories")
    if not isinstance(given, (dict, list, type(None))):
        raise ReadError("has repositories that are not a list")
    entries = list(given.values()) if isinstance(given, dict) else listed(given)
    asked = {*mapping(values.get("require")), *mapping(values.get("require-dev"))}
    for entry in entries:
        if not isinstance(entry, (dict, bool)):
            raise ReadError("has a repository that is not an object")
        yield from composer_repository(place, mapping(entry), asked)


def composer_repository(
    place: Path, entry: Mapping[str, object], asked: set[str]
) -> Iterator[Source]:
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
    elif any(value is not False for value in entry.values()):
        raise ReadError("has a repository without a type")


def names_below(place: Path, pattern: str) -> Iterator[str]:
    """The names in directories that Composer links to. Only composer.json is read there."""
    base, rest = (place.parent, pattern[3:]) if pattern.startswith("../") else (place, pattern)
    if Path(pattern).is_absolute() or ".." in rest or not rest.strip("./"):
        raise ReadError("takes packages from a directory that is not looked at")
    for directory in sorted(base.glob(rest))[:1000]:
        if is_there(directory / COMPOSER_FILE):
            name = parse_json(read_file(directory / COMPOSER_FILE)).get("name")
            if isinstance(name, str):
                yield name.lower()


def guessed(address: str, asked: Iterable[str]) -> tuple[str, ...]:
    """A repository holds one package, and its address mostly ends with the name of that."""
    last = re.split(r"[/:]", address.removesuffix("/").removesuffix(".git"))[-1].lower()
    fitting = tuple(sorted(one.lower() for one in asked if one.lower().split("/")[-1] == last))
    return fitting or EVERYTHING


def npmrc(place: Path, file: str) -> Iterator[Source]:
    for line in plain(read_file(place / file)).splitlines():
        if line.strip()[:1] in {"", ";", "#", "["}:
            continue
        name, mark, value = (unquoted(part.strip()) for part in line.partition("="))
        if "${" in name and not name.startswith("//"):
            raise ReadError(f"has a setting with the name {name}")
        if mark and name.startswith("@") and name.endswith(":registry"):
            yield Source((f"{name.removesuffix(':registry')}/*",), value)
        elif mark and name == "registry":
            yield Source(EVERYTHING, value)


def unquoted(text: str) -> str:
    """As npm reads it: with double quotes as JSON, and single quotes are left away."""
    if len(text) > 1 and text[0] == text[-1] == "'":
        text = text[1:-1]
    if len(text) > 1 and text[0] == text[-1] == '"':
        try:
            return str(json.loads(text))
        except ValueError as error:
            raise ReadError("has a name in quotes that cannot be read") from error
    if "\\" in text:
        raise ReadError("has a line with a backslash, which is not followed")
    return text


def yarn_sources(place: Path, file: str) -> Iterator[Source]:
    values = parse_yaml(read_file(place / file))
    if address := text(values, "npmRegistryServer"):
        yield Source(EVERYTHING, address)
    scopes = table(values, "npmScopes")
    for scope in scopes:
        if address := text(table(scopes, scope), "npmRegistryServer"):
            yield Source((f"@{scope}/*",), address)


def old_yarn_sources(place: Path, file: str) -> Iterator[Source]:
    found = plain(read_file(place / file))
    if "registry" in found.lower() or "\\" in found:
        yield Source(EVERYTHING, "", f"{file} (Yarn 1) {NOT_SUPPORTED}")


def bun_sources(place: Path, file: str) -> Iterator[Source]:
    values = toml(read_file(place / file))
    if {"registry", "scopes"} & table(values, "install").keys():
        yield Source(EVERYTHING, "", f"{file} (Bun) {NOT_SUPPORTED}")


def pnpm_sources(place: Path, file: str) -> Iterator[Source]:
    values = parse_yaml(read_file(place / file))
    if {"registries", "registry", "namedRegistries"} & values.keys():
        yield Source(EVERYTHING, "", f"registries in {file} {NOT_SUPPORTED}")


def pyproject_sources(place: Path, file: str) -> Iterator[Source]:
    tool = table(toml(read_file(place / file)), "tool")
    yield from uv_sources(table(tool, "uv"))
    yield from poetry_sources(table(tool, "poetry"))
    if table(tool, "pdm").get("source"):
        yield Source(EVERYTHING, "", f"[[tool.pdm.source]] in {file} {NOT_SUPPORTED}")


def uv_settings(place: Path, file: str) -> Iterator[Source]:
    yield from uv_sources(toml(read_file(place / file)))


def uv_sources(uv: Mapping[str, object]) -> Iterator[Source]:
    addresses: dict[str, str] = {}
    for index in items(uv, "index"):
        address = text(mapping(index), "url")
        if not address:
            raise ReadError("has an index without an address")
        addresses[of_text(mapping(index).get("name"))] = address
        if mapping(index).get("explicit") is not True:
            yield Source(EVERYTHING, address)
    for settings in (uv, table(uv, "pip")):
        for part in ("index-url", "extra-index-url", "find-links"):
            written = settings.get(part)
            for one in listed(written) or [written]:
                if isinstance(one, str):
                    yield Source(EVERYTHING, one)
                elif one is not None:
                    raise ReadError(f"has a {part} that is not text")
        if settings.get("no-index") is True:
            yield Source(EVERYTHING, "a directory")
    sources = table(uv, "sources")
    for name, given in sources.items():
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
    for source in map(mapping, items(poetry, "source")):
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


def pip_settings(place: Path, file: str) -> Iterator[Source]:
    if re.search(
        r"index[-_]url|find[-_]links|no[-_]index", plain(read_file(place / file)), re.IGNORECASE
    ):
        yield Source(EVERYTHING, "", f"{file} {NOT_SUPPORTED}")


def pipenv_sources(place: Path, file: str) -> Iterator[Source]:
    for source in items(toml(read_file(place / file)), "source"):
        yield Source(EVERYTHING, of_text(mapping(source).get("url")))


def list_sources(place: Path, _file: str) -> Iterator[Source]:
    """What the lists for pip say, also the ones that another list refers to."""
    found = lists.find(place)
    for name, why in found.troubles:
        yield Source(EVERYTHING, "", f"{name} {why}")
    for one in found.files:
        try:
            lines = lists.lines_of(one.content)
        except ReadError as error:
            yield Source(EVERYTHING, "", f"{one.name} {error}")
            continue
        for line in lines:
            if re.match(r"--no-index\b", line):
                yield Source(EVERYTHING, "", f"{one.name} has the line --no-index")
            elif match := lists.INDEX.match(line):
                yield Source(EVERYTHING, match[1].strip("\"'"))
            elif match := re.match(r"([\w.-]+)\s*(?:\[[^]]*\])?\s*@\s*(\S+)", line):
                yield Source((normal(match[1]),), match[2])


type Reads = Callable[[Path, str], Iterator[Source]]
READERS: dict[str, tuple[tuple[str, Reads], ...]] = {
    "composer": ((COMPOSER_FILE, composer_sources),),
    "npm": (
        (".npmrc", npmrc),
        (".yarnrc.yml", yarn_sources),
        (".yarnrc", old_yarn_sources),
        ("bunfig.toml", bun_sources),
        (PNPM_FILE, pnpm_sources),
    ),
    "python": (
        ("pyproject.toml", pyproject_sources),
        ("uv.toml", uv_settings),
        ("pip.conf", pip_settings),
        ("pip.ini", pip_settings),
        ("environment.yml", pip_settings),
        ("environment.yaml", pip_settings),
        ("Pipfile", pipenv_sources),
        ("", list_sources),
    ),
}
