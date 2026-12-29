"""Names that can be private stay here, and the user always hears which and what to do."""

import json
import shlex
from pathlib import Path

import pytest
from tests.test_fetch import Registry, fetch, registry
from tests.test_review import answers, asked, names, project
from tests.work import Work

from upgradeorder.read import pnpm

__all__ = ["registry"]
CORP = "https://npm.corp.invalid/"
NPM = {"dependencies": {"@corp/x": "^1.0.0", "corp-ui": "^1.0.0"}}
INDEX = "--index-url https://pypi.corp.invalid/simple\n"


def private(url: str) -> list[dict[str, str]]:
    return [{"type": "composer", "url": url}]


def test_the_data_is_written_when_every_name_stays_here(work: Work, registry: Registry) -> None:
    work.composer("acme/app", {"fw/core": "^7.0"}, repositories=private("https://satis.invalid"))
    code, output, _ = fetch(work, registry, "--yes")
    assert (code, registry.asked, work.data.exists()) == (0, [], True)
    assert "--include fw/core" in output
    result = work.run("plan", work.top, "--data", work.data, "--to", "fw/*:^8.0")
    assert "fetch' first" not in result.stderr
    assert "fw/core: declared to come from https://satis.invalid" in result.stdout
    start = (
        f"  upgradeorder fetch {shlex.quote(str(work.top))} --data {shlex.quote(str(work.data))} "
    )
    assert start in result.stdout
    assert f"--composer-registry {registry.address} --include fw/core\n" in result.stdout
    document = json.loads(
        work.run("plan", work.top, "--data", work.data, "--to", "fw/*:^8.0", "--json").stdout
    )
    assert document["include"] == ["fw/core"]


def test_nobody_is_asked_for_a_yes_when_nothing_is_sent(work: Work, registry: Registry) -> None:
    work.composer("acme/app", {"fw/core": "^7.0"}, repositories=private("https://satis.invalid"))
    assert fetch(work, registry)[0] == 0
    assert work.data.exists()


def test_the_advice_keeps_what_was_included_before(work: Work, registry: Registry) -> None:
    registry.add("one/a", {"version": "1.0.0"})
    needs = {"one/a": "^1.0", "two/b": "^1.0"}
    work.composer("acme/app", needs, repositories=private("https://satis.invalid"))
    _, output, _ = fetch(work, registry, "--yes", "--include", "one/*")
    assert "--include 'one/*' --include two/b\n" in output
    result = work.run("plan", work.top, "--data", work.data, "--to", "two/*:^2.0")
    assert "--include 'one/*' --include two/b\n" in result.stdout


@pytest.mark.parametrize(
    ("url", "needs", "offered"),
    [
        (
            "https://nova.laravel.com",
            {"laravel/framework": "^11.0", "laravel/nova": "^4.0"},
            {"laravel/framework"},
        ),
        (
            "https://packages.drupal.org/8",
            {"drupal/core-recommended": "^10.0", "drupal/token": "^1.0", "drush/drush": "^12"},
            {"drupal/core-recommended", "drush/drush"},
        ),
    ],
)
def test_a_known_public_place_only_keeps_its_own_names(
    work: Work, url: str, needs: dict[str, str], offered: set[str]
) -> None:
    work.composer("acme/app", needs, repositories=private(url))
    names, text = asked(work)
    assert names == offered
    assert f"next to {url}" in text.replace("/...", "/8")


def test_the_index_of_pytorch_does_not_keep_everything(work: Work) -> None:
    index = '[[tool.uv.index]]\nurl = "https://download.pytorch.org/whl/cu130"\n'
    work.python("app", project("app", "torch", "django", more=index))
    assert asked(work)[0] == {"django"}


@pytest.mark.parametrize(
    ("file", "content", "why"),
    [
        (".yarnrc.yml", "npmScopes: [", "is not usable YAML"),
        (".yarnrc.yml", "npmScopes: 5\n", "npmScopes"),
        (".npmrc", b"\xff\xfe@\0", "is not UTF-8"),
        (".npmrc", "${SCOPE}:registry=https://npm.corp.invalid\n", "${SCOPE}"),
        (".yarnrc", 'registry "https://npm.corp.invalid"\n', "is not supported"),
        ("bunfig.toml", "[install.scopes]\ncorp = 'https://x.invalid'\n", "is not supported"),
        ("bunfig.toml", "[[[", "is not TOML"),
        ("pnpm-workspace.yaml", "registries:\n  '@corp': https://x.invalid\n", "not supported"),
        ("pnpm-workspace.yaml", "a: [", "is not usable YAML"),
    ],
)
def test_a_file_that_is_not_understood_keeps_all_names(
    work: Work, file: str, content: str | bytes, why: str
) -> None:
    place = work.npm("app", NPM)
    (place / file).write_bytes(content if isinstance(content, bytes) else content.encode())
    names, text = asked(work)
    assert names == set()
    assert f"{file}" in text
    assert why in text
    assert "corp.invalid" not in text


def test_a_link_keeps_all_names_also_when_others_ask_for_them(work: Work, tmp_path: Path) -> None:
    (tmp_path / "real").write_text(f"@corp:registry={CORP}\n")
    place = work.npm("app", NPM)
    try:
        (place / ".npmrc").symlink_to(tmp_path / "real")
    except OSError:
        pytest.skip("this system has no links")
    work.npm("other", {"dependencies": {"corp-ui": "^1.0.0", "frame": "^1.0.0"}})
    names, text = asked(work)
    assert names == {"frame"}
    assert ".npmrc is a symbolic link" in text


@pytest.mark.parametrize(
    ("line", "found"),
    [
        (f'"@corp:registry" = "{CORP}"', {"corp-ui"}),
        (f"'@corp:registry'='{CORP}'", {"corp-ui"}),
        (f"registry={CORP}", set()),
        (f'"registry" = {CORP}', set()),
        ("registry=https://registry.npmjs.org/", {"corp-ui", "@corp/x"}),
        ("; @corp:registry=x\nsave-exact=true", {"corp-ui", "@corp/x"}),
    ],
)
def test_every_way_to_name_a_registry_in_npmrc(work: Work, line: str, found: set[str]) -> None:
    (work.npm("app", NPM) / ".npmrc").write_text(f"{line}\n")
    assert asked(work)[0] == found


@pytest.mark.parametrize(
    ("file", "content"),
    [
        (".yarnrc", 'lastUpdateCheck 5\nyarn-path ".yarn/x.js"\n'),
        ("bunfig.toml", "telemetry = 1\n"),
    ],
)
def test_a_file_that_says_nothing_about_places_is_not_in_the_way(
    work: Work, file: str, content: str
) -> None:
    (work.npm("app", NPM) / file).write_text(content)
    assert asked(work)[0] == {"corp-ui", "@corp/x"}


@pytest.mark.parametrize(
    ("files", "why"),
    [
        ({"uv.toml": "index = ["}, "uv.toml is not TOML"),
        ({"uv.toml": "index = 5\n"}, "uv.toml has a index"),
        ({"pip.conf": f"[global]\nindex-url = {CORP}\n"}, "pip.conf is not supported"),
        ({"requirements.txt": "-r reqs/base.txt\n", "reqs/base.txt": INDEX}, "pypi.corp.invalid"),
        ({"requirements.txt": "-r ../../base.txt\n"}, "outside"),
        ({"requirements.txt": "-r gone.txt\n"}, "gone.txt"),
        ({"requirements.txt": "--index-url \\\n  https://pypi.corp.invalid/x\n"}, "corp.invalid"),
        ({"requirements.txt": "-ihttps://pypi.corp.invalid/x\n"}, "corp.invalid"),
        ({"requirements.txt": "--no-index\n"}, "--no-index"),
        ({"Pipfile": f"[[source]]\nurl = '{CORP}'\n"}, "corp.invalid"),
    ],
)
def test_a_place_for_python_is_found_or_everything_stays(
    work: Work, files: dict[str, str], why: str
) -> None:
    place = work.python("app", project("app", "corp-lib"))
    for file, content in files.items():
        (place / file).parent.mkdir(exist_ok=True)
        (place / file).write_text(content)
    names, text = asked(work)
    assert names == set()
    assert why in text


def test_a_source_of_pdm_is_not_supported(work: Work) -> None:
    more = '[[tool.pdm.source]]\nname = "corp"\nurl = "https://pypi.corp.invalid"\n'
    work.python("app", project("app", "corp-lib", more=more))
    names, text = asked(work)
    assert names == set()
    assert "[[tool.pdm.source]] in pyproject.toml is not supported" in text


def test_a_path_that_cannot_be_followed_keeps_everything(work: Work) -> None:
    given = [{"type": "path", "url": "../../../elsewhere/*"}]
    work.composer("acme/app", {"corp/pay": "^1.0"}, repositories=given)
    assert asked(work)[0] == set()


@pytest.mark.parametrize("file", [pnpm.FILE, ".yarnrc.yml"])
def test_a_tag_in_yaml_never_makes_an_object(work: Work, tmp_path: Path, file: str) -> None:
    made = tmp_path / "made"
    text = f"packages: !!python/object/apply:os.mkdir [{json.dumps(str(made))}]\n"
    (work.npm("app", {"dependencies": {"frame": "^1.0.0"}}) / file).write_text(text)
    asked(work)
    assert not made.exists()


def test_a_large_workspace_file_is_not_read(work: Work) -> None:
    text = "packages:\n" + "  - 'packages/one'\n" * 40_000
    (work.npm("app", NPM) / pnpm.FILE).write_text(text)
    names, output = asked(work)
    assert names == set()
    assert "is larger than 512 KB" in output


OVERRIDES = {"overrides": {"frame": "18.0.0"}}


@pytest.mark.parametrize("content", [OVERRIDES, {"pnpm": OVERRIDES}])
def test_overrides_in_the_root_count_for_every_member(
    work: Work, content: dict[str, object]
) -> None:
    work.npm_package("frame", {"18.0.0": {}, "19.0.0": {}})
    root = work.npm("acme", {"private": True, "workspaces": ["packages/*"], **content})
    (root / "packages" / "ui").mkdir(parents=True)
    values = {"name": "ui", "dependencies": {"frame": "^18.0.0"}}
    (root / "packages" / "ui" / "package.json").write_text(json.dumps(values))
    plan, code = answers(work, "frame:^19.0.0")
    assert (sorted(names(plan, "notCertain")), names(plan, "waves"), code) == (
        ["acme", "ui"],
        [],
        3,
    )


def test_an_override_does_not_change_the_advice(work: Work) -> None:
    """React-dom 18.3.0 was not read. Without any requirement it seems to go with everything."""
    work.npm_package("react", {"18.2.0": {}, "18.3.1": {}, "19.0.0": {}, "19.0.9": {}})
    doms = {one: {"peerDependencies": {"react": f"^{one}"}} for one in ("18.3.1", "19.0.9")}
    work.npm_package("react-dom", doms)
    work.known.packages["npm"]["react-dom"].unread = ["18.3.0"]
    needs = {"dependencies": {"react": "^18.2.0", "react-dom": "^18.2.0"}}
    work.npm("app", needs)
    expected = answers(work, "react:^19.0.0")[0]["waves"][0]["repositories"][0]
    changed = {"name": "app", **needs, "overrides": {"cross-spawn": "7.0.5"}}
    work.write("app", changed, "package.json")
    found = answers(work, "react:^19.0.0")[0]["notCertain"][0]
    for part in ("changes", "holds", "lowered", "versions"):
        assert found[part] == expected[part]


def test_a_member_that_shares_a_catalog_line_is_named(work: Work) -> None:
    work.npm_package("frame", {"18.0.0": {}, "19.0.0": {}})
    work.npm_package("old", {"1.0.0": {"peerDependencies": {"frame": "^18.0.0"}}})
    root = work.npm("acme", {"private": True})
    (root / pnpm.FILE).write_text("packages: ['packages/*']\ncatalog: {frame: ^18.0.0}\n")
    for name, more in (("x", {}), ("y", {"old": "^1.0.0"})):
        (root / "packages" / name).mkdir(parents=True)
        values = {"name": name, "dependencies": {"frame": "catalog:", **more}}
        (root / "packages" / name / "package.json").write_text(json.dumps(values))
    plan, _ = answers(work, "frame:^19.0.0")
    step = plan["waves"][0]["repositories"][0]
    assert (step["repository"], names(plan, "heldBack")) == ("x", ["y"])
    assert step["sameLineAs"] == ["y"]
    text = work.plan(to="frame:^19.0.0").stdout
    assert "y uses the same line in pnpm-workspace.yaml and is not ready" in text


def test_a_root_that_is_only_a_uv_workspace_is_fine(work: Work) -> None:
    work.python_package("frame", {"2.0.0": {}, "3.0.0": {}})
    root = work.python("root", '[tool.uv.workspace]\nmembers = ["m*"]\n')
    (root / "m1").mkdir()
    (root / "m1" / "pyproject.toml").write_text(project("m1", "frame>=2,<3"))
    plan, code = answers(work, "frame:>=3,<4")
    assert (names(plan, "waves"), code) == (["m1"], 0)


def test_the_project_itself_in_a_list_is_nothing_new(work: Work) -> None:
    work.python_package("frame", {"2.0.0": {}, "3.0.0": {}})
    place = work.python("app", project("app", "frame>=2,<3"))
    (place / "requirements-dev.txt").write_text(".[dev]\n-e ./\n--editable .[a,b]\n")
    plan, code = answers(work, "frame:>=3,<4")
    assert (names(plan, "waves"), code) == (["app"], 0)


def test_constraints_only_count_for_what_is_installed(work: Work) -> None:
    work.python_package("frame", {"2.0.0": {}, "3.0.0": {}})
    work.python_package("other", {"1.0.0": {}})
    place = work.python("app", "frame\n-c limits/constraints.txt\n", file="requirements.txt")
    (place / "limits").mkdir()
    (place / "limits" / "constraints.txt").write_text("frame==2.0.0\nother==1.0.0\n")
    plan, code = answers(work, "frame:>=3,<4")
    change = plan["waves"][0]["repositories"][0]["changes"][0]
    assert (change["package"], change["file"], code) == ("frame", "limits/constraints.txt", 0)
    assert "other" not in plan["waves"][0]["repositories"][0]["versions"]
    (place / "requirements.txt").write_text("other\n-c limits/constraints.txt\n")
    plan, code = answers(work, "frame:>=3,<4")
    assert (names(plan, "notAffected"), code) == (["app"], 0)


def test_a_list_in_another_directory_is_read(work: Work) -> None:
    work.python_package("frame", {"2.0.0": {}, "3.0.0": {}})
    place = work.python("app", "-r reqs/base.txt\n", file="requirements.txt")
    (place / "reqs").mkdir()
    (place / "reqs" / "base.txt").write_text("frame==2.0.0\n")
    plan, code = answers(work, "frame:>=3,<4")
    change = plan["waves"][0]["repositories"][0]["changes"][0]
    assert (change["kind"], change["file"], code) == ("require", "reqs/base.txt", 0)


@pytest.mark.parametrize("pattern", ["C:\\\\elsewhere", "\\\\\\\\host\\\\share", "/etc"])
def test_a_member_pattern_that_leaves_the_repository_on_any_system_is_named(
    work: Work, pattern: str
) -> None:
    (work.npm("app", NPM) / pnpm.FILE).write_text(f"packages:\n  - '{pattern}'\n")
    result = work.run("fetch", work.top, "--dry-run")
    assert "has a member outside it" in result.stdout + result.stderr


def test_the_names_are_listed_by_owner_with_a_count_and_the_smallest_first(
    work: Work, registry: Registry
) -> None:
    many = {f"symfony/p{number}": "^1.0" for number in range(8)}
    work.composer("acme/app", {**many, "globex/payroll": "^1.0", "other/a": "^1", "other/b": "^1"})
    _, output, _ = fetch(work, registry, "--dry-run")
    lines = [line for line in output.splitlines() if line.startswith("  ")]
    everything = ", ".join(f"p{number}" for number in range(8))
    assert lines[:3] == [
        "  globex (1): payroll",
        "  other (2): a, b",
        f"  symfony (8): {everything}",
    ]
    assert any("--exclude" in line for line in lines)


def test_a_list_can_go_to_a_file_and_is_never_only_a_number(
    work: Work, registry: Registry, tmp_path: Path
) -> None:
    many = {f"symfony/p{number}": "^1.0" for number in range(8)}
    work.composer("acme/app", many)
    _, output, _ = fetch(work, registry, "--dry-run", "--list", str(tmp_path / "names.txt"))
    written = tmp_path / "names-composer.txt"
    assert str(written) in output
    assert "symfony (8): p0, p1" in written.read_text()


def test_the_command_to_copy_says_to_leave_out_what_is_private(
    work: Work, registry: Registry
) -> None:
    work.composer("acme/app", {"fw/core": "^7.0"}, repositories=private("https://satis.invalid"))
    _, output, _ = fetch(work, registry, "--dry-run")
    assert "leave out what is private" in output
