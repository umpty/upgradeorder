import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import override

import pytest
from tests.work import Work

CORE = {"frame/core": "^7.0"}


class Registry(ThreadingHTTPServer):
    """A registry that remembers what it was asked."""

    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Answers)
        self.packages: dict[str, object] = {}
        self.asked: list[str] = []
        self.failures: dict[str, int] = {}
        self.redirect: str | None = None

    @property
    def address(self) -> str:
        return f"http://127.0.0.1:{self.server_port}"

    def add(self, name: str, *versions: dict[str, object]) -> None:
        self.packages[f"/p2/{name}.json"] = {"packages": {name: list(versions)}}


class Answers(BaseHTTPRequestHandler):
    server: Registry

    def do_GET(self) -> None:
        self.server.asked.append(self.path)
        status, content = 404, b"{}"
        if self.server.failures.get(self.path, 0) > 0:
            self.server.failures[self.path] -= 1
            status = 503
        elif self.path in self.server.packages:
            found = self.server.packages[self.path]
            status, content = 200, found if isinstance(found, bytes) else json.dumps(found).encode()
        self.send_response(302 if self.server.redirect else status)
        if self.server.redirect:
            self.send_header("Location", self.server.redirect)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)

    @override
    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def registry() -> Iterator[Registry]:
    with Registry() as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        yield server
        server.shutdown()
        thread.join()


def fetch(work: Work, registry: Registry, *arguments: str) -> tuple[int, str, str]:
    result = work.run(
        "fetch", work.top, "--data", work.data, "--composer-registry", registry.address, *arguments
    )
    return result.returncode, result.stdout, result.stderr


def test_a_plan_from_what_was_fetched(work: Work, registry: Registry) -> None:
    registry.add(
        "frame/core",
        {"version": "v8.0.0", "require": {"php": ">=8.4", "frame/text": "^8.0"}},
        {"version": "v7.4.0", "require": {"php": ">=8.2"}},
        {"version": "v7.3.0", "require": "__unset"},
        {"version": "v6.0.0", "require": {"old/thing": "*"}},
    )
    registry.add("frame/text", {"version": "8.0.0"}, {"version": "dev-main"})
    work.composer("acme/log", CORE, "1.0.0")
    code, output, _ = fetch(work, registry, "--yes")
    assert (code, "2 packages in" in output) == (0, True)
    assert sorted(registry.asked) == ["/p2/frame/core.json", "/p2/frame/text.json"]
    result = work.run("plan", work.top, "--data", work.data, "--to", "frame/*:^8.0")
    assert (result.returncode, "acme/log" in result.stdout) == (0, True)
    assert "packages as of 20" in result.stdout


def test_versions_that_nothing_can_ask_for_are_not_followed(work: Work, registry: Registry) -> None:
    registry.add(
        "frame/core",
        {"version": "7.0.0", "require": {}},
        {"version": "6.0.0", "require": {"old/thing": "*"}},
        {"version": "5.0.0", "require": {"older/thing": "*"}},
    )
    registry.add("other/pdf", {"version": "1.0.0", "require": {"frame/core": "^6.0"}})
    registry.add("old/thing", {"version": "1.0.0"})
    work.composer("acme/log", {**CORE, "other/pdf": "^1.0"}, "1.0.0")
    assert fetch(work, registry, "--yes")[0] == 0
    assert "/p2/old/thing.json" in registry.asked
    assert "/p2/older/thing.json" not in registry.asked


def test_names_that_can_be_private_stay_here(work: Work, registry: Registry) -> None:
    registry.add("frame/core", {"version": "7.0.0", "require": {"acme/log": "*"}})
    needs = {**CORE, "acme/secret": "^1.0", "acme/shop": "*", "partner/x": "*", "ext-intl": "*"}
    work.composer("acme/log", needs, "1.0.0")
    work.composer("acme/shop", {}, "1.0.0")
    _, output, _ = fetch(work, registry, "--yes", "--exclude", "partner/*")
    assert registry.asked == ["/p2/frame/core.json"]
    assert "acme/secret: same owner as a repository here" in output
    assert "partner/x: excluded" in output
    fetch(work, registry, "--yes", "--exclude", "partner/*", "--include", "acme/*")
    assert "/p2/acme/secret.json" in registry.asked
    assert "/p2/acme/shop.json" not in registry.asked


@pytest.mark.parametrize("arguments", [["--dry-run"], []])
def test_nothing_is_sent_without_a_yes(
    work: Work, registry: Registry, arguments: list[str]
) -> None:
    work.composer("acme/log", CORE, "1.0.0")
    code, output, error = fetch(work, registry, *arguments)
    assert "1 names for" in output
    assert code == (0 if arguments else 2)
    assert arguments or "nothing was sent" in error
    assert registry.asked == []
    assert not work.data.exists()


def test_a_package_that_is_not_there_is_named(work: Work, registry: Registry) -> None:
    work.composer("acme/log", CORE, "1.0.0")
    code, output, _ = fetch(work, registry, "--yes")
    assert (code, "no data about frame/core: not there" in output) == (0, True)


def test_a_registry_that_is_busy_is_asked_again(work: Work, registry: Registry) -> None:
    registry.add("frame/core", {"version": "7.0.0"})
    registry.failures["/p2/frame/core.json"] = 1
    work.composer("acme/log", CORE, "1.0.0")
    assert fetch(work, registry, "--yes")[0] == 0
    assert len(registry.asked) == 2


@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (b"<html>", "the answer is not JSON"),
        (b'{"packages": {"frame/core": [1]}}', "a version that is not an object"),
        (b'{"packages": {"frame/core": [{"version": "1.0", "require": 1}]}}', "not an object"),
    ],
)
def test_an_answer_that_makes_no_sense_is_not_certain(
    work: Work, registry: Registry, answer: bytes, reason: str
) -> None:
    registry.packages["/p2/frame/core.json"] = answer
    work.composer("acme/log", CORE, "1.0.0")
    code, _, error = fetch(work, registry, "--yes")
    assert code == 1
    assert reason in error


def test_a_registry_does_not_send_names_elsewhere(work: Work, registry: Registry) -> None:
    registry.redirect = "http://127.0.0.2:1/"
    work.composer("acme/log", CORE, "1.0.0")
    code, _, error = fetch(work, registry, "--yes")
    assert (code, "sends the request on to 127.0.0.2" in error) == (1, True)


def test_an_answer_that_is_missing_makes_the_data_not_certain(
    work: Work, registry: Registry
) -> None:
    registry.add("frame/core", {"version": "7.0.0"})
    registry.packages["/p2/other/pdf.json"] = b"<html>"
    work.composer("acme/log", {**CORE, "other/pdf": "*"}, "1.0.0")
    code, output, _ = fetch(work, registry, "--yes")
    assert (code, "no data about other/pdf: the answer is not JSON" in output) == (3, True)


@pytest.mark.parametrize(
    "address", ["http://example.invalid", "ftp://127.0.0.1", "https://u:p@example.invalid", "x"]
)
def test_a_registry_needs_a_safe_address(work: Work, address: str) -> None:
    work.composer("acme/log", CORE, "1.0.0")
    result = work.run("fetch", work.top, "--composer-registry", address, "--yes")
    assert result.returncode == 2
    assert "https://" in result.stderr


def test_a_stopped_fetch_keeps_the_old_data(work: Work, registry: Registry) -> None:
    registry.add("frame/core", {"version": "7.0.0"})
    work.composer("acme/log", CORE, "1.0.0")
    fetch(work, registry, "--yes")
    before = work.data.read_bytes()
    registry.shutdown()
    registry.server_close()
    code, _, error = fetch(work, registry, "--yes")
    assert code == 1
    assert "it cannot be reached" in error
    assert work.data.read_bytes() == before
    assert list(work.data.parent.glob(".packages*")) == []


@pytest.mark.parametrize("option", ["--dry-run", "--yes"])
def test_a_repository_that_was_not_read_is_named(
    work: Work, registry: Registry, option: str
) -> None:
    registry.add("frame/core", {"version": "7.0.0"})
    work.composer("acme/log", CORE, "1.0.0")
    (work.top / "broken").mkdir()
    (work.top / "broken" / "composer.json").write_text("{")
    code, _, error = fetch(work, registry, option)
    assert code == 3
    assert f"{Path('broken', 'composer.json')}: is not JSON" in error


def test_the_plan_tells_how_to_know_more(work: Work, registry: Registry) -> None:
    registry.add("frame/core", {"version": "7.0.0"}, {"version": "8.0.0"})
    registry.add("acme/text", {"version": "1.0.0"})
    work.composer("acme/log", {**CORE, "acme/text": "^1.0", "other/gone": "*"}, "1.0.0")
    fetch(work, registry, "--yes")
    arguments = ("plan", work.top, "--data", work.data, "--to", "frame/*:^8.0")
    text = work.run(*arguments).stdout
    assert "not enough is known about acme/text: same owner as a repository here\n" in text
    assert f"--composer-registry {registry.address} --include acme/text\n" in text
    assert "not enough is known about other/gone: not there\n" in text
    why = json.loads(work.run(*arguments, "--json").stdout)["plans"][0]["whyNoData"]
    assert why == {"acme/text": "same owner as a repository here", "other/gone": "not there"}
    registry.add("other/gone", {"version": "1.0.0"})
    assert fetch(work, registry, "--yes", "--include", "acme/text")[0] == 0
    assert "Wave 1: can go now\n  acme/log\n" in work.run(*arguments).stdout
