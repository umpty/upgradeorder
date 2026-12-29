"""The order of npm repositories is played with npm, and what cannot be played is said."""

import json
import shutil
import stat
import sys
from pathlib import Path
from typing import Any, Self

import pytest
from tests.test_npm import line_world, plan
from tests.work import Work

from upgradeorder import npmcheck
from upgradeorder.known import save
from upgradeorder.model import Kind, Release, Requirement
from upgradeorder.npmcheck import Findings

NPM = shutil.which("npm")
needs_npm = pytest.mark.skipif(NPM is None, reason="npm is not here")


def document(
    work: Work, *arguments: str, environment: dict[str, str] | None = None
) -> tuple[int, dict[str, Any]]:
    save(work.known, work.data)
    result = work.run(
        "plan",
        work.top,
        "--data",
        work.data,
        "--to",
        "core:^19.0.0",
        "--json",
        *arguments,
        environment=environment,
        check=True,
    )
    return result.returncode, json.loads(result.stdout)["plans"][0]


def test_without_npm_the_order_is_not_called_ready(work: Work) -> None:
    line_world(work, "18", "19", old=False)
    code, found = document(work, environment={npmcheck.ENVIRONMENT: "/nowhere/npm"})
    assert code == 4
    assert found["orderChecked"] == "no"
    assert "not on this machine" in found["orderNotCheckedBecause"]
    assert {one["orderChecked"] for wave in found["waves"] for one in wave["repositories"]} == {
        False
    }
    text = work.run(
        "plan",
        work.top,
        "--data",
        work.data,
        "--to",
        "core:^19.0.0",
        check=True,
        environment={npmcheck.ENVIRONMENT: "/nowhere/npm"},
    )
    assert "Order not checked with npm, because npm is not on this machine" in text.stdout
    assert "order not checked with npm" in text.stdout
    assert text.returncode == 4


def test_leaving_the_check_out_is_said_and_is_no_error(work: Work) -> None:
    line_world(work, "18", "19", old=False)
    found = plan(work, to="core:^19.0.0")
    assert found["orderChecked"] == "left out"
    assert work.plan(to="core:^19.0.0").returncode == 0


@pytest.mark.skipif(sys.platform == "win32", reason="a shell script is used")
def test_npm_that_hangs_is_not_waited_for(
    work: Work, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = tmp_path / "npm"
    fake.write_text(
        '#!/bin/sh\nif [ "$1" = "--version" ]; then echo 11.0.0; exit 0; fi\nsleep 30\n'
    )
    fake.chmod(fake.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setattr(npmcheck, "TIME_LIMIT", 1)
    line_world(work, "18", "19", old=False)
    code, found = document(work, environment={npmcheck.ENVIRONMENT: str(fake)})
    assert code == 4
    assert found["orderNotCheckedBecause"] == "npm did not finish in time"


def test_a_step_that_npm_refuses_is_put_later_and_played_again(
    work: Work, monkeypatch: pytest.MonkeyPatch
) -> None:
    line_world(work, "18", "19", old=False)
    first = [["@acme/r2"], ["@acme/r4"], ["@acme/r3"]]
    assert work.waves(to="core:^19.0.0") == first
    rounds: list[Findings] = []

    class Fake:
        def __init__(self, _planner: object, _npm: str) -> None:
            return None

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def run(self) -> tuple[Findings, set[str]]:
            found = (
                Findings() if rounds else Findings(victims={"@acme/r3": frozenset({"@acme/r2"})})
            )
            rounds.append(found)
            return found, set()

    monkeypatch.setattr("upgradeorder.plan.Check", Fake)
    monkeypatch.setattr("upgradeorder.plan.find_npm", lambda: "npm")
    code, found = document(work)
    assert code == 0
    assert found["orderChecked"] == "yes"
    assert len(rounds) == 2
    order = [[one["repository"] for one in wave["repositories"]] for wave in found["waves"]]
    assert order.index(["@acme/r3"]) < order.index(["@acme/r2"])


def test_what_npm_refuses_in_the_end_is_not_certain_with_its_own_reason(
    work: Work, monkeypatch: pytest.MonkeyPatch
) -> None:
    line_world(work, "18", "19", old=False)

    class Fake:
        def __init__(self, _planner: object, _npm: str) -> None:
            return None

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def run(self) -> tuple[Findings, set[str]]:
            return Findings(stuck={"@acme/r2": "ERESOLVE could not resolve"}), set()

    monkeypatch.setattr("upgradeorder.plan.Check", Fake)
    monkeypatch.setattr("upgradeorder.plan.find_npm", lambda: "npm")
    code, found = document(work)
    unsure = {one["repository"]: one["doubts"] for one in found["notCertain"]}
    assert code == 3
    assert "npm refuses it at its own turn: ERESOLVE could not resolve" in unsure["@acme/r2"]


def test_a_mistake_in_the_program_ends_with_a_clear_error_and_no_plan(
    work: Work, monkeypatch: pytest.MonkeyPatch
) -> None:
    line_world(work, "18", "19", old=False)

    def broken(*_: object) -> None:
        raise KeyError("@frame/dom")

    monkeypatch.setattr("upgradeorder.plan.Planner.solve_once", broken)
    result = work.plan(to="core:^19.0.0")
    assert result.returncode == 1
    assert result.stdout == ""
    assert "no plan was made, because of an error in the program (KeyError)" in result.stderr
    assert "Traceback" not in result.stderr


def test_what_a_registry_says_about_a_release() -> None:
    release = Release(
        "1.0.0",
        (
            Requirement("a", "^1.0.0"),
            Requirement("b", "2.x", Kind.PEER, optional=True),
            Requirement("node", ">=20", Kind.ENGINE),
        ),
    )
    said = npmcheck.manifest_of(release)
    assert said["dependencies"] == {"a": "^1.0.0"}
    assert said["peerDependencies"] == {"b": "2.x"}
    assert said["peerDependenciesMeta"] == {"b": {"optional": True}}
    assert said["engines"] == {"node": ">=20"}


def test_what_npm_says_is_short_and_clean() -> None:
    text = (
        "npm error code ERESOLVE\nnpm error Could not resolve\x1b[31m x\nnpm error A complete log"
    )
    said = npmcheck.reason_of(text)
    assert said.startswith("Could not resolve")
    assert "\x1b" not in said


@needs_npm
def test_a_release_that_npm_says_breaks_a_repository_is_not_called_certain(work: Work) -> None:
    """The model puts r4 before r3, and npm refuses r3 as it is after the release of r4."""
    line_world(work, "18", "19", old=False)
    off = plan(work, to="core:^19.0.0")
    assert [[one["repository"] for one in wave["repositories"]] for wave in off["waves"]] == [
        ["@acme/r2"],
        ["@acme/r4"],
        ["@acme/r3"],
    ]
    code, found = document(work)
    assert (code, found["orderChecked"]) == (3, "yes")
    assert [one["repository"] for wave in found["waves"] for one in wave["repositories"]] == [
        "@acme/r2"
    ]
    assert {one["repository"] for one in found["notCertain"]} == {"@acme/r3", "@acme/r4"}


def test_a_break_that_the_model_claims_and_npm_does_not_see_is_dropped(
    work: Work, monkeypatch: pytest.MonkeyPatch
) -> None:
    work.npm_package("frame", {"18.3.0": {}, "19.0.0": {}, "19.2.0": {}})
    core = {"frame": "^18.0.0"}
    newest = {"dependencies": {"part": "^9.0.0"}}
    work.npm_package("table", {"1.0.0": {"peerDependencies": core}, "2.0.0": {}, "2.1.0": newest})
    work.npm_package("part", {"1.0.0": {}})
    work.npm("@acme/ui", {"dependencies": {**core, "table": "^1.0.0"}}, "v1.0.0")
    work.npm_package("form", {"1.0.0": {"dependencies": {"@acme/ui": "^1.0.0"}}})
    work.npm("@acme/site", {"dependencies": {"form": "^1.0.0"}})
    before = work.answer(to="frame:^19.0.0")["plans"][0]
    assert before["heldBack"][0]["onlyAfterTheseReleases"] is True
    rounds: list[int] = []

    class Fake:
        def __init__(self, _planner: object, _npm: str) -> None:
            return None

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def run(self) -> tuple[Findings, set[str]]:
            rounds.append(1)
            return Findings(cleared={"@acme/site"} if len(rounds) == 1 else set()), set()

    monkeypatch.setattr("upgradeorder.plan.Check", Fake)
    monkeypatch.setattr("upgradeorder.plan.find_npm", lambda: "npm")
    save(work.known, work.data)
    result = work.run(
        "plan", work.top, "--data", work.data, "--to", "frame:^19.0.0", "--json", check=True
    )
    found = json.loads(result.stdout)["plans"][0]
    assert found["heldBack"] == []
    assert [one["repository"] for one in found["notAffected"]] == ["@acme/site"]
