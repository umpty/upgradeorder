import argparse
import errno
import json
import os
import shlex
import signal
import sys
import warnings
from collections.abc import Iterable, Iterator, Mapping
from importlib.metadata import version
from pathlib import Path
from typing import NoReturn, override

from upgradeorder.clean import clean, visible
from upgradeorder.fetch import NO_RELEASES, NOT_THERE, Names, choose_names, collect, owner
from upgradeorder.known import Known, default_file, load, now, save
from upgradeorder.model import Repository, Wish
from upgradeorder.plan import Options, Plan, Planner, WishError
from upgradeorder.read.values import ReadError
from upgradeorder.registry.npm import NpmRegistry
from upgradeorder.registry.packagist import Packagist
from upgradeorder.registry.pypi import PyPI
from upgradeorder.registry.web import Web, WebError, is_safe
from upgradeorder.report import Answer, document
from upgradeorder.rules import RULES
from upgradeorder.scan import READERS, Scan, scan
from upgradeorder.text import answer_lines

PROGRAM = "upgradeorder"
CLOSED_PIPE = errno.EINVAL if sys.platform == "win32" else errno.EPIPE
DONE, FAILED, WRONG_USAGE, NOT_CERTAIN, NOT_CHECKED = range(5)
CODES = (
    "exit codes: 0 every repository has a certain answer, 1 failed, 2 wrong usage, "
    "3 something was not read or is not certain, 4 the order was not checked with npm"
)


REGISTRIES: dict[str, type[Packagist | NpmRegistry | PyPI]] = {
    "composer": Packagist,
    "npm": NpmRegistry,
    "python": PyPI,
}


class StopError(Exception):
    """The run cannot go on, with the reason for the user."""

    def __init__(self, reason: str, code: int = FAILED) -> None:
        super().__init__(reason)
        self.code = code


class Parser(argparse.ArgumentParser):
    @override
    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        self.exit(WRONG_USAGE, f"{self.prog}: {clean(message)}\n")


def wish(text: str) -> Wish:
    pattern, mark, constraint = text.partition(":")
    if not (pattern.strip() and mark and constraint.strip()):
        raise argparse.ArgumentTypeError(
            f"{text!r} is not a wish. Write a package and a version, such as 'symfony/*:^8.0'"
        )
    return Wish(pattern.strip().lower(), constraint.strip())


def arguments() -> argparse.ArgumentParser:
    parser = Parser(
        prog=PROGRAM,
        allow_abbrev=False,
        description="Tells in which order repositories can go to a new version.",
        epilog=f"{CODES}. example: %(prog)s plan ~/work --to 'symfony/*:^8.0'",
    )
    parser.add_argument("--version", action="version", version=version(PROGRAM))
    commands = parser.add_subparsers(dest="command", required=True, metavar="command")

    def command(name: str, purpose: str) -> argparse.ArgumentParser:
        added = commands.add_parser(
            name, help=purpose, description=purpose, epilog=CODES, allow_abbrev=False
        )
        added.add_argument(
            "paths",
            nargs="+",
            type=Path,
            metavar="directory",
            help="a repository, or a directory with repositories in it",
        )
        added.add_argument(
            "--only",
            choices=sorted(RULES),
            help="look at one package manager and leave the others out",
        )
        added.add_argument(
            "--data",
            type=Path,
            metavar="file",
            help="the file that fetch writes, instead of the one in the cache directory",
        )
        return added

    fetch = command("fetch", "Ask the registries what other packages need, and keep that.")
    fetch.add_argument(
        "--include",
        action="append",
        default=[],
        metavar="pattern",
        help="also ask about these names, which look private",
    )
    fetch.add_argument(
        "--exclude", action="append", default=[], metavar="pattern", help="never ask these names"
    )
    fetch.add_argument("--dry-run", action="store_true", help="only list the names")
    fetch.add_argument(
        "--list",
        type=Path,
        metavar="file",
        help="write the list of names to this file, to read it before saying yes",
    )
    fetch.add_argument("--yes", action="store_true", help="do not ask before the names are sent")
    for ecosystem, registry in REGISTRIES.items():
        fetch.add_argument(
            f"--{ecosystem}-registry",
            default=registry.address,
            metavar="address",
            help=f"where {ecosystem} packages are looked up, instead of {registry.address}",
        )
    plan = command("plan", "Tell what can go now, what waits for what, and what is in the way.")
    plan.add_argument(
        "--to",
        type=wish,
        required=True,
        action="append",
        metavar="package:version",
        help="the wish, such as 'symfony/*:^8.0' or 'php:8.4'",
    )
    plan.add_argument(
        "--no-dev", action="store_true", help="leave out what is only needed for development"
    )
    plan.add_argument(
        "--no-npm-check",
        action="store_true",
        help="do not play the order of npm repositories with the npm of this machine",
    )
    plan.add_argument("--json", action="store_true", help="one JSON document")
    return parser


def read(options: argparse.Namespace) -> Scan:
    readers = [one for one in READERS if options.only in {None, one.ecosystem}]
    found = scan(options.paths, tuple(readers))
    if not found.repositories:
        tell_problems(found)
        raise StopError("no repository was found that can be read")
    return found


def tell_problems(found: Scan) -> None:
    for problem in found.problems:
        sys.stderr.write(f"{PROGRAM}: {clean(problem.where)}: {clean(problem.what)}\n")


def run_fetch(options: argparse.Namespace) -> int:
    with Web() as web:
        return fetch(options, web)


def fetch(options: argparse.Namespace, web: Web) -> int:
    file = options.data or default_file(os.environ)
    found = read(options)
    registries = [
        registry(web, given(options, ecosystem))
        for ecosystem, registry in REGISTRIES.items()
        if any(one.manifest.ecosystem == ecosystem for one in found.repositories)
    ]
    names = {
        registry.ecosystem: choose_names(
            found.repositories,
            registry,
            RULES[registry.ecosystem],
            options.include,
            options.exclude,
        )
        for registry in registries
    }
    for registry in registries:
        lines = list(name_lines(names[registry.ecosystem], registry.address))
        if options.list:
            written = write_list(options.list, lines, registry.ecosystem)
            lines = [lines[0], f"  the names are in {clean(str(written))}"]
        print_lines(lines)
    sys.stdout.flush()
    tell_problems(found)
    known = Known(now(), options=chosen_options(options))
    known.kept = {ecosystem: one.can_be_asked() for ecosystem, one in names.items()}
    if options.dry_run:
        print_lines(kept_lines(options, known.options, names_in(known.kept)))
        return NOT_CERTAIN if found.problems else DONE
    if any(one.asked for one in names.values()) and not (options.yes or agreed()):
        raise StopError("nothing was sent. Use --yes to go on without a question", WRONG_USAGE)
    broken = False
    for registry in registries:
        ecosystem = registry.ecosystem
        rules = RULES[ecosystem]
        collected = collect(found.repositories, registry, rules, names[ecosystem], progress)
        failures = set(collected.missing.values()) - {NOT_THERE, NO_RELEASES}
        if failures and not collected.packages:
            raise StopError(f"{registry.address}: {min(failures)}. {file} is as it was")
        broken = broken or bool(failures)
        known.packages[ecosystem] = collected.packages
        known.missing[ecosystem] = collected.missing | names[ecosystem].kept
        print_lines(
            f"  no data about {clean(name)}: {clean(why)}"
            for name, why in sorted(collected.missing.items())
        )
    save(known, file)
    count = sum(map(len, known.packages.values()))
    print_lines([f"{count} packages in {clean(str(file))}"])
    print_lines(kept_lines(options, known.options, names_in(known.kept)))
    return NOT_CERTAIN if broken or found.problems else DONE


def chosen_options(options: argparse.Namespace) -> list[str]:
    """What has to be said again to ask the same, without the directories and the data file."""
    found = ["--only", options.only] if options.only else []
    for ecosystem, registry in REGISTRIES.items():
        address = getattr(options, f"{ecosystem}_registry")
        if address != registry.address:
            found += [f"--{ecosystem}-registry", address]
    found += [part for pattern in options.exclude for part in ("--exclude", pattern)]
    return found + [part for pattern in options.include for part in ("--include", pattern)]


def names_in(kept: Mapping[str, Mapping[str, str]]) -> list[str]:
    return sorted({name for names in kept.values() for name in names})


def kept_lines(
    options: argparse.Namespace, before: list[str], names: Iterable[str]
) -> Iterator[str]:
    """The command that asks about names that were kept here as well."""
    more = [part for name in names for part in ("--include", name)]
    if more:
        data = ["--data", str(options.data)] if options.data else []
        command = [PROGRAM, "fetch", *map(str, options.paths), *data, *before, *more]
        yield ""
        yield "Names that can be private were kept here."
        yield "To ask about them as well, leave out what is private:"
        yield f"  {visible(shlex.join(command))}"


def given(options: argparse.Namespace, ecosystem: str) -> str:
    address: str = getattr(options, f"{ecosystem}_registry").rstrip("/")
    if not is_safe(address):
        raise StopError(f"{address} does not start with https://", WRONG_USAGE)
    return address


def name_lines(names: Names, address: str) -> Iterator[str]:
    yield f"{len(names.asked)} names for {clean(address)}"
    yield from owner_lines(names.asked)
    if names.kept:
        yield f"{len(names.kept)} names are not sent"
        yield from (f"  {clean(name)}: {clean(why)}" for name, why in names.kept.items())
    places: dict[str, list[str]] = {}
    for name in names.asked:
        if name in names.beside:
            places.setdefault(names.beside[name], []).append(clean(name))
    for place, used in places.items():
        yield f"look whether these are public, they are used next to {clean(place)}: " + ", ".join(
            used
        )


def owner_lines(asked: Iterable[str]) -> Iterator[str]:
    """One line for every owner with how many names it has, the smallest first."""
    groups: dict[str, list[str]] = {}
    for name in asked:
        who = owner(name)
        groups.setdefault(who or "", []).append(name[len(who) + 1 :] if who else name)
    for who, found in sorted(groups.items(), key=lambda one: (len(one[1]), one[0])):
        label = clean(who) if who else "no owner"
        yield f"  {label} ({len(found)}): " + ", ".join(map(clean, found))
    if groups:
        yield "  leave an owner out with --exclude 'owner/*', and a name with --exclude name"


def write_list(file: Path, lines: list[str], ecosystem: str) -> Path:
    """The whole list, so that it can be read in full before anything is sent."""
    target = file.with_name(f"{file.stem}-{ecosystem}{file.suffix}")
    try:
        target.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError as error:
        raise StopError(f"{target} cannot be written: {error.strerror}") from error
    return target


def agreed() -> bool:
    if not (sys.stdin and sys.stdin.isatty()):
        return False
    sys.stderr.write("The names above are sent. Send them? [y/N] ")
    sys.stderr.flush()
    return sys.stdin.readline().strip().lower() in {"y", "yes"}


def progress(done: int, waiting: int) -> None:
    if sys.stderr.isatty():
        end = "\r\x1b[K" if waiting == 0 else ""
        sys.stderr.write(f"\r\x1b[K{done} packages, {waiting} in this round{end}")
        sys.stderr.flush()


def playing(what: str, done: int, waiting: int) -> None:
    """What is tried with npm and how many calls are left."""
    if sys.stderr.isatty():
        left = waiting - done
        end = "\r\x1b[K" if left == 0 else ""
        sys.stderr.write(
            f"\r\x1b[Kplaying the order with npm, {what}: {left} of {waiting} left{end}"
        )
        sys.stderr.flush()


def known_packages(options: argparse.Namespace) -> Known | None:
    file = options.data or default_file(os.environ)
    if not options.data and not file.exists():
        return None
    try:
        return load(file)
    except ReadError as error:
        raise StopError(f"{file} {error}") from error


def run_plan(options: argparse.Namespace) -> int:
    known = known_packages(options)
    found = read(options)
    plans = list(plans_for(options, found.repositories, known))
    answer = Answer(
        tuple(map(str, options.to)),
        known.date if known else None,
        tuple(plans),
        tuple(found.problems),
        tuple(found.repositories),
        known.missing if known else {},
        known.kept if known else {},
    )
    if options.json:
        sys.stdout.write(json.dumps(document(answer), indent=2) + "\n")
    else:
        print_lines(answer_lines(answer))
        if known:
            print_lines(kept_lines(options, known.options, answer.include))
        if known is None:
            sys.stderr.write(f"{PROGRAM}: run '{PROGRAM} fetch' first to know about packages\n")
    if not answer.is_complete:
        return NOT_CERTAIN
    return NOT_CHECKED if answer.is_unchecked else DONE


def plans_for(
    options: argparse.Namespace, repositories: list[Repository], known: Known | None
) -> Iterator[Plan]:
    for one in options.to:
        refusals = []
        plans = []
        for ecosystem, rules in RULES.items():
            own = [item for item in repositories if item.manifest.ecosystem == ecosystem]
            if not own:
                continue
            packages = known.packages.get(ecosystem, {}) if known else {}
            if not rules.is_constraint(one.constraint):
                refusals.append(f"{one.constraint} is not a version for {ecosystem}")
                continue
            try:
                planner = Planner(
                    rules,
                    own,
                    packages.values(),
                    one,
                    Options(
                        development=not options.no_dev,
                        check=not options.no_npm_check,
                        progress=playing,
                    ),
                )
                plans.append(planner.solve())
            except WishError as error:
                refusals.append(str(error))
        if not plans:
            raise StopError("; ".join(refusals), WRONG_USAGE)
        yield from plans


def print_lines(lines: Iterable[str]) -> None:
    sys.stdout.writelines(f"{line}\n" for line in lines)


def run() -> int:
    options = arguments().parse_args()
    try:
        return run_fetch(options) if options.command == "fetch" else run_plan(options)
    except StopError as error:
        sys.stderr.write(f"{PROGRAM}: {clean(str(error))}\n")
        return error.code
    except WebError as error:
        sys.stderr.write(f"{PROGRAM}: {clean(str(error))}\n")
        return FAILED
    except Exception as error:
        kind = type(error).__name__
        sys.stderr.write(
            f"{PROGRAM}: no plan was made, because of an error in the program ({kind})\n"
        )
        if os.environ.get("UPGRADEORDER_DEBUG"):
            raise
        return FAILED


def main() -> int:
    if sys.stdout is None:
        sys.exit(f"{PROGRAM}: there is no standard output")
    warnings.simplefilter("ignore", SyntaxWarning)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, lambda *_: sys.exit(128 + signal.SIGTERM))
    try:
        try:
            return run()
        finally:
            sys.stdout.flush()
    except KeyboardInterrupt:
        return 128 + signal.SIGINT
    except OSError as error:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        if error.errno != CLOSED_PIPE:
            sys.stderr.write(f"{PROGRAM}: {error.strerror}\n")
            return FAILED
    return DONE
