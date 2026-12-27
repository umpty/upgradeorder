<img src=".github/logo.svg" width="72" height="72" alt="">

# upgradeorder

Tells in which order many repositories that depend on each other can go to a new version of a language or framework, and what holds each of them back.

Not released yet.

## Install and update

```sh
uv tool install git+https://github.com/umpty/upgradeorder@release
uv tool upgrade upgradeorder
```

As a library: `uv add git+https://github.com/umpty/upgradeorder --branch release`, and `uv lock --upgrade-package upgradeorder` to update.

## Usage

```sh
upgradeorder world
```

```python
from upgradeorder import greet

greet("world")
```

## Development

```sh
make check
```

See [CONTRIBUTING.md](CONTRIBUTING.md).

## License

[MIT](LICENSE)
