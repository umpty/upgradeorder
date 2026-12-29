import json
from pathlib import Path

import pytest
from tests.work import Json, Work, git

from upgradeorder.scan import below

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
            "member": None,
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


@pytest.mark.parametrize("icons", ["^1.0.0", "^2.0.0"])
def test_a_copy_beside_others_is_what_they_see_from_then_on(frame: Work, icons: str) -> None:
    """Table brings frame 18 along. Icons 1 only goes with 19, so it has to be able to go up."""
    needs_new = {"peerDependencies": {"frame": "^19.0.0"}}
    frame.npm_package("icons", {"1.0.0": needs_new, "2.0.0": {}})
    frame.npm_package("table", {"1.0.0": {"peerDependencies": CORE}})
    needs = {"frame": ">=18", "icons": "^1.0.0", "table": "^1.0.0"}
    frame.npm_package("site", {"1.0.0": {"dependencies": needs}})
    frame.npm("@acme/shop", {"dependencies": {**CORE, "icons": icons, "site": "^1.0.0"}})
    held = plan(frame)["heldBack"]
    assert [one["repository"] for one in held] == ([] if icons == "^1.0.0" else ["@acme/shop"])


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
    """The release of ui allows the newest table, and that asks for a part that does not exist."""
    newest = {"dependencies": {"part": "^9.0.0"}}
    tables = {"1.0.0": {"peerDependencies": CORE}, "2.0.0": {}, "2.1.0": newest}
    frame.npm_package("table", tables)
    frame.npm_package("part", {"1.0.0": {}})
    frame.npm("@acme/ui", {"dependencies": {**CORE, "table": "^1.0.0"}}, "v1.0.0")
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
    given = [(one["package"], one["other"], one["through"]) for one in held["reasons"]]
    assert ("chart", "icons", ["form"]) in given
    assert given[0][:2] == ("form", "icons")


def test_an_optional_peer_does_not_stop_a_set(frame: Work) -> None:
    optional = {"peerDependenciesMeta": {"icons": {"optional": True}}}
    chart = {"peerDependencies": {"icons": "^1.0.0"}, **optional}
    frame.npm_package("icons", {"1.0.0": {}, "2.0.0": {"peerDependencies": {"chart": "^1.0.0"}}})
    frame.npm_package("chart", {"1.0.0": {}, "1.2.0": chart})
    frame.npm_package("form", {"1.0.0": {"dependencies": {"icons": "~1.0.0", "chart": "*"}}})
    frame.npm("@acme/shop", {"dependencies": {**CORE, "form": "^1.0.0"}})
    assert list(steps(plan(frame))) == ["@acme/shop"]


def test_what_depends_on_the_order_of_npm_is_not_certain(frame: Work) -> None:
    """Helper 5 goes to frame 19 at the top, unless another helper would be there before it."""
    peers = {"peerDependencies": {"frame": "*"}, "dependencies": {"inner": "^1.0.0"}}
    frame.npm_package("inner", {"1.0.0": {"peerDependencies": CORE}})
    frame.npm_package("helper", {"5.0.0": peers, "8.0.0": {}})
    frame.npm_package("b", {"1.0.0": {"dependencies": {"helper": "^5.0.0"}}})
    frame.npm_package("z", {"1.0.0": {"dependencies": {"helper": "^8.0.0"}}})
    frame.npm("@acme/shop", {"dependencies": {**CORE, "b": "^1.0.0", "z": "^1.0.0"}})
    doubts = plan(frame)["notCertain"][0]["doubts"]
    assert doubts == ["whether npm can install it depends on the order in which it puts packages"]
    frame.npm("@acme/shop", {"dependencies": {**CORE, "b": "^1.0.0"}})
    assert plan(frame)["heldBack"][0]["repository"] == "@acme/shop"


def test_a_tree_without_end_is_not_certain(frame: Work, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("upgradeorder.nested.MOST_COPIES", 5)
    monkeypatch.setattr("upgradeorder.arborist.MOST_NODES", 5)
    for number in range(8):
        needs = {"dependencies": {f"part{number + 1}": "*"}} if number < 7 else {}
        frame.npm_package(f"part{number}", {"1.0.0": needs})
    frame.npm("@acme/shop", {"dependencies": {**CORE, "part0": "*"}})
    result = frame.plan(to=WISH)
    assert (result.returncode, "too many copies to look at" in result.stdout) == (3, True)


def test_a_member_behind_a_link_out_of_the_repository_is_not_found(tmp_path: Path) -> None:
    (tmp_path / "outside" / "private").mkdir(parents=True)
    (tmp_path / "clone" / "own" / "ui").mkdir(parents=True)
    (tmp_path / "clone" / "packages").symlink_to(tmp_path / "outside")
    assert [path.name for path in below(tmp_path / "clone", "*/*")] == ["ui"]
    assert below(tmp_path / "clone", "packages/private") == []


@pytest.mark.parametrize("optional", [True, False])
def test_an_optional_peer_only_counts_where_a_package_ends_up(frame: Work, optional: bool) -> None:
    """Icons goes up to frame 19, away from the frame 18 of ui. npm refuses it when required."""
    meta = {"peerDependenciesMeta": {"frame": {"optional": True}}} if optional else {}
    frame.npm_package("icons", {"2.0.0": {"peerDependencies": {"frame": "^19.0.0"}, **meta}})
    frame.npm_package("ui", {"1.0.0": {"dependencies": {**CORE, "icons": "^2.0.0"}}})
    frame.npm("@acme/shop", {"dependencies": {**CORE, "ui": "^1.0.0"}})
    assert ("@acme/shop" in steps(plan(frame))) == optional


def test_an_optional_peer_is_in_the_way_of_what_cannot_go_up(frame: Work) -> None:
    meta = {"peerDependenciesMeta": {"frame": {"optional": True}}}
    old = {"peerDependencies": {"frame": "^17.0.0"}, **meta}
    frame.npm_package("icons", {"2.0.0": old, "3.0.0": {}})
    frame.npm_package("ui", {"1.0.0": {"dependencies": {**CORE, "icons": "^2.0.0"}}})
    needs = {**CORE, "ui": "^1.0.0", "icons": "^3.0.0"}
    frame.npm("@acme/shop", {"dependencies": needs})
    reasons = plan(frame)["heldBack"][0]["reasons"]
    assert ["ui"] in [one["through"] for one in reasons]


def test_a_fitting_copy_goes_beside_an_optional_peer(frame: Work) -> None:
    meta = {"peerDependenciesMeta": {"frame": {"optional": True}}}
    frame.npm_package("chart", {"1.0.0": {"peerDependencies": CORE, **meta}, "2.0.0": {}})
    frame.npm_package("site", {"1.0.0": {"dependencies": {"chart": "~1.0.0"}}})
    needs = {**CORE, "chart": "^2.0.0", "site": "^1.0.0"}
    frame.npm("@acme/shop", {"dependencies": needs})
    assert steps(plan(frame))["@acme/shop"]["bringsAlong"] == ["frame 18.3.0"]


def test_what_comes_later_goes_around_what_is_there(frame: Work) -> None:
    """Form brings frame 18, but icons at the top only goes with 19. With hooks nothing suits."""
    meta = {"peerDependenciesMeta": {"frame": {"optional": True}}}
    frame.npm_package("icons", {"2.0.0": {"peerDependencies": {"frame": "^19.0.0"}, **meta}})
    frame.npm_package("hooks", {"1.0.0": {"peerDependencies": CORE, **meta}})
    frame.npm_package("form", {"1.0.0": {"dependencies": {"frame": "^18.0.0"}}})
    needs = {"icons": "^2.0.0", "form": "*"}
    frame.npm("@acme/ui", {"dependencies": needs})
    assert plan(frame)["notAffected"][0]["repository"] == "@acme/ui"
    frame.npm("@acme/ui", {"dependencies": {**needs, "hooks": "*"}})
    held = plan(frame)["heldBack"][0]
    assert (held["repository"], held["alsoWithoutTheWish"]) == ("@acme/ui", True)


def test_a_package_stays_where_it_sees_its_peers(frame: Work) -> None:
    """Icons could go to frame 19 at the top, but dom only goes with 18 and stays below."""
    frame.npm_package("dom", {"18.0.0": {"peerDependencies": CORE}})
    peers = {"peerDependencies": {"frame": ">=18", "dom": "^18.0.0"}}
    frame.npm_package("table", {"1.0.0": {"peerDependencies": CORE}})
    frame.npm_package("icons", {"1.0.0": {"dependencies": {"table": "*"}, **peers}})
    frame.npm_package("kit", {"1.0.0": {"dependencies": {"icons": "*"}, **peers}})
    frame.npm_package("form", {"1.0.0": {"dependencies": {"kit": "*"}}})
    frame.npm("@acme/shop", {"dependencies": {**CORE, "form": "*"}})
    assert list(steps(plan(frame))) == ["@acme/shop"]


def test_a_shared_peer_is_compared_with_what_npm_took_for_the_set(frame: Work) -> None:
    """Chart 1.0.0 at the top would do, but for table npm starts with chart 1.2.0 and frame 18."""
    meta = {"peerDependenciesMeta": {"frame": {"optional": True}}}
    chart = {"1.0.0": {}, "1.2.0": {"peerDependencies": CORE, **meta}}
    frame.npm_package("chart", chart)
    frame.npm_package("table", {"1.0.0": {"peerDependencies": {"chart": "^1.0.0"}}})
    hooks = {"peerDependencies": {"frame": ">=18"}, "dependencies": {"table": "*"}}
    frame.npm_package("hooks", {"1.0.0": hooks})
    frame.npm("@acme/shop", {"dependencies": {**CORE, "chart": "~1.0.0", "hooks": "*"}})
    assert steps(plan(frame)) == {}


def test_tells_when_an_older_release_is_needed_after_one_of_our_own(frame: Work) -> None:
    """The new ui allows dom 19 as well. npm takes that and then stops at table, below site."""
    new = {"peerDependencies": {"frame": "^19.0.0"}}
    frame.npm_package("dom", {"18.0.0": {"peerDependencies": CORE}, "19.0.0": new})
    peers = {"peerDependencies": {**CORE, "dom": ">=18"}}
    frame.npm_package("table", {"1.0.0": {}, "1.1.0": peers})
    needs = {"frame": "^18.0.0 || ^19.0.0", "dom": "^18.0.0", "table": "^1.0.0"}
    frame.npm("@acme/ui", {"dependencies": needs}, "v1.0.0")
    frame.npm("@acme/site", {"dependencies": {"@acme/ui": "^1.0.0"}})
    held = plan(frame)["heldBack"][0]
    assert (held["repository"], held["onlyAfterTheseReleases"]) == ("@acme/site", True)
    assert held["holds"] == [{"package": "@acme/ui", "at": "1.0.0", "insteadOf": "1.1.0"}]
    assert "needs @acme/ui 1.0.0 then, npm takes 1.1.0 by itself" in frame.plan(to=WISH).stdout


def test_packages_that_contradict_each_other_at_the_top_are_refused(frame: Work) -> None:
    """Ui brings frame, hooks and the icons of hooks want different ones. npm stops there."""
    meta = {"peerDependenciesMeta": {"frame": {"optional": True}}}
    frame.npm_package("icons", {"1.0.0": {"peerDependencies": {"frame": "^19.0.0"}, **meta}})
    needs = {"dependencies": {"icons": "*"}, "peerDependencies": CORE, **meta}
    frame.npm_package("hooks", {"1.0.0": needs})
    frame.npm_package("a", {"1.0.0": {"dependencies": {"frame": ">=18"}}})
    frame.npm("@acme/form", {"dependencies": {"a": "*", "hooks": "*"}})
    found = plan(frame)
    assert [one["repository"] for one in found["heldBack"]] == ["@acme/form"]


def test_a_set_that_npm_refuses_is_not_called_ready(work: Work) -> None:
    """The peer of d on core 3 is optional, and npm still stops at it, with b asking for core 2."""
    work.npm_package("core", {"2.0.0": {}, "3.0.0": {}})
    work.npm_package("b", {"1.0.0": {"peerDependencies": {"core": "^2.0.0"}}})
    optional = {
        "peerDependencies": {"core": "3.x"},
        "peerDependenciesMeta": {"core": {"optional": True}},
    }
    work.npm_package("d", {"3.0.0": optional})
    needs = {"core": ">=2.0.0", "b": "^1.0.0", "d": ">=1.0.0"}
    work.npm_package("r0", {"1.0.0": {"dependencies": needs}})
    work.npm("@acme/app", {"dependencies": {"core": "^2.0.0", "r0": "^1.0.0"}})
    found = plan(work, to="core:^3.0.0")
    assert "@acme/app" not in steps(found)
    asked = {
        (one["package"], one["version"], one["constraint"])
        for one in found["heldBack"][0]["reasons"]
    }
    assert {("d", "3.0.0", "3.x"), ("b", "1.0.0", "^2.0.0")} <= asked


def line_world(work: Work, low: str, high: str, *, old: bool) -> None:
    """Three repositories in a straight line, with peers that name only the older versions."""
    work.npm_package(
        "core", {f"{low}.0.0": {}, f"{low}.1.0": {}, f"{high}.0.0": {}, f"{high}.1.0": {}}
    )
    work.npm_package(
        "d",
        {
            "1.0.0": {"peerDependencies": {"core": f"~{low}.0.0"}},
            "2.0.0": {"peerDependencies": {"core": f"{high}.x"}},
        },
    )
    work.npm_package("old", {"1.0.0": {"peerDependencies": {"core": f"^{low}.0.0"}}})
    core, d = {"core": f"^{low}.0.0", "d": "^1.0.0"}, {"d": "^1.0.0"}
    work.npm("@acme/r2", {"dependencies": {**core, "@acme/r3": "^1.0.0"}}, "v1.0.0")
    third = {"dependencies": {**core, "@acme/r4": ">=1.0.0"}}
    if old:
        third["devDependencies"] = {"old": "1.x"}
    work.npm("@acme/r3", third, "v1.0.0")
    work.npm(
        "@acme/r4",
        {
            "dependencies": d,
            "peerDependencies": {"core": f"~{low}.0.0"},
            "devDependencies": {"core": f"^{low}.0.0"},
        },
        "v1.0.0",
    )


def test_a_release_that_breaks_what_is_not_ready_waits_for_it(work: Work) -> None:
    line_world(work, "18", "19", old=False)
    found = plan(work, to="core:^19.0.0")
    order = [[one["repository"] for one in wave["repositories"]] for wave in found["waves"]]
    assert order == [["@acme/r2"], ["@acme/r4"], ["@acme/r3"]]
    assert steps(found)["@acme/r4"]["goesAfterBecause"] == ["@acme/r2"]


def test_a_release_that_cannot_wait_for_what_it_breaks_is_not_certain(work: Work) -> None:
    line_world(work, "2", "3", old=True)
    found = plan(work, to="core:^3.0.0")
    assert found["waves"] == []
    unsure = {one["repository"]: one["doubts"] for one in found["notCertain"]}
    assert "which waits for it" in " ".join(unsure["@acme/r4"])


def test_a_range_with_a_word_in_it_is_read_as_npm_reads_it(frame: Work) -> None:
    """Tailwind plugins ask for tailwindcss >=3.0.0 || insiders, and npm leaves the word out."""
    frame.npm_package("tailwindcss", {"3.4.0": {}, "4.0.0": {}})
    animate = {"peerDependencies": {"tailwindcss": ">=3.0.0 || insiders"}}
    frame.npm_package("tailwindcss-animate", {"1.0.7": animate})
    needs = {"devDependencies": {"tailwindcss": "^3.4.0", "tailwindcss-animate": "^1.0.7"}}
    frame.npm("land", needs)
    found = plan(frame, to="tailwindcss:^4.0.0")
    assert list(steps(found)) == ["land"]
    assert found["heldBack"] == []


def test_a_range_that_is_only_a_word_is_a_doubt_and_never_held_back(frame: Work) -> None:
    frame.npm_package("tailwindcss", {"3.4.0": {}, "4.0.0": {}})
    animate = {"peerDependencies": {"tailwindcss": "insiders"}}
    frame.npm_package("tailwindcss-animate", {"1.0.7": animate})
    needs = {"devDependencies": {"tailwindcss": "^3.4.0", "tailwindcss-animate": "^1.0.7"}}
    frame.npm("land", needs)
    found = plan(frame, to="tailwindcss:^4.0.0")
    assert found["heldBack"] == []
    unsure = {one["repository"]: " ".join(one["doubts"]) for one in found["notCertain"]}
    assert "insiders" in unsure["land"]


def test_optional_dependencies_of_packages_are_not_looked_at(work: Work) -> None:
    """Said in the README: the optional dependency of lib brings a peer that npm then refuses."""
    work.npm_package("core", {"2.0.0": {}, "3.0.0": {}})
    work.npm_package("native", {"1.0.0": {"peerDependencies": {"core": "^2.0.0"}}})
    work.npm_package("lib", {"1.0.0": {"optionalDependencies": {"native": "^1.0.0"}}})
    work.npm("@acme/app", {"dependencies": {"core": "^2.0.0", "lib": "^1.0.0"}})
    found = plan(work, to="core:^3.0.0")
    assert list(steps(found)) == ["@acme/app"]
