"""Tests for the Hermes plugin's fetch: a local fake SOCKS5 proxy and a local HTTP server, no real network, no charges.

Run from the repository root: pip install "httpx[socks]" pytest && pytest hermes-plugin/tests
"""
import gzip
import socket
import struct
import sys
import threading
import time
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gate_fetch  # noqa: E402
from gate_fetch import DeadlineExceeded, Limits, fetch  # noqa: E402

CAP = 64 * 1024
BIG = 64 * 1024 * 1024  # what the origin offers when it tries to oversend
BLOCK = b"x" * 65536


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, status, body=b"", headers=()):
        self.send_response(status)
        for k, v in headers:
            self.send_header(k, v)
        if not any(k.lower() == "content-length" for k, _ in headers):
            self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _pour(self, total, delay=0.0, piece=BLOCK):
        """Write `total` bytes (or forever if total is None) until the peer goes away."""
        state = self.server.state
        sent = 0
        try:
            while total is None or sent < total:
                self.wfile.write(piece)
                self.wfile.flush()
                sent += len(piece)
                if delay:
                    time.sleep(delay)
            state["pour_finished"] = True
        except OSError:
            state["pour_aborted"] = True
        finally:
            state["poured"] = sent
            self.close_connection = True

    def do_GET(self):
        state = self.server.state
        state["requests"].append((self.command, self.path, dict(self.headers)))
        port = self.server.server_port
        if self.path == "/x":
            self._send(200, b"hello through the gate", [("Content-Type", "text/plain")])
        elif self.path == "/long":
            self._send(200, ("y" * 500).encode(), [("Content-Type", "text/plain")])
        elif self.path == "/big-unknown-length":  # no Content-Length: body ends when the server closes
            self.send_response(200)
            self.send_header("Connection", "close")
            self.end_headers()
            self._pour(BIG)
        elif self.path == "/big-declared":  # honest large Content-Length, body follows at once
            self.send_response(200)
            self.send_header("Content-Length", str(BIG))
            self.end_headers()
            self._pour(BIG)
        elif self.path == "/endless-drip":  # a body that never ends and never reaches the byte cap
            self.send_response(200)
            self.send_header("Connection", "close")
            self.end_headers()
            self._pour(None, delay=0.05, piece=b"z" * 64)
        elif self.path == "/gzip-bomb":
            bomb = gzip.compress(b"\0" * (32 * 1024 * 1024))  # ~32 KiB on the wire, 32 MiB decoded
            self._send(200, bomb, [("Content-Encoding", "gzip"), ("Content-Type", "text/plain")])
        elif self.path == "/gzip-small":
            self._send(200, gzip.compress(b"packed hello"), [("Content-Encoding", "gzip")])
        elif self.path.startswith("/loop/"):  # endless redirect chain, each hop with a large body
            n = int(self.path.rsplit("/", 1)[1])
            self.send_response(302)
            self.send_header("Location", f"/loop/{n + 1}")
            self.send_header("Content-Length", str(8 * 1024 * 1024))
            self.end_headers()
            self._pour(8 * 1024 * 1024)
        elif self.path == "/hop-once":
            self._send(302, b"", [("Location", "/x")])
        elif self.path == "/to-other-origin":  # localhost -> 127.0.0.1 is another origin
            self._send(302, b"", [("Location", f"http://127.0.0.1:{port}/x")])
        elif self.path == "/odd-charset":
            self._send(200, b"plain text", [("Content-Type", "text/plain; charset=no-such-charset")])
        elif self.path == "/to-ftp":
            self._send(302, b"", [("Location", "ftp://example.invalid/file")])
        else:
            self._send(404, b"nope")

    do_HEAD = do_GET

    def log_message(self, *a):
        pass


def _recv_exact(sock, n):
    buf = b""
    while len(buf) < n:
        part = sock.recv(n - len(buf))
        if not part:
            raise ConnectionError("peer closed during the SOCKS5 handshake")
        buf += part
    return buf


def _socks5_server(stats):
    """Minimal SOCKS5 (no auth, CONNECT) that always dials 127.0.0.1:<port> and counts relayed bytes."""
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(16)

    def pump(a, b, key):
        try:
            while data := a.recv(65536):
                b.sendall(data)
                if key:
                    stats[key] += len(data)
        except OSError:
            pass
        finally:
            for s in (a, b):
                try:
                    s.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
            if key:  # the upstream-to-client pump is the last user of both sockets
                time.sleep(0.05)
                a.close()
                b.close()

    def handle(c):
        # A small send buffer, so "bytes relayed" tracks what the client side accepted, not what
        # the kernel was willing to queue for it.
        c.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 32 * 1024)
        try:
            _ver, nmethods = _recv_exact(c, 2)
            _recv_exact(c, nmethods)
            c.sendall(b"\x05\x00")
            _ver, _cmd, _rsv, atyp = _recv_exact(c, 4)
            if atyp == 3:
                host = _recv_exact(c, _recv_exact(c, 1)[0]).decode()
            elif atyp == 1:
                host = socket.inet_ntoa(_recv_exact(c, 4))
            else:
                host = socket.inet_ntop(socket.AF_INET6, _recv_exact(c, 16))
            port = struct.unpack(">H", _recv_exact(c, 2))[0]
            stats["connects"].append((host, port))
            up = socket.create_connection(("127.0.0.1", port))
            c.sendall(b"\x05\x00\x00\x01" + socket.inet_aton("127.0.0.1") + struct.pack(">H", port))
        except (OSError, ConnectionError):
            c.close()
            return
        threading.Thread(target=pump, args=(c, up, None), daemon=True).start()
        threading.Thread(target=pump, args=(up, c, "to_client"), daemon=True).start()

    def serve():
        while True:
            try:
                c, _ = srv.accept()
            except OSError:
                return
            threading.Thread(target=handle, args=(c,), daemon=True).start()

    threading.Thread(target=serve, daemon=True).start()
    return srv


@pytest.fixture
def gate():
    """A local origin behind a local fake SOCKS5 gate. Yields (base_url, origin_state, gate_stats, limits)."""
    http = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    http.daemon_threads = True
    http.state = {"requests": []}
    threading.Thread(target=http.serve_forever, daemon=True).start()
    stats = {"connects": [], "to_client": 0}
    srv = _socks5_server(stats)
    limits = Limits(proxy_url=f"socks5h://127.0.0.1:{srv.getsockname()[1]}", timeout=10, max_bytes=CAP)
    yield f"http://localhost:{http.server_port}", http.state, stats, limits
    gate_fetch.close_clients()
    http.shutdown()
    http.server_close()
    srv.close()


def _wait_for(predicate, seconds=5.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def test_fetch_goes_through_socks5h(gate):
    base, _state, stats, limits = gate
    out = fetch(f"{base}/x", limits=limits)
    assert out["status"] == 200
    assert out["body"] == "hello through the gate"
    assert out["bytes_read"] == len("hello through the gate")
    assert out["truncated"] is False and out["refused"] is None
    assert out["warning"]  # plain http is flagged
    assert stats["connects"][0][0] == "localhost"  # DNS name handed to the proxy (socks5h)


def test_oversized_body_stops_at_the_cap(gate):
    base, state, stats, limits = gate
    out = fetch(f"{base}/big-unknown-length", limits=limits)
    assert out["bytes_read"] == CAP and out["truncated"] is True
    assert _wait_for(lambda: state.get("pour_aborted") or state.get("pour_finished"))
    assert state.get("pour_aborted") and not state.get("pour_finished")
    assert stats["to_client"] < BIG // 8


def test_large_content_length_is_refused_before_the_body(gate):
    base, state, stats, limits = gate
    out = fetch(f"{base}/big-declared", limits=limits)
    assert out["body"] == "" and out["bytes_read"] == 0
    assert "Content-Length" in out["refused"]
    assert _wait_for(lambda: state.get("pour_aborted") or state.get("pour_finished"))
    assert state.get("pour_aborted") and not state.get("pour_finished")
    assert stats["to_client"] < BIG // 8


def test_endless_body_hits_the_deadline(gate):
    base, state, stats, limits = gate
    started = time.monotonic()
    with pytest.raises(DeadlineExceeded, match="deadline"):
        fetch(f"{base}/endless-drip", limits=replace(limits, timeout=1))
    assert 0.9 <= time.monotonic() - started < 4  # a read arrives every 50 ms, so only the deadline stops it
    assert stats["to_client"] < CAP
    assert _wait_for(lambda: state.get("pour_aborted"))


def test_redirect_chain_stops_at_the_limit_without_reading_bodies(gate):
    base, state, stats, limits = gate
    out = fetch(f"{base}/loop/0", limits=replace(limits, max_redirects=3))
    assert out["status"] == 302 and "redirect limit of 3" in out["refused"]
    assert out["redirects"] == [f"{base}/loop/{n}" for n in range(3)]
    assert [path for _m, path, _h in state["requests"]] == [f"/loop/{n}" for n in range(4)]
    assert stats["to_client"] < 4 * 8 * 1024 * 1024 // 4


def test_caller_headers_are_dropped_on_a_cross_origin_redirect(gate):
    base, state, _stats, limits = gate
    out = fetch(f"{base}/to-other-origin", headers={"X-Api-Key": "k"}, limits=limits)
    assert out["status"] == 200
    first, second = state["requests"]
    assert first[2].get("X-Api-Key") == "k" and "X-Api-Key" not in second[2]


def test_https_to_http_redirect_is_refused(monkeypatch):
    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(302, headers={"Location": "http://plain.example/next"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(gate_fetch, "_client", lambda proxy_url: client)
    out = fetch("https://secure.example/start")
    assert "https to plain http" in out["refused"]
    assert seen == ["https://secure.example/start"]


def test_head_and_trim_and_gzip(gate):
    base, state, _stats, limits = gate
    head = fetch(f"{base}/x", method="head", limits=limits)
    assert head["body"] == "" and head["bytes_read"] == 0 and state["requests"][0][0] == "HEAD"
    trimmed = fetch(f"{base}/long", limits=replace(limits, max_body=100))
    assert trimmed["body"] == "y" * 100 and trimmed["truncated"] is True
    assert fetch(f"{base}/gzip-small", limits=limits)["body"] == "packed hello"
    bomb = fetch(f"{base}/gzip-bomb", limits=limits)
    assert bomb["truncated"] is True and bomb["bytes_read"] <= CAP


def test_one_tunnel_for_two_calls(gate):
    base, _state, stats, limits = gate
    fetch(f"{base}/x", limits=limits)
    fetch(f"{base}/x", limits=limits)
    assert len(stats["connects"]) == 1  # keep-alive: the second call reused the first tunnel


def test_rejects_bad_input():
    for bad in ["file:///etc/passwd", "ftp://x", "not a url", ""]:
        with pytest.raises(ValueError):
            fetch(bad)
    with pytest.raises(ValueError):
        fetch("https://example.com", method="POST")
    with pytest.raises(ValueError, match="proxy_url"):
        fetch("https://example.com", limits=Limits(proxy_url="socks4://127.0.0.1:1080"))
