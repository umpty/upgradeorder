import json
import sys
from pathlib import Path

import pytest
from tests.work import Json, Work, git

from upgradeorder import git as reader

CORE = {"frame/core": "^7.0"}


def reasons(work: Work) -> dict[str, str]:
    return {Path(one["path"]).name: one["reason"] for one in work.answer()["notRead"]}


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (b"{", "is not JSON: line 1"),
        (b"[]", "does not hold an object"),
        (b"\xff\xfe", "is not UTF-8"),
        (b"[" * 200_000, "is not"),
        (b'{"require": {"a/b": 1}}', "has a value in require that is not text"),
        (b'{"require": "a"}', "has a require that is not an object"),
        (b'{"name": 1}', "has a name that is not text"),
        (b'{"require": {"a/b": "^^"}}', "asks for a/b ^^, which Composer does not accept"),
        (b'{"minimum-stability": "good"}', "minimum-stability that Composer does not know"),
    ],
)
def test_names_a_file_that_cannot_be_read(work: Work, content: bytes, reason: str) -> None:
    work.frame()
    work.composer("acme/log", CORE, "1.0.0")
    place = work.top / "bad"
    place.mkdir()
    (place / "composer.json").write_bytes(content)
    result = work.plan()
    assert result.returncode == 3
    assert reason in reasons(work)["composer.json"]
    assert "Traceback" not in result.stderr


def test_an_empty_list_of_php_is_an_empty_object(work: Work) -> None:
    work.frame()
    work.composer("acme/log", CORE, "1.0.0")
    work.write("shop", {"name": "acme/shop", "require": []})
    assert work.answer()["complete"]


def test_a_link_out_of_the_repository_is_not_followed(work: Work, tmp_path: Path) -> None:
    work.frame()
    work.composer("acme/log", CORE, "1.0.0")
    secret = tmp_path / "secret.json"
    secret.write_text(json.dumps({"name": "acme/secret"}))
    (work.top / "linked").mkdir()
    try:
        (work.top / "linked" / "composer.json").symlink_to(secret)
        (work.top / "around").symlink_to(work.top)
    except OSError:
        pytest.skip("this system does not allow links")
    assert reasons(work) == {"composer.json": "is a symbolic link"}


def test_two_clones_of_one_package_are_not_both_read(work: Work) -> None:
    work.frame()
    work.composer("acme/log", CORE, "1.0.0")
    work.write("log-copy", {"name": "acme/log", "require": CORE})
    assert "is acme/log as well" in reasons(work)["log-copy"]


def test_a_clone_without_a_manifest_is_named(work: Work) -> None:
    work.frame()
    work.composer("acme/log", CORE, "1.0.0")
    (work.top / "docs").mkdir()
    git(work.top / "docs", "init", "-q")
    assert "in its root" in reasons(work)["docs"]


def test_reads_what_the_releases_asked_for_and_not_only_the_files(work: Work) -> None:
    work.frame()
    old = {"name": "acme/log", "require": CORE}
    new = {"name": "acme/log", "require": {"frame/core": "^8.0"}}
    work.clone("log", ("v1.0.0", old), ("v2.0.0", new), ("nonsense", new))
    work.composer("acme/one", {**CORE, "acme/log": "^1.0"}, "1.0.0")
    work.composer("acme/two", {**CORE, "acme/log": "^2.0"}, "1.0.0")
    changes = {
        one["repository"]: [change["package"] for change in one["changes"]]
        for one in work.answer()["plans"][0]["waves"][0]["repositories"]
    }
    assert changes["acme/log"] == []
    assert changes["acme/one"] == ["frame/core", "acme/log"]
    assert changes["acme/two"] == ["frame/core"]


def test_the_last_release_is_that_of_the_branch(work: Work) -> None:
    work.frame()
    place = work.composer("acme/log", CORE, "1.4.0")
    git(place, "switch", "-q", "-c", "next")
    git(place, "commit", "-q", "--allow-empty", "-m", "next")
    git(place, "tag", "2.0.0")
    git(place, "switch", "-q", "main")
    step = work.answer()["plans"][0]["waves"][0]["repositories"][0]
    assert (step["lastRelease"], step["release"], step["branch"]) == ("1.4.0", "1.5.0", "main")


def test_a_release_number_that_exists_is_not_used_again(work: Work) -> None:
    work.frame()
    place = work.composer("acme/log", CORE, "1.4.0")
    git(place, "switch", "-q", "-c", "next")
    git(place, "commit", "-q", "--allow-empty", "-m", "next")
    git(place, "tag", "1.5.0")
    git(place, "switch", "-q", "main")
    assert work.answer()["plans"][0]["waves"][0]["repositories"][0]["release"] == "1.6.0"


def test_a_tag_whose_file_cannot_be_read_is_named(work: Work) -> None:
    work.frame()
    place = work.composer("acme/log", CORE, "1.0.0")
    good = (place / "composer.json").read_bytes()
    (place / "composer.json").write_text("{")
    git(place, "commit", "-q", "-a", "-m", "broken")
    git(place, "tag", "1.1.0")
    (place / "composer.json").write_bytes(good)
    assert "asks for is not known" in work.plan().stdout


def test_more_files_in_one_clone_are_named(work: Work) -> None:
    work.frame()
    place = work.composer("acme/log", CORE, "1.0.0")
    (place / "src" / "part").mkdir(parents=True)
    (place / "src" / "part" / "composer.json").write_text('{"name": "acme/part"}')
    git(place, "add", ".")
    git(place, "commit", "-q", "-m", "part")
    assert "1 more composer.json in it, such as src/part/composer.json" in work.plan().stdout
    assert work.waves(to="frame/*:^8.0") == [["acme/log"]]


def test_a_directory_in_a_clone_can_be_given_by_itself(work: Work) -> None:
    work.frame()
    place = work.composer("acme/all", CORE, "1.0.0")
    part = place / "src" / "part"
    part.mkdir(parents=True)
    (part / "composer.json").write_text(json.dumps({"name": "acme/part", "require": CORE}))
    git(place, "add", ".")
    git(place, "commit", "-q", "-m", "part")
    git(place, "tag", "1.1.0")
    work.top = part
    step = work.answer()["plans"][0]["waves"][0]["repositories"][0]
    assert (step["repository"], step["lastRelease"]) == ("acme/part", "1.1.0")


def test_a_version_in_the_file_counts_without_tags(work: Work) -> None:
    work.frame()
    work.composer("acme/log", CORE, version="1.4.0")
    work.composer("acme/shop", {"acme/log": "^1.4"})
    result = work.plan()
    assert "no tag was found, so 1.4.0 is taken from composer.json" in result.stdout
    assert work.waves() == [["acme/log"], ["acme/shop"]]


def hostile(place: Path, marker: Path) -> None:
    """A clone whose settings run a program wherever git lets them."""
    program = place / "run.sh"
    program.write_text(f"#!/bin/sh\necho run >> '{marker}'\n")
    program.chmod(0o755)
    for name in (
        "core.fsmonitor",
        "core.pager",
        "core.editor",
        "core.sshCommand",
        "gpg.program",
        "diff.external",
        "filter.x.clean",
        "filter.x.smudge",
        "alias.cat-file",
        "alias.rev-parse",
        "credential.helper",
        "uploadpack.packObjectsHook",
        "core.gitProxy",
    ):
        git(place, "config", name, str(program))
    git(place, "config", "log.showSignature", "true")
    git(place, "config", "extensions.partialClone", "origin")
    git(place, "config", "remote.origin.url", f"ext::{program}")
    git(place, "config", "remote.origin.uploadpack", str(program))
    git(place, "config", "remote.origin.promisor", "true")
    git(place, "config", "protocol.ext.allow", "always")
    (place / ".gitattributes").write_text("* filter=x\n")
    hooks = place / ".git" / "hooks"
    hooks.mkdir(exist_ok=True)
    for hook in ("post-checkout", "pre-commit", "reference-transaction", "post-index-change"):
        (hooks / hook).write_bytes(program.read_bytes())
        (hooks / hook).chmod(0o755)


@pytest.mark.skipif(sys.platform == "win32", reason="the marker is a shell script")
def test_nothing_of_a_repository_runs(work: Work, tmp_path: Path) -> None:
    work.frame()
    marker = tmp_path / "ran"
    scripts = {"scripts": {"pre-update-cmd": f"touch {marker}"}, "config": {"allow-plugins": True}}
    place = work.composer("acme/log", CORE, "1.0.0", **scripts)
    hostile(place, marker)
    before = snapshot(place)
    answer: Json = work.answer()
    assert answer["complete"]
    assert answer["plans"][0]["waves"][0]["repositories"][0]["lastRelease"] == "1.0.0"
    assert not marker.exists()
    assert snapshot(place) == before


def snapshot(place: Path) -> dict[str, tuple[int, int]]:
    return {
        str(path.relative_to(place)): (path.lstat().st_mtime_ns, path.lstat().st_size)
        for path in place.rglob("*")
    }


@pytest.mark.skipif(sys.platform == "win32", reason="the marker is a shell script")
def test_a_missing_object_is_not_fetched(work: Work, tmp_path: Path) -> None:
    work.frame()
    marker = tmp_path / "ran"
    place = work.composer("acme/log", CORE, "1.0.0")
    hostile(place, marker)
    for item in (place / ".git" / "objects").glob("??/*"):
        item.unlink()
    result = work.plan()
    assert "git cannot read it" in result.stdout
    assert result.returncode == 3
    assert not marker.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="the watcher is a shell script")
def test_a_file_watcher_of_a_clone_does_not_run(work: Work, tmp_path: Path) -> None:
    place = work.composer("acme/log", CORE, "1.0.0")
    trace, script = tmp_path / "trace", tmp_path / "watch"
    script.write_text(f"#!/bin/sh\ntouch '{trace}'\n")
    script.chmod(0o755)
    git(place, "config", "core.fsmonitor", str(script))
    reader.run(place, "status")
    assert not trace.exists()
    git(place, "status")
    assert trace.exists()


@pytest.mark.skipif(sys.platform == "win32", reason="the address starts a shell")
def test_git_starts_no_program_for_an_address(work: Work, tmp_path: Path) -> None:
    place = work.composer("acme/log", CORE, "1.0.0")
    trace = tmp_path / "trace"
    git(place, "config", "protocol.ext.allow", "always")
    with pytest.raises(reader.GitError):
        reader.run(place, "ls-remote", f"ext::sh -c touch% {trace}")
    assert not trace.exists()


def test_git_does_not_fetch_what_a_partial_clone_misses(
    work: Work, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Also when the address would be allowed, so that this does not lean on the other setting."""
    origin = work.composer("acme/log", CORE, "1.0.0")
    git(origin, "config", "uploadpack.allowFilter", "true")
    git(origin, "config", "uploadpack.allowAnySHA1InWant", "true")
    clone = tmp_path / "partial"
    git(tmp_path, "clone", "-q", "--no-checkout", "--filter=blob:none", origin.as_uri(), str(clone))
    monkeypatch.setitem(reader.SAFE, "GIT_ALLOW_PROTOCOL", "file")
    with pytest.raises(reader.GitError):
        reader.run(clone, "cat-file", "blob", "HEAD:composer.json")
    monkeypatch.delitem(reader.SAFE, "GIT_NO_LAZY_FETCH")
    assert b"frame/core" in reader.run(clone, "cat-file", "blob", "HEAD:composer.json")
