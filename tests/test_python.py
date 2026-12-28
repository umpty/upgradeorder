from pathlib import Path

import pytest
from tests.work import Json, Work, git

from upgradeorder.rules.base import RuleError
from upgradeorder.rules.python import PythonRules, parse_constraint, parse_version

WISH = "django:>=5.0,<6"
RULES = PythonRules()


def project(name: str, *needs: str, more: str = "") -> str:
    listed = ", ".join(f"'{need}'" for need in needs)
    return f'[project]\nname = "{name}"\nversion = "0"\ndependencies = [{listed}]\n{more}'


@pytest.fixture
def django(work: Work) -> Work:
    work.python_package(
        "django",
        {
            "4.2.1": {"requires_python": ">=3.8"},
            "5.0.0": {"requires_python": ">=3.10"},
            "5.1.0": {"requires_python": ">=3.10"},
            "6.0b1": {"requires_python": ">=3.12"},
        },
    )
    return work


def plan(work: Work, *arguments: str, to: str = WISH) -> Json:
    found: Json = work.answer(*arguments, to=to)["plans"][0]
    return found


def steps(found: Json) -> dict[str, Json]:
    return {one["repository"]: one for wave in found["waves"] for one in wave["repositories"]}


def test_the_upper_end_moves_up(django: Work) -> None:
    django.python("acme-log", project("Acme_Log", "Django>=4.2,<5"), "v2.4.0")
    django.python("acme-shop", project("acme-shop", "django~=4.2", "acme.log>=2.4,<3"))
    found = plan(django)
    assert [[one["repository"] for one in wave["repositories"]] for wave in found["waves"]] == [
        ["acme-log"],
        ["acme-shop"],
    ]
    changes = {name: one["changes"][0]["to"] for name, one in steps(found).items()}
    assert changes == {"acme-log": ">=4.2,<6", "acme-shop": ">=4.2,<6"}
    assert steps(found)["acme-log"]["runtime"] == "3.10"


def test_poetry_keeps_its_own_way_of_writing(django: Work) -> None:
    text = """
[tool.poetry]
name = "acme-log"
version = "1.0.0"
[tool.poetry.dependencies]
python = "^3.9"
django = "^4.2"
tzdata = {version = "*", markers = "sys_platform == 'win32'"}
local = {path = "../local"}
[tool.poetry.group.test.dependencies]
other-test = "~1.2"
"""
    django.python_package("other-test", {"1.2.0": {}})
    django.python("acme-log", text)
    unsure = plan(django)["notCertain"][0]
    assert unsure["changes"][0]["to"] == "^4.2 || >=5.0,<6"
    assert unsure["doubts"] == ["it takes local from another place than the registry"]
    assert unsure["noDataAbout"] == []


def test_a_requirement_for_another_system_or_language_does_not_count(django: Work) -> None:
    django.python_package(
        "helper",
        {
            "1.0.0": {
                "requires_dist": [
                    'django<5; sys_platform == "win32"',
                    'django<5; python_version < "3.12"',
                ]
            }
        },
    )
    django.python("acme-log", project("acme-log", "django>=4.2", "helper"))
    assert steps(plan(django))["acme-log"]["runtime"] == "3.12"


def test_an_extra_can_be_in_the_way(django: Work) -> None:
    django.python_package(
        "tables", {"1.0.0": {"requires_dist": ['django<5; extra == "web"', "helper"]}}
    )
    django.python_package("helper", {"1.0.0": {}})
    django.python("acme-a", project("acme-a", "django>=4.2", "tables"))
    django.python("acme-b", project("acme-b", "django>=4.2", "tables[web]"))
    found = plan(django)
    assert list(steps(found)) == ["acme-a"]
    reason = found["heldBack"][0]["reasons"][0]
    assert (reason["package"], reason["other"]) == ("tables[web]", "django")


def test_an_extra_of_our_own_is_shown_apart(django: Work) -> None:
    django.python_package("tables", {"1.0.0": {"requires_dist": ["django<5"]}})
    more = "[project.optional-dependencies]\nweb = ['tables>=1']\n"
    django.python("acme-log", project("acme-log", "django>=4.2", more=more), "1.0.0")
    assert "with --no-dev it can go" in django.plan(to=WISH).stdout
    assert list(steps(plan(django, "--no-dev"))) == ["acme-log"]


def test_versions_whose_needs_are_not_known_are_not_a_reason_to_say_no(django: Work) -> None:
    django.python_package("tables", {"2.0.0": {"requires_dist": ["django<5"]}}, unread=["1.0.0"])
    django.python("acme-log", project("acme-log", "django>=4.2", "tables"))
    unsure = plan(django)["notCertain"][0]
    assert unsure["noDataAbout"] == ["tables"]


def test_a_withdrawn_version_only_counts_when_it_is_asked_for(django: Work) -> None:
    django.python_package("tables", {"1.0.0": {}, "1.1.0": {"withdrawn": True}})
    django.python("acme-a", project("acme-a", "django>=4.2", "tables>=1.1"))
    django.python("acme-b", project("acme-b", "django>=4.2", "tables==1.1.0"))
    assert list(steps(plan(django))) == ["acme-b"]


def test_the_language_can_be_the_wish(work: Work) -> None:
    more = "requires-python = '>=3.9,<3.13'\n"
    work.python_package("old", {"1.0": {"requires_python": "<3.14"}})
    work.python("acme-a", project("acme-a", more=more))
    work.python("acme-b", project("acme-b", "old"))
    found = plan(work, to="python:3.14")
    assert steps(found)["acme-a"]["changes"][0]["to"] == ">=3.9,<3.15"
    assert [one["repository"] for one in found["heldBack"]] == ["acme-b"]


@pytest.mark.parametrize(
    ("file", "content", "reason"),
    [
        ("pyproject.toml", "[", "is not TOML"),
        ("pyproject.toml", "[project]\nname='x'\ndynamic=['dependencies']", "code does not run"),
        ("pyproject.toml", "[project]\nname='x'\ndependencies=['a ^1']", "is not a requirement"),
        ("pyproject.toml", "[project]\nname='x'\ndependencies=[1]", "that is not text"),
        ("setup.cfg", "[metadata]\nname=x\n[options]\ninstall_requires=file: a", "another file"),
        ("setup.py", "import os; os.abort()", "would have to run"),
        ("Pipfile", "", "is not supported"),
        ("requirements.txt", "a b c", "is not a requirement"),
    ],
)
def test_names_what_cannot_be_read(django: Work, file: str, content: str, reason: str) -> None:
    django.python("acme-log", project("acme-log", "django>=4.2"))
    place = django.top / "bad"
    place.mkdir()
    (place / file).write_text(content)
    answer = django.answer(to=WISH)
    assert not answer["complete"]
    assert [Path(one["path"]).name for one in answer["notRead"]] == [file]
    assert reason in answer["notRead"][0]["reason"]


def test_reads_a_list_for_pip(django: Work) -> None:
    lines = "django>=4.2,<5  # web\nhelper==1.0 \\\n    --hash=sha256:00\n\n"
    django.python_package("helper", {"1.0": {}})
    django.python("site", lines, file="requirements.txt")
    assert steps(plan(django))["site"]["changes"][0]["to"] == ">=4.2,<6"
    django.python(
        "other", f"{lines}-r more.txt\ngit+https://example.invalid/x\n", file="requirements.txt"
    )
    doubts = plan(django)["notCertain"][0]["doubts"]
    assert "more.txt is not there" in doubts
    assert any("it takes a package from git+https" in one for one in doubts)


def test_reads_the_settings_of_setuptools(django: Work) -> None:
    text = """
[metadata]
name = acme-log
version = 1.2.0
[options]
python_requires = >=3.9
install_requires =
    django>=4.2,<5
    # a remark
[options.extras_require]
fast = helper
"""
    django.python_package("helper", {"1.0": {}})
    django.python("acme-log", text, file="setup.cfg")
    step = steps(plan(django))["acme-log"]
    assert (step["file"], step["release"]) == ("setup.cfg", "1.3.0")


def test_a_release_from_before_the_file_existed_is_not_known(django: Work) -> None:
    place = django.top / "acme-log"
    place.mkdir()
    (place / "setup.py").write_text("")
    git(place, "init", "-q", "-b", "main")
    git(place, "add", ".")
    git(place, "commit", "-q", "-m", "old")
    git(place, "tag", "1.0.0")
    django.python_package("tables", {"1.0.0": {"requires_dist": ["django<5"]}})
    django.python("acme-log", project("acme-log", "tables"), "2.0.0")
    django.python("acme-shop", project("acme-shop", "django>=4.2", "acme-log<2"))
    assert "asks for is not known" in django.plan(to=WISH).stdout
    assert plan(django)["notCertain"][0]["noDataAbout"] == ["acme-log"]


@pytest.mark.parametrize(
    ("constraint", "allowed", "refused"),
    [
        ("^1.2", "1.2 1.9", "2.0 1.1"),
        ("^0.3", "0.3.1", "0.4"),
        ("^0.0.3", "0.0.3", "0.0.4"),
        ("~1.2.3", "1.2.9", "1.3"),
        ("~1", "1.9", "2"),
        ("~=1.2", "1.9", "2.0"),
        ("*", "1.0", "1.0b1"),
        ("1.2", "1.2", "1.3"),
        ("1.2.*", "1.2.9", "1.3"),
        ("^1 || ^3", "1.1 3.1", "2"),
        (">=1.0b1", "1.0b1 1.0", "1.0a1"),
        ("", "3", "3rc1"),
    ],
)
def test_constraints(constraint: str, allowed: str, refused: str) -> None:
    assert all(RULES.allows(constraint, version) for version in allowed.split())
    assert not any(RULES.allows(constraint, version) for version in refused.split())


@pytest.mark.parametrize("text", ["^", "^x", ">=", "latest", ",", "=>1", "1 2"])
def test_refuses_what_is_not_a_constraint(text: str) -> None:
    with pytest.raises(RuleError):
        parse_constraint(text)


@pytest.mark.parametrize(
    ("old", "new", "both"),
    [
        (">=4.2,<5", ">=5.0,<6", ">=4.2,<6"),
        ("~=4.2.1", ">=5.0,<6", ">=4.2.1,<6"),
        ("==4.2.*", "==5.*", ">=4.2,<6"),
        ("==4.2.1", "==5.0.2", ">=4.2.1,<=5.0.2"),
        ("<5", ">=5.0", ""),
        (">=4.2,!=4.2.3,<5", "^5.0", ">=4.2,!=4.2.3,<6"),
        ("^4.2", ">=5.0,<6", "^4.2 || >=5.0,<6"),
        ("4.2", "^5.0", "4.2 || ^5.0"),
        ("<5,!=5.1", "==5.1", "<=5.1"),
    ],
)
def test_widening(old: str, new: str, both: str) -> None:
    assert RULES.widened(old, new) == both


def test_the_order_of_versions() -> None:
    names = ["1.0.dev1", "1.0a1", "1.0b2", "1.0rc1", "1.0", "1.0.post1", "1.1", "1!0.1"]
    assert RULES.ordered(reversed([*names, "nonsense"])) == names
    assert parse_version("1.0") == parse_version("1.0.0")


def test_members_of_a_workspace_use_each_other_as_they_are(django: Work) -> None:
    root = django.python("acme-ui", project("acme-ui", "django>=4.2,<5"), "v1.0.0")
    names = [f"example-{number}" for number in range(3)]
    for name in names:
        place = root / "examples" / name
        place.mkdir(parents=True)
        source = "[tool.uv.sources]\nacme-ui = { workspace = true }\n"
        (place / "pyproject.toml").write_text(project(name, "acme-ui[fast]") + source)
    members = "[tool.uv.workspace]\nmembers = ['.', 'examples/*']\n"
    (root / "pyproject.toml").write_text(project("acme-ui", "django>=4.2,<5") + members)
    found = plan(django)
    assert found["notCertain"] == []
    waves = [[one["repository"] for one in wave["repositories"]] for wave in found["waves"]]
    assert [sorted(wave) for wave in waves] == [["acme-ui", *names]]


def test_what_depends_on_something_uncertain_says_so(django: Work) -> None:
    django.python("acme-ui", project("acme-ui", "django>=4.2,<5", "secret>=1"), "v1.0.0")
    django.python("acme-app", project("acme-app", "django>=4.2,<5", "acme-ui>=1"), "v1.0.0")
    text = django.plan(to="django:>=5.0,<6").stdout
    assert "    depends on acme-ui, which is not certain either\n" in text


def test_a_release_can_be_asked_for_with_an_extra(django: Work) -> None:
    more = "[project.optional-dependencies]\nfast = ['django>=4.2,<5']\n"
    django.python("acme-ui", project("acme-ui", more=more), "v1.0.0")
    django.python("acme-app", project("acme-app", "django>=4.2,<5", "acme-ui[fast]>=1"))
    waves = plan(django)["waves"]
    assert [[one["repository"] for one in wave["repositories"]] for wave in waves] == [
        ["acme-ui"],
        ["acme-app"],
    ]


def test_only_an_unfinished_version_is_in_range_and_uv_takes_it(django: Work) -> None:
    django.python_package("b", {"1.0.0b1": {}, "2.0.0": {}})
    django.python("acme-r1", project("acme-r1", "django>=4.2,<5", "b==1.*"))
    found = plan(django)
    assert list(steps(found)) == ["acme-r1"]
    assert found["heldBack"] == []
