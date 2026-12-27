import json

import pytest
from tests.work import Json, Work, git

CORE = {"frame": "^18.0.0"}
WISH = "frame:^19.0.0"


@pytest.fixture
def frame(work: Work) -> Work:
    work.npm_package("frame", {"18.3.0": {}, "19.0.0": {}, "19.2.0": {}})
    return work


def plan(work: Work, *arguments: str, to: str = WISH) -> Json:
    found: Json = work.answer(*arguments, to=to)["plans"][0]
    return found


def steps(found: Json) -> dict[str, Json]:
    return {one["repository"]: one for wave in found["waves"] for one in wave["repositories"]}


def test_a_peer_of_a_package_of_our_own_decides_the_order(frame: Work) -> None:
    frame.npm("@acme/ui", {"peerDependencies": CORE, "devDependencies": CORE}, "v1.4.0")
    frame.npm("@acme/shop", {"dependencies": {**CORE, "@acme/ui": "^1.0.0"}})
    found = plan(frame)
    assert [[one["repository"] for one in wave["repositories"]] for wave in found["waves"]] == [
        ["@acme/ui"],
        ["@acme/shop"],
    ]
    step = steps(found)["@acme/ui"]
    assert {one["kind"] for one in step["changes"]} == {"peer", "development"}
    assert step["release"] == "1.5.0"


def test_a_dependency_gets_its_own_copy_and_is_not_in_the_way(frame: Work) -> None:
    frame.npm_package("chart", {"1.0.0": {"dependencies": CORE}})
    frame.npm("@acme/shop", {"dependencies": {**CORE, "chart": "^1.0.0"}})
    step = steps(plan(frame))["@acme/shop"]
    assert step["bringsAlong"] == ["frame 18.3.0"]


def test_a_peer_below_a_dependency_is_in_the_way(frame: Work) -> None:
    frame.npm_package("icons", {"2.0.0": {"peerDependencies": CORE}})
    needs = {"dependencies": {"icons": "^2.0.0"}, "peerDependencies": {"frame": ">=18"}}
    frame.npm_package("chart", {"1.0.0": needs})
    frame.npm("@acme/shop", {"dependencies": {**CORE, "chart": "^1.0.0"}})
    held = plan(frame)["heldBack"]
    assert held[0]["reasons"] == [
        {
            "package": "icons",
            "version": "2.0.0",
            "newest": True,
            "relation": "needs",
            "other": "frame",
            "constraint": "^18.0.0",
            "through": ["chart"],
        }
    ]


def test_an_optional_peer_only_counts_when_it_is_there(frame: Work) -> None:
    optional = {"peerDependencies": CORE, "peerDependenciesMeta": {"frame": {"optional": True}}}
    frame.npm_package("icons", {"1.0.0": optional})
    frame.npm("@acme/tool", {"dependencies": {"icons": "^1.0.0"}})
    frame.npm("@acme/shop", {"dependencies": {**CORE, "icons": "^1.0.0"}})
    found = plan(frame)
    assert [one["repository"] for one in found["notAffected"]] == ["@acme/tool"]
    assert [one["repository"] for one in found["heldBack"]] == ["@acme/shop"]


def test_tells_when_npm_takes_a_version_that_does_not_fit(frame: Work) -> None:
    frame.npm_package(
        "icons",
        {"1.0.0": {"peerDependencies": {"frame": "*"}}, "1.1.0": {"peerDependencies": CORE}},
    )
    frame.npm("@acme/shop", {"dependencies": {**CORE, "icons": "^1.0.0"}})
    result = frame.plan(to=WISH)
    assert "needs icons 1.0.0, npm takes 1.1.0 by itself" in result.stdout


def test_a_deprecated_version_is_not_what_npm_takes(frame: Work) -> None:
    old = {"peerDependencies": CORE, "deprecated": "do not use"}
    frame.npm_package("icons", {"1.0.0": {"peerDependencies": {"frame": "*"}}, "1.1.0": old})
    frame.npm("@acme/shop", {"dependencies": {**CORE, "icons": "^1.0.0"}})
    assert steps(plan(frame))["@acme/shop"]["holds"] == []


@pytest.mark.parametrize(
    ("values", "doubt"),
    [
        ({"overrides": {"frame": "19"}}, "it overrides versions of dependencies"),
        ({"resolutions": {"frame": "19"}}, "it overrides versions of dependencies"),
        ({"dependencies": {"x": "git+https://u:secret@example.invalid/x"}}, "it takes x from git"),
        ({"dependencies": {"x": "npm:frame@^18"}}, "it uses frame under the name x"),
        ({"dependencies": {"x": "next"}}, "it takes x from next, which is not a version"),
        ({"dependencies": {"x": "file:../x"}}, "it takes x from a directory that was not read"),
    ],
)
def test_what_cannot_be_judged_is_not_certain(frame: Work, values: Json, doubt: str) -> None:
    dependencies = {**CORE, **values.pop("dependencies", {})}
    frame.npm("@acme/shop", {"dependencies": dependencies, **values})
    result = frame.plan(to=WISH)
    assert result.returncode == 3
    assert "Wave" not in result.stdout
    assert doubt in result.stdout
    assert "secret" not in result.stdout


def test_packages_in_one_repository_go_without_a_release_in_between(frame: Work) -> None:
    root = frame.npm("acme", {"private": True, "workspaces": ["packages/*", "!packages/old"]})
    for name, needs in (
        ("ui", {"peerDependencies": CORE}),
        ("shop", {"dependencies": {**CORE, "@acme/ui": "workspace:*"}}),
        ("old", {"dependencies": {"nothing": "^1.0.0"}}),
    ):
        place = root / "packages" / name
        place.mkdir(parents=True)
        (place / "package.json").write_text(json.dumps({"name": f"@acme/{name}", **needs}))
    git(root, "add", ".")
    git(root, "commit", "-q", "-m", "packages")
    git(root, "tag", "@acme/ui@1.4.0")
    found = plan(frame)
    assert [[one["repository"] for one in wave["repositories"]] for wave in found["waves"]] == [
        ["@acme/ui"],
        ["@acme/shop"],
    ]
    assert steps(found)["@acme/ui"]["lastRelease"] == "1.4.0"
    assert "1 more package.json in it, such as packages/old" in frame.plan(to=WISH).stdout


def test_members_outside_the_repository_are_not_read(frame: Work) -> None:
    frame.npm("@acme/shop", {"dependencies": CORE, "workspaces": ["../../*", "/etc"]})
    result = frame.plan(to=WISH)
    assert "has a member outside it: ../../*" in result.stdout
    assert result.returncode == 3


@pytest.mark.parametrize(
    "pattern", [".", "./", "", "/", "!.", "!../../**", "[", "**x", "a\0b", "~"]
)
def test_a_strange_member_is_no_accident(frame: Work, pattern: str) -> None:
    frame.npm("@acme/shop", {"dependencies": CORE, "workspaces": [pattern]})
    result = frame.plan(to=WISH)
    assert result.returncode in {0, 3}
    assert "@acme/shop" in result.stdout


def test_node_can_be_the_wish(work: Work) -> None:
    work.npm_package("old", {"1.0.0": {"engines": {"node": "<20"}}})
    work.npm("@acme/a", {"engines": {"node": ">=18 <22"}})
    work.npm("@acme/b", {"dependencies": {"old": "^1.0.0"}})
    found = plan(work, to="node:^22.0.0")
    assert steps(found)["@acme/a"]["changes"][0]["to"] == ">=18 <22 || ^22.0.0"
    assert [one["repository"] for one in found["heldBack"]] == ["@acme/b"]


def test_an_engine_does_not_count_when_the_wish_is_about_something_else(frame: Work) -> None:
    frame.npm_package("old", {"1.0.0": {"engines": {"node": "<1"}}})
    frame.npm("@acme/shop", {"dependencies": {**CORE, "old": "^1.0.0"}})
    assert list(steps(plan(frame))) == ["@acme/shop"]


def test_a_peer_under_another_name_is_not_in_the_way(frame: Work) -> None:
    for optional in (True, False):
        other = {"peerDependencies": {"@frame/native": "npm:frame@>=20.0.0-beta"}}
        meta = {"peerDependenciesMeta": {"@frame/native": {"optional": True}}} if optional else {}
        frame.npm_package("chart", {"1.0.0": {**other, **meta}})
        frame.npm("@acme/shop", {"dependencies": {**CORE, "chart": "^1.0.0"}})
        assert ("@acme/shop" in steps(plan(frame))) == optional


def test_npm_takes_an_older_copy_when_everything_next_to_it_allows_that(frame: Work) -> None:
    frame.npm_package("lint", {"8.0.0": {}, "10.0.0": {}})
    frame.npm_package("rules", {"5.0.0": {"peerDependencies": {"lint": "^8.0.0"}}})
    frame.npm_package("scripts", {"1.0.0": {"dependencies": {"lint": "*", "rules": "^5.0.0"}}})
    frame.npm("@acme/shop", {"dependencies": {**CORE, "scripts": "^1.0.0"}})
    assert list(steps(plan(frame))) == ["@acme/shop"]
    other = {"peerDependencies": {"lint": "^10.0.0"}}
    frame.npm_package("more", {"1.0.0": other})
    needs = {"lint": "*", "rules": "^5.0.0", "more": "^1.0.0"}
    frame.npm_package("scripts", {"1.0.0": {"dependencies": needs}})
    assert steps(plan(frame)) == {}


def test_a_refusal_names_only_what_it_depends_on(frame: Work) -> None:
    """Every other package at the top would otherwise double the number of combinations."""
    for number in range(24):
        frame.npm_package(f"part{number}", {f"{one}.0.0": {} for one in range(1, 4)})
    parts = {f"part{number}": ">=1" for number in range(24)}
    icons = {"peerDependencies": CORE}
    frame.npm_package("icons", {"2.0.0": icons})
    needs = {"dependencies": {**parts, "icons": "^2.0.0"}, "peerDependencies": {"frame": ">=18"}}
    frame.npm_package("chart", {f"1.{one}.0": needs for one in range(4)})
    frame.npm("@acme/shop", {"dependencies": {**CORE, **parts, "chart": "^1.0.0"}})
    assert [one["repository"] for one in plan(frame)["heldBack"]] == ["@acme/shop"]


@pytest.mark.parametrize("carried", [["old"], True])
def test_what_a_package_carries_along_is_not_installed(
    frame: Work, carried: list[str] | bool
) -> None:
    frame.npm_package("old", {"1.0.0": {"dependencies": {"gone": "^1.0.0"}}})
    needs = {"dependencies": {"old": "^2.0.0"}, "bundleDependencies": carried}
    frame.npm_package("chart", {"1.0.0": needs})
    frame.npm("@acme/shop", {"dependencies": {**CORE, "chart": "^1.0.0"}})
    assert list(steps(plan(frame))) == ["@acme/shop"]


def test_a_copy_beside_others_is_what_they_see_from_then_on(frame: Work) -> None:
    """The old table brings frame 18 beside icons, which was satisfied with 19 higher up."""
    frame.npm_package("icons", {"1.0.0": {"peerDependencies": {"frame": "^19.0.0"}}})
    frame.npm_package("table", {"1.0.0": {"peerDependencies": CORE}})
    needs = {"frame": ">=18", "icons": "^1.0.0", "table": "^1.0.0"}
    frame.npm_package("site", {"1.0.0": {"dependencies": needs}})
    frame.npm("@acme/shop", {"dependencies": {**CORE, "site": "^1.0.0"}})
    reasons = plan(frame)["heldBack"][0]["reasons"]
    assert {(one["other"], *one["through"]) for one in reasons} == {("frame", "site")}


def test_a_repository_is_not_in_its_own_directory_of_packages(frame: Work) -> None:
    """The release of ui that form asks for is another copy, and its peers are looked at."""
    frame.npm_package("table", {"1.0.0": {"peerDependencies": CORE}, "3.0.0": {}})
    peers = {"peerDependencies": {"frame": ">=18"}}
    frame.npm("@acme/ui", {"dependencies": {"table": "^1.0.0", "form": "*"}, **peers}, "v1.0.0")
    frame.npm_package("form", {"1.0.0": {"dependencies": {"@acme/ui": "~1.0.0"}}})
    assert [one["repository"] for one in plan(frame)["heldBack"]] == ["@acme/ui"]


def test_its_own_release_cannot_be_installed_before_it_is_there(frame: Work) -> None:
    frame.npm_package("form", {"1.0.0": {"dependencies": {"@acme/ui": "~1.1.0"}}})
    needs = {"dependencies": {"form": "*"}, "peerDependencies": CORE}
    frame.npm("@acme/ui", needs, "v1.0.0")
    assert steps(plan(frame)) == {}


def test_a_release_that_is_used_deeper_is_waited_for(frame: Work) -> None:
    frame.npm("@acme/ui", {"peerDependencies": CORE}, "v1.0.0")
    frame.npm_package("form", {"1.0.0": {"dependencies": {"@acme/ui": "^1.1.0"}}})
    frame.npm("@acme/shop", {"dependencies": {**CORE, "form": "^1.0.0"}})
    found = plan(frame)
    assert [[one["repository"] for one in wave["repositories"]] for wave in found["waves"]] == [
        ["@acme/ui"],
        ["@acme/shop"],
    ]


def test_tells_what_breaks_after_a_release_of_our_own(frame: Work) -> None:
    """npm takes the newest frame for ui and then stops at table, which nobody asked to change."""
    frame.npm_package("table", {"1.0.0": {}, "1.1.0": {"peerDependencies": CORE}})
    frame.npm("@acme/ui", {"dependencies": {"table": "^1.0.0"}, "peerDependencies": CORE}, "v1.0.0")
    frame.npm_package("form", {"1.0.0": {"dependencies": {"@acme/ui": "^1.0.0"}}})
    frame.npm("@acme/site", {"dependencies": {"form": "^1.0.0"}})
    found = plan(frame)
    assert list(steps(found)) == ["@acme/ui"]
    held = found["heldBack"][0]
    assert (held["repository"], held["onlyAfterTheseReleases"]) == ("@acme/site", True)
    assert "can be installed today, and not after the releases above" in frame.plan(to=WISH).stdout


def test_a_copy_that_was_lifted_decides_where_the_next_one_goes(frame: Work) -> None:
    """The first helper is lifted, so the second stays beside frame 18, where it fits."""
    helper = {"peerDependencies": {"frame": "*"}, "dependencies": {"inner": "^1.0.0"}}
    frame.npm_package("inner", {"1.0.0": {"peerDependencies": CORE}})
    frame.npm_package("helper", {"5.0.0": helper, "8.0.0": {}})
    frame.npm_package("a", {"1.0.0": {"dependencies": {"helper": "^8.0.0"}}})
    old = {"dependencies": {"frame": "^18.0.0", "helper": "^5.0.0"}}
    frame.npm_package("b", {"1.0.0": old})
    needs = {"dependencies": {**CORE, "a": "^1.0.0", "b": "^1.0.0"}}
    frame.npm("@acme/shop", needs)
    assert list(steps(plan(frame))) == ["@acme/shop"]


def test_peers_are_worked_out_without_what_is_at_the_top(frame: Work) -> None:
    """chart 1.0.0 is there and fits icons, but for form npm starts with the newest chart."""
    frame.npm_package("icons", {"1.0.0": {}, "2.0.0": {"peerDependencies": {"chart": "^1.0.0"}}})
    new = {"peerDependencies": {"icons": "^1.0.0"}}
    frame.npm_package("chart", {"1.0.0": {}, "1.2.0": new})
    frame.npm_package("form", {"1.0.0": {"dependencies": {"icons": "~2.0.0"}}})
    frame.npm("@acme/shop", {"dependencies": {**CORE, "chart": "1.0.0", "form": "^1.0.0"}})
    held = plan(frame)["heldBack"][0]
    assert [(one["package"], one["other"], one["through"]) for one in held["reasons"]] == [
        ("chart", "icons", ["form"])
    ]


def test_an_optional_peer_does_not_stop_a_set(frame: Work) -> None:
    optional = {"peerDependenciesMeta": {"icons": {"optional": True}}}
    chart = {"peerDependencies": {"icons": "^1.0.0"}, **optional}
    frame.npm_package("icons", {"1.0.0": {}, "2.0.0": {"peerDependencies": {"chart": "^1.0.0"}}})
    frame.npm_package("chart", {"1.0.0": {}, "1.2.0": chart})
    frame.npm_package("form", {"1.0.0": {"dependencies": {"icons": "~1.0.0", "chart": "*"}}})
    frame.npm("@acme/shop", {"dependencies": {**CORE, "form": "^1.0.0"}})
    assert list(steps(plan(frame))) == ["@acme/shop"]
