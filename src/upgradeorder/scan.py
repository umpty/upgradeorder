"""Finds repositories below directories and reads what they say. No code of them runs."""

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from itertools import islice
from pathlib import Path, PurePosixPath

from upgradeorder import git
from upgradeorder.model import Kind, Manifest, Problem, Release, Repository
from upgradeorder.read import composer, npm
from upgradeorder.read.values import ReadError, read_file
from upgradeorder.rules import RULES
from upgradeorder.rules.base import Rules

SKIPPED = {"node_modules", "vendor", "venv", "__pycache__", "dist", "build"}
DEEPEST = 4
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
)


@dataclass
class Scan:
    repositories: list[Repository] = field(default_factory=list)
    problems: list[Problem] = field(default_factory=list)


def scan(paths: Iterable[Path], readers: tuple[Reader, ...] = READERS) -> Scan:
    result = Scan()
    seen: set[Path] = set()
    for path in paths:
        if not path.is_dir():
            result.problems.append(Problem(str(path), "is not a directory"))
            continue
        for directory in directories(path, readers, result.problems):
            resolved = directory.resolve()
            if resolved in seen:
                continue
            seen.add(resolved)
            for member in members(directory, readers, result.problems):
                if member.resolve() not in seen:
                    seen.add(member.resolve())
                    read_directory(member, readers, result)
            if len(seen) > MOST_REPOSITORIES:
                what = f"has more than {MOST_REPOSITORIES} repositories, the rest was not read"
                result.problems.append(Problem(str(path), what))
                return result
            read_directory(directory, readers, result)
    drop_doubles(result)
    return result


def has_manifest(directory: Path, readers: tuple[Reader, ...]) -> bool:
    return any((directory / reader.file).exists() for reader in readers)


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
    paths = islice(directory.glob(pattern.strip("/") or "."), MOST_REPOSITORIES)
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
    if not found:
        files = " or ".join(reader.file for reader in readers)
        result.problems.append(Problem(str(directory), f"has no {files} in its root"))
    for reader in found:
        try:
            manifest = reader.parse(read_file(directory / reader.file))
        except ReadError as error:
            result.problems.append(Problem(str(directory / reader.file), str(error)))
            continue
        result.repositories.append(repository(directory, manifest, reader, result.problems))


def repository(
    directory: Path, manifest: Manifest, reader: Reader, problems: list[Problem]
) -> Repository:
    rules = RULES[manifest.ecosystem]
    notes: list[str] = []
    released: dict[str, Release] = {}
    latest = branch = changed = None
    root = clone_of(directory)
    if root:
        try:
            branch, changed = git.branch(root), git.changed(root)
            released, latest = releases(root, directory, manifest, reader, notes)
            if not released and git.is_shallow(root):
                notes.append("this is a shallow clone, which can be without its tags")
            read = {
                PurePosixPath(one.relative_to(directory))
                for one in members(directory, (reader,), [])
            }
            notes += others(root, directory, reader, read)
        except (git.GitError, UnicodeDecodeError) as error:
            problems.append(Problem(str(directory), f"git cannot read it: {error}"))
    version = manifest.release.version
    if not released and version and rules.readable(version):
        released = {version: published(manifest, version)}
        latest = version
        notes.append(f"no tag was found, so {version} is taken from {reader.file}")
    return Repository(
        name=manifest.name or directory.resolve().name,
        path=directory,
        manifest=manifest,
        released=tuple(released.values()),
        latest=latest,
        branch=branch,
        changed=changed,
        notes=tuple(notes),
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


def releases(
    root: Path, directory: Path, manifest: Manifest, reader: Reader, notes: list[str]
) -> tuple[dict[str, Release], str | None]:
    """All tagged versions with what each asks for, and the last one on this branch."""
    if not manifest.name:
        return {}, None
    rules = RULES[manifest.ecosystem]
    versions = {
        version: tag
        for tag in git.tags(root)
        if (version := tagged_version(tag.name, manifest.name, rules, reader.prefixed_tags))
    }
    newest = rules.ordered(versions)[-MOST_TAGS:]
    if len(newest) < len(versions):
        notes.append(f"only the newest {MOST_TAGS} of {len(versions)} tags were read")
    file = PurePosixPath(directory.resolve().relative_to(root).as_posix()) / reader.file
    contents = git.files(root, [versions[version].commit for version in newest], file)
    parsed: dict[bytes, Manifest | None] = {}
    found = {}
    unread = []
    for version in newest:
        content = contents.get(versions[version].commit)
        if content is None:
            continue
        if content not in parsed:
            parsed[content] = parse_or_none(reader, content)
        old = parsed[content]
        if old is None:
            unread.append(version)
        elif old.name == manifest.name:
            found[version] = published(old, version)
    if unread:
        notes.append(f"{reader.file} cannot be read in {len(unread)} tags, such as {unread[-1]}")
    merged = [version for version in found if versions[version].merged]
    return found, last_finished(merged or list(found), rules)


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
