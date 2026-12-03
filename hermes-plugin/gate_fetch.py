"""Bounded fetch through an open Phase AI Proxy gate (a local SOCKS5 port).

No Hermes imports here, so the module can be tested on its own. The plugin entry
point (``__init__.py``) wraps ``fetch`` as a Hermes tool.

What one call is bounded by:
  * time: ``timeout`` is a deadline for the whole call (connect, every redirect
    hop, headers and body). It is checked between socket reads, and one read
    waits at most ``min(time left, READ_STALL)`` seconds, so a call ends at most
    READ_STALL seconds after the deadline;
  * body bytes: at most ``max_bytes`` of the final response's body are read from
    the gate, then the connection is closed. A response whose Content-Length is
    over the cap is refused before any body is read. Bodies of redirect
    responses are never read;
  * redirects: followed here, at most ``max_redirects``; a redirect from https
    to http is refused; caller headers are dropped when a redirect leaves the
    origin;
  * memory: gzip bodies are decoded with the same byte cap on the output.

Not bounded: request and response headers, TLS and SOCKS handshakes, and bytes
the exit already sent when the connection is closed. The exit meters what it
relays, so those bytes are metered too.
"""
from __future__ import annotations

import threading
import time
import zlib
from dataclasses import dataclass
from urllib.parse import urljoin, urlparse

import httpx

DEFAULT_PROXY = "socks5h://127.0.0.1:1080"
ALLOWED_METHODS = {"GET", "HEAD"}
REDIRECT_STATUSES = {301, 302, 303, 307, 308}
HTTP_WARNING = "plain HTTP is readable at the exit; prefer https"
READ_STALL = 10.0  # longest single wait for the next bytes, in seconds


class DeadlineExceeded(TimeoutError):
    pass


@dataclass(frozen=True)
class Limits:
    proxy_url: str = DEFAULT_PROXY
    timeout: float = 30.0
    max_bytes: int = 262144
    max_body: int = 20000
    max_redirects: int = 5

    def checked(self) -> "Limits":
        scheme = urlparse(self.proxy_url).scheme
        if scheme not in {"socks5", "socks5h", "http", "https"}:
            raise ValueError(f"proxy_url must be socks5h://, socks5://, http:// or https://, got {scheme!r}")
        if not self.timeout > 0:
            raise ValueError("timeout must be above 0")
        if self.max_bytes < 1 or self.max_body < 0 or self.max_redirects < 0:
            raise ValueError("max_bytes must be at least 1; max_body and max_redirects at least 0")
        return self


# One client per gate address for the life of the process: calls to the same origin reuse a
# kept-alive connection (one tunnel) instead of opening a new one per call.
_lock = threading.Lock()
_clients: dict[str, httpx.Client] = {}


def _client(proxy_url: str) -> httpx.Client:
    with _lock:
        client = _clients.get(proxy_url)
        if client is None:
            # trust_env=False: only the configured gate decides where traffic goes, not HTTP(S)_PROXY.
            client = httpx.Client(proxy=proxy_url, follow_redirects=False, trust_env=False)
            _clients[proxy_url] = client
        return client


def close_clients() -> None:
    with _lock:
        clients = list(_clients.values())
        _clients.clear()
    for client in clients:
        client.close()


def _origin(url: httpx.URL) -> tuple:
    return (url.scheme, url.host, url.port or (443 if url.scheme == "https" else 80))


def _left(deadline: float) -> float:
    left = deadline - time.monotonic()
    if left <= 0:
        raise DeadlineExceeded
    return left


def _read_capped(resp: httpx.Response, max_bytes: int, deadline: float) -> tuple[bytes, int, bool, str | None]:
    encoding = resp.headers.get("content-encoding", "identity").strip().lower()
    inflater = zlib.decompressobj(zlib.MAX_WBITS | 16) if encoding in {"gzip", "x-gzip"} else None
    note = None
    if inflater is None and encoding not in {"identity", ""}:
        note = f"content-encoding {encoding!r} is not decoded; body bytes are returned as received"
    declared = resp.headers.get("content-length", "")
    out = bytearray()
    wire = 0
    for chunk in resp.iter_raw():  # no chunk_size: a buffered chunk would hide the deadline
        _left(deadline)
        chunk = chunk[: max_bytes - wire]
        wire += len(chunk)
        if inflater is None:
            out += chunk
        else:
            try:
                # max_length must stay positive: 0 would mean "no limit" to zlib.
                out += inflater.decompress(chunk, max_bytes - len(out))
            except zlib.error:
                return bytes(out), wire, True, "gzip body could not be decoded; returned what was decoded before"
            if inflater.eof:
                return bytes(out), wire, False, note
            if len(out) >= max_bytes:
                return bytes(out), wire, True, note  # decoded output reached the cap (gzip bomb guard)
        if wire >= max_bytes:
            complete = declared.isdigit() and int(declared) == wire
            return bytes(out), wire, not complete, note
    return bytes(out), wire, False, note


def fetch(url: str, method: str = "GET", headers: dict | None = None, limits: Limits | None = None) -> dict:
    limits = (limits or Limits()).checked()
    method = (method or "GET").upper()
    if method not in ALLOWED_METHODS:
        raise ValueError(f"method must be one of {sorted(ALLOWED_METHODS)}")
    target = urlparse(url or "")
    if target.scheme not in {"http", "https"} or not target.hostname:
        raise ValueError("url must be an absolute http(s) URL")
    if headers is not None and not isinstance(headers, dict):
        raise ValueError("headers must be an object of strings")
    deadline = time.monotonic() + limits.timeout
    client = _client(limits.proxy_url)

    # The tool decodes gzip itself with a bounded output, so it asks for nothing else.
    caller_headers = {str(k): str(v) for k, v in (headers or {}).items() if str(k).lower() != "accept-encoding"}
    current = httpx.URL(url)
    send_headers = dict(caller_headers)
    hops: list[str] = []
    saw_plain_http = False

    try:
        while True:
            saw_plain_http = saw_plain_http or current.scheme == "http"
            request = client.build_request(
                method, current, headers={**send_headers, "Accept-Encoding": "gzip"},
                timeout=httpx.Timeout(min(_left(deadline), READ_STALL)),
            )
            resp = client.send(request, stream=True)
            try:
                result = {
                    "status": resp.status_code,
                    "final_url": str(current),
                    "redirects": list(hops),
                    "headers": dict(resp.headers),
                    "body": "",
                    "bytes_read": 0,
                    "truncated": False,
                    "refused": None,
                    "note": None,
                    "warning": HTTP_WARNING if saw_plain_http else None,
                }
                location = resp.headers.get("location")
                if resp.status_code in REDIRECT_STATUSES and location:
                    # The redirect body is not read: closing the response below drops it.
                    try:
                        nxt = httpx.URL(urljoin(str(current), location))
                    except (httpx.InvalidURL, ValueError):
                        nxt = None
                    if nxt is None or nxt.scheme not in {"http", "https"} or not nxt.host:
                        result["refused"] = f"redirect to a non-http(s) URL: {location!r}"
                        return result
                    if current.scheme == "https" and nxt.scheme == "http":
                        result["refused"] = f"redirect from https to plain http ({nxt}) is not followed"
                        return result
                    if len(hops) >= limits.max_redirects:
                        result["refused"] = f"redirect limit of {limits.max_redirects} reached; next would be {nxt}"
                        return result
                    if _origin(nxt) != _origin(current):
                        send_headers = {}  # caller headers stay with the origin they were given for
                    hops.append(str(current))
                    current = nxt
                    continue

                if method == "HEAD":
                    return result
                declared = resp.headers.get("content-length", "")
                if declared.isdigit() and int(declared) > limits.max_bytes:
                    result["truncated"] = True
                    result["refused"] = (
                        f"Content-Length {declared} is over the cap of {limits.max_bytes} bytes; the body was not read"
                    )
                    return result
                data, wire, truncated, note = _read_capped(resp, limits.max_bytes, deadline)
                try:
                    text = data.decode(resp.charset_encoding or "utf-8", errors="replace")
                except LookupError:  # the server named a charset Python does not know
                    text = data.decode("utf-8", errors="replace")
                result["body"] = text[: limits.max_body]
                result["bytes_read"] = wire
                result["truncated"] = truncated or len(text) > limits.max_body
                result["note"] = note
                return result
            finally:
                resp.close()
    except (DeadlineExceeded, httpx.TimeoutException):
        raise DeadlineExceeded(
            f"the call did not finish within the deadline of {limits.timeout:g} s and was stopped; "
            "bytes relayed before the stop are metered, so do not retry the same URL unchanged"
        ) from None
