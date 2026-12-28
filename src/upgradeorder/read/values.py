"""Typed access to the content of files that anybody can have written."""

import json
from collections.abc import Mapping
from pathlib import Path

LARGEST_FILE = 16 * 1024 * 1024


class ReadError(Exception):
    """A file cannot be read or does not hold what it should."""


class NothingHereError(ReadError):
    """The file is fine and has nothing about dependencies in it."""

    def __init__(self) -> None:
        super().__init__("says nothing about dependencies")


def is_there(path: Path) -> bool:
    """Also a link that leads nowhere is there."""
    return path.is_symlink() or path.exists()


def read_file(path: Path) -> bytes:
    """Reads a regular file. Links are not followed: they can lead out of the repository."""
    try:
        if path.is_symlink():
            raise ReadError("is a symbolic link")
        if not path.exists():
            raise ReadError("is not there")
        if not path.is_file():
            raise ReadError("is not a regular file")
        if path.stat().st_size > LARGEST_FILE:
            raise ReadError(f"is larger than {LARGEST_FILE // 1024 // 1024} MB")
        return path.read_bytes()
    except OSError as error:
        raise ReadError(error.strerror or "cannot be read") from error


def parse_json(content: bytes) -> Mapping[str, object]:
    try:
        parsed = json.loads(content.decode("utf-8-sig"))
    except UnicodeDecodeError as error:
        raise ReadError("is not UTF-8") from error
    except json.JSONDecodeError as error:
        raise ReadError(f"is not JSON: line {error.lineno}, {error.msg}") from error
    except (RecursionError, ValueError) as error:
        raise ReadError("is not usable JSON") from error
    if not isinstance(parsed, dict):
        raise ReadError("does not hold an object")
    return parsed


def table(values: Mapping[str, object], name: str) -> Mapping[str, object]:
    """A part that is an object. PHP writes an empty one as a list."""
    found = values.get(name)
    if found is None or found == []:
        return {}
    if not isinstance(found, dict):
        raise ReadError(f"has a {name} that is not an object")
    return found


def texts(values: Mapping[str, object], name: str) -> dict[str, str]:
    """A part with only text in it, such as names with constraints."""
    found = {}
    for key, value in table(values, name).items():
        if not isinstance(value, str):
            raise ReadError(f"has a value in {name} that is not text")
        found[key] = value
    return found


def text(values: Mapping[str, object], name: str) -> str | None:
    found = values.get(name)
    if found is not None and not isinstance(found, str):
        raise ReadError(f"has a {name} that is not text")
    return found


def items(values: Mapping[str, object], name: str) -> list[object]:
    found = values.get(name)
    if found is None:
        return []
    if not isinstance(found, list):
        raise ReadError(f"has a {name} that is not a list")
    return found
