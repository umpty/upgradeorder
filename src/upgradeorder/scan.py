"""Finds repositories below directories and reads what they say. No code of them runs."""

from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from itertools import islice
from pathlib import Path, PurePosixPath

from upgradeorder import git
from upgradeorder.model import Kind, Manifest, Problem, Release, Repository
from upgradeorder.read import composer, npm, python
from upgradeorder.read.values import NothingHereError, ReadError, read_file
from upgradeorder.rules import RULES
from upgradeorder.rules.base import Rules

SKIPPED = {"node_modules", "vendor", "venv", "__pycache__", "dist", "build"}
DEEPEST = 4
AT_ONCE = 8
MOST_REPOSITORIES = 5000
MOST_TAGS = 3000


@dataclass(frozen=True)
class Reader:
    ecosystem: str
    file: str
    parse: Callable[[bytes], Manifest]
    prefixed_tags: bool
    members: Callable[[bytes], list[str]] = lambda _: []


READERS = (
    Reader(composer.ECOSYSTEM, composer.FILE, composer.parse, prefixed_tags=False),
    Reader(npm.ECOSYSTEM, npm.FILE, npm.parse, prefixed_tags=True, members=npm.workspaces),
    Reader(python.ECOSYSTEM, "pyproject.toml", python.parse_pyproject, True, python.workspaces),
    Reader(python.ECOSYSTEM, "setup.cfg", python.parse_setup_cfg, prefixed_tags=True),
    Reader(python.ECOSYSTEM, "requirements.txt", python.parse_requirements, prefixed_tags=True),
)
NEEDS_CODE = {"setup.py": "would have to run to tell what it needs", "Pipfile": "is not supported"}


@dataclass
class Scan:
    repositories: list[Repository] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)


def scan(paths: Iterable[Path], readers: tuple[Reader, ...] = READERS) -> Scan:
    result = Scan()
    found = list(places(paths, readers, result.problems))

    def read(place: Path) -> Scan:
        part = Scan()
        read_directory(place, readers, part)
        return part

    with ThreadPoolExecutor(AT_ONCE) as pool:
        for part in pool.map(read, found):
            result.repositories += part.repositories
            result.problems += part.problems
    drop_doubles(result)
    return result


def places(
    paths: Iterable[Path], readers: tuple[Reader, ...], problems: list[Problem]
) -> Iterator[Path]:
    """Every repository and every member of one, once."""
    seen: set[Path] = set()
    for path in paths:
        if not path.is_dir():
            problems.append(Problem(str(path), "is not a directory"))
            continue
        for directory in directories(path, readers, problems):
            if directory.resolve() in seen:
                continue
            for place in (*members(directory, readers, problems), directory):
                if place.resolve() not in seen:
                    seen.add(place.resolve())
                    yield place
            if len(seen) > MOST_REPOSITORIES:
                what = f"has more than {MOST_REPOSITORIES} repositories, the rest was not read"
                problems.append(Problem(str(path), what))
                return


def has_manifest(directory: Path, readers: tuple[Reader, ...]) -> bool:
    files = [*(reader.file for reader in readers), *NEEDS_CODE]
    return any((directory / file).exists() for file in files)


def directories(
    top: Path, readers: tuple[Reader, ...], problems: list[Problem], depth: int = 0
) -> Iterator[Path]:
    clone = git.is_clone(top)
    found = clone or has_manifest(top, readers)
    if found:
        yield top
    if clone or (found and depth):
        return
    try:
        below = sorted(child for child in top.iterdir() if may_enter(child))
    except OSError as error:
        problems.append(Problem(str(top), error.strerror or "cannot be read"))
        return
    if depth == DEEPEST:
        if below:
            problems.append(Problem(str(top), "is too deep, nothing below it was read"))
        return
    for child in below:
        yield from directories(child, readers, problems, depth + 1)


def members(directory: Path, readers: tuple[Reader, ...], problems: list[Problem]) -> list[Path]:
    """The packages that a repository says it has below its root."""
    found: dict[Path, None] = {}
    for reader in readers:
        try:
            patterns = reader.members(read_file(directory / reader.file))
        except ReadError:
            continue
        for pattern in patterns:
            if pattern.startswith("!"):
                for left_out in below(directory, pattern[1:]):
                    found.pop(left_out, None)
                continue
            if PurePosixPath(pattern).is_absolute() or ".." in PurePosixPath(pattern).parts:
                problems.append(Problem(str(directory), f"has a member outside it: {pattern}"))
                continue
            for path in below(directory, pattern):
                if (path / reader.file).is_file():
                    found[path] = None
    return list(found)


def below(directory: Path, pattern: str) -> list[Path]:
    """What a pattern finds below a repository. The repository itself is read anyway."""
    parts = PurePosixPath(pattern).parts
    if not parts or ".." in parts or PurePosixPath(pattern).is_absolute():
        return []
    paths = islice(directory.glob("/".join(parts)), MOST_REPOSITORIES)
    return sorted(
        path
        for path in paths
        if not SKIPPED & set(path.relative_to(directory).parts)
        and path != directory
        and path.is_dir()
        and path.resolve().is_relative_to(directory.resolve())
    )


def may_enter(path: Path) -> bool:
    return (
        not path.name.startswith(".")
        and path.name not in SKIPPED
        and not path.is_symlink()
        and path.is_dir()
    )


def read_directory(directory: Path, readers: tuple[Reader, ...], result: Scan) -> None:
    found = [reader for reader in readers if (directory / reader.file).exists()]
    done: set[str] = set()
    for reader in found:
        if reader.ecosystem in done:
            continue
        try:
            manifest = reader.parse(read_file(directory / reader.file))
        except NothingHereError:
            continue
        except ReadError as error:
            result.problems.append(Problem(str(directory / reader.file), str(error)))
        else:
            result.repositories.append(repository(directory, manifest, reader, result.problems))
        done.add(reader.ecosystem)
    if python.ECOSYSTEM not in done:
        for name, why in NEEDS_CODE.items():
            if (directory / name).exists():
                result.problems.append(Problem(str(directory / name), why))
                return
    if not done:
        result.problems.append(Problem(str(directory), "has no file that can be read in its root"))


def repository(
    directory: Path, manifest: Manifest, reader: Reader, problems: list[Problem]
) -> Repository:
    rules = RULES[manifest.ecosystem]
    notes: list[str] = []
    past = History()
    branch = changed = None
    root = clone_of(directory)
    if root:
        try:
            branch, changed = git.branch(root), git.changed(root)
            past = history(root, directory, manifest, reader)
            if not past.latest and git.is_shallow(root):
                notes.append("this is a shallow clone, which can be without its tags")
            read = {
                PurePosixPath(one.relative_to(directory))
                for one in members(directory, (reader,), [])
            }
            notes += others(root, directory, reader, read)
        except (git.GitError, UnicodeDecodeError) as error:
            problems.append(Problem(str(directory), f"git cannot read it: {error}"))
    version = manifest.release.version
    if not past.latest and version and rules.readable(version):
        past.released = {version: published(manifest, version)}
        past.latest = version
        notes.append(f"no tag was found, so {version} is taken from {reader.file}")
    return Repository(
        name=manifest.name or directory.resolve().name,
        path=directory,
        manifest=manifest,
        released=tuple(past.released.values()),
        unread=tuple(past.unread),
        latest=past.latest,
        branch=branch,
        changed=changed,
        notes=(*past.notes, *notes),
    )


def clone_of(directory: Path) -> Path | None:
    resolved = directory.resolve()
    return next((path for path in (resolved, *resolved.parents) if git.is_clone(path)), None)


def published(manifest: Manifest, version: str) -> Release:
    """What users of a version have to install, which is without the tools for development."""
    release = manifest.release

    def filled(links: composer.Links) -> composer.Links:
        return tuple((name, version if text == composer.SELF else text) for name, text in links)

    return Release(
        version,
        tuple(
            one for one in release.requirements if one.kind not in {Kind.DEVELOPMENT, Kind.PLATFORM}
        ),
        filled(release.replaces),
        filled(release.provides),
        filled(release.conflicts),
    )


@dataclass
class History:
    """The tagged versions of a package, and the ones whose needs are not known."""

    released: dict[str, Release] = field(default_factory=dict)
    unread: list[str] = field(default_factory=list)
    latest: str | None = None
    notes: list[str] = field(default_factory=list)


def history(root: Path, directory: Path, manifest: Manifest, reader: Reader) -> History:
    """All tagged versions with what each asks for, and the last one on this branch."""
    found = History()
    if not manifest.name:
        return found
    rules = RULES[manifest.ecosystem]
    versions = {
        version: tag
        for tag in git.tags(root)
        if (version := tagged_version(tag.name, manifest.name, rules, reader.prefixed_tags))
    }
    newest = rules.ordered(versions)[-MOST_TAGS:]
    if len(newest) < len(versions):
        found.notes.append(f"only the newest {MOST_TAGS} of {len(versions)} tags were read")
    file = PurePosixPath(directory.resolve().relative_to(root).as_posix()) / reader.file
    contents = git.files(root, [versions[version].commit for version in newest], file)
    parsed: dict[bytes, Manifest | None] = {}
    strangers = set()
    for version in newest:
        content = contents.get(versions[version].commit)
        if content is not None and content not in parsed:
            parsed[content] = parse_or_none(reader, content)
        old = parsed.get(content) if content is not None else None
        if old is None:
            found.unread.append(version)
        elif old.name == manifest.name:
            found.released[version] = published(old, version)
        else:
            strangers.add(version)
    if found.unread:
        count, last = len(found.unread), found.unread[-1]
        found.notes.append(
            f"what {last} asks for is not known, because {reader.file} is missing or cannot be "
            f"read there{f', and so for {count - 1} more' if count > 1 else ''}"
        )
    own = [version for version in newest if version not in strangers]
    merged = [version for version in own if versions[version].merged]
    found.latest = last_finished(merged or own, rules)
    return found


def parse_or_none(reader: Reader, content: bytes) -> Manifest | None:
    try:
        return reader.parse(content)
    except ReadError:
        return None


def last_finished(versions: list[str], rules: Rules) -> str | None:
    best = max(map(rules.stability, versions), default=0)
    return next((one for one in reversed(versions) if rules.stability(one) == best), None)


def tagged_version(tag: str, name: str, rules: Rules, prefixed: bool) -> str | None:
    """The version that a tag stands for, also as in name@1.2.3 where that is a habit."""
    short = name.rsplit("/", 1)[-1]
    prefixes = [""]
    if prefixed:
        prefixes += [f"{part}{mark}" for part in (name, short) for mark in "@-/_"]
    for prefix in prefixes:
        if tag.startswith(prefix):
            version = tag[len(prefix) :]
            bare = version[1:] if version[:1] in {"v", "V"} else version
            if bare[:1].isdigit() and rules.readable(bare):
                return bare
    return None


def others(root: Path, directory: Path, reader: Reader, read: set[PurePosixPath]) -> list[str]:
    """Names the files of the same kind that are in the clone and are not read."""
    if directory.resolve() != root:
        return []
    found = [path for path in git.paths(root) if path.endswith(f"/{reader.file}")]
    found = [
        path
        for path in found
        if not SKIPPED & set(PurePosixPath(path).parts) and PurePosixPath(path).parent not in read
    ]
    if not found:
        return []
    return [f"{len(found)} more {reader.file} in it, such as {found[0]}, were not read"]


def drop_doubles(result: Scan) -> None:
    """Two clones of one package cannot both be the package."""
    first: dict[tuple[str, str], Repository] = {}
    kept = []
    for one in result.repositories:
        key = (one.manifest.ecosystem, one.manifest.name or "")
        if one.manifest.name and key in first:
            what = f"is {one.name} as well, which was read from {first[key].path}"
            result.problems.append(Problem(str(one.path), what))
            continue
        first.setdefault(key, one)
        kept.append(one)
    result.repositories = kept
