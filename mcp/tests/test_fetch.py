"""Fetch through a local fake SOCKS5 proxy to a local HTTP server: no real network, no charges."""
import asyncio
import gzip
import socket
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from phase_proxy_mcp import server
from phase_proxy_mcp.server import fetch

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
def gate(monkeypatch):
    """A local origin behind a local fake SOCKS5 gate. Yields (base_url, origin_state, gate_stats)."""
    http = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    http.daemon_threads = True
    http.state = {"requests": []}
    threading.Thread(target=http.serve_forever, daemon=True).start()
    stats = {"connects": [], "to_client": 0}
    srv = _socks5_server(stats)
    monkeypatch.setenv("PHASE_PROXY_URL", f"socks5h://127.0.0.1:{srv.getsockname()[1]}")
    monkeypatch.setenv("PHASE_PROXY_MAX_BYTES", str(CAP))
    monkeypatch.setenv("PHASE_PROXY_TIMEOUT", "10")
    for name in ("PHASE_PROXY_MAX_BODY", "PHASE_PROXY_MAX_REDIRECTS"):
        monkeypatch.delenv(name, raising=False)
    yield f"http://localhost:{http.server_port}", http.state, stats
    http.shutdown()
    http.server_close()
    srv.close()


def run(*calls):
    """Run fetch calls in one event loop and close the shared client in that loop."""

    async def go():
        try:
            return [await fetch(*args, **kwargs) for args, kwargs in calls]
        finally:
            await server.aclose()

    return asyncio.run(go())


def one(*args, **kwargs):
    return run((args, kwargs))[0]


def _wait_for(predicate, seconds=5.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return predicate()


def test_fetch_goes_through_socks5h(gate):
    base, _state, stats = gate
    out = one(f"{base}/x")
    assert out["status"] == 200
    assert out["body"] == "hello through the gate"
    assert out["bytes_read"] == len("hello through the gate")
    assert out["truncated"] is False and out["refused"] is None
    assert out["warning"]  # plain http is flagged
    assert stats["connects"][0][0] == "localhost"  # DNS name handed to the proxy (socks5h)


def test_oversized_body_stops_at_the_cap(gate):
    base, state, stats = gate
    out = one(f"{base}/big-unknown-length")
    assert out["status"] == 200
    assert out["bytes_read"] == CAP
    assert len(out["body"].encode()) <= CAP
    assert out["truncated"] is True
    # The origin was cut off: it did not get to send its 64 MiB, and the gate relayed a small part of it.
    assert _wait_for(lambda: state.get("pour_aborted") or state.get("pour_finished"))
    assert state.get("pour_aborted") and not state.get("pour_finished")
    assert stats["to_client"] < BIG // 8


def test_large_content_length_is_refused_before_the_body(gate):
    base, state, stats = gate
    out = one(f"{base}/big-declared")
    assert out["status"] == 200
    assert out["body"] == "" and out["bytes_read"] == 0
    assert out["truncated"] is True
    assert "Content-Length" in out["refused"]
    assert _wait_for(lambda: state.get("pour_aborted") or state.get("pour_finished"))
    assert state.get("pour_aborted") and not state.get("pour_finished")
    assert stats["to_client"] < BIG // 8


def test_endless_body_hits_the_total_deadline(gate, monkeypatch):
    base, state, stats = gate
    monkeypatch.setenv("PHASE_PROXY_TIMEOUT", "1")
    started = time.monotonic()
    with pytest.raises(TimeoutError, match="total deadline"):
        one(f"{base}/endless-drip")
    elapsed = time.monotonic() - started
    assert 0.9 <= elapsed < 4  # a per-read timeout would never fire: a read arrives every 50 ms
    assert stats["to_client"] < CAP  # the byte cap was not what stopped it
    assert _wait_for(lambda: state.get("pour_aborted"))  # the connection was closed, the origin stopped


def test_redirect_chain_stops_at_the_limit_without_reading_bodies(gate, monkeypatch):
    base, state, stats = gate
    monkeypatch.setenv("PHASE_PROXY_MAX_REDIRECTS", "3")
    out = one(f"{base}/loop/0")
    assert out["status"] == 302
    assert "redirect limit of 3" in out["refused"]
    assert out["body"] == "" and out["bytes_read"] == 0
    assert out["redirects"] == [f"{base}/loop/{n}" for n in range(3)]
    assert out["final_url"] == f"{base}/loop/3"
    assert [path for _m, path, _h in state["requests"]] == [f"/loop/{n}" for n in range(4)]
    # Four hops each offered an 8 MiB body; none of them was read in full.
    assert stats["to_client"] < 4 * 8 * 1024 * 1024 // 4


def test_redirect_is_followed_and_reported(gate):
    base, _state, _stats = gate
    out = one(f"{base}/hop-once")
    assert out["status"] == 200 and out["body"] == "hello through the gate"
    assert out["redirects"] == [f"{base}/hop-once"]
    assert out["final_url"] == f"{base}/x"


def test_caller_headers_are_dropped_on_a_cross_origin_redirect(gate):
    base, state, _stats = gate
    out = one(f"{base}/to-other-origin", headers={"X-Api-Key": "secret-for-localhost"})
    assert out["status"] == 200
    first, second = state["requests"]
    assert first[2].get("X-Api-Key") == "secret-for-localhost"
    assert "X-Api-Key" not in second[2]


def test_redirect_to_another_scheme_is_refused(gate):
    base, _state, _stats = gate
    out = one(f"{base}/to-ftp")
    assert out["status"] == 302 and "non-http(s)" in out["refused"]


def test_unknown_charset_falls_back_to_utf8(gate):
    base, _state, _stats = gate
    assert one(f"{base}/odd-charset")["body"] == "plain text"


def test_https_to_http_redirect_is_refused(monkeypatch):
    """No TLS server in the tests: feed the redirect through a mock transport instead of the gate."""
    import httpx

    seen = []

    def handler(request):
        seen.append(str(request.url))
        return httpx.Response(302, headers={"Location": "http://plain.example/next"})

    async def go():
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        monkeypatch.setattr(server, "_get_client", lambda timeout: client)
        try:
            return await fetch("https://secure.example/start")
        finally:
            await client.aclose()

    out = asyncio.run(go())
    assert out["status"] == 302
    assert "https to plain http" in out["refused"]
    assert seen == ["https://secure.example/start"]  # the http hop was never requested
    assert out["warning"] is None


def test_head_reads_no_body(gate):
    base, state, _stats = gate
    out = one(f"{base}/x", method="head")
    assert out["status"] == 200 and out["body"] == "" and out["bytes_read"] == 0
    assert state["requests"][0][0] == "HEAD"


def test_returned_text_is_trimmed_and_flagged(gate, monkeypatch):
    base, _state, _stats = gate
    monkeypatch.setenv("PHASE_PROXY_MAX_BODY", "100")
    out = one(f"{base}/long")
    assert out["body"] == "y" * 100
    assert out["bytes_read"] == 500
    assert out["truncated"] is True and out["refused"] is None


def test_gzip_is_decoded_with_a_bounded_output(gate):
    base, state, _stats = gate
    small = one(f"{base}/gzip-small")
    assert small["body"] == "packed hello" and small["truncated"] is False
    assert state["requests"][0][2].get("Accept-Encoding") == "gzip"
    bomb = one(f"{base}/gzip-bomb")
    assert bomb["truncated"] is True
    assert len(bomb["body"]) <= 20000
    assert bomb["bytes_read"] <= CAP


def test_one_client_and_one_tunnel_for_two_calls(gate):
    base, _state, stats = gate

    async def go():
        try:
            await fetch(f"{base}/x")
            first = server._client
            await fetch(f"{base}/x")
            return first is server._client
        finally:
            await server.aclose()

    assert asyncio.run(go())
    assert len(stats["connects"]) == 1  # keep-alive: the second call reused the first tunnel


def test_rejects_bad_input(monkeypatch):
    for bad in ["file:///etc/passwd", "ftp://x", "not a url"]:
        with pytest.raises(ValueError):
            asyncio.run(fetch(bad))
    with pytest.raises(ValueError):
        asyncio.run(fetch("https://example.com", method="POST"))
    monkeypatch.setenv("PHASE_PROXY_URL", "socks4://127.0.0.1:1080")
    with pytest.raises(ValueError, match="PHASE_PROXY_URL"):
        asyncio.run(fetch("https://example.com"))
    monkeypatch.delenv("PHASE_PROXY_URL")
    monkeypatch.setenv("PHASE_PROXY_MAX_BYTES", "lots")
    with pytest.raises(ValueError, match="PHASE_PROXY_MAX_BYTES"):
        asyncio.run(fetch("https://example.com"))


def test_tools_are_registered_with_hints():
    tools = {t.name: t for t in asyncio.run(server.mcp.list_tools())}
    assert sorted(tools) == ["fetch_via_phase_proxy", "phase_proxy_gate_status"]
    fetch_tool, status_tool = tools["fetch_via_phase_proxy"], tools["phase_proxy_gate_status"]
    assert "total deadline" in fetch_tool.description
    assert fetch_tool.title and status_tool.title
    # A fetch spends the prepaid balance: clients should keep asking before calling it.
    assert fetch_tool.annotations.destructive_hint is True and fetch_tool.annotations.read_only_hint is False
    assert status_tool.annotations.read_only_hint is True and status_tool.annotations.open_world_hint is False


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def test_gate_status_open_requests_no_connection(gate):
    _base, _state, stats = gate
    result = asyncio.run(server.gate_status())
    assert result["open"] is True
    assert stats["connects"] == []  # greeting only: nothing relayed, nothing metered


def test_gate_status_closed(monkeypatch):
    monkeypatch.setenv("PHASE_PROXY_URL", f"socks5h://127.0.0.1:{_free_port()}")
    result = asyncio.run(server.gate_status())
    assert result["open"] is False
    assert "open-gate.sh" in result["detail"]


def test_gate_status_not_socks_and_no_credentials_echoed(monkeypatch):
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)

    def answer():
        c, _ = srv.accept()
        c.recv(16)
        c.sendall(b"HTTP/1.1 400 Bad Request\r\n\r\n")
        c.close()

    threading.Thread(target=answer, daemon=True).start()
    monkeypatch.setenv("PHASE_PROXY_URL", f"socks5h://user:secret@127.0.0.1:{srv.getsockname()[1]}")
    result = asyncio.run(server.gate_status())
    srv.close()
    assert result["open"] is False
    assert "not a SOCKS5 gate" in result["detail"]
    assert "secret" not in str(result) and "user" not in result["gate"]


def test_versions_match_the_registry_card():
    import json
    import pathlib
    import re

    from phase_proxy_mcp import __version__

    root = pathlib.Path(__file__).resolve().parents[1]
    card = json.loads((root / "server.json").read_text())
    pyproject = re.search(r'^version = "([^"]+)"', (root / "pyproject.toml").read_text(), re.M).group(1)
    assert card["version"] == card["packages"][0]["version"] == pyproject == __version__
    assert card["packages"][0]["identifier"] == "phase-proxy-mcp"
    assert f"mcp-name: {card['name']}" in (root / "README.md").read_text()
