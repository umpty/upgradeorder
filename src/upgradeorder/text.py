"""Writes plans for people."""

import shlex
from collections.abc import Iterable, Iterator

from upgradeorder.clean import clean
from upgradeorder.fetch import SAME_OWNER
from upgradeorder.model import BESIDE, without_extra
from upgradeorder.plan import Blocked, Move, Plan
from upgradeorder.reasons import Reason, reasons
from upgradeorder.report import Answer
from upgradeorder.solver import Relation

LANGUAGES = {"composer": "PHP", "npm": "Node", "python": "Python"}
SHOWN = 6


def answer_lines(answer: Answer) -> Iterator[str]:
    for place, plan in enumerate(answer.plans):
        if place:
            yield ""
        yield from plan_lines(plan, answer)
    yield from left_lines(answer)


def plan_lines(plan: Plan, answer: Answer) -> Iterator[str]:
    since = f"packages as of {answer.date}" if answer.date else "no data about other packages"
    yield f"{clean(str(plan.wish))} ({plan.ecosystem}), {since}"
    for number, wave in enumerate(plan.waves, 1):
        yield ""
        yield f"Wave {number}: {'can go now' if number == 1 else f'after wave {number - 1}'}"
        for move in wave:
            yield from move_lines(move, plan)
    if plan.unsure:
        yield ""
        yield "Not certain"
        for move in plan.unsure:
            yield from unsure_lines(move, plan, answer)
    if plan.blocked:
        yield ""
        yield "Held back"
        for blocked in plan.blocked:
            yield from blocked_lines(blocked, plan)
    if plan.unaffected:
        yield ""
        yield f"Not affected: {listed(one.name for one in plan.unaffected)}"
    if plan.left_alone:
        yield ""
        yield f"No {clean(plan.wish.constraint)} exists of: {listed(plan.left_alone)}"


def listed(names: Iterable[str]) -> str:
    known = [clean(name) for name in names]
    more = f" and {len(known) - SHOWN} more, see --json" if len(known) > SHOWN + 1 else ""
    return ", ".join(known[:SHOWN] if more else known) + more


def move_lines(move: Move, plan: Plan) -> Iterator[str]:
    yield f"  {clean(move.repository.name)}"
    yield from (f"    {line}" for line in work(move, plan))


def work(move: Move, plan: Plan) -> Iterator[str]:
    for edit in move.edits:
        kind = "" if edit.requirement.kind == "require" else f" ({edit.requirement.kind})"
        yield (
            f"{clean(edit.requirement.name)}{kind}: "
            f"{clean(edit.requirement.constraint)} -> {clean(edit.constraint)}"
        )
    if move.unreleased:
        last = move.repository.latest
        yield f"release {move.release}, the files are ahead of {last}"
    elif move.release:
        yield f"release {move.release}"
    elif not move.edits:
        yield "nothing to change"
    if move.together:
        yield f"at the same time as {listed(move.together)}, they need each other"
    if move.uses:
        yield f"uses {listed(f'{name} {move.versions[name]}' for name in move.uses)}"
    if move.runtime and move.runtime != move.runtime_today:
        yield f"runs on {LANGUAGES[plan.ecosystem]} {move.runtime} or newer"
    for name, version, taken in move.held:
        yield f"needs {clean(name)} {version}, npm takes {taken} by itself"
    if move.beside:
        yield f"brings {listed(move.beside)} along, for one package only"
    for name, old, new in move.lowered:
        yield f"takes {clean(name)} down from {old} to {new}"
    if (
        move.itself
        and plan.ecosystem == "composer"
        and not move.repository.manifest.release.version
    ):
        yield f"Composer needs COMPOSER_ROOT_VERSION={move.itself}, others here ask for this one"


def unsure_lines(move: Move, plan: Plan, answer: Answer) -> Iterator[str]:
    yield f"  {clean(move.repository.name)}"
    reasons_for: dict[str | None, list[str]] = {}
    for name in move.guessed:
        reasons_for.setdefault(answer.why_unknown(plan.ecosystem, name), []).append(name)
    for why, names in reasons_for.items():
        hint = f". Ask for it with: fetch --include {shlex.quote(names[0])}"
        ending = f": {clean(why)}{clean(hint) if why == SAME_OWNER else ''}" if why else ""
        yield f"    not enough is known about {listed(names)}{ending}"
    for doubt in move.doubts:
        yield f"    {clean(doubt)}"
    open_ones = {one.repository.name for one in plan.unsure}
    if unsettled := sorted({without_extra(one) for one in move.uses} & open_ones):
        yield f"    depends on {listed(unsettled)}, which is not certain either"
    if move.edits or move.release:
        yield from (f"    if that fits: {line}" for line in work(move, plan))


def blocked_lines(blocked: Blocked, plan: Plan) -> Iterator[str]:
    yield f"  {clean(blocked.repository.name)}"
    if blocked.waits_for:
        yield f"    waits for {listed(blocked.waits_for)}"
    found = reasons(blocked)
    for reason in found[:SHOWN]:
        yield f"    {reason_line(reason)}"
    if len(found) > SHOWN:
        yield f"    and {len(found) - SHOWN} more reasons, see --json"
    if not found and not blocked.waits_for:
        yield "    no combination of versions works"
    if blocked.development_only:
        yield "    only for development, with --no-dev it can go"
    if blocked.broken_later:
        yield "    can be installed today, and not after the releases above"
    if blocked.broken_today:
        yield f"    cannot be installed today either, without {clean(str(plan.wish))}"


def reason_line(reason: Reason) -> str:
    who = clean(reason.package) or "it"
    version = f" {reason.version}" if reason.version else ""
    newest = " (newest)" if reason.newest else ""
    through = f", through {' and '.join(map(clean, reason.through))}" if reason.through else ""
    says = {
        Relation.CONFLICTS: "does not go with",
        Relation.REPLACES: "takes the place of",
    }.get(reason.relation, "asks for")
    wanted = "from its own repository" if reason.constraint == BESIDE else reason.constraint
    other = f"{clean(reason.needs)} {clean(wanted)}".strip()
    return f"{who}{version}{newest} {says} {other}{through}"


def left_lines(answer: Answer) -> Iterator[str]:
    if answer.problems:
        yield ""
        yield "Not read"
        for problem in answer.problems:
            yield f"  {clean(problem.where)}: {clean(problem.what)}"
    notes: dict[str, list[str]] = {}
    for one in answer.repositories:
        for note in one.notes:
            notes.setdefault(note, []).append(one.name)
    if notes:
        yield ""
        yield "Taken into account"
        for note, names in notes.items():
            yield f"  {listed(names)}: {clean(note)}"
