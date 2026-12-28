"""Finds the lists for pip in a repository, and the lists that those refer to."""

import re
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from upgradeorder.read.values import ReadError, read_file

MAIN = "requirements.txt"
MOST = 200
REFERENCE = re.compile(r"(-r|--requirement|-c|--constraint)[=\s]*[\"']?([^\s\"']+)")
INDEX = re.compile(
    r"(?:-i|-f|--(?!no-)[a-z-]*index[a-z-]*|--pypi-url|--find-l[a-z-]*)[=\s]*(\S+)", re.IGNORECASE
)


@dataclass(frozen=True)
class List:
    """A list, whether requirements.txt brings it, and whether it only sets limits."""

    name: str
    content: bytes
    is_main: bool
    only_limits: bool


@dataclass
class Found:
    files: list[List] = field(default_factory=list)
    troubles: list[tuple[str, str]] = field(default_factory=list)

    def names(self) -> set[str]:
        return {one.name for one in self.files}


def lines_of(content: bytes) -> list[str]:
    try:
        joined = re.sub(r"\\\r?\n", " ", content.decode("utf-8-sig"))
    except UnicodeDecodeError as error:
        raise ReadError("is not UTF-8") from error
    lines = [re.sub(r"(^|\s)#.*$", "", line).strip() for line in joined.splitlines()]
    return [line for line in lines if line]


def find(directory: Path) -> Found:
    """The lists in the usual places, and everything that they refer to in the repository."""
    found = Found()
    usual = {
        path.relative_to(directory).as_posix()
        for pattern in ("*requirements*.txt", "requirements/*.txt")
        for path in directory.glob(pattern)
        if "constraint" not in path.name
    }
    waiting = [(name, name == MAIN, False) for name in sorted(usual, key=lambda one: one != MAIN)]
    seen: set[tuple[str, bool]] = set()
    for name, is_main, only_limits in waiting:
        if (name, only_limits) in seen:
            continue
        seen.add((name, only_limits))
        if len(seen) > MOST:
            found.troubles.append((name, "is one of too many lists"))
            break
        try:
            content = read_file(directory / name)
            lines = lines_of(content)
        except ReadError as error:
            found.troubles.append((name, str(error)))
            continue
        found.files.append(List(name, content, is_main, only_limits))
        for line in lines:
            if match := REFERENCE.match(line):
                other = beside(directory, name, match[2])
                if other is None:
                    found.troubles.append((name, f"refers to {match[2]}, which is outside it"))
                else:
                    limits = only_limits or match[1] in {"-c", "--constraint"}
                    waiting.append((other, is_main, limits))
    return found


def beside(directory: Path, name: str, other: str) -> str | None:
    """The place of another list in the repository, or nothing when it is not in there."""
    if "://" in other or "${" in other or PurePosixPath(other).is_absolute():
        return None
    top = directory.resolve()
    target = (directory / name).parent / other
    resolved = target.parent.resolve() / target.name
    return resolved.relative_to(top).as_posix() if resolved.is_relative_to(top) else None
