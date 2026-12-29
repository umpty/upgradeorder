"""Turns plans into one document for programs."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from upgradeorder.clean import clean
from upgradeorder.model import Problem, Repository, without_extra
from upgradeorder.plan import LEFT_OUT, NOT_CHECKED, Blocked, Move, Plan
from upgradeorder.reasons import reasons

FORMAT = 1


@dataclass(frozen=True)
class Answer:
    """Everything that a run found out."""

    wishes: tuple[str, ...]
    date: str | None
    plans: tuple[Plan, ...]
    problems: tuple[Problem, ...]
    repositories: tuple[Repository, ...]
    missing: Mapping[str, Mapping[str, str]] = field(default_factory=dict)
    kept: Mapping[str, Mapping[str, str]] = field(default_factory=dict)

    def why_unknown(self, ecosystem: str, name: str) -> str | None:
        return self.missing.get(ecosystem, {}).get(without_extra(name))

    @property
    def include(self) -> tuple[str, ...]:
        """The names that were kept here and of which too little is known for an answer."""
        found = {
            without_extra(name)
            for plan in self.plans
            for move in plan.unsure
            for name in move.guessed
            if without_extra(name) in self.kept.get(plan.ecosystem, {})
        }
        return tuple(sorted(found))

    @property
    def is_unchecked(self) -> bool:
        """Whether the order of a package manager that is played with its own program was not."""
        return any(plan.npm.startswith(NOT_CHECKED) or plan.npm_unchecked for plan in self.plans)

    @property
    def is_complete(self) -> bool:
        return not self.problems and not any(plan.unsure for plan in self.plans)


def document(answer: Answer) -> dict[str, object]:
    return {
        "format": FORMAT,
        "wishes": list(answer.wishes),
        "packagesFrom": answer.date,
        "complete": answer.is_complete,
        "include": cleaned(answer.include),
        "plans": [plan_document(plan, answer) for plan in answer.plans],
        "notRead": [
            {"path": clean(problem.where), "reason": clean(problem.what)}
            for problem in answer.problems
        ],
        "notes": [
            {**identity(one), "note": clean(note)}
            for one in answer.repositories
            for note in one.notes
        ],
    }


def identity(repository: Repository) -> dict[str, object]:
    return {
        "repository": clean(repository.name),
        "path": clean(str(repository.path)),
        "ecosystem": repository.manifest.ecosystem,
        "branch": repository.branch and clean(repository.branch),
        "lastRelease": repository.latest,
    }


def plan_document(plan: Plan, answer: Answer) -> dict[str, object]:
    return {
        "ecosystem": plan.ecosystem,
        "wish": clean(str(plan.wish)),
        "targets": list(map(clean, plan.targets)),
        "withoutWishedVersion": list(map(clean, plan.left_alone)),
        "orderChecked": order_checked(plan),
        "npmVersion": clean(plan.npm_version) if plan.npm_version else None,
        "orderNotCheckedBecause": clean(plan.npm.removeprefix(NOT_CHECKED))
        if plan.npm.startswith(NOT_CHECKED)
        else None,
        "waves": [
            {
                "wave": number,
                "repositories": [move_document(move, plan) for move in wave],
            }
            for number, wave in enumerate(plan.waves, 1)
        ],
        "notCertain": [move_document(move, plan) for move in plan.unsure],
        "whyNoData": {
            clean(name): clean(why)
            for name in sorted({name for move in plan.unsure for name in move.guessed})
            if (why := answer.why_unknown(plan.ecosystem, name))
        },
        "heldBack": [blocked_document(blocked) for blocked in plan.blocked],
        "notAffected": [identity(one) for one in plan.unaffected],
    }


def order_checked(plan: Plan) -> str | None:
    """Whether the order was played with npm: yes, no, left out, or nothing to play."""
    if not plan.npm:
        return None
    if plan.npm == LEFT_OUT:
        return "left out"
    return "no" if plan.npm.startswith(NOT_CHECKED) else "yes"


def move_document(move: Move, plan: Plan) -> dict[str, object]:
    return {
        **identity(move.repository),
        "orderChecked": order_checked(plan) == "yes"
        and move.repository.name not in plan.npm_unchecked
        if plan.npm
        else None,
        "file": move.repository.manifest.file,
        "changes": [
            {
                "package": clean(edit.requirement.name),
                "kind": str(edit.requirement.kind),
                "from": clean(edit.requirement.constraint),
                "to": clean(edit.constraint),
                "wished": edit.wished,
                "file": clean(edit.requirement.file or move.repository.manifest.file),
            }
            for edit in move.edits
        ],
        "release": move.release,
        "alreadyInFiles": move.unreleased,
        "goesAfterBecause": cleaned(move.follows),
        "sameLineAs": sorted({clean(name) for name, _ in move.shared}),
        "togetherWith": cleaned(move.together),
        "needsReleaseOf": cleaned(move.uses),
        "runtime": move.runtime,
        "lowered": [
            {"package": clean(name), "from": old, "to": new} for name, old, new in move.lowered
        ],
        "holds": [
            {"package": clean(name), "at": version, "insteadOf": taken}
            for name, version, taken in move.held
        ],
        "bringsAlong": cleaned(move.beside),
        "canStayBehind": [
            {"package": clean(name), "at": older, "unless": clean(wanted)}
            for name, older, wanted in move.behind
        ],
        "lockedWith": cleaned(move.locked),
        "extensions": cleaned(move.extensions),
        "platform": "linux" if move.repository.manifest.ecosystem == "python" else None,
        "oldestRuntimeAllowed": move.lowest_runtime,
        "refusedOnOldest": move.refused_there,
        "onlyElsewhere": [
            {"package": clean(name), "systems": list(systems)} for name, systems in move.left_out
        ],
        "unfinished": [
            {"package": clean(name), "version": version} for name, version in move.unfinished
        ],
        "rootVersion": move.itself,
        "versions": {clean(name): version for name, version in sorted(move.versions.items())},
        "noDataAbout": cleaned(move.guessed),
        "doubts": cleaned(move.doubts),
    }


def cleaned(texts: Iterable[str]) -> list[str]:
    return [clean(text) for text in texts]


def blocked_document(blocked: Blocked) -> dict[str, object]:
    return {
        **identity(blocked.repository),
        "waitsFor": cleaned(blocked.waits_for),
        "lockedWith": cleaned(blocked.locked),
        "onlyUnfinished": [
            {"package": clean(name), "version": version} for name, version in blocked.unfinished
        ],
        "reasons": [
            {
                "package": clean(reason.package) or None,
                "version": reason.version,
                "newest": reason.newest,
                "relation": str(reason.relation),
                "other": clean(reason.needs),
                "constraint": clean(reason.constraint),
                "through": cleaned(reason.through),
                "member": clean(reason.member) or None,
            }
            for reason in reasons(blocked)
        ],
        "onlyForDevelopment": blocked.development_only,
        "alsoWithoutTheWish": blocked.broken_today,
        "onlyAfterTheseReleases": blocked.broken_later,
        "npmSays": clean(blocked.npm_says) if blocked.npm_says else None,
        "holds": [
            {"package": clean(name), "at": version, "insteadOf": taken}
            for name, version, taken in blocked.held
        ],
    }
