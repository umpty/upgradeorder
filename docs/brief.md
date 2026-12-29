# Brief

| Field | Value |
|---|---|
| Size | tool |
| Blueprint | [cli.md](https://github.com/umpty/handbook/blob/main/blueprints/cli.md) |
| Stack | python |
| Owner | ssl |

## Problem

Fifty repositories that use each other have to go to a new version of a framework. Each one can only go when its dependencies allow it, some of those are repositories of your own that first need a release, some need each other, and some are held back by a package that nobody here maintains. People find the order by trying: open a branch, watch the installation fail, read which package is in the way, go there first. The error of a package manager is about one project at one moment. Nothing says beforehand what can go today, what waits for what, and which package from outside to look at first.

## Users

Developers who maintain many repositories of their own: a family of Symfony bundles, the services and shared packages of a company, a design system with its applications. They know their package manager and version constraints well.

## Prior art

The tools marked as used were run in a container on made up repositories: a chain, a repository that needs two others of which one needs the other, and two that need each other.

| Tool | Used or read | Gets right | Gets wrong | We take |
|---|---|---|---|---|
| `composer why-not` 2.8 | Used | Names exactly what shuts a version out, also in dependencies | One project. Lists what is in the way today and does not look whether a later version solves it, nor in which order | The wording of who asks for what |
| RepoHub 1.9 (`@aikotools/repo-maintenance`) | Used, its order on three graphs | Layers over separate npm repositories, and carries the update out | Looks at names and never at versions. Two repositories that need each other disappear from the layers without a word. A repository that needs two others lands in the same layer as the one it has to wait for | Layers that can be done side by side |
| repoverse 0.1 | Used | `plan` shows an order over many repositories | The graph comes from git submodules or is written by hand, and knows no versions | |
| Renovate | Read, its manual | Opens the change in every repository | Every repository by itself: a pull request that cannot be installed fails and waits | |
| Moderne | Read, its manual | Waves of repositories for a migration | Sold as a platform, made for Java, and the waves follow the graph and not the versions | The word wave |
| Lerna, Nx, Changesets | Read, their manuals | Release order inside one repository | One repository | |
| caniusepython3 | Read, its manual | "What holds me back" for a whole list of dependencies | Archived, and only for Python 3 | Naming what is in the way |

No tool was found that answers the question for separate repositories with version constraints. That is the result of about twenty searches on GitHub, npm, PyPI, crates.io and the web, and no proof.

## What makes this one worth using

1. The order is right. A repository is only called ready when there is a complete set of versions with which it can be installed, found by a complete search over everything the registry has and everything an earlier wave releases. Random plans are followed with the real package managers, and each step has to install, and each step that waits has to fail before its turn.
2. It says what it does not know. Without data about a package the answer is "not certain", never "ready" and never "held back".
3. Nothing of a repository runs. Only files and git objects are read.

## Stack

Python: the users are developers, the work is glue between the formats of three package managers, and the rules of Python versions are a library there ([stack.md](https://github.com/umpty/handbook/blob/main/stack.md), step 4). Rust was ruled out because speed is not the point: the budget is met.

## Scope

- `upgradeorder fetch <directory>...` asks the public registry what other packages need, after listing the names, and keeps the answer in one file with its date.
- `upgradeorder plan <directory>... --to <package>:<version>` prints waves, what is not certain, what is held back and by what, as text or JSON.

## Non goals

- Changing files, opening pull requests, making releases, running tests.
- Judging whether code works with the new version. Allowed is not tested, and the plan is about what is allowed.
- Private registries. Their packages are named as not known.

## Updates

`uv tool install` and `uv tool upgrade` from the `release` branch. The one file that is stored holds a format number. It is a cache: a version that cannot read it asks to run `fetch` again.

## Budgets

`make bench` measures them, also in every pull request.

| Budget | Target | Measured by |
|---|---|---|
| Start, median of `--version` | under 200 ms | `tests/bench.py` |
| A plan for 50 repositories over 300 packages | under 10 s | `tests/bench.py` |
| Memory of that plan | under 500 MB | `tests/bench.py` |

Measured on a Linux worker of GitHub on 2026-12-27: 142 ms, 7.0 s and 62 MB.

## Entry points

| Input | Defended against |
|---|---|
| Arguments | Parsed into types before anything is read |
| Files of a repository | Read as data up to 16 MB, never run and never followed through a symbolic link. A file that the package manager would refuse is named as not read |
| Clones | Read with git commands that only look objects up. Hooks, filters, signature programs, file watchers and fetching of missing objects are off, also when the clone asks for them |
| The data file | Checked for its format. It is written beside the old one and renamed |
| The registry | Only over https, through the proxy of the system when there is one, without following it to another host, up to 128 MB for an answer. Names are sent only after a yes. Names with the owner of a repository here, and names that a file says to come from another place, are taken to be private |
| Names and versions in the output | Control characters, invisible characters and credentials in addresses are written out or hidden |

## Choices

- **A complete search.** Version constraints with ranges, conflicts and replacements cannot be answered by looking at one edge at a time. The solver learns from every dead end, so "held back" is a proof and not the end of patience. When it needs too many steps it says "not certain".
- **A release can take a possibility away, and for npm that is not fully covered.** For Composer and Python a wider range keeps the old version possible. For npm the newest version wins without searching, so a release with a narrow peer range can break a repository that is not ready. The plan installs again after each wave every repository that has not gone yet or is held back, as it is, and every step after the last wave. A repository that is broken by a release goes later than the repository that breaks it, or the release is not certain, or the repository is named with the release.
- **For npm the tree is built the way npm does it**: by depth and then by name, each copy as high as it can go. The combinations at the top are searched, and what is below follows from them. When a proof depends on that order, the answer is "not certain" and not "held back".
- **A doubt is never dropped.** What a reader cannot use becomes a doubt of the repository, and a repository with a doubt is "not certain", whatever the wish. A release that was only understood in part counts as not known for everybody who uses it.
- **YAML is read with a library.** The files of pnpm and Yarn decide which names are private and which versions count, so a reader of our own that knows half of YAML would be a risk. Its loader makes nothing but text, lists and maps.
- **Widening before moving.** The advice is always to allow the new version beside the old one. Such a release is meant to break nothing, and the proof installs the repositories that are not ready again after every wave to see whether that is true.
- **The number of the next release is an assumption**: the next minor version, or the next patch version before 1.0. It is printed, because the plan depends on it.

## Deviations

None from the blueprint.

## Done

- Random plans for each package manager are followed by the real one: every step installs at its own turn (npm: played with npm itself before the answer is given), everything held back cannot be installed with any change of its own, and after every wave the repositories that have not gone yet, and after the last wave every step, still install for Composer and Python. For npm the order is played with npm itself, and what npm refuses is changed or not certain; the numbers are in the README. A waiting step may be one wave later than needed, with a change that is not named; the proof fails when that is more than 3 percent of the waiting steps.
- The rules for versions are compared with the real libraries on random pairs. For npm that comparison asks the library strictly and `npm install` asks it loosely, so the job fails on ranges with words or other mistakes in them (3,626 differences in the last run). Asked loosely, 4 of 15,767 nearly all real pairs differed, all made up ranges that the program calls not understood, and of 60,000 random pairs one broken range got a wrong yes.
- The order for a public family of packages is checked with the real package manager.
- Nothing runs from a hostile clone, on Linux and macOS.
- Every option, exit code and JSON field is documented and tested.
