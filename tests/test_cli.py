import os
import subprocess
import sys
from importlib.metadata import version
from pathlib import Path

import pytest
from tests.work import SCRIPT, Work


def test_prints_version(work: Work) -> None:
    assert work.run("--version").stdout == f"{version('upgradeorder')}\n"


@pytest.mark.parametrize("command", [[], ["plan"], ["fetch"]])
def test_help_names_the_exit_codes(work: Work, command: list[str]) -> None:
    result = work.run(*command, "--help")
    assert result.returncode == 0
    assert "exit codes: 0" in " ".join(result.stdout.split())


@pytest.mark.parametrize(
    "arguments", [[], ["--unknown"], ["plan"], ["plan", "."], ["plan", ".", "--t", "a:1"], ["x"]]
)
def test_wrong_usage_is_explained(work: Work, arguments: list[str]) -> None:
    result = work.run(*arguments)
    assert result.returncode == 2
    assert result.stderr.startswith("usage: upgradeorder")


def test_stops_quietly_when_output_is_closed() -> None:
    reader, writer = os.pipe()
    os.close(reader)
    try:
        result = subprocess.run(
            [SCRIPT, "--version"], check=False, stdout=writer, stderr=subprocess.PIPE
        )
    finally:
        os.close(writer)
    assert (result.returncode, result.stderr) == (0, b"")


def test_reports_output_that_cannot_be_written() -> None:
    with Path(os.devnull).open("rb") as read_only:
        result = subprocess.run(
            [SCRIPT, "--version"],
            check=False,
            stdout=read_only,
            stderr=subprocess.PIPE,
            text=True,
        )
    assert result.returncode == 1
    assert result.stderr.startswith("upgradeorder: ")


@pytest.mark.skipif(sys.platform == "win32", reason="there is no shell that closes it")
def test_fails_without_output() -> None:
    result = subprocess.run(["/bin/sh", "-c", '"$0" >&-', SCRIPT], check=False, capture_output=True)
    assert result.returncode == 1
    assert result.stderr.endswith(b": there is no standard output\n")


def test_a_directory_without_repositories_fails(work: Work) -> None:
    result = work.plan()
    assert result.returncode == 1
    assert "no repository was found" in result.stderr


def test_data_that_cannot_be_read_fails(work: Work) -> None:
    work.composer("acme/log", {}, "1.0.0")
    for content, message in (
        ("{", "is not JSON"),
        ('{"format": 99}', "was not made by this version"),
        ('{"format": 1, "packages": {"composer": {"a/b": [1]}}}', "something else than versions"),
        ('{"format": 1, "packages": {"composer": {"a/b": [{"versions": [1]}]}}}', "not text"),
        (
            '{"format": 1, "packages": {"composer": {"a/b": [{"requires": [["c"]]}]}}}',
            "not complete",
        ),
    ):
        work.data.write_text(content)
        result = work.run("plan", work.top, "--data", work.data, "--to", "a/*:^1.0")
        assert result.returncode == 1
        assert message in result.stderr
        assert "Traceback" not in result.stderr


def test_several_wishes_give_several_plans(work: Work) -> None:
    work.frame()
    work.composer("acme/log", {"frame/core": "^7.0"}, "1.0.0")
    result = work.plan("--to", "php:8.4")
    assert result.stdout.count("Wave 1: can go now") == 2
