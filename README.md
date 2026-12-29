<img src=".github/logo.svg" width="72" height="72" alt="">

# upgradeorder

Tells in which order many repositories that depend on each other can go to a new version of a language or framework, and what holds each of them back.

Not released yet.

## Install and update

```sh
uv tool install git+https://github.com/umpty/upgradeorder@release
uv tool upgrade upgradeorder
```

## Usage

Ask the registry once what the packages of others need. It shows the names first, and leaves out the ones that look private:

```sh
upgradeorder fetch ~/work
```

Then ask for a plan:

```sh
upgradeorder plan ~/work --to "symfony/*:^8.0"
```

```
symfony/*:^8.0 (composer), packages as of 2026-12-27 10:00 UTC

Wave 1: can go now
  acme/log
    symfony/console: ^7.0 -> ^7.0 || ^8.0
    release 2.5.0
    runs on PHP 8.4 or newer

Wave 2: after wave 1
  acme/billing
    symfony/console: ^7.0 -> ^7.0 || ^8.0
    release 1.1.0
    uses acme/log 2.5.0
    runs on PHP 8.4 or newer
```

A repository goes as soon as a complete set of versions exists with which it can be installed. The advice is always to allow the new version beside the old one, so a release should not break a repository that is not ready. That is tried with npm, not assumed, see below.

The wish is a package or a pattern with a version, or the language itself:

```sh
upgradeorder plan ~/work --to "react:^19.0.0"
upgradeorder plan ~/work --to "django:>=6,<7" --no-dev
upgradeorder plan ~/work --to "php:8.4"
upgradeorder plan ~/work --to "symfony/*:^8.0" --json
```

For each clone below the directory it reads `composer.json`, `package.json`, `pnpm-workspace.yaml` with its catalogs, `pyproject.toml`, `setup.cfg`, lists for pip such as `requirements.txt` and `requirements-dev.txt`, the members of workspaces, and the git tags. Nothing in them is changed or run. `upgradeorder plan --help` describes every option, and [docs/json.md](docs/json.md) the JSON output.

### What the answer says

| Part | Meaning |
|---|---|
| Wave | Can go now, or after the waves before it. The releases of one wave can be made in any order, each installs with the others released (tried in random worlds, see below) |
| Not certain | Something is not known or not understood, and the reason is named. It is never called ready or held back, also when the wish seems to have nothing to do with it |
| Held back | It cannot go, also not when it allows newer versions of everything it uses. The packages that are in the way are named, and the repositories that it waits for |
| Not affected | Everything in it was understood, it installs as it is, and the wish does not reach it |
| Not read | A file with dependencies that was found and not used |

The exit code is 0 when every repository has a certain answer, 1 when it failed, 2 for wrong usage, 3 when something was not read or is not certain, and 4 when the answer is certain and the order of npm repositories could not be checked with npm.

### What to know

- Allowed is not tested. The plan is about what the package managers accept, not about whether the code works with the new version.
- `fetch` sends the names of packages to Packagist, npm and PyPI. A name stays here when it has the owner of one of your repositories, or when a file of the repository says that it comes from another place: `.npmrc`, `.yarnrc.yml`, `repositories` of Composer, an index or a source of uv, Poetry, Pipfile or pip. A place that can have every name keeps all names of that repository here that no other repository asks for. The places of Nova (`nova.laravel.com`), Drupal (`packages.drupal.org`) and the PyTorch index only keep their own names. A file that exists and cannot be read or understood keeps all names of its repository, and says why. That counts for a link, `.yarnrc` of Yarn 1, `bunfig.toml`, `registries` in `pnpm-workspace.yaml`, `[[tool.pdm.source]]`, `pip.conf` and a list for pip that is not there. Settings outside the repositories are not read, and private registries are not asked.
- `fetch` shows every name that it is going to send, in full, one line for each owner with its count and the smallest first. `--list file` writes that list to a file instead, to read it before you say yes. `--exclude` leaves an owner or a name out.
- `fetch` always writes its data file and prints the names that stayed here, with the exact command that asks about them as well: the same command with `--include NAME`. `plan` says the same. Nothing is sent before you have seen the names and said yes, and `--yes` says it in advance.
- An answer for Python is for the version of Python that it names, on Linux with an x86 processor. What is only installed on another system is named and not looked at. The members of a workspace of uv go together, because uv finds one set of versions for all of them. A package that says it does not go with a newer Python is taken at its word, as pip does. `uv lock` looks past that.
- The PHP extensions that new versions need are printed, and not looked up on the machine.
- A wider range still allows the old version, and a package manager can stay there. Ask for the new one: `composer update --with "symfony/console:^8.0"`, `npm install react@^19.0.0`, which also writes that range, or `uv lock --upgrade-package "django>=6"`. For npm the plan says where that happens: `npm can stay on react 18.3.1 with this range, or stop there: ask for ^19.0.0`.
- `--to "symfony/*:8"` means every 8. An unfinished version, such as a release candidate, is only used for Python, when the finished ones do not work out. uv does that by itself, and the plan says so.
- The number of a coming release is a guess: the next minor version, or the next patch version before 1.0. The plan prints it, because others depend on it.
- A package can have more versions than `fetch` reads: of the ones from npm and PyPI it takes the newest, the newest of every minor version and what is asked for exactly. Packages that only match in a few exact versions, such as `boto3` and `aiobotocore`, can end up as not certain.
- npm does not search for versions that go together, so the plan names the ones to ask for: `needs chart 2.1.0, npm takes 2.3.0 by itself`. It is about npm 11 with `--strict-peer-deps`, also for repositories that use pnpm or Yarn, and it looks at the members of a workspace one by one. A repository with `overrides`, also in the root of its workspace, is not certain.
- npm: the model only proposes the order. Then `plan` plays it with the npm of this machine (`npm install --package-lock-only --strict-peer-deps`, and then the lock file is read for anything that is missing or does not fit), in a temporary directory, against a registry of its own on 127.0.0.1 that serves the fetched packages and the releases of the plan as far as each step has come. Nothing is published, no script runs, no repository is touched, nothing is asked from the network. Every step is installed at its turn and after the last wave, and every repository that has not gone yet or is held back is installed as it is after the releases before it. What npm refuses puts the release behind the repository that it breaks, or the step behind the release that breaks it, and the plan is played again, at most three times. When it does not come right, the step is not certain, with the reason that npm gave. A repository that npm refuses after the releases and cannot be moved is held back with `npm says`. `UPGRADEORDER_NPM` names another npm. `--no-npm-check` leaves the check out, and says so.
- The check takes time, because npm starts for every call. `plan` shows on a terminal what is tried and how many calls are left. Only releases that a repository can reach are played for it, and every npm call starts npm once. Measured with `python -m tests.bench_npm`: 10 repositories 1.9 s without and 24 s with the check, 50 repositories 7 s and 111 s (before these changes 28 s and 343 s). 200 repositories were not measured again; they took 1,112 s before. `--no-npm-check` leaves it out.
- The answer names the npm that checked it: `Order checked with npm 11.21.3`, and `npmVersion` in the JSON. Another major version of npm can say something else.
- Not looked at for npm: the optional dependencies of packages. A package that has `optionalDependencies` whose package has a peer that does not go with the wish makes npm stop, and the plan then says that the repository can go, and the check does not see it either, because the registry of the check has no optional dependencies. Overrides, and packages that carry their dependencies along (`bundleDependencies`), are not looked at either.
- Python: a package that was built again under the same version on PyPI is read by its first files, which `fetch` summarises. uv can then refuse what the plan says can go, for example `scikit-learn==1.4.0` with a wish for `numpy:>=2,<3`.
- Without npm, with an npm that does not start or does not finish in 90 seconds, every step says `order not checked with npm` and the exit code is 4. A plan is never called ready without it. Repositories that take a package from a directory beside them are not played, and say so.
- What remains for npm: the registry only has the versions that `fetch` read, and your npm can be another version than the one that was tried. The [proof on GitHub](https://github.com/umpty/upgradeorder/actions/runs/52460012724) (seed 500000, npm 10.9.11 and 11.21.3), completed by hand for the parts that stopped early, judged 1,036 of 1,040 random npm worlds in its eight parts. The other 4 were not checked and said so. Where the plan was checked with the same major version of npm that followed it, there was no wrong certain answer in 777 worlds. There was one where they differ: a plan checked with npm 11 that npm 10 refuses. So an answer only holds for the npm that it names. 8.3 percent of the answers were not certain (346 of 4,157, in the seven parts that were counted); on 26 real projects none was.
- Requirements that are made by code, such as in `setup.py`, are not read, and the repository is named.

## Development

```sh
make check
```

`make prove` follows random plans with the real package managers, and needs PHP, Composer, Node and npm. `make bench` measures the budgets in [docs/brief.md](docs/brief.md).

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[MIT](LICENSE)
