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
    monkeypatch.setattr("upgradeorder.plan.find_npm", lambda: ("npm", "11.0.0"))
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
    monkeypatch.setattr("upgradeorder.plan.find_npm", lambda: ("npm", "11.0.0"))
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
    monkeypatch.setattr("upgradeorder.plan.find_npm", lambda: ("npm", "11.0.0"))
    save(work.known, work.data)
    result = work.run(
        "plan", work.top, "--data", work.data, "--to", "frame:^19.0.0", "--json", check=True
    )
    found = json.loads(result.stdout)["plans"][0]
    assert found["heldBack"] == []
    assert [one["repository"] for one in found["notAffected"]] == ["@acme/site"]


def test_a_repository_that_npm_installs_is_never_held_back(
    work: Work, monkeypatch: pytest.MonkeyPatch
) -> None:
    work.npm_package("frame", {"18.3.0": {}, "19.0.0": {}})
    work.npm_package("icons", {"2.0.0": {"peerDependencies": {"frame": "^18.0.0"}}})
    work.npm("@acme/shop", {"dependencies": {"frame": "^18.0.0", "icons": "^2.0.0"}})
    held = work.answer(to="frame:^19.0.0")["plans"][0]["heldBack"]
    assert [one["repository"] for one in held] == ["@acme/shop"]

    class Fake:
        def __init__(self, _planner: object, _npm: str) -> None:
            return None

        def __enter__(self) -> Self:
            return self

        def __exit__(self, *_: object) -> None:
            return None

        def run(self) -> tuple[Findings, set[str]]:
            return Findings(lenient={"@acme/shop"}), set()

    monkeypatch.setattr("upgradeorder.plan.Check", Fake)
    monkeypatch.setattr("upgradeorder.plan.find_npm", lambda: ("npm", "11.0.0"))
    save(work.known, work.data)
    result = work.run(
        "plan", work.top, "--data", work.data, "--to", "frame:^19.0.0", "--json", check=True
    )
    found = json.loads(result.stdout)["plans"][0]
    assert found["heldBack"] == []
    doubts = {one["repository"]: " ".join(one["doubts"]) for one in found["notCertain"]}
    assert "npm installs it with the wished version" in doubts["@acme/shop"]
    assert result.returncode == 3


FAKE = """#!/bin/sh
if [ "$1" = "--version" ]; then echo "${FAKE_VERSION:-6.14.18}"; exit 0; fi
{
  echo "ARGS $*"
  echo "CWD $(pwd)"
  echo "HOME $HOME"
  env | grep -i '^npm_config\\|proxy' | sed 's/^/ENV /'
  echo "PACKAGE $(cat package.json)"
} >> "$RECORD"
if [ -n "$FAKE_FAIL" ]; then echo "$FAKE_FAIL" >&2; exit 1; fi
if [ -n "$FAKE_SLEEP" ]; then echo $$ > "$FAKE_SLEEP"; sleep 60; fi
printf '{"packages":{"":{}}}' > package-lock.json
"""


def fake(tmp_path: Path) -> dict[str, str]:
    script = tmp_path / "npm"
    script.write_text(FAKE)
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    return {npmcheck.ENVIRONMENT: str(script), "RECORD": str(tmp_path / "record.txt")}


def held_world(work: Work) -> None:
    work.npm_package("frame", {"18.3.0": {}, "19.0.0": {}})
    chart = {"peerDependencies": {"frame": "^18.0.0 || ^19.0.0"}}
    work.npm_package("chart", {"1.0.0": chart, "1.1.0": {"peerDependencies": {"frame": "^18.0.0"}}})
    work.npm("@acme/shop", {"dependencies": {"frame": "^18.0.0", "chart": "^1.0.0"}}, "v1.0.0")


def played(work: Work, tmp_path: Path, **more: str) -> tuple[int, dict[str, Any], str]:
    environment = fake(tmp_path) | more
    save(work.known, work.data)
    result = work.run(
        "plan", work.top, "--data", work.data, "--to", "frame:^19.0.0", "--json",
        environment=environment, check=True,
    )  # fmt: skip
    record = Path(environment["RECORD"])
    text = record.read_text() if record.exists() else ""
    return result.returncode, json.loads(result.stdout)["plans"][0], text


@pytest.mark.skipif(sys.platform == "win32", reason="a shell script is used")
def test_the_answer_names_the_version_of_npm_that_checked_it(work: Work, tmp_path: Path) -> None:
    held_world(work)
    code, found, _ = played(work, tmp_path)
    assert (code, found["orderChecked"], found["npmVersion"]) == (0, "yes", "6.14.18")
    save(work.known, work.data)
    result = work.run(
        "plan", work.top, "--data", work.data, "--to", "frame:^19.0.0",
        environment=fake(tmp_path), check=True,
    )  # fmt: skip
    assert "Order checked with npm 6.14.18" in result.stdout


@pytest.mark.skipif(sys.platform == "win32", reason="a shell script is used")
def test_npm_is_started_safely_and_with_what_the_user_does(work: Work, tmp_path: Path) -> None:
    held_world(work)
    home = str(Path.home())
    environment = {
        "npm_config_registry": "https://elsewhere.invalid/",
        "HTTPS_PROXY": "http://proxy.invalid:3128",
    }
    before = {one.name for one in Path(tempfile_dir()).glob(f"{npmcheck.PREFIX}*")}
    _, _, text = played(work, tmp_path, **environment)
    lines = text.splitlines()
    args = next(line for line in lines if line.startswith("ARGS"))
    assert "--ignore-scripts" in args
    assert "--strict-peer-deps" in args
    assert "--package-lock-only" in args
    assert "--registry http://127.0.0.1:" in args
    assert "elsewhere.invalid" not in text
    assert "proxy.invalid" not in text.replace("NO_PROXY", "").replace("no_proxy", "")
    assert f"HOME {home}" in lines
    assert all("scripts" not in line for line in lines if line.startswith("PACKAGE"))
    config = [line for line in lines if line.startswith("ENV npm_config_user")]
    assert config
    assert all(npmcheck.PREFIX in line.split("=", 1)[1] for line in config)
    assert all(npmcheck.PREFIX in line for line in lines if line.startswith("CWD"))
    assert {one.name for one in Path(tempfile_dir()).glob(f"{npmcheck.PREFIX}*")} == before


def tempfile_dir() -> str:
    import tempfile  # noqa: PLC0415

    return tempfile.gettempdir()


@pytest.mark.skipif(sys.platform == "win32", reason="a shell script is used")
def test_the_user_asks_for_the_wished_version_and_pins_what_is_held(
    work: Work, tmp_path: Path
) -> None:
    held_world(work)
    _, found, text = played(work, tmp_path)
    shop = found["waves"][0]["repositories"][0]
    assert shop["holds"] == [{"package": "chart", "at": "1.0.0", "insteadOf": "1.1.0"}]
    packages = [line for line in text.splitlines() if line.startswith("PACKAGE")]
    assert any('"frame": "^19.0.0"' in line and '"chart": "1.0.0"' in line for line in packages)


@pytest.mark.skipif(sys.platform == "win32", reason="a shell script is used")
def test_a_failure_that_is_no_refusal_is_not_called_one(work: Work, tmp_path: Path) -> None:
    held_world(work)
    code, found, _ = played(work, tmp_path, FAKE_FAIL="npm error code ENOSPC\nnpm error no space")
    assert code == 4
    assert found["orderChecked"] == "no"
    assert "npm failed: " in found["orderNotCheckedBecause"]
    assert found["notCertain"] == []


@pytest.mark.skipif(sys.platform == "win32", reason="a shell script is used")
def test_a_refusal_with_a_code_of_npm_is_one(work: Work, tmp_path: Path) -> None:
    held_world(work)
    code, found, _ = played(work, tmp_path, FAKE_FAIL="npm error code ERESOLVE\nnpm error x")
    assert found["orderChecked"] == "yes"
    assert code == 3
    assert found["notCertain"]


def test_the_registry_listens_to_this_machine_only() -> None:
    registry = npmcheck.Registry({}, {}, {})
    try:
        assert registry.server_address[0] == "127.0.0.1"
    finally:
        registry.server_close()


def test_the_registry_says_which_version_is_latest_and_which_is_deprecated() -> None:
    old = Release("1.0.0")
    bad = Release("1.1.0", deprecated=True)
    registry = npmcheck.Registry({"x": {"1.0.0": old, "1.1.0": bad}}, {}, {"x": "1.0.0"})
    try:
        registry.stages["s"] = frozenset()
        said = registry.packument("s", "x")
    finally:
        registry.server_close()
    assert said is not None
    assert said["dist-tags"] == {"latest": "1.0.0"}
    versions: dict[str, Any] = said["versions"]  # type: ignore[assignment]
    assert "deprecated" in versions["1.1.0"]
    assert "deprecated" not in versions["1.0.0"]


def lock(**packages: dict[str, Any]) -> dict[str, Any]:
    return {"packages": {"": {}, **{key.replace("__", "/"): one for key, one in packages.items()}}}


def test_a_lock_file_with_something_missing_or_invalid_is_refused() -> None:
    ok = lock(node_modules__a={"version": "1.2.0", "peerDependencies": {"b": "^2.0.0"}})
    ok["packages"]["node_modules/b"] = {"version": "2.1.0"}
    ok["packages"][""] = {"dependencies": {"a": "^1.0.0"}}
    assert npmcheck.lock_problem(ok) is None
    ok["packages"]["node_modules/b"]["version"] = "3.0.0"
    assert "invalid: b@3.0.0 does not satisfy ^2.0.0" in str(npmcheck.lock_problem(ok))
    del ok["packages"]["node_modules/b"]
    assert "missing: b@^2.0.0" in str(npmcheck.lock_problem(ok))
    meta = {"b": {"optional": True}}
    ok["packages"]["node_modules/a"]["peerDependenciesMeta"] = meta
    assert npmcheck.lock_problem(ok) is None


@pytest.mark.skipif(sys.platform == "win32", reason="a shell script is used")
def test_a_release_that_a_repository_cannot_reach_does_not_make_a_new_call(
    work: Work, tmp_path: Path
) -> None:
    held_world(work)
    work.npm_package("leftpad", {"1.0.0": {}})
    work.npm("@acme/lone", {"dependencies": {"leftpad": "^1.0.0"}}, "v1.0.0")
    _, _, text = played(work, tmp_path)
    packages = [line for line in text.splitlines() if line.startswith("PACKAGE")]
    assert sum('"leftpad"' in line for line in packages) == 1


@pytest.mark.skipif(sys.platform == "win32", reason="a shell script is used")
def test_nothing_is_left_running_after_a_kill_and_the_next_run_cleans_up(
    work: Work, tmp_path: Path
) -> None:
    import os  # noqa: PLC0415
    import signal  # noqa: PLC0415
    import subprocess  # noqa: PLC0415
    import time  # noqa: PLC0415

    held_world(work)
    save(work.known, work.data)
    environment = os.environ | fake(tmp_path) | {"FAKE_SLEEP": str(tmp_path / "pid")}
    program = subprocess.Popen(
        [sys.executable, "-m", "upgradeorder", "plan", str(work.top), "--data", str(work.data),
         "--to", "frame:^19.0.0"],
        env=environment, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )  # fmt: skip
    pid_file = tmp_path / "pid"
    for _ in range(300):
        if pid_file.exists() and pid_file.read_text().strip():
            break
        time.sleep(0.1)
    sleeper = int(pid_file.read_text())
    left = list(Path(tempfile_dir()).glob(f"{npmcheck.PREFIX}*"))
    assert left
    os.kill(program.pid, signal.SIGKILL)
    program.wait()
    for _ in range(100):
        try:
            os.kill(sleeper, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    with pytest.raises(ProcessLookupError):
        os.kill(sleeper, 0)
    fresh = fake(tmp_path)
    work.plan(to="frame:^19.0.0")
    result = work.run(
        "plan",
        work.top,
        "--data",
        work.data,
        "--to",
        "frame:^19.0.0",
        environment=fresh,
        check=True,
    )
    assert result.returncode in {0, 3}
    assert not any(one.exists() for one in left)


def test_what_is_tried_and_how_many_calls_are_left_is_told(
    work: Work, monkeypatch: pytest.MonkeyPatch
) -> None:
    told: list[tuple[str, int, int]] = []
    monkeypatch.setattr("upgradeorder.cli.playing", lambda *one: told.append(one))
    if NPM is None:
        pytest.skip("npm is not here")
    held_world(work)
    document_for = work.run
    save(work.known, work.data)
    document_for("plan", work.top, "--data", work.data, "--to", "frame:^19.0.0", check=True)
    assert told
    assert all(total >= done for _, done, total in told)
    assert {what for what, _, _ in told} >= {"as they are today"}


@needs_npm
def test_every_step_is_played_again_after_the_last_wave(
    work: Work, monkeypatch: pytest.MonkeyPatch
) -> None:
    line_world(work, "18", "19", old=False)
    calls: list[tuple[str, frozenset[str]]] = []

    def record(_self: npmcheck.Check, label: str, released: frozenset[str]) -> str | None:
        calls.append((label, released))
        return None

    monkeypatch.setattr(npmcheck.Check, "install", record)
    document(work)
    last = [
        released
        for label, released in calls
        if label.startswith("@acme/r2\0")
        and "\0changed" in label
        and released == {"@acme/r3", "@acme/r4"}
    ]
    assert last


@needs_npm
def test_what_is_held_back_or_not_affected_is_played_after_all_releases(
    work: Work, monkeypatch: pytest.MonkeyPatch
) -> None:
    held_world(work)
    work.npm_package("leftpad", {"1.0.0": {}})
    work.npm("@acme/lone", {"dependencies": {"leftpad": "^1.0.0"}}, "v1.0.0")
    calls: list[tuple[str, frozenset[str]]] = []

    def record(_self: npmcheck.Check, label: str, released: frozenset[str]) -> str | None:
        calls.append((label, released))
        return None

    monkeypatch.setattr(npmcheck.Check, "install", record)
    save(work.known, work.data)
    work.run("plan", work.top, "--data", work.data, "--to", "frame:^19.0.0", check=True)
    assert any(label.startswith("@acme/lone\0") and released for label, released in calls)


@pytest.mark.skipif(sys.platform == "win32", reason="a shell script is used")
def test_a_repository_that_is_not_played_is_named_and_the_exit_code_says_so(
    work: Work, tmp_path: Path
) -> None:
    held_world(work)
    work.npm("@acme/other", {"dependencies": {"frame": "^18.0.0"}}, "v1.0.0")
    work.npm("@acme/linked", {"dependencies": {"frame": "^18.0.0", "@acme/other": "workspace:*"}})
    code, found, _ = played(work, tmp_path)
    checked = {
        one["repository"]: one["orderChecked"]
        for wave in found["waves"]
        for one in wave["repositories"]
    }
    assert checked["@acme/linked"] is False
    assert checked["@acme/other"] is True
    assert code == 4


def test_every_repository_that_would_be_held_back_is_tried_once_with_npm(
    work: Work, monkeypatch: pytest.MonkeyPatch
) -> None:
    work.npm_package("frame", {"18.3.0": {}, "19.0.0": {}})
    work.npm_package("icons", {"2.0.0": {"peerDependencies": {"frame": "^18.0.0"}}})
    work.npm("@acme/shop", {"dependencies": {"frame": "^18.0.0", "icons": "^2.0.0"}})
    asked: list[str] = []

    def record(_self: npmcheck.Check, label: str, _released: frozenset[str]) -> str | None:
        asked.append(label)
        return None

    monkeypatch.setattr(npmcheck.Check, "install", record)
    monkeypatch.setattr("upgradeorder.plan.find_npm", lambda: ("npm", "11.0.0"))
    save(work.known, work.data)
    result = work.run(
        "plan", work.top, "--data", work.data, "--to", "frame:^19.0.0", "--json", check=True
    )
    assert sum("\0lenient" in label for label in asked) >= 1
    found = json.loads(result.stdout)["plans"][0]
    assert found["heldBack"] == []
