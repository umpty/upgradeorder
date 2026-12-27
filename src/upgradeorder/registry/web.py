"""Downloads JSON from a registry, with limits on time and size."""

import ipaddress
import time
import urllib.error
import urllib.request
import zlib
from collections.abc import Mapping
from dataclasses import dataclass
from http.client import HTTPMessage
from importlib.metadata import version
from typing import IO, override
from urllib.parse import urlsplit

from upgradeorder.read.values import ReadError, parse_json

SECONDS = 30
TRIES = 3
LARGEST = 128 * 1024 * 1024
GZIP = 16 + zlib.MAX_WBITS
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


class SameSite(urllib.request.HTTPRedirectHandler):
    @override
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        if urlsplit(newurl)[:2] != urlsplit(req.full_url)[:2]:
            raise WebError(f"it sends the request on to {urlsplit(newurl).hostname}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


@dataclass(frozen=True)
class Web:
    """Requests to one registry. Nothing is sent but the address and the name of this program."""

    pause: float = 1.0

    def get(self, address: str, accept: str = "application/json") -> Mapping[str, object] | None:
        """The answer, or nothing when the registry does not have it."""
        if not is_safe(address):
            raise WebError("the address of a registry has to start with https://")
        opener = urllib.request.build_opener(SameSite())
        request = urllib.request.Request(  # noqa: S310
            address,
            headers={
                "Accept": accept,
                "Accept-Encoding": "gzip",
                "User-Agent": f"upgradeorder/{version('upgradeorder')}",
            },
        )
        problem = ""
        for turn in range(TRIES):
            if turn:
                time.sleep(self.pause * 2**turn)
            try:
                with opener.open(request, timeout=SECONDS) as answer:
                    content = answer.read(LARGEST + 1)
                    if answer.headers.get("Content-Encoding") == "gzip":
                        content = zlib.decompressobj(GZIP).decompress(content, LARGEST + 1)
                if len(content) > LARGEST:
                    raise WebError(f"the answer is larger than {LARGEST // 1024 // 1024} MB")
                return parse_json(content)
            except urllib.error.HTTPError as error:
                error.close()
                if error.code in NOT_THERE:
                    return None
                problem = f"it answered {error.code}"
                if error.code not in BUSY:
                    break
            except ReadError as error:
                raise WebError(f"the answer {error}") from error
            except zlib.error as error:
                raise WebError("the answer is damaged") from error
            except (urllib.error.URLError, OSError) as error:
                reason = getattr(error, "reason", error)
                problem = f"it cannot be reached: {reason}"
        raise WebError(problem)
