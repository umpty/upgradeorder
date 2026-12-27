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
