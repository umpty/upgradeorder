import pytest

from upgradeorder.rules import RULES, composer, npm
from upgradeorder.rules.base import RuleError

COMPOSER = [
    ("^1.2", "1.2.0 1.9.9 1.2.0-beta1", "1.1.9 2.0.0 2.0.0-beta1"),
    ("^0.3", "0.3.0 0.3.9", "0.4.0 1.3.0 0.2.9"),
    ("^0.0.3", "0.0.3", "0.0.4"),
    ("^0", "0.0.1 0.9", "1.0"),
    ("~1.2", "1.2.0 1.9.0", "2.0.0 1.1.0"),
    ("~1.2.3", "1.2.3 1.2.9", "1.3.0 1.2.2"),
    ("~1", "1.0 1.9", "2.0"),
    ("~1.2.3-beta2", "1.2.3-beta2 1.2.3", "1.2.3-beta1"),
    ("1.2.*", "1.2.0 1.2.9", "1.3.0"),
    ("1.0 - 2.0", "1.0.0 2.0.9", "2.1.0 0.9"),
    ("1.0.0 - 2.1.0", "2.1.0", "2.1.1"),
    (">=1.0 <1.1 || >=1.2", "1.0.5 1.2.0", "1.1.0"),
    (">=1.0,<1.1|>=1.2", "1.0.5 1.2.0", "1.1.0"),
    ("1.0", "1.0.0 v1.0", "1.0.1"),
    ("!=1.0", "1.0.1", "1.0.0"),
    (">1.0", "1.0.1", "1.0.0 dev-main"),
    ("<=1.0", "1.0.0 0.9", "1.0.1"),
    ("*", "1.0.0 dev-main", ""),
    ("v*", "1.0.0", "dev-main"),
    ("dev-main", "dev-main", "dev-other 1.0"),
    ("!=dev-main", "dev-other", "dev-main"),
    (">dev-main", "", "dev-main 1.0"),
    ("dev-main#abc123", "dev-main", "1.0"),
    ("dev-main as 1.0.x-dev", "dev-main", "1.0"),
    ("1.x-dev", "1.x-dev", "1.0"),
    ("^2.x-dev", "2.0.0 2.4", "3.0"),
    ("master", "dev-master", "1.0"),
    (">=1.0@beta", "1.0.0-beta1 1.0", "1.0.0-alpha1"),
    ("@dev", "1.0", ""),
    ("2024.01.05", "2024.01.05", "2024.01.06"),
]
NPM = [
    ("^1.2.3", "1.2.3 1.9.0", "2.0.0 1.2.2 1.3.0-beta.1"),
    ("^0.3.0", "0.3.9", "0.4.0"),
    ("^0.0.3", "0.0.3", "0.0.4"),
    ("~1.2", "1.2.0 1.2.9", "1.3.0"),
    ("~1", "1.9.0", "2.0.0"),
    ("1.x", "1.0.0 1.9.0", "2.0.0"),
    ("", "1.0.0", "1.0.0-beta.1"),
    ("1.2.3 - 2.3", "2.3.9", "2.4.0"),
    ("1.2.3 - 2.3.4", "2.3.4", "2.3.5"),
    (">=1.2.3-beta.2", "1.2.3-beta.10 1.2.4", "1.2.4-beta.3 1.2.3-beta.1"),
    (">1", "2.0.0", "1.9.0"),
    ("<=1", "1.9.0", "2.0.0"),
    ("<1.2", "1.1.9", "1.2.0"),
    (">=1", "1.0.0", "0.9.0"),
    (">*", "", "1.0.0"),
    ("^1 || ^3", "1.0.0 3.1.0", "2.0.0"),
    ("> 1.0.0 < 2", "1.5.0", "2.0.0 1.0.0"),
    ("=1.0.0", "1.0.0 1.0.0+build", "1.0.1"),
    ("<=1.0.0", "1.0.0", "1.0.1"),
    ("~>0.1.7-1||>= 0", "0.1.9", "0.1.7-x-y.7"),
    (">=3.0.0 || insiders", "3.5.0", "2.0.0"),
    (">=3.0.0 insiders", "3.0.0", "2.9.0"),
    ("insiders || ^1", "1.2.0", "2.0.0"),
    (">=3 || >=4.0.0 || next", "3.1.0", "2.0.0"),
    (">=0.0.0 || ^1.0.0-beta.1", "1.0.0", "1.0.0-beta.2"),
]


@pytest.mark.parametrize(("constraint", "allowed", "refused"), COMPOSER)
def test_composer_constraints(constraint: str, allowed: str, refused: str) -> None:
    parsed = composer.parse_constraint(constraint)
    versions = {one: parsed.allows(composer.parse_version(one)) for one in allowed.split()}
    assert all(versions.values()), versions
    versions = {one: parsed.allows(composer.parse_version(one)) for one in refused.split()}
    assert not any(versions.values()), versions


@pytest.mark.parametrize(("constraint", "allowed", "refused"), NPM)
def test_npm_ranges(constraint: str, allowed: str, refused: str) -> None:
    parsed = npm.parse_constraint(constraint)
    versions = {one: parsed.allows(npm.parse_version(one)) for one in allowed.split()}
    assert all(versions.values()), versions
    versions = {one: parsed.allows(npm.parse_version(one)) for one in refused.split()}
    assert not any(versions.values()), versions


@pytest.mark.parametrize("text", ["^^1", "", "~>1.2", "1.0 ||", "^next", "~next", "latest"])
def test_composer_refuses(text: str) -> None:
    with pytest.raises(RuleError):
        composer.parse_constraint(text)


@pytest.mark.parametrize(
    "text",
    ["^^1", "latest", "^", "1.2.3.4", "99999999999999999999.0.0", "01", "insiders", "a || b c"],
)
def test_npm_refuses(text: str) -> None:
    with pytest.raises(RuleError):
        npm.parse_constraint(text)


@pytest.mark.parametrize("text", ["1.0", "01.0.0", "1.0.0-01", "99999999999999999999.0.0"])
def test_npm_refuses_versions(text: str) -> None:
    with pytest.raises(RuleError):
        npm.parse_version(text)


def test_composer_orders_versions() -> None:
    names = "1.0.0-dev 1.0.0-alpha1 1.0.0-beta1 1.0.0-beta2 1.0.0-RC1 1.0.0 1.0.0-p1 1.0.1 1.10.0"
    rules = RULES["composer"]
    assert rules.ordered(reversed([*names.split(), "dev-main", "nonsense"])) == names.split()


@pytest.mark.parametrize(
    ("version", "following"),
    [("1.2.3", "1.3.0"), ("0.3.4", "0.3.5"), ("2.0.0-beta1", "2.0.0"), ("v1.0", "1.1.0")],
)
def test_the_next_release_breaks_nothing(version: str, following: str) -> None:
    assert RULES["composer"].next_release(version) == following


@pytest.mark.parametrize(
    ("first", "second", "meet"),
    [
        ("1.0", "^1.0", True),
        ("1.0 || 2.0", "^2.0", True),
        ("^1.0", "^2.0", False),
        (">1.0", "<=1.0.1", True),
        (">2.0", "<2.0", False),
        ("*", "^3.4", True),
        ("dev-main", "^1.0", False),
    ],
)
def test_composer_ranges_that_meet(first: str, second: str, *, meet: bool) -> None:
    assert RULES["composer"].overlaps(first, second) is meet
    assert RULES["composer"].overlaps(second, first) is meet


@pytest.mark.parametrize(
    ("text", "lowest"),
    [("^1.0", None), ("^1.0@beta", 2), ("@dev", 0), ("^1.0-RC1 || ^2.0", 3), ("dev-main", 0)],
)
def test_a_requirement_can_let_unfinished_versions_in(text: str, lowest: int | None) -> None:
    assert RULES["composer"].stability_flag(text) == lowest
