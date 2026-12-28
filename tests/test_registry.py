import gzip
import json
import socket
import threading
from base64 import b64encode
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import override

import pytest

from upgradeorder.fetch import Collector
from upgradeorder.model import Requirement
from upgradeorder.registry.npm import NpmRegistry
from upgradeorder.registry.pypi import PyPI
from upgradeorder.registry.web import Web, WebError
from upgradeorder.rules.npm import NpmRules
from upgradeorder.rules.python import PythonRules


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Answers)
        self.pages: dict[str, object] = {}
        self.moved: dict[str, str] = {}
        self.asked: list[str] = []
        self.connections: set[int] = set()
        self.hang_up = False

    @property
    def address(self) -> str:
        return f"http://127.0.0.1:{self.server_port}"


class Answers(BaseHTTPRequestHandler):
    server: Server
    protocol_version = "HTTP/1.1"

    def do_GET(self) -> None:
        self.server.asked.append(self.path)
        self.server.connections.add(self.client_address[1])
        content = b"{}"
        if self.path in self.server.moved:
            self.send_response(301)
            self.send_header("Location", self.server.moved[self.path])
        elif self.path in self.server.pages:
            content = gzip.compress(json.dumps(self.server.pages[self.path]).encode())
            self.send_response(200)
            self.send_header("Content-Encoding", "gzip")
        else:
            self.send_response(404)
        self.send_header("Content-Length", str(len(content)))
        self.end_headers()
        self.wfile.write(content)
        self.close_connection = self.server.hang_up

    @override
    def log_message(self, format: str, *args: object) -> None:
        pass


@pytest.fixture
def server() -> Iterator[Server]:
    with Server() as server:
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        yield server
        server.shutdown()
        thread.join()


@pytest.fixture
def web() -> Iterator[Web]:
    with Web(pause=0) as web:
        yield web


def test_a_connection_is_used_again(server: Server, web: Web) -> None:
    server.pages["/a"] = {"a": 1}
    assert [web.get(f"{server.address}/a") for _ in range(5)] == [{"a": 1}] * 5
    assert web.get(f"{server.address}/b") is None
    assert len(server.connections) == 1


def test_a_connection_that_was_closed_meanwhile_is_replaced(server: Server, web: Web) -> None:
    server.pages["/a"] = {"a": 1}
    server.hang_up = True
    assert [web.get(f"{server.address}/a") for _ in range(3)] == [{"a": 1}] * 3
    assert (len(server.asked), len(server.connections)) == (3, 3)


def test_goes_along_within_the_registry_only(server: Server, web: Web) -> None:
    server.pages["/new"] = {"a": 1}
    server.moved = {"/old": "/new", "/away": "http://127.0.0.2:1/", "/round": "/round"}
    assert web.get(f"{server.address}/old") == {"a": 1}
    with pytest.raises(WebError, match=r"sends the request on to 127\.0\.0\.2"):
        web.get(f"{server.address}/away")
    with pytest.raises(WebError, match="keeps sending"):
        web.get(f"{server.address}/round")


def test_an_answer_that_unpacks_to_too_much_is_refused(
    server: Server, web: Web, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("upgradeorder.registry.web.LARGEST", 1000)
    server.pages["/a"] = ["x" * 100_000]
    with pytest.raises(WebError, match="larger than"):
        web.get(f"{server.address}/a")


def test_a_python_package_is_read_version_by_version(server: Server, web: Web) -> None:
    server.pages["/simple/tables/"] = {"versions": ["1.0", "2.0", "2.1", "3.0"]}
    needs = {"requires_dist": ["frame>=2"], "requires_python": ">=3.9"}
    file = {"filename": "x.whl"}
    server.pages["/pypi/tables/1.0/json"] = {"info": needs, "urls": [file]}
    server.pages["/pypi/tables/2.0/json"] = {"info": {**needs, "yanked": True}, "urls": [file]}
    server.pages["/pypi/tables/2.1/json"] = {"info": needs, "urls": []}
    registry = PyPI(web, server.address)
    package = registry.fetch("tables")
    assert package is not None
    found = {version: registry.needs(package, version) for version in package.unread}
    withdrawn = {version: one and one.deprecated for version, one in found.items()}
    assert withdrawn == {"1.0": False, "2.0": True, "2.1": True, "3.0": None}
    assert found["1.0"] is not None
    assert [one.name for one in found["1.0"].requirements] == ["python", "frame"]
    assert registry.fetch("nothing") is None


def test_an_npm_package_keeps_what_was_not_understood_apart(server: Server, web: Web) -> None:
    versions = {
        "1.0.0": {"peerDependencies": {"frame": "^18"}},
        "1.1.0": {"dependencies": 1},
        "2.0.0": {"deprecated": "do not use"},
    }
    server.pages["/@other%2Fui"] = {"versions": versions, "dist-tags": {"latest": "1.0.0"}}
    server.pages["/@other/ui"] = server.pages["/@other%2Fui"]
    registry = NpmRegistry(web, server.address)
    package = registry.fetch("@other/ui")
    assert package is not None
    known = [one for one in package.unread if registry.needs(package, one)]
    assert known == ["1.0.0", "2.0.0"]
    assert (package.latest, package.deprecated) == ("1.0.0", {"2.0.0"})


def test_an_extra_is_only_followed_when_something_asks_for_it(server: Server, web: Web) -> None:
    needs = {
        "tables": ["helper", 'fast-core; extra == "fast"', 'sphinx; extra == "docs"'],
        "charts": ["tables[fast]"],
        "helper": [],
        "fast-core": [],
        "sphinx": [],
    }
    for name, asked in needs.items():
        server.pages[f"/simple/{name}/"] = {"versions": ["1.0"]}
        page = {"info": {"requires_dist": asked}, "urls": [{"filename": "x.whl"}]}
        server.pages[f"/pypi/{name}/1.0/json"] = page
    registry = PyPI(web, server.address)
    for first, found in (("tables", {"tables", "helper"}), ("charts", needs.keys() - {"sphinx"})):
        collector = Collector(registry, PythonRules(), frozenset())
        collector.collect([Requirement("tables", ">=1"), Requirement(first, ">=1")])
        assert collector.packages.keys() == found
        assert collector.missing == {}


def test_the_version_that_is_asked_for_is_read_among_many(server: Server, web: Web) -> None:
    versions: dict[str, object] = {f"1.{one // 40}.{one % 40}": {} for one in range(1600)}
    server.pages["/frame"] = {"versions": versions, "dist-tags": {"latest": "1.39.39"}}
    collector = Collector(NpmRegistry(web, server.address), NpmRules(), frozenset())
    collector.collect([Requirement("frame", "1.7.13"), Requirement("frame", "^1.0.0")])
    releases = collector.packages["frame"].releases
    assert {"1.7.13", "1.39.39"} <= releases.keys()
    assert len(releases) < 30


@pytest.mark.parametrize("registry", [PyPI, NpmRegistry])
def test_a_list_of_versions_of_another_kind_is_an_error(
    server: Server, web: Web, registry: type[PyPI | NpmRegistry]
) -> None:
    server.pages = {"/simple/x/": {"versions": 1}, "/x": {"versions": 1}}
    with pytest.raises(WebError, match="the answer about x"):
        registry(web, server.address).fetch("x")


def test_a_proxy_is_asked_for_a_tunnel_and_nothing_else(monkeypatch: pytest.MonkeyPatch) -> None:
    lines: list[bytes] = []
    with socket.create_server(("127.0.0.1", 0)) as proxy:

        def answer() -> None:
            for _ in range(3):
                connection, _ = proxy.accept()
                with connection:
                    lines.append(connection.recv(4096))
                    connection.sendall(b"HTTP/1.1 403 Forbidden\r\n\r\n")

        thread = threading.Thread(target=answer)
        thread.start()
        address = f"http://me:se%40cret@127.0.0.1:{proxy.getsockname()[1]}"
        monkeypatch.setenv("https_proxy", address)
        monkeypatch.delenv("no_proxy", raising=False)
        monkeypatch.delenv("NO_PROXY", raising=False)
        with Web(pause=0) as web, pytest.raises(WebError, match="cannot be reached") as failed:
            web.get("https://registry.example.invalid/private-name")
        thread.join()
    assert len(lines) == 3
    assert all(one.startswith(b"CONNECT registry.example.invalid:443 ") for one in lines)
    assert b"Proxy-Authorization: Basic " + b64encode(b"me:se@cret") in lines[0]
    assert b"private-name" not in b"".join(lines)
    assert "cret" not in str(failed.value)


@pytest.mark.parametrize(
    "address", ["http://example.invalid/x", "file:///etc/passwd", "https:///x"]
)
def test_nothing_is_asked_over_an_open_connection(web: Web, address: str) -> None:
    with pytest.raises(WebError, match="has to start with https"):
        web.get(address)


def test_the_newest_version_for_every_python_is_read(server: Server, web: Web) -> None:
    """Version 1.2.3 is the last one for Python 3.10, and is lost among a hundred others."""
    versions = [f"1.{one // 20}.{one % 20}" for one in range(120)]
    files = [
        {
            "filename": f"frame-{one}-py3-none-any.whl" if place % 2 else f"frame-{one}.tar.gz",
            "requires-python": ">=3.10" if place <= versions.index("1.2.3") else ">=3.12",
        }
        for place, one in enumerate(versions)
    ]
    server.pages["/simple/frame/"] = {"versions": versions, "files": files}
    registry = PyPI(web, server.address)
    package = registry.fetch("frame")
    assert package is not None
    assert {"1.2.3", "1.5.19"} <= {*registry.choose(package, versions)}


def test_an_old_trial_is_read_when_nothing_finished_came_of_it(server: Server, web: Web) -> None:
    versions = ["1.0.0b1", "2.0.0rc1", "2.0.0", "2.1.0b1", "2.1.0"]
    server.pages["/simple/frame/"] = {"versions": versions, "files": []}
    server.pages["/pypi/frame/1.0.0b1/json"] = {"info": {}, "urls": [{"filename": "x.whl"}]}
    collector = Collector(PyPI(web, server.address), PythonRules(), frozenset())
    collector.collect([Requirement("frame", "==1.*")])
    assert "1.0.0b1" in collector.packages["frame"].releases
    package = PyPI(web, server.address).fetch("frame")
    assert package is not None
    assert package.unread == ["1.0.0b1", "2.0.0", "2.1.0"]
