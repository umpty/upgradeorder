"""Reads commits and files from a clone. Only objects are read: no hook, filter, pager or alias
runs, and nothing is fetched."""

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

SECONDS = 60
LARGEST_FILE = 16 * 1024 * 1024
FIELDS = 3
SAFE = {
    "GIT_NO_LAZY_FETCH": "1",
    "GIT_OPTIONAL_LOCKS": "0",
    "GIT_TERMINAL_PROMPT": "0",
    "GIT_ALLOW_PROTOCOL": "",
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "LC_ALL": "C",
}


class GitError(Exception):
    """The clone cannot be read."""


@dataclass(frozen=True)
class Tag:
    name: str
    commit: str
    merged: bool


def run(directory: Path, *arguments: str, data: bytes = b"") -> bytes:
    inherited = {name: text for name, text in os.environ.items() if not name.startswith("GIT_")}
    command = ["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=", "--no-pager"]
    try:
        result = subprocess.run(
            [*command, "-c", f"safe.directory={directory.resolve()}", *arguments],
            cwd=directory,
            input=data,
            capture_output=True,
            timeout=SECONDS,
            check=False,
            env=inherited | SAFE,
        )
    except FileNotFoundError as error:
        raise GitError("git is not installed") from error
    except subprocess.TimeoutExpired as error:
        raise GitError(f"git took longer than {SECONDS} seconds") from error
    if result.returncode:
        lines = result.stderr.decode(errors="replace").strip().splitlines()
        raise GitError(lines[0] if lines else f"git stopped with {result.returncode}")
    return result.stdout


def is_clone(directory: Path) -> bool:
    return (directory / ".git").exists()


def branch(directory: Path) -> str | None:
    found = run(directory, "rev-parse", "--symbolic-full-name", "HEAD").decode(errors="replace")
    name = found.strip()
    return name.removeprefix("refs/heads/") if name.startswith("refs/heads/") else None


def changed(directory: Path) -> int | None:
    """The time of the last commit, in seconds since 1970."""
    text = run(directory, "cat-file", "commit", "HEAD").decode(errors="replace")
    found = re.search(r"^committer .* (\d+) [+-]\d{4}$", text.split("\n\n")[0], re.MULTILINE)
    return int(found[1]) if found else None


def is_shallow(directory: Path) -> bool:
    return run(directory, "rev-parse", "--is-shallow-repository").strip() == b"true"


def tags(directory: Path) -> list[Tag]:
    merged = set(
        run(directory, "for-each-ref", "--merged=HEAD", "--format=%(refname)", "refs/tags")
        .decode(errors="replace")
        .splitlines()
    )
    lines = run(
        directory, "for-each-ref", "--format=%(objectname) %(*objectname) %(refname)", "refs/tags"
    )
    found = []
    for line in lines.decode(errors="replace").splitlines():
        direct, peeled, reference = line.split(" ", FIELDS - 1)
        found.append(
            Tag(reference.removeprefix("refs/tags/"), peeled or direct, reference in merged)
        )
    return found


def files(directory: Path, commits: list[str], file: PurePosixPath) -> dict[str, bytes]:
    """The content of one file in many commits. A commit without the file is left out."""
    if not commits:
        return {}
    if any(sign in str(file) for sign in "\n\r\0"):
        raise GitError("a directory in it has a line break in its name")
    questions = "".join(f"{commit}:{file}\n" for commit in commits)
    sizes = run(
        directory, "cat-file", "--batch-check=%(objecttype) %(objectsize)", data=questions.encode()
    )
    wanted = []
    for commit, line in zip(commits, sizes.decode(errors="replace").splitlines(), strict=True):
        parts = line.split()
        if parts[0] == "blob" and parts[1].isdigit() and int(parts[1]) <= LARGEST_FILE:
            wanted.append((commit, int(parts[1])))
    answer = run(
        directory,
        "cat-file",
        "--batch=%(objectsize)",
        data="".join(f"{commit}:{file}\n" for commit, _ in wanted).encode(),
    )
    found = {}
    position = 0
    for commit, size in wanted:
        position = answer.index(b"\n", position) + 1
        found[commit] = answer[position : position + size]
        position += size + 1
    return found


def paths(directory: Path) -> list[str]:
    """All file names in the last commit."""
    listed = run(directory, "ls-tree", "-r", "-z", "--name-only", "--full-tree", "HEAD")
    return listed.decode(errors="replace").split("\0")
