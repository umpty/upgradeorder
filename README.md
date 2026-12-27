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

A repository goes as soon as a complete set of versions exists with which it can be installed. The advice is always to allow the new version beside the old one, so a release breaks nothing for the repositories that are not ready.

The wish is a package or a pattern with a version, or the language itself:

```sh
upgradeorder plan ~/work --to "react:^19.0.0"
upgradeorder plan ~/work --to "django:>=6,<7" --no-dev
upgradeorder plan ~/work --to "php:8.4"
upgradeorder plan ~/work --to "symfony/*:^8.0" --json
```

It reads `composer.json`, `package.json`, `pyproject.toml` and `setup.cfg`, the members of workspaces, and the git tags of every clone below the directory. Nothing in them is changed or run. `upgradeorder plan --help` describes every option, and [docs/json.md](docs/json.md) the JSON output.

### What the answer says

| Part | Meaning |
|---|---|
| Wave | Can go now, or after the waves before it. Everything in one wave can be done side by side |
| Not certain | Something is not known, and the reason is named. It is never called ready or held back |
| Held back | It cannot go, also not when it allows newer versions of everything it uses. The packages that are in the way are named, and the repositories that it waits for |
| Not affected | Installs as it is, and the wish does not reach it |

The exit code is 0 when every repository has a certain answer, 1 when it failed, 2 for wrong usage, and 3 when something was not read or is not certain.

### What to know

- Allowed is not tested. The plan is about what the package managers accept, not about whether the code works with the new version.
- `fetch` sends the names of packages to Packagist, npm and PyPI. A name with the owner of one of your repositories stays here, unless `--include` names it. Private registries are not asked.
- The number of a coming release is a guess: the next minor version, or the next patch version before 1.0. The plan prints it, because others depend on it.
- A package can have more versions than `fetch` reads: of the ones from npm and PyPI it takes the newest, the newest of every minor version and what is asked for exactly. Packages that only match in a few exact versions, such as `boto3` and `aiobotocore`, can end up as not certain.
- npm does not search for versions that go together, so the plan names the ones to ask for: `needs chart 2.1.0, npm takes 2.3.0 by itself`. It is about npm 11 with `--strict-peer-deps`. What `overrides` change is not looked at.
- Requirements that are made by code, such as in `setup.py`, are not read, and the repository is named.

## Development

```sh
make check
```

`make prove` follows random plans with the real package managers, and needs PHP, Composer, Node and npm. `make bench` measures the budgets in [docs/brief.md](docs/brief.md).

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[MIT](LICENSE)
