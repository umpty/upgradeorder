"""Puts planned releases in front of the real registries of npm and Python."""

import base64
import hashlib
import json
import threading
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import override

from tests.prove.follow import Json

NPM = "https://registry.npmjs.org"
PYPI = "https://pypi.org/simple"
SIMPLE = "application/vnd.pypi.simple.v1+json"
SHORT = "application/vnd.npm.install-v1+json"


class Overlay(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self) -> None:
        super().__init__(("127.0.0.1", 0), Answers)
        self.npm: dict[str, dict[str, Json]] = {}
        self.python: dict[str, dict[str, str]] = {}
        self.wished: dict[str, str] = {}
        self.cache: dict[str, bytes | None] = {}
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def address(self) -> str:
        return f"http://127.0.0.1:{self.server_port}"

    def real(self, address: str, accept: str) -> Json | None:
        if address not in self.cache:
            request = urllib.request.Request(address, headers={"Accept": accept})  # noqa: S310
            try:
                with urllib.request.urlopen(request, timeout=60) as answer:  # noqa: S310
                    self.cache[address] = answer.read()
            except urllib.error.HTTPError as error:
                error.close()
                self.cache[address] = None
        content = self.cache[address]
        found: Json | None = None if content is None else json.loads(content)
        return found


class Answers(BaseHTTPRequestHandler):
    server: Overlay

    def do_GET(self) -> None:
        parts = self.path.strip("/").split("/")
        if "/-/" in self.path:
            self.send_response(302)
            self.send_header("Location", f"{NPM}{self.path}")
            self.send_header("Content-Length", "0")
            self.end_headers()
        elif parts[0] == "npm":
            self.reply(self.npm("/".join(parts[1:])), "application/json")
        elif parts[0] == "simple":
            self.reply(self.python(parts[1]), SIMPLE)
        else:
            metadata = self.server.python[parts[1]][parts[2]]
            self.reply(metadata.encode(), "text/plain")

    def npm(self, path: str) -> bytes | None:
        name = path.replace("%2f", "/")
        found = self.server.real(f"{NPM}/{path}", SHORT)
        planned = self.server.npm.get(name, {})
        if found is None and not planned:
            return None
        found = found or {"name": name, "dist-tags": {}, "versions": {}}
        for version, values in planned.items():
            digest = hashlib.sha512(f"{name}@{version}".encode()).digest()
            integrity = f"sha512-{base64.b64encode(digest).decode()}"
            dist = {"tarball": f"{NPM}/{name}/{version}.tgz", "integrity": integrity}
            found["versions"][version] = values | {"name": name, "version": version, "dist": dist}
            found["dist-tags"]["latest"] = version
        return json.dumps(found).encode()

    def python(self, name: str) -> bytes | None:
        found = self.server.real(f"{PYPI}/{name}/", SIMPLE)
        planned = self.server.python.get(name, {})
        if found is None and not planned:
            return None
        found = found or {"meta": {"api-version": "1.1"}, "name": name, "versions": [], "files": []}
        for version in planned:
            file = f"{name.replace('-', '_')}-{version}-py3-none-any.whl"
            address = f"{self.server.address}/files/{name}/{version}/{file}"
            described = {"filename": file, "url": address, "hashes": {}, "core-metadata": True}
            found["files"].append(described)
            found["versions"].append(version)
        return json.dumps(found).encode()

    def reply(self, content: bytes | None, kind: str) -> None:
        self.send_response(404 if content is None else 200)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(content or b"")))
        self.end_headers()
        self.wfile.write(content or b"")

    @override
    def log_message(self, format: str, *args: object) -> None:
        pass
