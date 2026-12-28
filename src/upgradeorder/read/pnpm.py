"""Reads pnpm-workspace.yaml: the members, the versions that they share, and what is overridden."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import lru_cache

import yaml

from upgradeorder.read.values import ReadError, items, table, texts

FILE = "pnpm-workspace.yaml"
CATALOG = "catalog:"
LARGEST = 512 * 1024


@dataclass(frozen=True)
class Workspace:
    members: tuple[str, ...] = ()
    catalogs: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    overrides: bool = False

    def version(self, name: str, constraint: str) -> str | None:
        """What a dependency on the catalog stands for, when it is in there."""
        catalog = constraint.removeprefix(CATALOG).strip() or "default"
        return self.catalogs.get(catalog, {}).get(name)


def parse(content: bytes) -> Workspace:
    values = parse_yaml(content)
    members = [one for one in items(values, "packages") if isinstance(one, str)]
    named = table(values, "catalogs")
    catalogs = {name: texts(named, name) for name in named}
    if shared := texts(values, "catalog"):
        catalogs["default"] = shared
    return Workspace(tuple(members), catalogs, bool(values.get("overrides")))


@lru_cache(maxsize=32)
def parse_yaml(content: bytes) -> Mapping[str, object]:
    """Every value stays text, and nothing in the file can make an object of another kind."""
    if len(content) > LARGEST:
        raise ReadError(f"is larger than {LARGEST // 1024} KB")
    try:
        values = yaml.load(content.decode("utf-8-sig"), Loader=yaml.BaseLoader)  # noqa: S506
    except UnicodeDecodeError as error:
        raise ReadError("is not UTF-8") from error
    except (yaml.YAMLError, RecursionError, ValueError, AttributeError) as error:
        raise ReadError("is not usable YAML") from error
    if values is None:
        return {}
    if not isinstance(values, dict) or not all(isinstance(one, str) for one in values):
        raise ReadError("does not hold an object")
    return {name: one if one != "" else None for name, one in values.items()}
