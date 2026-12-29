"""Puts repositories in the order in which they can go.

A repository goes when it can be installed with the wish, using only versions that exist or that an
earlier step releases. Adding a release never makes an installation impossible, so taking every
repository as soon as it can go gives the shortest order.
"""

from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from fnmatch import fnmatchcase
from pathlib import Path

from upgradeorder.arborist import Node
from upgradeorder.attempt import Edit, Goal, Impossible, Possible, Subject, attempt, wished_edits
from upgradeorder.clean import clean
from upgradeorder.model import (
    BESIDE,
    OVERRIDDEN,
    Kind,
    Package,
    Release,
    Repository,
    Requirement,
    Wish,
    without_extra,
)
from upgradeorder.npmcheck import Check, Findings, NotCheckedError, find_npm
from upgradeorder.read.pnpm import FILE as CATALOG_FILE
from upgradeorder.resolve import Installed, Stuck, install, resolve
from upgradeorder.rules.base import RuleError, Rules
from upgradeorder.scan import published
from upgradeorder.solver import Fact, Relation
from upgradeorder.universe import UNKNOWN, Universe

LARGEST_GROUP_TO_SPLIT = 12
MOST_REPLANS = 4
MOST_CHECKS = 3
LEFT_OUT = "left out"
NOT_CHECKED = "not checked: "
LENIENT = (
    "npm installs it with the wished version and any version of the rest, "
    "so it is not held back, and no order was worked out"
)
TELLING = frozenset({Relation.NEEDS, Relation.CONFLICTS, Relation.REPLACES})
NOT_FOR_USERS = frozenset({Kind.DEVELOPMENT, Kind.EXTRA})
OWN_BUSINESS = frozenset({Kind.DEVELOPMENT, Kind.PLATFORM})


class WishError(Exception):
    """The wish cannot be about anything that was read."""


@dataclass(frozen=True)
class Move:
    """What one repository has to do, and the versions it is then installed with."""

    repository: Repository
    edits: tuple[Edit, ...]
    release: str | None
    unreleased: bool
    versions: dict[str, str]
    uses: tuple[str, ...]
    runtime: str | None
    runtime_today: str | None
    lowered: tuple[tuple[str, str, str], ...]
    itself: str | None
    guessed: tuple[str, ...] = ()
    doubts: tuple[str, ...] = ()
    together: tuple[str, ...] = ()
    held: tuple[tuple[str, str, str], ...] = ()
    beside: tuple[str, ...] = ()
    behind: tuple[tuple[str, str, str], ...] = ()
    locked: tuple[str, ...] = ()
    extensions: tuple[str, ...] = ()
    left_out: tuple[tuple[str, tuple[str, ...]], ...] = ()
    lowest_runtime: str | None = None
    refused_there: bool = False
    unfinished: tuple[tuple[str, str], ...] = ()
    shared: tuple[tuple[str, str], ...] = ()
    follows: tuple[str, ...] = ()


@dataclass(frozen=True)
class Blocked:
    repository: Repository
    waits_for: tuple[str, ...]
    facts: tuple[Fact, ...]
    development_only: bool
    broken_today: bool
    broken_later: bool
    telling: tuple[Fact, ...]
    newest: dict[str, str]
    asked: tuple[tuple[str, str], ...] = ()
    unfinished: tuple[tuple[str, str], ...] = ()
    locked: tuple[str, ...] = ()
    held: tuple[tuple[str, str, str], ...] = ()
    npm_says: str = ""


@dataclass
class Plan:
    """The answer for the repositories of one package manager."""

    ecosystem: str
    wish: Wish
    targets: tuple[str, ...] = ()
    left_alone: tuple[str, ...] = ()
    waves: list[tuple[Move, ...]] = field(default_factory=list)
    unsure: list[Move] = field(default_factory=list)
    blocked: list[Blocked] = field(default_factory=list)
    unaffected: list[Repository] = field(default_factory=list)
    npm: str = ""
    npm_version: str = ""
    npm_unchecked: tuple[str, ...] = ()


@dataclass(frozen=True)
class Options:
    development: bool = True
    check: bool = False
    follows: Mapping[str, frozenset[str]] = field(default_factory=dict)
    doubts: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    npm_broken: Mapping[str, tuple[frozenset[str], str]] = field(default_factory=dict)
    npm_lenient: frozenset[str] = frozenset()
    progress: Callable[[str, int, int], None] | None = None


@dataclass
class Learned:
    """What the plan has to take along after npm refused something."""

    follows: dict[str, frozenset[str]] = field(default_factory=dict)
    doubts: dict[str, tuple[str, ...]] = field(default_factory=dict)
    broken: dict[str, tuple[frozenset[str], str]] = field(default_factory=dict)
    lenient: set[str] = field(default_factory=set)


def learn(found: Findings, planner: Planner, learned: Learned, *, last: bool) -> None:
    """What npm refused changes the order, or in the end the doubt that goes with it."""
    follows, doubts, broken = learned.follows, learned.doubts, learned.broken
    for name, by in found.later.items():
        if last:
            text = f"npm refuses it after the release of {planner.releases_of(by)}"
            doubts[name] = (*doubts.get(name, ()), text)
        else:
            follows[name] = follows.get(name, frozenset()) | by
    for name, by in found.victims.items():
        for one in by:
            if last:
                text = f"its release breaks {planner.releases_of({name})} for npm"
                doubts[one] = (*doubts.get(one, ()), text)
            else:
                follows[one] = follows.get(one, frozenset()) | {name}
    for name, text in found.stuck.items():
        doubts[name] = (*doubts.get(name, ()), f"npm refuses it at its own turn: {text}")
    for name, (by, text) in found.held.items():
        broken[name] = (by, f"{text} (after {planner.releases_of(by)})")
    for name in found.cleared:
        broken[name] = (frozenset(), "")
    learned.lenient |= found.lenient


def without_extras(edits: tuple[Edit, ...]) -> tuple[Edit, ...]:
    """An extra is written on the line of its package, so it changes along with that."""
    changed = {(without_extra(edit.requirement.name), edit.constraint) for edit in edits}
    return tuple(
        edit
        for edit in edits
        if "[" not in edit.requirement.name
        or (without_extra(edit.requirement.name), edit.constraint) not in changed
        or not any(
            other.requirement.name == without_extra(edit.requirement.name) for other in edits
        )
    )


class Planner:
    def __init__(
        self,
        rules: Rules,
        repositories: Iterable[Repository],
        packages: Iterable[Package],
        wish: Wish,
        options: Options = Options(),
    ) -> None:
        repositories, packages = list(repositories), list(packages)
        self.start = (rules, repositories, packages, wish, options)
        self.follows = dict(options.follows)
        self.more_doubts = dict(options.doubts)
        self.npm_broken = dict(options.npm_broken)
        self.lenient = set(options.npm_lenient)
        self.cleared = {name for name, (_, text) in self.npm_broken.items() if not text}
        self.turns: dict[str, tuple[Possible, frozenset[str]]] = {}
        self.rules = rules
        self.wish = wish
        self.repositories = {self.key(one): one for one in repositories}
        self.numbers = {name: self.next_number(one) for name, one in self.repositories.items()}
        self.requirements = {
            name: tuple(
                requirement
                for requirement in one.manifest.release.requirements
                if options.development or requirement.kind not in NOT_FOR_USERS
            )
            for name, one in self.repositories.items()
        }
        self.doubts = self.leave_out_strangers()
        for name, texts in self.more_doubts.items():
            self.doubts[name] = (*self.doubts[name], *texts)
        self.universe = Universe(
            rules,
            [*(one for one in packages if one.name not in self.repositories), *self.own_packages()],
            {
                name: published(one.manifest, self.numbers[name])
                for name, one in self.repositories.items()
            },
            {
                requirement.constraint
                for asked in self.requirements.values()
                for requirement in asked
                if requirement.kind == Kind.PLATFORM and rules.readable(requirement.constraint)
            },
            uses_runtime=not rules.nested or fnmatchcase(rules.runtime, wish.pattern),
        )
        for asked in self.requirements.values():
            self.universe.ensure(requirement.name for requirement in asked)
        self.plan = Plan(rules.ecosystem, wish)
        self.goal = self.find_goal()
        self.released: frozenset[str] = frozenset()
        self.owners = {name: (name,) * len(asked) for name, asked in self.requirements.items()}
        self.fellows = self.find_fellows()
        for name in self.repositories:
            self.leave_out_lists(name)
        self.inside = {name: self.asked_of_fellows(name) for name in self.repositories}
        self.lock_together()
        self.linked = frozenset(
            without_extra(one.name)
            for asked in self.requirements.values()
            for one in asked
            if one.constraint == BESIDE
        )

    def leave_out_strangers(self) -> dict[str, tuple[str, ...]]:
        """A package from a directory beside it is only known when that directory was read."""
        doubts = {}
        for name, asked in self.requirements.items():
            strangers = {
                one.name
                for one in asked
                if one.constraint == BESIDE and without_extra(one.name) not in self.repositories
            }
            self.requirements[name] = tuple(one for one in asked if one.name not in strangers)
            doubts[name] = (
                *self.repositories[name].manifest.doubts,
                *(
                    f"it takes {one} from a directory that was not read"
                    for one in sorted(strangers)
                ),
            )
        return doubts

    def find_fellows(self) -> dict[str, tuple[str, ...]]:
        """The members of one workspace, for which uv finds one set of versions."""
        together: dict[Path, list[str]] = {}
        for name, one in self.repositories.items():
            if one.workspace is not None:
                together.setdefault(one.workspace, []).append(name)
        return {name: tuple(names) for names in together.values() for name in names}

    def leave_out_lists(self, name: str) -> None:
        """Lists beside the package can be alternatives. One that does not fit is not looked at."""
        everything = self.requirements[name]
        lists = {one.file for one in everything if one.kind == Kind.DEVELOPMENT and one.file}
        lists.discard(CATALOG_FILE)
        if not lists or isinstance(self.today(name), Installed):
            return
        kept = tuple(one for one in everything if one.file not in lists)
        self.requirements[name] = kept
        if not isinstance(self.today(name), Installed):
            self.requirements[name] = everything
            return
        for file in sorted(lists):
            self.requirements[name] = (*kept, *(one for one in everything if one.file == file))
            if isinstance(self.today(name), Installed):
                kept = self.requirements[name]
            else:
                self.doubts[name] += (f"{file} does not go together with the rest",)
        self.requirements[name] = kept
        self.owners[name] = (name,) * len(kept)

    def asked_of_fellows(self, name: str) -> tuple[Requirement, ...]:
        fellows = self.fellows.get(name, ())
        return tuple(one for one in self.requirements[name] if without_extra(one.name) in fellows)

    def lock_together(self) -> None:
        """Every member of a workspace needs what all of them need."""
        joined = {}
        for name, fellows in self.fellows.items():
            both = [
                (one, fellow)
                for fellow in fellows
                for one in self.requirements[fellow]
                if one not in self.inside[fellow]
            ]
            joined[name] = both
        doubtful = {name for name in self.fellows if self.doubts[name]}
        for name, both in joined.items():
            self.requirements[name] = tuple(one for one, _ in both)
            self.owners[name] = tuple(owner for _, owner in both)
            self.doubts[name] += tuple(
                f"it is locked together with {fellow}, which is not certain"
                for fellow in self.fellows[name]
                if fellow in doubtful and fellow != name
            )

    def own_part(self, name: str, asked: tuple[Requirement, ...]) -> tuple[Requirement, ...]:
        """What one member asks for itself, of what its workspace asks for."""
        own = tuple(
            one for one, owner in zip(asked, self.owners[name], strict=True) if owner == name
        )
        return (*own, *self.inside[name]) if name in self.fellows else own

    def key(self, repository: Repository) -> str:
        return repository.manifest.name or f"({repository.path})"

    def next_number(self, repository: Repository) -> str:
        taken = {release.version for release in repository.released} | {*repository.unread}
        number = self.rules.next_release(repository.latest or "0.0.0")
        while number in taken:
            number = self.rules.next_release(number)
        return number

    def own_packages(self) -> list[Package]:
        """Our own packages with their releases. Without a release nothing is known about them."""
        return [
            Package(
                name,
                {release.version: release for release in one.released},
                bool(one.released or one.unread),
                unread=list(one.unread),
            )
            for name, one in self.repositories.items()
        ]

    def find_goal(self) -> Goal:
        """The packages that the wish is about: those that have such a version."""
        runtime = self.rules.runtime
        if fnmatchcase(runtime, self.wish.pattern):
            constraint = self.rules.runtime_wish(self.wish.constraint)
            if not self.universe.mask(runtime, constraint):
                raise WishError(f"no known version of {runtime} is allowed by {constraint}")
            self.plan.targets = (runtime,)
            return Goal({runtime: constraint})
        constraint = self.rules.wish(self.wish.constraint)
        targets, left_alone = [], []
        for name, entry in sorted(self.universe.entries.items()):
            if not fnmatchcase(name, self.wish.pattern) or name == runtime:
                continue
            if self.universe.mask(name, constraint) & ~self.gate(name):
                targets.append(name)
            elif entry.known:
                left_alone.append(name)
        if not targets:
            known = f", which {', '.join(left_alone)} does not have" if left_alone else ""
            raise WishError(f"nothing that was read asks for {self.wish}{known}")
        self.plan.targets = tuple(targets)
        self.plan.left_alone = tuple(left_alone)
        flag = self.rules.stability_flag(constraint)
        return Goal(
            dict.fromkeys(targets, constraint),
            {} if flag is None else dict.fromkeys(targets, flag),
        )

    def gate(self, name: str) -> int:
        entry = self.universe.entries[name]
        return entry.bit(entry.planned) if entry.planned else 0

    def solve(self) -> Plan:
        """The plan, and for npm the order as played with the npm of the user."""
        planner, plan = self.settle()
        if not self.rules.nested:
            return plan
        if not self.start[4].check:
            plan.npm = LEFT_OUT
            return plan
        return self.played(planner, plan)

    def played(self, planner: Planner, plan: Plan) -> Plan:
        """Plays the waves with npm, and again with a plan changed by what was refused."""
        try:
            npm, version = find_npm()
        except NotCheckedError as error:
            plan.npm = f"{NOT_CHECKED}{error}"
            plan.npm_unchecked = tuple(self.repositories)
            return plan
        learned = Learned()
        for turn in range(MOST_CHECKS + 1):
            try:
                with Check(planner, npm) as check:
                    found, skipped = check.run()
            except NotCheckedError as error:
                plan.npm = f"{NOT_CHECKED}{error}"
                plan.npm_unchecked = tuple(self.repositories)
                return plan
            plan.npm, plan.npm_unchecked = "checked", tuple(sorted(skipped))
            plan.npm_version = version
            if found.is_empty:
                return plan
            learn(found, planner, learned, last=turn == MOST_CHECKS)
            planner, plan = self.settle(
                learned.follows, learned.doubts, learned.broken, frozenset(learned.lenient)
            )
            plan.npm, plan.npm_unchecked = "checked", tuple(sorted(skipped))
            plan.npm_version = version
        return plan

    def settle(
        self,
        follows: Mapping[str, frozenset[str]] | None = None,
        doubts: Mapping[str, tuple[str, ...]] | None = None,
        broken: Mapping[str, tuple[frozenset[str], str]] | None = None,
        lenient: frozenset[str] = frozenset(),
    ) -> tuple[Planner, Plan]:
        """A plan in which no release breaks what is not ready, and every advice installs."""
        planner = (
            self.again(follows or {}, doubts or {}, broken or {}, lenient)
            if follows or doubts or broken or lenient
            else self
        )
        follows = dict(follows or {})
        later: dict[str, frozenset[str]] = {}
        victims: dict[str, frozenset[str]] = {}
        for _ in range(MOST_REPLANS):
            plan = planner.solve_once()
            if not planner.rules.nested:
                return planner, plan
            later, victims = planner.broken_steps()
            wanted: dict[str, frozenset[str]] = {}
            for name, by in later.items():
                wanted[name] = wanted.get(name, frozenset()) | by
            for name, by in victims.items():
                for one in by:
                    wanted[one] = wanted.get(one, frozenset()) | {name}
            new = {
                name: by for name, by in wanted.items() if not by <= follows.get(name, frozenset())
            }
            if not new:
                return planner, plan
            for name, by in new.items():
                follows[name] = follows.get(name, frozenset()) | by
            planner = self.again(follows, doubts or {}, broken or {}, lenient)
        texts: dict[str, tuple[str, ...]] = dict(doubts or {})
        for name, by in later.items():
            more = f"it cannot be installed after the release of {planner.releases_of(by)}"
            texts[name] = (*texts.get(name, ()), more)
        for name, by in victims.items():
            more = f"it cannot be installed as it is after the release of {planner.releases_of(by)}"
            texts[name] = (*texts.get(name, ()), more)
        last = self.again(follows, texts, broken or {}, lenient)
        return last, last.solve_once()

    def again(
        self,
        follows: Mapping[str, frozenset[str]],
        doubts: Mapping[str, tuple[str, ...]] | None = None,
        broken: Mapping[str, tuple[frozenset[str], str]] | None = None,
        lenient: frozenset[str] = frozenset(),
    ) -> Planner:
        rules, repositories, packages, wish, options = self.start
        return Planner(
            rules,
            repositories,
            packages,
            wish,
            replace(
                options,
                follows=follows,
                doubts=doubts or {},
                npm_broken=broken or {},
                npm_lenient=lenient,
            ),
        )

    def broken_steps(self) -> tuple[dict[str, frozenset[str]], dict[str, frozenset[str]]]:
        """What cannot be installed after the releases of the plan: the steps, and the repositories
        as they are, which have to be left alone until their turn."""
        waves = [
            [self.key(move.repository) for move in wave if move.release] for wave in self.plan.waves
        ]
        everything = self.released
        later: dict[str, frozenset[str]] = {}
        victims: dict[str, frozenset[str]] = {}
        for place, wave in enumerate(self.plan.waves):
            before = frozenset(one for names in waves[:place] for one in names)
            beside = frozenset(waves[place])
            for move in wave:
                name = self.key(move.repository)
                if name not in self.turns:
                    continue
                result, at_turn = self.turns[name]
                if not self.installs(name, result.requirements, everything, result.installed.held):
                    others = sorted(everything - at_turn - {name})
                    later[name] = self.culprits(
                        name, result.requirements, at_turn, others, result.installed.held
                    )
                asked = self.requirements[name]
                now = self.today(name)
                if not isinstance(now, Installed):
                    continue
                reached = (before | beside) - {name}
                if not self.installs(name, asked, reached, now.held):
                    victims[name] = self.culprits(
                        name, asked, frozenset(), sorted(reached), now.held
                    )
        return later, victims

    def culprits(
        self,
        name: str,
        requirements: tuple[Requirement, ...],
        base: frozenset[str],
        candidates: list[str],
        allowed: Iterable[tuple[str, str, str]],
    ) -> frozenset[str]:
        found = frozenset(
            one
            for one in candidates
            if not self.installs(name, requirements, base | {one}, allowed)
        )
        return found or frozenset(candidates)

    def releases_of(self, names: Iterable[str]) -> str:
        return " and ".join(f"{clean(name)} {self.numbers[name]}" for name in sorted(names))

    def installs(
        self,
        name: str,
        requirements: tuple[Requirement, ...],
        released: frozenset[str],
        allowed: Iterable[tuple[str, str, str]] = (),
    ) -> bool:
        """Whether npm installs it as written, without a version that has to be asked for."""
        question = self.subject(name, Goal()).question(requirements, released, guess=False)
        answer = resolve(self.universe, question)
        return isinstance(answer, Installed) and set(answer.held) <= set(allowed)

    def solve_once(self) -> Plan:
        waiting: dict[str, frozenset[str] | None] = {}
        for name in self.repositories:
            if self.doubts[name] or self.is_affected(name):
                waiting[name] = None
            else:
                self.plan.unaffected.append(self.repositories[name])
        self.assume(waiting)
        certain = {name for name in waiting if not self.doubts[name]}
        while True:
            alone = self.next_wave(waiting, certain)
            rest = [
                name
                for name in waiting
                if name in certain and name not in alone and self.is_ready(name)
            ]
            groups = list(self.next_groups(rest))
            if not alone and not groups:
                break
            self.accept(alone, groups, waiting)
        for name in waiting:
            if not self.is_ready(name):
                late = self.releases_of(self.follows[name] - self.released)
                self.doubts[name] += (
                    f"it has to wait for the release of {late}, which waits for it",
                )
        self.explain(list(waiting))
        if self.rules.nested:
            self.look_back()
            self.look_back_at_held()
            self.name_what_npm_broke()
            self.name_shared_lines()
        self.plan.left_alone = tuple(name for name in self.plan.left_alone if name in self.used())
        return self.plan

    def name_shared_lines(self) -> None:
        """A line in a catalog changes for every member, also for the ones that cannot go yet."""
        later = {self.key(one.repository) for one in self.plan.blocked}
        later |= {self.key(one.repository) for one in self.plan.unsure}
        for place in reversed(range(len(self.plan.waves))):
            wave = self.plan.waves[place]
            self.plan.waves[place] = tuple(
                replace(move, shared=self.sharing(move, later)) for move in wave
            )
            later |= {self.key(move.repository) for move in wave}

    def sharing(self, move: Move, others: set[str]) -> tuple[tuple[str, str], ...]:
        lines = {
            (edit.requirement.name, edit.requirement.constraint, edit.requirement.file)
            for edit in move.edits
            if edit.requirement.file == CATALOG_FILE
        }
        return tuple(
            (self.repositories[other].name, CATALOG_FILE)
            for other in sorted(others - {self.key(move.repository)})
            if self.repositories[other].catalog == move.repository.catalog
            and any(
                (one.name, one.constraint, one.file) in lines for one in self.requirements[other]
            )
        )

    def look_back(self) -> None:
        """npm does not search, so a release of our own can get in the way of a repository that
        nothing else changes for."""
        for repository in tuple(self.plan.unaffected):
            name = self.key(repository)
            if name in self.cleared:
                continue
            subject = self.subject(name, Goal())
            after = resolve(
                self.universe, subject.question(subject.requirements, self.released, guess=False)
            )
            before = self.today(name)
            if not isinstance(before, Installed):
                continue
            if isinstance(after, Installed):
                if held := tuple(one for one in after.held if one not in before.held):
                    self.plan.unaffected.remove(repository)
                    blocked = self.blocked(name, (), (), broken_later=True)
                    self.plan.blocked.append(replace(blocked, held=held))
                continue
            self.plan.unaffected.remove(repository)
            answer = Impossible(after.facts, after.too_hard)
            if doubt := self.doubt(name, answer):
                self.plan.unsure.append(self.not_known(name, doubt))
            else:
                self.plan.blocked.append(self.blocked(name, (), after.facts, broken_later=True))

    def name_what_npm_broke(self) -> None:
        """What npm refused after the releases of the plan, and cannot be put in another place."""
        for name, (_by, text) in self.npm_broken.items():
            if not text:
                continue
            for repository in tuple(self.plan.unaffected):
                if self.key(repository) == name:
                    self.plan.unaffected.remove(repository)
                    blocked = self.blocked(name, (), (), broken_later=True)
                    self.plan.blocked.append(replace(blocked, npm_says=text))
            for place, one in enumerate(tuple(self.plan.blocked)):
                if self.key(one.repository) == name and not one.npm_says:
                    self.plan.blocked[place] = replace(one, broken_later=True, npm_says=text)

    def look_back_at_held(self) -> None:
        """What is held back stays as it is, and has to go on installing after every release."""
        for place, one in enumerate(tuple(self.plan.blocked)):
            name = self.key(one.repository)
            now = self.today(name)
            if one.broken_later or one.broken_today or not isinstance(now, Installed):
                continue
            if name in self.cleared:
                continue
            subject = self.subject(name, Goal())
            question = subject.question(subject.requirements, self.released, guess=False)
            after = resolve(self.universe, question)
            if isinstance(after, Stuck):
                broken = self.blocked(
                    name, one.waits_for, (*one.facts, *after.facts), broken_later=True
                )
            elif held := tuple(one for one in after.held if one not in now.held):
                broken = replace(
                    self.blocked(name, one.waits_for, one.facts, broken_later=True), held=held
                )
            else:
                continue
            self.plan.blocked[place] = broken

    def used(self) -> set[str]:
        """The packages that matter for the answer, and not all that could have."""
        moves = [move for wave in self.plan.waves for move in wave] + self.plan.unsure
        found = {name for move in moves for name in move.versions}
        return found | {one.name for asked in self.requirements.values() for one in asked}

    def assume(self, names: Iterable[str]) -> None:
        """Until a repository goes, its planned release is taken to allow the wish."""
        for name in names:
            repository = self.repositories[name]
            asked = published(repository.manifest, self.numbers[name]).requirements
            widened = tuple(
                replace(one, constraint=self.rules.widened(one.constraint, wish))
                if (wish := self.goal.targets.get(one.name))
                and not self.universe.mask(one.name, one.constraint)
                & self.universe.mask(one.name, wish)
                else one
                for one in asked
            )
            self.set_release(name, widened)

    def set_release(self, name: str, requirements: tuple[Requirement, ...]) -> None:
        release = published(self.repositories[name].manifest, self.numbers[name])
        kept = tuple(one for one in requirements if one.kind not in OWN_BUSINESS)
        self.universe.plan_release(name, replace(release, requirements=kept))

    def try_one(
        self, name: str, released: frozenset[str], *, guess: bool = False
    ) -> Possible | Impossible:
        return attempt(self.subject(name, self.goal), released, guess=guess)

    def subject(self, name: str, goal: Goal) -> Subject:
        lowest = self.repositories[name].manifest.lowest_stability
        return Subject(self.universe, name, self.requirements[name], lowest, goal)

    def is_affected(self, name: str) -> bool:
        """Tells whether the wish can reach this repository at all."""
        if self.rules.runtime in self.goal.targets:
            return True
        reached = {name}
        waiting = [
            requirement.name
            for requirement in self.requirements[name]
            if self.rules.nested or not requirement.optional
        ]
        while waiting:
            if (one := waiting.pop()) in reached:
                continue
            entry = self.universe.entries[one]
            unclear = without_extra(one) in self.repositories and entry.unread
            if one in self.goal.targets or UNKNOWN in entry.versions or unclear:
                return True
            reached.add(one)
            waiting += self.universe.asked_by(one)
        return False

    def next_wave(
        self, waiting: dict[str, frozenset[str] | None], certain: set[str]
    ) -> dict[str, Possible]:
        """Tries the repositories for which something changed since the last time."""
        found = {}
        for name, needed in waiting.items():
            nothing_new = needed is not None and not needed & self.released
            if name not in certain or (nothing_new and not self.rules.nested):
                continue
            if not self.is_ready(name):
                continue
            result = self.try_one(name, self.released)
            if isinstance(result, Possible):
                found[name] = result
            else:
                waiting[name] = result.waits_for
        return found

    def is_ready(self, name: str) -> bool:
        return self.follows.get(name, frozenset()) <= self.released

    def next_groups(self, names: list[str]) -> Iterator[dict[str, Possible]]:
        """Repositories that need each other, in the smallest groups that can go at once."""
        while group := self.supporting(names):
            while smaller := self.smaller_group(group):
                group = smaller
            yield group
            names = [name for name in names if name not in group]

    def supporting(self, names: list[str], *, guess: bool = False) -> dict[str, Possible]:
        """The largest part of these that can go when all of that part is released."""
        self.assume(names)
        group = list(names)
        asked: dict[str, tuple[Requirement, ...]] = {}
        while group:
            released = self.released | {
                name for name in group if self.is_released(name) or name in self.linked
            }
            found = {}
            for name in group:
                result = self.try_one(name, released, guess=guess)
                if isinstance(result, Possible):
                    found[name] = result
            now = {name: self.own_part(name, result.requirements) for name, result in found.items()}
            if len(found) == len(group) and now == asked:
                return found
            for name, requirements in now.items():
                self.set_release(name, requirements)
            group = list(found)
            asked = now
        return {}

    def is_released(self, name: str) -> bool:
        """Tells whether the planned release of a repository differs from its last one."""
        repository = self.repositories[name]
        planned = self.universe.entries[name].releases[self.numbers[name]]
        last = next((one for one in repository.released if one.version == repository.latest), None)
        if last is None:
            return repository.latest is not None
        return set(planned.requirements) != set(last.requirements)

    def smaller_group(self, group: dict[str, Possible]) -> dict[str, Possible] | None:
        """A part of the group that does not need the rest of it."""
        for part in sorted(self.closed_parts(group), key=len):
            if len(part) < len(group) and (found := self.supporting(part)):
                return found
        if 1 < len(group) <= LARGEST_GROUP_TO_SPLIT:
            for left_out in group:
                gone = {left_out, *self.fellows.get(left_out, ())}
                if found := self.supporting([name for name in group if name not in gone]):
                    return found
        return None

    def closed_parts(self, group: dict[str, Possible]) -> list[list[str]]:
        """For every repository the ones it needs, and the ones that those need."""
        uses = {
            name: [
                other
                for other in group
                if other != name
                and (
                    self.uses_planned(result.installed, other)
                    or other in self.fellows.get(name, ())
                )
            ]
            for name, result in group.items()
        }
        parts = set()
        for name in group:
            reached: set[str] = set()
            waiting = [name]
            while waiting:
                if (one := waiting.pop()) not in reached:
                    reached.add(one)
                    waiting += uses[one]
            parts.add(frozenset(reached))
        return [[name for name in group if name in part] for part in parts]

    def uses_planned(self, installed: Installed, name: str) -> bool:
        """Tells whether the planned release of a repository is in it, at the top or below."""
        number = self.numbers[name]
        return installed.versions.get(name) == number or (name, number) in installed.below

    def accept(
        self,
        alone: dict[str, Possible],
        groups: list[dict[str, Possible]],
        waiting: dict[str, frozenset[str] | None],
    ) -> None:
        moves = []
        for name, result in alone.items():
            self.turns[name] = (result, self.released)
            move = self.move(name, result)
            if self.does_nothing(move):
                self.plan.unaffected.append(move.repository)
            else:
                moves.append(move)
        released = {self.key(move.repository) for move in moves if move.release}
        released |= self.linked & alone.keys()
        for group in groups:
            for name, result in group.items():
                self.set_release(name, self.own_part(name, result.requirements))
            together = {name for name in group if self.is_released(name) or name in self.linked}
            released |= together
            for name, result in group.items():
                self.turns[name] = (result, self.released | together)
                move = self.move(name, result, released=self.released | together)
                others = tuple(self.repositories[one].name for one in group if one != name)
                moves.append(replace(move, together=others))
        for name, result in alone.items():
            self.set_release(name, self.own_part(name, result.requirements))
        self.released |= released
        for name in (*alone, *(name for group in groups for name in group)):
            del waiting[name]
        if moves:
            self.plan.waves.append(tuple(moves))

    def does_nothing(self, move: Move) -> bool:
        return (
            not (move.edits or move.release or self.goal.targets.keys() & move.versions.keys())
            and self.rules.runtime not in self.goal.targets
        )

    def move(
        self,
        name: str,
        result: Possible,
        *,
        released: frozenset[str] | None = None,
        unsure: bool = False,
    ) -> Move:
        repository = self.repositories[name]
        before = self.today(name)
        versions = {
            other: version
            for other, version in result.installed.versions.items()
            if other not in {name, self.rules.runtime} and version != UNKNOWN and "[" not in other
        }
        edits = tuple(edit for edit in result.edits if self.owners[name][edit.place] == name)
        published_edits = any(edit.requirement.kind not in OWN_BUSINESS for edit in edits)
        asked = self.own_part(name, result.requirements)
        needed = self.needs_release(name, asked, released or self.released)
        release = self.numbers[name] if needed else None
        itself = any(
            one.name == name
            for other, version in versions.items()
            for one in self.asked(other, version)
        )
        return Move(
            repository=repository,
            follows=tuple(
                sorted(self.repositories[one].name for one in self.follows.get(name, ()))
            ),
            edits=without_extras(edits),
            release=release,
            unreleased=release is not None and not published_edits,
            versions=versions,
            uses=tuple(
                sorted(other for other in versions if self.uses_planned_name(other, versions))
            ),
            runtime=self.lowest_runtime(result.installed),
            runtime_today=self.lowest_runtime(before) if isinstance(before, Installed) else None,
            lowered=self.lowered(before, versions),
            itself=self.numbers[name] if itself else None,
            guessed=result.installed.guessed if unsure else (),
            doubts=(*self.doubts[name], *result.installed.doubts),
            held=result.installed.held,
            beside=self.outside_wish(result.installed),
            behind=self.can_stay_behind(result, released or self.released),
            locked=tuple(one for one in self.fellows.get(name, ()) if one != name),
            extensions=self.new_extensions(name, before, result.installed),
            left_out=self.for_other_systems(result),
            lowest_runtime=self.floor(result),
            refused_there=self.is_refused_at(name, self.floor(result), result),
            unfinished=tuple(
                (one, version)
                for one, version in sorted(versions.items())
                if self.rules.falls_back and self.is_unfinished(one, version)
            ),
        )

    def can_stay_behind(
        self, result: Possible, released: frozenset[str]
    ) -> tuple[tuple[str, str, str], ...]:
        """Where npm takes an older version with the wider range, or stops because of it."""
        if not self.rules.nested:
            return ()
        installed = result.installed
        held = {name: version for name, version, _ in installed.held}
        needs = tuple(
            replace(one, constraint=held.pop(one.name, one.constraint))
            for one in result.requirements
        )
        needs += tuple(Requirement(name, at, Kind.DEVELOPMENT) for name, at in held.items())
        answer = install(self.universe, released, needs)
        found = []
        for name, wish in self.goal.targets.items():
            now = installed.versions.get(name)
            if now and isinstance(answer, Node):
                taken = answer.children.get(name)
                if taken and not self.rules.allows(wish, taken.version):
                    found.append((name, taken.version, wish))
                continue
            asked = [one.constraint for one in result.requirements if one.name == name]
            asked += [
                one.constraint
                for other, version in installed.versions.items()
                for one in self.asked(other, version)
                if one.name == name and one.kind == Kind.PEER
            ]
            entry = self.universe.entries[name]
            older = [
                version
                for version in entry.versions
                if version not in {now, entry.planned, UNKNOWN}
                and not self.rules.allows(wish, version)
                and all(self.allows(constraint, version) for constraint in asked)
            ]
            if now and older:
                found.append((name, older[-1], wish))
        return tuple(found)

    def allows(self, constraint: str, version: str) -> bool:
        try:
            return self.rules.allows(constraint, version)
        except RuleError:
            return False

    def new_extensions(
        self, name: str, before: Installed | Stuck, installed: Installed
    ) -> tuple[str, ...]:
        """What the machine needs now, and did not need for the versions of today."""

        def needed(versions: dict[str, str]) -> set[str]:
            releases = [
                release
                for one, version in versions.items()
                if (release := self.universe.entries[one].releases.get(version))
            ]
            offered = {one for release in releases for one in release.offered}
            return {one for release in releases for one in release.extensions} - offered

        had = needed(before.versions) if isinstance(before, Installed) else set()
        own = self.repositories[name].manifest.release.extensions
        return tuple(sorted(needed(installed.versions) - had - {*own}))

    def for_other_systems(self, result: Possible) -> tuple[tuple[str, tuple[str, ...]], ...]:
        """What is only installed on another system than the one that was looked at."""
        newest = self.rules.runtimes[-1] if self.rules.runtimes else ""
        runtime = result.installed.versions.get(self.rules.runtime, newest)
        asked = list(result.requirements)
        for name, version in result.installed.versions.items():
            asked += [one for one in self.asked(name, version) if not one.extra]
        found: dict[str, set[str]] = {}
        for one in asked:
            if one.condition and one.name not in result.installed.versions:
                for system in self.rules.only_on(one.condition, runtime):
                    found.setdefault(one.name, set()).add(system)
        return tuple((name, tuple(sorted(systems))) for name, systems in sorted(found.items()))

    def floor(self, result: Possible) -> str | None:
        """The oldest version of the language that the files allow."""
        runtime = self.rules.runtime
        entry = self.universe.entries[runtime]
        asked = [one.constraint for one in result.requirements if one.name == runtime]
        allowed = entry.present
        for constraint in asked:
            allowed &= self.universe.mask(runtime, constraint)
        if not asked or not allowed:
            return None
        return self.rules.label(entry.versions[(allowed & -allowed).bit_length() - 2])

    def is_refused_at(self, name: str, runtime: str | None, result: Possible) -> bool:
        """Whether it certainly has no solution on the oldest version of the language."""
        if runtime is None or runtime == self.lowest_runtime(result.installed):
            return False
        only = Requirement(self.rules.runtime, self.rules.runtime_wish(runtime))
        asked = (*result.requirements, only)
        question = self.subject(name, self.goal).question(asked, self.released, guess=True)
        answer = resolve(self.universe, question)
        return isinstance(answer, Stuck) and not answer.too_hard

    def is_unfinished(self, name: str, version: str) -> bool:
        best = max(self.universe.entries[name].stabilities, default=0)
        return self.rules.stability(version) < best

    def only_unfinished(self, facts: tuple[Fact, ...]) -> tuple[tuple[str, str], ...]:
        """The wished packages that are in the way because only a trial version fits."""
        found = []
        for name in sorted({fact.needs for fact in facts} & self.goal.targets.keys()):
            entry = self.universe.entries[name]
            fitting = self.universe.mask(name, self.goal.targets[name]) & ~self.gate(name)
            versions = [
                version
                for place, version in enumerate(entry.versions, 1)
                if fitting >> place & 1 and version != UNKNOWN
            ]
            if versions and all(self.is_unfinished(name, one) for one in versions):
                found.append((name, versions[-1]))
        return tuple(found)

    def outside_wish(self, installed: Installed) -> tuple[str, ...]:
        """Copies of the wished packages in another version, for the use of one package."""
        return tuple(
            f"{name} {version}"
            for name, version in installed.below
            if name in self.goal.targets
            and version != installed.versions.get(name)
            and not self.rules.allows(self.goal.targets[name], version)
        )

    def asked(self, name: str, version: str) -> tuple[Requirement, ...]:
        release = self.universe.entries[name].releases.get(version)
        return release.requirements if release else ()

    def uses_planned_name(self, name: str, versions: dict[str, str]) -> bool:
        return name in self.numbers and versions[name] == self.numbers[name]

    def lowest_runtime(self, installed: Installed) -> str | None:
        version = installed.versions.get(self.rules.runtime)
        return self.rules.label(version) if version else None

    def needs_release(
        self, name: str, requirements: tuple[Requirement, ...], released: frozenset[str]
    ) -> bool:
        """Tells whether others wait for a release: the last one asks for something else."""
        repository = self.repositories[name]
        last = next((one for one in repository.released if one.version == repository.latest), None)
        if last is None:
            return repository.latest is not None
        now = {one for one in requirements if one.kind not in OWN_BUSINESS}
        return now != set(last.requirements) and not self.last_release_will_do(name, last, released)

    def last_release_will_do(self, name: str, last: Release, released: frozenset[str]) -> bool:
        if wished_edits(self.universe, last.requirements, self.goal):
            return False
        question = self.subject(name, self.goal).question(last.requirements, released, guess=False)
        return isinstance(resolve(self.universe, question), Installed)

    def lowered(
        self, before: Installed | Stuck, versions: dict[str, str]
    ) -> tuple[tuple[str, str, str], ...]:
        """Packages that go to an older version than they would have without the wish."""
        if not isinstance(before, Installed):
            return ()
        found = []
        for other, version in sorted(versions.items()):
            old = before.versions.get(other, UNKNOWN)
            order = self.universe.entries[other].versions
            if old != UNKNOWN and order.index(version) < order.index(old):
                found.append((other, old, version))
        return tuple(found)

    def today(self, name: str) -> Installed | Stuck:
        """What is installed now, without the wish and without any new release."""
        subject = self.subject(name, Goal())
        question = subject.question(subject.requirements, frozenset(), guess=False)
        return resolve(self.universe, question)

    def with_overrides(self, name: str) -> bool:
        return any(OVERRIDDEN in doubt for doubt in self.doubts[name])

    def explain(self, names: list[str]) -> None:
        """Parts what is left into what is not known and what is certainly in the way."""
        unsure = self.supporting(names)
        before = self.released
        self.released |= unsure.keys()
        unsure |= self.supporting([name for name in names if name not in unsure], guess=True)
        self.released = before
        for name, result in unsure.items():
            self.plan.unsure.append(self.move(name, result, unsure=True))
        held = [name for name in names if name not in unsure]
        for name in held:
            self.set_release(name, ())
        everything = self.released | frozenset(names)
        for name in held:
            answer = self.try_one(name, everything, guess=True)
            waits_for: tuple[str, ...] = ()
            facts: tuple[Fact, ...] = ()
            if isinstance(answer, Possible):
                waits_for = self.really_needed(name, held, answer.installed)
            elif doubt := self.doubt(name, answer):
                self.plan.unsure.append(self.not_known(name, doubt))
                continue
            elif self.with_overrides(name):
                self.plan.unsure.append(self.not_known(name, "without that it cannot go"))
                continue
            elif odd := self.not_understood_near(name, answer.facts):
                self.plan.unsure.append(self.not_known(name, f"{odd} is not understood"))
                continue
            elif name in self.lenient:
                self.plan.unsure.append(self.not_known(name, LENIENT))
                continue
            else:
                facts = answer.facts
            self.plan.blocked.append(self.blocked(name, waits_for, facts))

    def blocked(
        self,
        name: str,
        waits_for: tuple[str, ...],
        facts: tuple[Fact, ...],
        *,
        broken_later: bool = False,
    ) -> Blocked:
        unfinished = self.only_unfinished(facts)
        telling = self.telling(facts)
        if unfinished:
            wished = {one for one, _ in unfinished}
            telling = tuple(one for one in telling if one.package or one.needs not in wished)
        return Blocked(
            self.repositories[name],
            waits_for,
            facts,
            development_only=not broken_later and self.works_without_tools(name),
            broken_today=not broken_later and not isinstance(self.today(name), Installed),
            broken_later=broken_later,
            telling=telling,
            asked=tuple(
                zip(
                    self.owners[name],
                    (one.constraint for one in self.requirements[name]),
                    strict=True,
                )
            ),
            unfinished=unfinished,
            locked=tuple(one for one in self.fellows.get(name, ()) if one != name),
            newest={
                fact.package: newest
                for fact in facts
                if (newest := self.universe.newest(fact.package))
            },
        )

    def really_needed(self, name: str, held: list[str], installed: Installed) -> tuple[str, ...]:
        """The repositories without whose release it stays impossible, whatever they need."""
        needed = [one for one in held if one != name and self.uses_planned(installed, one)]
        released = self.released | (frozenset(self.repositories) - frozenset(held)) | {*needed}
        for other in tuple(needed):
            without = released - {other}
            if isinstance(self.try_one(name, without, guess=True), Possible):
                needed.remove(other)
                released = without
        return tuple(needed)

    def telling(self, facts: tuple[Fact, ...]) -> tuple[Fact, ...]:
        """The part of a proof that a person needs.

        First what the newest versions say against the wish, otherwise where two of them
        contradict each other, then what npm stops at below them, and only then everything.
        """
        latest: dict[str, int] = {}
        for fact in facts:
            if fact.package and fact.relation in TELLING:
                order = self.universe.entries[fact.package].versions
                place = order.index(fact.versions)
                latest[fact.package] = max(place, latest.get(fact.package, 0))
        now = [
            fact
            for fact in facts
            if fact.relation in TELLING
            and (
                not fact.package
                or self.universe.entries[fact.package].versions.index(fact.versions)
                == latest[fact.package]
            )
        ]
        against = [fact for fact in now if self.is_against(fact)]
        clashing = [fact for fact in now if any(self.clash(fact, other) for other in now)]
        deeper = [fact for fact in now if fact.through]
        partners = [
            fact
            for fact in now
            if fact not in against and any(self.clash(fact, one) for one in against)
        ]
        return tuple([*against, *partners] or clashing or deeper or now)

    def clash(self, first: Fact, second: Fact) -> bool:
        if first.needs != second.needs or {first.relation, second.relation} != {Relation.NEEDS}:
            return False
        both = self.universe.mask(first.needs, first.constraint)
        return not both & self.universe.mask(second.needs, second.constraint)

    def is_against(self, fact: Fact) -> bool:
        """Tells whether a requirement shuts out every wished version."""
        wish = self.goal.targets.get(fact.needs)
        if wish is None or fact.relation not in {Relation.NEEDS, Relation.CONFLICTS}:
            return False
        wanted = self.universe.mask(fact.needs, wish)
        named = self.universe.mask(fact.needs, fact.constraint)
        return not (wanted & ~named if fact.relation == Relation.CONFLICTS else wanted & named)

    def doubt(self, name: str, result: Impossible) -> str | None:
        """Why an answer that nothing is possible is not to be trusted."""
        if result.too_hard:
            return "there are too many combinations to try, so nothing was decided"
        unasked = [fact.needs for fact in result.facts if fact.relation == Relation.NOT_ASKED]
        if unasked:
            return f"{unasked[0]} would fit in place of another package, and nothing asks for it"
        if any(fact.by_order for fact in result.facts):
            return "whether npm can install it depends on the order in which it puts packages"
        accepts_all = self.repositories[name].manifest.lowest_stability == 0
        if accepts_all and self.rules.ecosystem == "composer":
            return "it accepts branches (minimum-stability dev), and only releases are looked at"
        return None

    def not_understood_near(self, name: str, facts: tuple[Fact, ...]) -> str | None:
        """A requirement that was not understood, of this repository or of what is in its way."""
        near = {one.name for one in self.requirements[name]}
        near |= {one for fact in facts for one in (fact.package, fact.needs) if one}
        for text in sorted(self.universe.not_understood):
            if text.split(" ", 1)[0] in near:
                return clean(text)
        return None

    def not_known(self, name: str, doubt: str) -> Move:
        repository = self.repositories[name]
        doubts = (*self.doubts[name], doubt)
        return Move(repository, (), None, False, {}, (), None, None, (), None, (), doubts)

    def works_without_tools(self, name: str) -> bool:
        everything = self.requirements[name]
        self.requirements[name] = tuple(one for one in everything if one.kind not in NOT_FOR_USERS)
        try:
            return len(self.requirements[name]) < len(everything) and isinstance(
                self.try_one(name, self.released), Possible
            )
        finally:
            self.requirements[name] = everything
