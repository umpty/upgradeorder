"""Writes plans for people."""

from collections.abc import Iterable, Iterator

from upgradeorder.clean import clean
from upgradeorder.model import BESIDE, without_extra
from upgradeorder.plan import NOT_CHECKED, Blocked, Move, Plan
from upgradeorder.reasons import Reason, reasons
from upgradeorder.report import Answer
from upgradeorder.solver import Relation

LANGUAGES = {"composer": "PHP", "npm": "Node", "python": "Python"}
SHOWN = 6
LOCKED = "in one lock with"


def answer_lines(answer: Answer) -> Iterator[str]:
    for place, plan in enumerate(answer.plans):
        if place:
            yield ""
        yield from plan_lines(plan, answer)
    yield from left_lines(answer)


def plan_lines(plan: Plan, answer: Answer) -> Iterator[str]:
    since = f"packages as of {answer.date}" if answer.date else "no data about other packages"
    yield f"{clean(str(plan.wish))} ({plan.ecosystem}), {since}"
    if plan.npm.startswith(NOT_CHECKED):
        yield f"Order not checked with npm, because {clean(plan.npm.removeprefix(NOT_CHECKED))}"
    elif plan.npm == "checked" and plan.npm_version:
        yield f"Order checked with npm {clean(plan.npm_version)}"
    for number, wave in enumerate(plan.waves, 1):
        yield ""
        when = "can go now" if number == 1 else f"after wave {number - 1}"
        if plan.npm.startswith(NOT_CHECKED):
            when += ", if the order is right"
        yield f"Wave {number}: {when}"
        yield from merged((move.repository.name, list(work(move, plan))) for move in wave)
    if plan.unsure:
        yield ""
        yield "Not certain"
        yield from merged(
            (move.repository.name, list(unsure_lines(move, plan, answer))) for move in plan.unsure
        )
    if plan.blocked:
        yield ""
        yield "Held back"
        yield from merged(
            (one.repository.name, list(blocked_lines(one, plan))) for one in plan.blocked
        )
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


def merged(parts: Iterable[tuple[str, list[str]]]) -> Iterator[str]:
    """The members of a workspace mostly have the same to say, which is said once."""
    together: dict[tuple[str, ...], list[str]] = {}
    for number, (name, lines) in enumerate(parts):
        alone = () if LOCKED in " ".join(lines) else (str(number),)
        together.setdefault((*alone, "", *lines), []).append(name)
    for key, names in together.items():
        yield f"  {listed(names)}"
        yield from (f"    {line}" for line in key[key.index("") + 1 :])


def work(move: Move, plan: Plan) -> Iterator[str]:
    for edit in move.edits:
        kind = "" if edit.requirement.kind == "require" else f" ({edit.requirement.kind})"
        where = f" in {clean(edit.requirement.file)}" if edit.requirement.file else ""
        yield (
            f"{clean(edit.requirement.name)}{kind}{where}: "
            f"{clean(edit.requirement.constraint)} -> {clean(edit.constraint)}"
        )
    if move.unreleased:
        last = move.repository.latest
        yield f"release {move.release}, the files are ahead of {last}"
    elif move.release:
        yield f"release {move.release}"
    elif not move.edits:
        yield "nothing to change"
    for name, file in move.shared:
        yield f"{clean(name)} uses the same line in {clean(file)} and is not ready"
    if plan.npm and (
        plan.npm.startswith(NOT_CHECKED) or move.repository.name in plan.npm_unchecked
    ):
        yield "order not checked with npm"
    if move.follows:
        yield f"goes after {listed(move.follows)}: sooner, one would break the other"
    if move.together:
        yield f"at the same time as {listed(move.together)}, they need each other"
    if move.uses:
        yield f"uses {listed(f'{name} {move.versions[name]}' for name in move.uses)}"
    if move.locked:
        yield locked_line(len(move.locked))
    yield from conditions(move, plan)
    if (
        move.itself
        and plan.ecosystem == "composer"
        and not move.repository.manifest.release.version
    ):
        yield f"Composer needs COMPOSER_ROOT_VERSION={move.itself}, others here ask for this one"


def conditions(move: Move, plan: Plan) -> Iterator[str]:
    """What has to be so, and what is different from what somebody would expect."""
    if plan.ecosystem == "python":
        yield from python_lines(move)
    elif move.runtime and move.runtime != move.runtime_today:
        yield f"runs on {LANGUAGES[plan.ecosystem]} {move.runtime} or newer"
    if move.extensions:
        yield f"needs {listed(move.extensions)} on the machine, and did not before"
    for name, found in move.unfinished:
        yield f"takes {clean(name)} {found}, which is not finished: no other works"
    for name, older, wanted in move.behind:
        yield (
            f"npm can stay on {clean(name)} {older} with this range, or stop there: "
            f"ask for {clean(wanted)}"
        )
    for name, version, taken in move.held:
        yield f"needs {clean(name)} {version}, npm takes {taken} by itself"
    if move.beside:
        yield f"brings {listed(move.beside)} along, for one package only"
    for name, old, new in move.lowered:
        yield f"takes {clean(name)} down from {old} to {new}"


def python_lines(move: Move) -> Iterator[str]:
    yield f"looked at for {f'Python {move.runtime} on ' if move.runtime else ''}Linux"
    if move.refused_there:
        yield (
            f"uv refuses it while requires-python allows Python {move.lowest_runtime}: "
            f"that has to become >={move.runtime}"
        )
    elif move.lowest_runtime and move.runtime and move.lowest_runtime != move.runtime:
        yield f"not certain for Python {move.lowest_runtime}, which requires-python allows as well"
    systems: dict[tuple[str, ...], list[str]] = {}
    for name, only in move.left_out:
        systems.setdefault(only, []).append(name)
    for only, names in systems.items():
        yield f"not looked at, only for {' and '.join(only)}: {listed(names)}"


def locked_line(others: int) -> str:
    return f"{LOCKED} the {others} other{'s' if others > 1 else ''} in its workspace"


def unsure_lines(move: Move, plan: Plan, answer: Answer) -> Iterator[str]:
    reasons_for: dict[str | None, list[str]] = {}
    for name in move.guessed:
        reasons_for.setdefault(answer.why_unknown(plan.ecosystem, name), []).append(name)
    for why, names in reasons_for.items():
        ending = f": {clean(why)}" if why else ""
        yield f"not enough is known about {listed(names)}{ending}"
    yield from map(clean, move.doubts)
    if move.locked:
        yield locked_line(len(move.locked))
    open_ones = {one.repository.name for one in plan.unsure}
    if unsettled := sorted({without_extra(one) for one in move.uses} & open_ones):
        yield f"depends on {listed(unsettled)}, which is not certain either"
    if move.edits or move.release:
        yield from (f"if that fits: {line}" for line in work(move, plan))


def blocked_lines(blocked: Blocked, plan: Plan) -> Iterator[str]:
    if blocked.waits_for:
        yield f"waits for {listed(blocked.waits_for)}"
    if blocked.locked:
        yield locked_line(len(blocked.locked))
    for name, version in blocked.unfinished:
        yield f"only {clean(version)} of {clean(name)} fits, and that is not finished"
    found = reasons(blocked)
    for reason in found[:SHOWN]:
        yield f"{reason_line(reason)}"
    if len(found) > SHOWN:
        yield f"and {len(found) - SHOWN} more reasons, see --json"
    for name, version, taken in blocked.held:
        yield f"needs {clean(name)} {version} then, npm takes {taken} by itself"
    if not (found or blocked.waits_for or blocked.unfinished or blocked.held):
        yield "no combination of versions works"
    if blocked.development_only:
        yield "only for development, with --no-dev it can go"
    if blocked.npm_says:
        yield f"npm says: {clean(blocked.npm_says)}"
    if blocked.broken_later:
        yield "can be installed today, and not after the releases above" + (
            " without a change" if blocked.held else ""
        )
    if blocked.broken_today:
        yield f"cannot be installed today either, without {clean(str(plan.wish))}"


def reason_line(reason: Reason) -> str:
    who = clean(reason.package or reason.member) or "it"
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
