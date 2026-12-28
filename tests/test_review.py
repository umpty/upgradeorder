"""An answer is only certain when everything that it depends on was read."""

import json
from pathlib import Path

import pytest
from tests.work import Json, Work, git

from upgradeorder.cli import DONE, NOT_CERTAIN

PROJECT = '[project]\nname = "{}"\nversion = "0"\ndependencies = [{}]\n'


def project(name: str, *needs: str, more: str = "") -> str:
    return PROJECT.format(name, ", ".join(f"'{need}'" for need in needs)) + more


@pytest.fixture
def frame(work: Work) -> Work:
    """The same package for all three package managers, in an old and a new version."""
    work.package("fw/core", {"7.0.0": {}, "8.0.0": {}})
    work.npm_package("frame", {"18.0.0": {}, "19.0.0": {}})
    work.python_package("frame", {"2.0.0": {}, "3.0.0": {}})
    return work


def answers(work: Work, to: str) -> tuple[Json, int]:
    result = work.plan("--json", to=to)
    return json.loads(result.stdout)["plans"][0], result.returncode


def names(plan: Json, part: str) -> list[str]:
    if part == "waves":
        return [one["repository"] for wave in plan["waves"] for one in wave["repositories"]]
    return [one["repository"] for one in plan[part]]


@pytest.mark.parametrize(
    "asked", ["catalog:", "next", "github:facebook/frame#main", "git+https://host.invalid/frame"]
)
def test_an_npm_dependency_that_has_no_version_is_not_certain(frame: Work, asked: str) -> None:
    frame.npm("app", {"dependencies": {"frame": asked}})
    plan, code = answers(frame, "frame:^19.0.0")
    assert (names(plan, "notCertain"), names(plan, "notAffected"), code) == (["app"], [], 3)


def test_a_branch_or_an_address_is_not_certain(frame: Work) -> None:
    frame.composer("acme/app", {"fw/core": "7.x-dev"})
    plan, code = answers(frame, "fw/core:^8.0")
    assert (names(plan, "notCertain"), code) == (["acme/app"], 3)
    frame.python("app", project("app", "frame @ git+https://host.invalid/frame@v2"))
    plan, code = answers(frame, "frame:>=3,<4")
    assert (names(plan, "notCertain"), code) == (["app"], 3)


def test_what_uses_a_release_that_was_not_understood_is_not_certain(frame: Work) -> None:
    frame.npm("ui", {"dependencies": {"frame": "github:facebook/frame#main"}}, "v1.0.0")
    frame.npm("app", {"dependencies": {"ui": "^1.0.0"}})
    plan, code = answers(frame, "frame:^19.0.0")
    assert (sorted(names(plan, "notCertain")), code) == (["app", "ui"], 3)


@pytest.mark.parametrize(
    ("script", "certain"),
    [
        ("from setuptools import setup\nsetup(install_requires=['frame<3'])\n", False),
        ("from setuptools import setup\nsetup(**settings)\n", False),
        ("import setuptools\nsetuptools.setup()\n", True),
        ("(", False),
    ],
)
def test_setup_py_beside_setup_cfg_can_ask_for_more(
    frame: Work, script: str, *, certain: bool
) -> None:
    place = frame.python("app", "[metadata]\nname = app\n[options]\n", file="setup.cfg")
    (place / "setup.py").write_text(script)
    plan, code = answers(frame, "frame:>=3,<4")
    assert names(plan, "notAffected") == (["app"] if certain else [])
    assert code == (DONE if certain else NOT_CERTAIN)


@pytest.mark.parametrize(
    "file",
    ["requirements.txt", "requirements-dev.txt", "dev-requirements.txt", "requirements/test.txt"],
)
def test_lists_beside_the_project_are_read(frame: Work, file: str) -> None:
    place = frame.python("app", project("app"))
    (place / file).parent.mkdir(exist_ok=True)
    (place / file).write_text("frame>=2,<3\n")
    plan, code = answers(frame, "frame:>=3,<4")
    change = plan["waves"][0]["repositories"][0]["changes"][0]
    assert (change["file"], change["to"], code) == (file, ">=2,<4", 0)
    assert f"frame (development) in {file}: " in frame.plan(to="frame:>=3,<4").stdout


def test_lists_that_exclude_each_other_are_named(frame: Work) -> None:
    place = frame.python("app", project("app"))
    (place / "requirements-new.txt").write_text("frame==3.0.0\n")
    (place / "requirements-old.txt").write_text("-r requirements-new.txt\nframe==2.0.0\n")
    result = frame.plan(to="frame:>=3,<4")
    assert result.returncode == NOT_CERTAIN
    assert "requirements-old.txt does not go together with the rest" in result.stdout


@pytest.mark.parametrize("file", ["Pipfile", "environment.yml"])
def test_files_that_are_not_supported_are_named(frame: Work, file: str) -> None:
    place = frame.python("app", project("app"))
    (place / file).write_text("")
    result = frame.plan(to="frame:>=3,<4")
    assert (result.returncode, f"{file}: is not supported" in result.stdout) == (NOT_CERTAIN, True)


PNPM = """
packages:
  - 'packages/*'
  - "!packages/old"
catalog:
  frame: ^18.0.0
catalogs:
  next: {frame: ^19.0.0}
"""


def test_the_workspace_of_pnpm_is_read_with_its_catalogs(frame: Work) -> None:
    root = frame.npm("acme", {"private": True})
    (root / "pnpm-workspace.yaml").write_text(PNPM)
    for name, asked in (("ui", "catalog:"), ("site", "catalog:next"), ("old", "^1.0.0")):
        (root / "packages" / name).mkdir(parents=True)
        values = {"name": name, "dependencies": {"frame": asked}}
        (root / "packages" / name / "package.json").write_text(json.dumps(values))
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "members")
    git(root, "tag", "ui@1.0.0")
    (root / "pnpm-lock.yaml").write_text("")
    assert "acme: it uses pnpm, and the answer is about npm" in frame.plan(to="frame:^19").stdout
    plan, _ = answers(frame, "frame:^19.0.0")
    steps = {one["repository"]: one for one in plan["waves"][0]["repositories"]}
    assert steps.keys() == {"ui", "site"}
    change = steps["ui"]["changes"][0]
    assert (change["from"], change["file"]) == ("^18.0.0", "pnpm-workspace.yaml")
    assert (steps["ui"]["lastRelease"], steps["ui"]["release"]) == ("1.0.0", "1.1.0")


@pytest.mark.parametrize("content", ["a: [", "- 1", "packages: {a: b}", "a: &a [*a]\nx: \x07"])
def test_a_workspace_file_that_makes_no_sense_is_named(frame: Work, content: str) -> None:
    root = frame.npm("acme", {"private": True})
    (root / "pnpm-workspace.yaml").write_text(content)
    result = frame.plan("--json", to="frame:^19.0.0")
    document = json.loads(frame.plan("--json", to="*:*").stdout) if not result.stdout else None
    read = document or json.loads(result.stdout)
    assert [Path(one["path"]).name for one in read["notRead"]] == ["pnpm-workspace.yaml"]


@pytest.mark.parametrize(("place", "code"), [("packages/more", 3), ("examples/more", 0)])
def test_a_file_that_is_no_member_is_named(frame: Work, place: str, code: int) -> None:
    root = frame.npm("acme", {"dependencies": {"frame": "^18.0.0"}})
    (root / place).mkdir(parents=True)
    (root / place / "package.json").write_text("{}")
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "more")
    result = frame.plan(to="frame:^19.0.0")
    assert (result.returncode, f"{place}/package.json" in result.stdout) == (code, True)


def test_npm_can_stay_behind_with_a_wider_range(frame: Work) -> None:
    frame.npm_package("core", {"2.0.0": {}, "2.1.0": {}, "3.0.0": {}})
    frame.npm_package("c", {"1.0.0": {"peerDependencies": {"core": "2.x"}}})
    needs = {"dependencies": {"core": "~2.0.0", "c": "~1.0.0"}}
    frame.npm_package("two", {"1.0.0": needs})
    frame.npm("app", {"dependencies": {"core": "^2.0.0", "two": "^1.0.0"}})
    text = frame.plan(to="core:^3.0.0").stdout
    assert "npm can stay on core 2.0.0 with this range, or stop there: ask for ^3.0.0" in text


def workspace(work: Work, *members: tuple[str, str]) -> None:
    root = work.python("root", '[tool.uv.workspace]\nmembers = ["m*"]\n' + project("root"))
    for name, content in members:
        (root / name).mkdir()
        (root / name / "pyproject.toml").write_text(content)


def test_the_members_of_a_uv_workspace_go_together_or_not_at_all(frame: Work) -> None:
    frame.python_package("old", {"1.0.0": {"requires_dist": ["frame<3"]}})
    range_ = "frame>=2,<3"
    workspace(frame, ("m1", project("m1", range_)), ("m2", project("m2", range_, "old")))
    plan, _ = answers(frame, "frame:>=3,<4")
    assert (names(plan, "waves"), sorted(names(plan, "heldBack"))) == ([], ["m1", "m2", "root"])
    frame.python_package("old", {"1.0.0": {}})
    plan, code = answers(frame, "frame:>=3,<4")
    steps = {one["repository"]: one for one in plan["waves"][0]["repositories"]}
    assert ({one: len(step["changes"]) for one, step in steps.items()}, code) == (
        {"m1": 1, "m2": 1, "root": 0},
        0,
    )
    assert sorted(steps["m1"]["lockedWith"]) == ["m2", "root"]


def test_a_doubt_about_one_member_counts_for_all(frame: Work) -> None:
    other = "frame @ git+https://host.invalid/frame"
    workspace(frame, ("m1", project("m1", "frame>=2,<3")), ("m2", project("m2", other)))
    plan, code = answers(frame, "frame:>=3,<4")
    assert (sorted(names(plan, "notCertain")), code) == (["m1", "m2", "root"], 3)


def test_extensions_that_are_new_are_printed(frame: Work) -> None:
    old = {"require": {"fw/core": "^7.0", "ext-gd": "*"}}
    new = {"require": {"fw/core": "^8.0", "ext-vips": "*", "ext-gd": "*", "ext-intl": "*"}}
    frame.package("lib/img", {"1.0.0": old, "2.0.0": new})
    frame.package("lib/intl", {"1.0.0": {"provide": {"ext-intl": "*"}}})
    needs = {"fw/core": "^7.0", "lib/img": "^1.0", "lib/intl": "*"}
    frame.composer("acme/app", needs)
    text = frame.plan(to="fw/core:^8.0").stdout
    assert "    needs ext-vips on the machine, and did not before\n" in text


@pytest.mark.parametrize(
    ("marker", "system"), [("sys_platform == 'darwin'", "macOS"), ("os_name == 'nt'", "Windows")]
)
def test_says_for_which_system_it_looked(frame: Work, marker: str, system: str) -> None:
    frame.python_package("m", {"1.0.0": {"requires_dist": ["frame<3"]}})
    frame.python("app", PROJECT.format("app", f"'frame>=2', \"m; {marker}\""))
    text = frame.plan(to="frame:>=3,<4").stdout
    assert "    looked at for Linux\n" in text
    assert f"not looked at, only for {system}: m\n" in text


def test_says_when_the_file_allows_an_older_python_than_works(frame: Work) -> None:
    frame.python_package("old", {"1.0.0": {"requires_dist": ["frame<3"]}})
    more = 'requires-python = ">=3.12"\n'
    needs = "'frame>=2', \"old; python_version < '3.13'\""
    frame.python("app", PROJECT.format("app", needs) + more)
    text = frame.plan(to="frame:>=3,<4").stdout
    assert "looked at for Python 3.13 on Linux" in text
    assert "while requires-python allows Python 3.12: that has to become >=3.13" in text


@pytest.mark.parametrize("content", [f"x = {'1' * 5000}\n", "[project]\nname = 5\n", "[[["])
def test_one_bad_repository_does_not_stop_the_others(frame: Work, content: str) -> None:
    frame.python("bad", content)
    frame.python("app", project("app", "frame>=2,<3"))
    plan, code = answers(frame, "frame:>=3,<4")
    assert (names(plan, "waves"), code) == (["app"], 3)


def test_a_fault_of_ours_does_not_stop_the_others(
    frame: Work, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("app", "bad"):
        frame.python(name, project(name, "frame>=2,<3"))
    real = Path.exists

    def broken(path: Path, **options: bool) -> bool:
        if path.name == "Pipfile" and path.parent.name == "bad":
            raise ZeroDivisionError
        return real(path, **options)

    monkeypatch.setattr(Path, "exists", broken)
    result = frame.plan(to="frame:>=3,<4")
    assert result.returncode == NOT_CERTAIN
    assert "work/bad: cannot be read (ZeroDivisionError)" in result.stdout.replace("\\", "/")
    assert "Wave 1: can go now\n  app\n" in result.stdout


def test_a_member_with_a_line_break_in_its_name(frame: Work) -> None:
    root = frame.npm("acme", {"dependencies": {"frame": "^18.0.0"}, "workspaces": ["packages/*"]})
    try:
        (root / "packages" / "a\nb").mkdir(parents=True)
    except OSError:
        pytest.skip("this system has no such names")
    values = {"name": "ui", "dependencies": {"frame": "^18.0.0"}}
    (root / "packages" / "a\nb" / "package.json").write_text(json.dumps(values))
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "member")
    git(root, "tag", "ui@1.0.0")
    result = frame.plan(to="frame:^19.0.0")
    assert result.returncode == NOT_CERTAIN
    assert "a directory in it has a line break in its name" in result.stdout


def asked(work: Work, *arguments: str) -> tuple[set[str], str]:
    result = work.run("fetch", work.top, "--dry-run", *arguments)
    head = result.stdout.split("names are not sent")[0]
    found: set[str] = set()
    for line in head.splitlines():
        if line.startswith("  ") and not line.startswith("  leave an owner out"):
            who, _, rest = line.strip().partition(": ")
            owner = who.rpartition(" (")[0]
            found |= {
                f"{owner}/{one}" if owner != "no owner" else one for one in rest.split(", ") if one
            }
    return found, result.stdout


def test_names_from_a_declared_index_stay_here(work: Work) -> None:
    index = '[[tool.uv.index]]\nname = "corp"\nurl = "https://t0ken@pypi.corp.invalid/x"\n'
    explicit = f'{index}explicit = true\n[tool.uv.sources]\ncorp-lib = {{ index = "corp" }}\n'
    work.python("a", project("a", "corp-lib", "frame", more=explicit))
    work.python("b", project("b", "corp-lib"))
    names, text = asked(work)
    assert names == {"frame"}
    assert "corp-lib: declared to come from https://pypi.corp.invalid/..." in text
    assert "t0ken" not in text
    assert asked(work, "--include", "corp-*")[0] == {"frame", "corp-lib"}


def test_an_index_that_can_have_everything_keeps_everything_here(work: Work) -> None:
    index = '[[tool.uv.index]]\nurl = "https://pypi.corp.invalid/simple"\n'
    work.python("a", project("a", "corp-lib", "frame", more=index))
    assert asked(work)[0] == set()
    work.python("b", project("b", "frame"))
    assert asked(work)[0] == {"frame"}
    assert asked(work, "--python-registry", "https://pypi.corp.invalid")[0] == {"corp-lib", "frame"}


@pytest.mark.parametrize(
    ("file", "content"),
    [
        (".npmrc", "@corp:registry=https://npm.corp.invalid/\n"),
        (".yarnrc.yml", "npmScopes:\n  corp:\n    npmRegistryServer: https://npm.corp.invalid\n"),
    ],
)
def test_names_of_a_private_scope_stay_here(work: Work, file: str, content: str) -> None:
    place = work.npm("app", {"dependencies": {"@corp/ui": "^1.0.0", "frame": "^18.0.0"}})
    (place / file).write_text(content)
    names, text = asked(work)
    assert names == {"frame"}
    assert "@corp/ui: declared to come from https://npm.corp.invalid" in text


@pytest.mark.parametrize(
    ("repositories", "found"),
    [
        (
            [{"type": "composer", "url": "https://satis.corp.invalid", "only": ["corp/*"]}],
            {"fw/core"},
        ),
        ([{"type": "composer", "url": "https://satis.corp.invalid"}], set()),
        ({"x": {"type": "vcs", "url": "git@host.invalid:me/pay.git"}}, {"fw/core"}),
        ([{"type": "package", "package": {"name": "corp/pay", "version": "1.0"}}], {"fw/core"}),
        ([{"type": "composer", "url": "https://repo.packagist.org"}], {"fw/core", "corp/pay"}),
        ([{"packagist.org": False}], {"fw/core", "corp/pay"}),
    ],
)
def test_names_from_a_declared_composer_repository_stay_here(
    work: Work, repositories: object, found: set[str]
) -> None:
    needs = {"fw/core": "^7.0", "corp/pay": "^1.0"}
    work.composer("acme/app", needs, repositories=repositories)
    assert asked(work)[0] == found


def test_a_public_package_with_a_private_name_is_not_used(work: Work) -> None:
    work.npm_package("frame", {"18.0.0": {}, "19.0.0": {}})
    work.known.missing["npm"] = {"@corp/ui": "declared to come from https://npm.corp.invalid"}
    place = work.npm("app", {"dependencies": {"@corp/ui": "^1.0.0", "frame": "^18.0.0"}})
    (place / ".npmrc").write_text("@corp:registry=https://npm.corp.invalid/\n")
    plan, code = answers(work, "frame:^19.0.0")
    assert (names(plan, "notCertain"), code) == (["app"], 3)


def test_says_that_only_an_unfinished_version_exists(work: Work) -> None:
    work.package("fw/core", {"7.0.0": {}, "8.0.0-RC1": {}})
    work.composer("acme/app", {"fw/core": "^7.0"})
    text = work.plan(to="fw/core:^8.0").stdout
    assert "    only 8.0.0-RC1 of fw/core fits, and that is not finished\n" in text
    assert "asks for fw/core" not in text


def test_uv_takes_an_unfinished_version_when_nothing_else_fits(work: Work) -> None:
    work.python_package("frame", {"2.0.0": {}, "3.0.0rc1": {}})
    work.python("app", project("app", "frame>=2.5"))
    text = work.plan(to="frame:>=2.5,<4").stdout
    assert "takes frame 3.0.0rc1, which is not finished: no other works" in text


@pytest.mark.parametrize(
    ("wish", "change"), [("fw/core:8", "^7.0 || ^8.0"), ("fw/core:8.0", "^7.0 || ^8.0")]
)
def test_a_bare_number_means_every_version_of_it(frame: Work, wish: str, change: str) -> None:
    frame.composer("acme/app", {"fw/core": "^7.0"})
    assert answers(frame, wish)[0]["waves"][0]["repositories"][0]["changes"][0]["to"] == change


def test_a_bare_number_for_python(frame: Work) -> None:
    frame.python("app", project("app", "frame>=2,<3"))
    plan, _ = answers(frame, "frame:3")
    assert plan["waves"][0]["repositories"][0]["changes"][0]["to"] == ">=2,<4"


def test_an_older_python_is_only_refused_when_that_is_certain(work: Work) -> None:
    newer = {"requires_python": ">=3.12"}
    work.python_package("frame", {"2.0.0": {}, "3.0.0": newer}, unread=["2.5.0"])
    more = 'requires-python = ">=3.10"\n'
    work.python("app", project("app", "frame>=2") + more)
    assert (
        "uv refuses it while requires-python allows Python 3.10" in work.plan(to="frame:>=3").stdout
    )
    text = work.plan(to="frame:>=2.5").stdout
    assert "not certain for Python 3.10, which requires-python allows as well" in text


def test_members_with_the_same_answer_are_told_once(frame: Work) -> None:
    needs = [(name, project(name, "frame>=2")) for name in ("m1", "m2", "m3")]
    workspace(frame, *needs)
    text = frame.plan(to="frame:>=3,<4").stdout
    assert "\n  m1, m2, m3, root\n    nothing to change\n    in one lock with the 3 others" in text


def test_a_trial_version_is_the_last_thing_that_is_advised(work: Work) -> None:
    old = {"requires_dist": ["frame<3"]}
    work.python_package("frame", {"2.0.0": {}, "3.0.0": {}})
    work.python("app", project("app", "frame>=2,<3", "forms>=1,<2"))
    work.python_package("forms", {"1.0.0": old, "2.0.0rc1": {}, "3.0.0": {}})
    changes = answers(work, "frame:>=3,<4")[0]["waves"][0]["repositories"][0]["changes"]
    assert ("forms", ">=1,<4") in [(one["package"], one["to"]) for one in changes]
    work.python_package("forms", {"1.0.0": old, "2.0.0rc1": {}, "3.0.0": old})
    text = work.plan(to="frame:>=3,<4").stdout
    assert "takes forms 2.0.0rc1, which is not finished: no other works" in text
