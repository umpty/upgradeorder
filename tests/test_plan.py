import pytest
from tests.work import Json, Work

CORE = {"frame/core": "^7.0"}


def steps(answer: Json) -> dict[str, Json]:
    return {
        one["repository"]: one
        for wave in answer["plans"][0]["waves"]
        for one in wave["repositories"]
    }


def test_widens_what_shuts_the_wish_out_and_releases_it(work: Work) -> None:
    work.frame()
    work.composer("acme/log", CORE, "v2.4.0")
    step = steps(work.answer())["acme/log"]
    assert [(one["from"], one["to"]) for one in step["changes"]] == [("^7.0", "^7.0 || ^8.0")]
    assert step["release"] == "2.5.0"
    assert step["runtime"] == "8.4"


def test_waits_for_the_release_of_a_repository_that_shuts_the_wish_out(work: Work) -> None:
    work.frame()
    work.composer("acme/log", CORE, "2.4.0")
    work.composer("acme/billing", {**CORE, "acme/log": "^2.4"}, "1.0.0")
    work.composer("acme/shop", {"acme/billing": "^1.0"})
    assert work.waves() == [["acme/log"], ["acme/billing"], ["acme/shop"]]


def test_does_not_wait_for_a_repository_that_allows_the_wish_already(work: Work) -> None:
    work.frame()
    work.composer("acme/log", {"frame/core": "^7.0 || ^8.0"}, "2.4.0")
    work.composer("acme/billing", {**CORE, "acme/log": "^2.4"}, "1.0.0")
    answer = work.answer()
    assert work.waves() == [["acme/billing", "acme/log"]]
    assert steps(answer)["acme/log"]["release"] is None


def test_a_change_that_is_not_released_does_not_count(work: Work) -> None:
    work.frame()
    place = work.composer("acme/log", CORE, "2.4.0")
    work.write(place.name, {"name": "acme/log", "require": {"frame/core": "^7.0 || ^8.0"}})
    work.composer("acme/billing", {**CORE, "acme/log": "^2.4"}, "1.0.0")
    answer = work.answer()
    assert work.waves() == [["acme/log"], ["acme/billing"]]
    assert steps(answer)["acme/log"]["release"] == "2.5.0"
    assert steps(answer)["acme/log"]["alreadyInFiles"]


def test_repositories_that_need_each_other_go_at_the_same_time(work: Work) -> None:
    work.frame()
    work.composer("acme/auth", {**CORE, "acme/user": "^1.0"}, "1.0.0")
    work.composer("acme/user", {**CORE, "acme/auth": "^1.0"}, "1.0.0")
    work.composer("acme/shop", {"acme/user": "^1.0"})
    answer = work.answer()
    assert work.waves() == [["acme/auth", "acme/user"], ["acme/shop"]]
    assert steps(answer)["acme/auth"]["togetherWith"] == ["acme/user"]
    assert steps(answer)["acme/auth"]["rootVersion"] == "1.1.0"


def test_two_circles_are_not_mixed(work: Work) -> None:
    work.frame()
    for first, second in (("a", "b"), ("c", "d")):
        work.composer(f"acme/{first}", {**CORE, f"acme/{second}": "^1.0"}, "1.0.0")
        work.composer(f"acme/{second}", {**CORE, f"acme/{first}": "^1.0"}, "1.0.0")
    found = steps(work.answer())
    assert {name: one["togetherWith"] for name, one in found.items()} == {
        "acme/a": ["acme/b"],
        "acme/b": ["acme/a"],
        "acme/c": ["acme/d"],
        "acme/d": ["acme/c"],
    }


def test_a_range_that_shuts_the_new_release_out_has_to_change(work: Work) -> None:
    work.frame()
    work.composer("acme/log", CORE, "2.4.0")
    work.composer("acme/billing", {**CORE, "acme/log": "~2.4.0"}, "1.0.0")
    changes = steps(work.answer())["acme/billing"]["changes"]
    assert {one["package"]: one["to"] for one in changes} == {
        "frame/core": "^7.0 || ^8.0",
        "acme/log": "~2.4.0 || ^2.5",
    }


def test_names_the_newest_package_from_outside_that_is_in_the_way(work: Work) -> None:
    work.frame()
    work.package("other/pdf", {"3.1.0": {"require": CORE}, "3.2.0": {"require": CORE}})
    work.composer("acme/shop", {**CORE, "other/pdf": "^3.0"})
    result = work.plan()
    assert result.returncode == 0
    assert "Held back\n  acme/shop\n" in result.stdout
    assert "other/pdf 3.2.0 (newest) asks for frame/core ^7.0" in result.stdout


def test_takes_a_later_package_from_outside_when_that_helps(work: Work) -> None:
    work.frame()
    later = {"require": {"frame/core": "^8.0"}}
    work.package("other/pdf", {"3.2.0": {"require": CORE}, "4.0.0": later, "5.0.0": later})
    work.composer("acme/shop", {**CORE, "other/pdf": "^3.0"})
    changes = steps(work.answer())["acme/shop"]["changes"]
    assert ("other/pdf", "^3.0 || ^4.0") in [(one["package"], one["to"]) for one in changes]


def test_says_that_it_does_not_know_a_package_without_data(work: Work) -> None:
    work.frame()
    work.composer("acme/shop", {**CORE, "acme/secret": "^1.0"})
    work.composer("acme/site", {"acme/shop": "*"})
    result = work.plan()
    assert result.returncode == 3
    assert "Wave" not in result.stdout
    assert "Not certain\n  acme/shop\n    not enough is known about acme/secret\n" in result.stdout


def test_without_data_nothing_can_go_for_certain(work: Work) -> None:
    work.composer("acme/log", CORE, "1.0.0")
    result = work.run("plan", work.top, "--to", "frame/*:^8.0", "--data", work.data)
    assert result.returncode == 1
    empty = {"XDG_CACHE_HOME": str(work.top), "LOCALAPPDATA": str(work.top)}
    result = work.run("plan", work.top, "--to", "frame/*:^8.0", environment=empty)
    assert result.returncode == 3
    assert "Wave" not in result.stdout
    assert "not enough is known about frame/core" in result.stdout
    assert "run 'upgradeorder fetch' first" in result.stderr


def test_a_tool_for_development_that_is_in_the_way_is_shown_apart(work: Work) -> None:
    work.frame()
    work.package("other/test", {"1.0.0": {"require": CORE}})
    work.composer("acme/log", CORE, "1.0.0", **{"require-dev": {"other/test": "^1.0"}})
    assert "only for development, with --no-dev it can go" in work.plan().stdout
    assert work.waves("--no-dev") == [["acme/log"]]


def test_what_waits_for_a_repository_that_is_held_back_says_so(work: Work) -> None:
    work.frame()
    work.package("other/pdf", {"3.2.0": {"require": CORE}})
    work.composer("acme/log", {**CORE, "other/pdf": "^3.0"}, "1.0.0")
    work.composer("acme/shop", {"acme/log": "^1.0"})
    held = {one["repository"]: one for one in work.answer()["plans"][0]["heldBack"]}
    assert held["acme/shop"]["waitsFor"] == ["acme/log"]
    assert held["acme/log"]["waitsFor"] == []


def test_the_language_can_be_the_wish(work: Work) -> None:
    work.frame()
    work.package("other/old", {"1.0.0": {"require": {"php": "<8.5"}}})
    work.composer("acme/a", {"php": "~8.2.0 || ~8.3.0"}, "1.0.0")
    work.composer("acme/b", {"php": ">=8.2", "other/old": "^1.0"})
    work.composer("acme/c", {}, "1.0.0", config={"platform": {"php": "8.2.10"}})
    answer = work.answer(to="php:8.5")
    found = steps(answer)
    assert found["acme/a"]["changes"][0]["to"] == "~8.2.0 || ~8.3.0 || 8.5.*"
    assert found["acme/c"]["changes"][0]["to"] == "8.5.0"
    assert found["acme/c"]["release"] is None
    assert [one["repository"] for one in answer["plans"][0]["heldBack"]] == ["acme/b"]


def test_a_pinned_language_that_is_too_old_has_to_change(work: Work) -> None:
    work.frame()
    work.composer("acme/shop", CORE, config={"platform": {"php": "8.2.10"}})
    changes = steps(work.answer())["acme/shop"]["changes"]
    assert ("platform", "8.2.10", "8.4.0") in [
        (one["kind"], one["from"], one["to"]) for one in changes
    ]


def test_tells_when_a_package_goes_down_to_an_older_version(work: Work) -> None:
    work.frame()
    work.package("other/pdf", {"3.0.0": {}, "3.2.0": {"require": CORE}})
    work.composer("acme/shop", {**CORE, "other/pdf": "^3.0"})
    assert "takes other/pdf down from 3.2.0 to 3.0.0" in work.plan().stdout


def test_a_repository_without_the_package_is_not_affected(work: Work) -> None:
    work.frame()
    work.composer("acme/log", CORE, "1.0.0")
    work.composer("acme/plain", {}, "1.0.0")
    assert "Not affected: acme/plain" in work.plan().stdout


def test_tells_which_packages_do_not_have_the_wished_version(work: Work) -> None:
    work.frame()
    work.package("frame/polyfill", {"1.0.0": {}})
    work.composer("acme/log", {**CORE, "frame/polyfill": "^1.0"}, "1.0.0")
    assert "No ^8.0 exists of: frame/polyfill" in work.plan().stdout


def test_a_package_without_a_release_is_not_certain(work: Work) -> None:
    work.frame()
    work.composer("acme/log", {})
    work.composer("acme/shop", {**CORE, "acme/log": "^1.0"})
    answer = work.answer()
    unsure = {one["repository"]: one for one in answer["plans"][0]["notCertain"]}
    assert unsure["acme/shop"]["noDataAbout"] == ["acme/log"]


def test_a_repository_that_asks_for_a_branch_is_not_certain(work: Work) -> None:
    work.frame()
    work.composer("acme/log", CORE, "1.0.0")
    work.composer("acme/shop", {**CORE, "acme/log": "dev-main"})
    result = work.plan()
    assert result.returncode == 3
    assert "asks for the branch dev-main of acme/log" in result.stdout


def test_what_cannot_be_installed_today_either_says_so(work: Work) -> None:
    work.frame()
    work.package("other/pdf", {"1.0.0": {"require": {"frame/core": "^6.0"}}})
    work.composer("acme/shop", {**CORE, "other/pdf": "^1.0"})
    assert "cannot be installed today either" in work.plan().stdout


@pytest.mark.parametrize("stand_in", ["provide", "replace"])
def test_a_package_can_stand_in_for_another_one(work: Work, stand_in: str) -> None:
    work.frame()
    work.package("other/log", {"1.0.0": {stand_in: {"virtual/log": "1.0"}}})
    work.composer("acme/a", {**CORE, "virtual/log": "^1.0", "other/log": "*"})
    work.composer("acme/b", {**CORE, "virtual/log": "^2.0", "other/log": "*"})
    work.composer("acme/c", {**CORE, "virtual/log": "^1.0"})
    answer = work.answer()
    assert list(steps(answer)) == ["acme/a"]
    unsure = [one["repository"] for one in answer["plans"][0]["notCertain"]]
    assert unsure == (["acme/b", "acme/c"] if stand_in == "provide" else ["acme/c"])


def test_a_conflict_is_respected(work: Work) -> None:
    work.frame()
    work.package("other/pdf", {"1.0.0": {"conflict": {"frame/core": ">=8.0"}}})
    work.composer("acme/shop", {**CORE, "other/pdf": "^1.0"})
    held = work.answer()["plans"][0]["heldBack"][0]
    assert held["reasons"][0]["package"] == "other/pdf"


@pytest.mark.parametrize(
    ("wish", "message"),
    [
        ("nothing/*:^8.0", "nothing that was read asks for nothing/*:^8.0"),
        ("frame/*:^9.0", "which frame/core does not have"),
        ("frame/*:^^", "is not a version for composer"),
        ("php:12.0", "no known version of php"),
        ("frame", "is not a wish"),
    ],
)
def test_refuses_a_wish_that_fits_nothing(work: Work, wish: str, message: str) -> None:
    work.frame()
    work.composer("acme/log", CORE, "1.0.0")
    result = work.plan(to=wish)
    assert result.returncode == 2
    assert message in result.stderr


def test_a_package_that_is_replaced_by_another_one_can_be_the_way_out(work: Work) -> None:
    work.frame()
    work.package("other/cache", {"1.0.0": {"require": CORE}})
    work.package("other/all", {"1.0.0": {}, "3.0.0": {"replace": {"other/cache": "self.version"}}})
    work.composer("acme/shop", {**CORE, "other/cache": "^1.0", "other/all": "*"})
    changes = steps(work.answer())["acme/shop"]["changes"]
    assert ("other/cache", "^1.0 || ^3.0") in [(one["package"], one["to"]) for one in changes]


def test_a_package_can_stand_in_when_a_version_that_is_not_installed_names_it(work: Work) -> None:
    work.frame()
    work.package("other/pdf", {"1.0.0": {"provide": {"virtual/log": "1.0"}}})
    old = {"require": {"other/pdf": "^1.0", "frame/core": "^7.0"}}
    work.package("other/help", {"1.0.0": old, "2.0.0": {}})
    needs = {"virtual/log": "^1.0", "other/help": "^1.0 || ^2.0"}
    work.composer("acme/log", {**CORE, **needs}, "1.0.0")
    assert work.waves() == [["acme/log"]]
    work.package("other/help", {"1.0.0": {}, "2.0.0": {}})
    assert work.waves() == []


def test_nothing_is_found_beyond_what_the_repository_allows_itself(work: Work) -> None:
    """Mail 1.0 names the package that could stand in, but mail 1.0 is not looked at."""
    work.frame()
    work.package("other/pdf", {"2.1.0": {"replace": {"other/mail": "self.version"}}})
    work.package("other/mail", {"1.0.0": {"require": {"other/pdf": "2.*"}}})
    work.package("other/auth", {"2.0.0": {}, "2.1.0": {"require": {"other/mail": "^1.0"}}})
    work.composer("acme/log", {**CORE, "other/auth": "^2.0", "other/mail": "^2.1"}, "1.0.0")
    assert work.waves() == []
