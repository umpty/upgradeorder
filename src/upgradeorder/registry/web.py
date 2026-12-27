"""Downloads JSON from a registry, with limits on time and size."""

import ipaddress
import ssl
import time
import zlib
from base64 import b64encode
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import cached_property
from http.client import HTTPConnection, HTTPException, HTTPResponse, HTTPSConnection
from importlib.metadata import version
from typing import Self
from urllib.parse import SplitResult, unquote, urljoin, urlsplit
from urllib.request import getproxies, proxy_bypass

from upgradeorder.read.values import ReadError, parse_json

SECONDS = 30
TRIES = 3
REDIRECTS = 5
LARGEST = 128 * 1024 * 1024
GZIP = 16 + zlib.MAX_WBITS
FOUND = 200
MOVED = {301, 302, 303, 307, 308}
NOT_THERE = {404, 410}
BUSY = {429, 500, 502, 503, 504}


class WebError(Exception):
    """The registry gave no usable answer."""


def is_safe(address: str) -> bool:
    """Accepts https, and http only for the machine itself."""
    parts = urlsplit(address)
    if parts.username or parts.password or not parts.hostname:
        return False
    if parts.scheme == "https":
        return True
    try:
        return parts.scheme == "http" and ipaddress.ip_address(parts.hostname).is_loopback
    except ValueError:
        return False


@dataclass
class Web:
    """Requests to registries. Nothing is sent but the address and the name of this program.

    A connection is used again, because Python packages take one request for every version.
    """

    pause: float = 1.0
    idle: dict[tuple[str, str], list[HTTPConnection]] = field(default_factory=dict)

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        for connections in self.idle.values():
            while connections:
                connections.pop().close()

    @cached_property
    def security(self) -> ssl.SSLContext:
        return ssl.create_default_context()

    @cached_property
    def program(self) -> str:
        return f"upgradeorder/{version('upgradeorder')}"

    def get(self, address: str, accept: str = "application/json") -> Mapping[str, object] | None:
        """The answer, or nothing when the registry does not have it."""
        if not is_safe(address):
            raise WebError("the address of a registry has to start with https://")
        problem = ""
        for turn in range(TRIES):
            if turn:
                time.sleep(self.pause * 2**turn)
            try:
                status, content = self.follow(address, accept)
            except zlib.error as error:
                raise WebError("the answer is damaged") from error
            except (HTTPException, OSError) as error:
                problem = f"it cannot be reached: {str(error) or type(error).__name__}"
                continue
            if status == FOUND:
                try:
                    return parse_json(content)
                except ReadError as error:
                    raise WebError(f"the answer {error}") from error
            if status in NOT_THERE:
                return None
            problem = f"it answered {status}"
            if status not in BUSY:
                break
        raise WebError(problem)

    def follow(self, address: str, accept: str) -> tuple[int, bytes]:
        for _ in range(REDIRECTS):
            status, content, moved = self.ask(urlsplit(address), accept)
            if status not in MOVED:
                return status, content
            further = urljoin(address, moved)
            if urlsplit(further)[:2] != urlsplit(address)[:2]:
                raise WebError(f"it sends the request on to {urlsplit(further).hostname}")
            address = further
        raise WebError("it keeps sending the request on")

    def ask(self, parts: SplitResult, accept: str) -> tuple[int, bytes, str]:
        """One request. A connection that was closed while it was idle is replaced."""
        idle = self.idle.setdefault((parts.scheme, parts.netloc), [])
        while True:
            try:
                connection = idle.pop()
                used = True
            except IndexError:
                connection = self.connect(parts)
                used = False
            try:
                answer = self.send(connection, parts, accept)
                content = read(answer)
            except ConnectionError, HTTPException:
                connection.close()
                if not used:
                    raise
                continue
            except BaseException:
                connection.close()
                raise
            if answer.will_close:
                connection.close()
            else:
                idle.append(connection)
            return answer.status, content, answer.headers.get("Location", "")

    def send(self, connection: HTTPConnection, parts: SplitResult, accept: str) -> HTTPResponse:
        path = parts._replace(scheme="", netloc="", fragment="").geturl() or "/"
        headers = {"Accept": accept, "Accept-Encoding": "gzip", "User-Agent": self.program}
        connection.request("GET", path, headers=headers)
        return connection.getresponse()

    def connect(self, parts: SplitResult) -> HTTPConnection:
        host = parts.hostname or ""
        if parts.scheme == "http":
            return HTTPConnection(host, parts.port, timeout=SECONDS)
        proxy = None if proxy_bypass(host) else getproxies().get("https")
        if not proxy:
            return HTTPSConnection(host, parts.port, timeout=SECONDS, context=self.security)
        through = urlsplit(proxy if "://" in proxy else f"http://{proxy}")
        connection = HTTPSConnection(
            through.hostname or "", through.port or 80, timeout=SECONDS, context=self.security
        )
        headers = {}
        if through.username:
            secret = f"{unquote(through.username)}:{unquote(through.password or '')}"
            headers["Proxy-Authorization"] = f"Basic {b64encode(secret.encode()).decode()}"
        connection.set_tunnel(host, parts.port or 443, headers)
        return connection


def read(answer: HTTPResponse) -> bytes:
    content = answer.read(LARGEST + 1)
    if len(content) <= LARGEST and answer.headers.get("Content-Encoding") == "gzip":
        content = zlib.decompressobj(GZIP).decompress(content, LARGEST + 1)
    if len(content) > LARGEST:
        raise WebError(f"the answer is larger than {LARGEST // 1024 // 1024} MB")
    return content
