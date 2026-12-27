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

It reads `composer.json` and the git tags of every clone below the directory. Nothing in them is changed or run.

## Development

```sh
make check
```

`make prove` follows random plans with the real package managers, and needs PHP, Composer, Node and npm.

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[MIT](LICENSE)
