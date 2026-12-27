"""The rules of every package manager, by its name."""

from upgradeorder.rules.base import Rules
from upgradeorder.rules.composer import ComposerRules
from upgradeorder.rules.npm import NpmRules
from upgradeorder.rules.python import PythonRules

RULES: dict[str, Rules] = {
    rules.ecosystem: rules for rules in (ComposerRules(), NpmRules(), PythonRules())
}
