# Integrations

All examples assume an **open gate** (official `open-gate.sh`), i.e. a local SOCKS5 listener at `socks5h://127.0.0.1:1080`. The gate speaks SOCKS5 only; tools that need an HTTP proxy go through a local HTTP→SOCKS5 bridge.

| Tool | How | File |
|---|---|---|
| Python `requests` | `pip install "requests[socks]"`, `socks5h://` proxies | [`examples/requests_example.py`](examples/requests_example.py) |
| Playwright | `proxy={"server": "socks5://127.0.0.1:1080"}` (Chromium resolves DNS through the proxy) | [`examples/playwright_example.py`](examples/playwright_example.py) |
| Crawlee (browser crawlers) | `ProxyConfiguration({ proxyUrls: ['socks5://127.0.0.1:1080'] })` | [`examples/crawlee_example.mjs`](examples/crawlee_example.mjs) |
| Scrapy | Scrapy's built-in proxy support is HTTP(S) only: run a local HTTP→SOCKS5 bridge, then a small middleware sets the proxy | [`scrapy/`](scrapy) |
| n8n | The HTTP Request node takes an HTTP proxy URL, so it needs the same HTTP→SOCKS5 bridge | — |

None of these examples has been run against a live gate (that costs money) or, for Playwright, Crawlee and Scrapy with gost, run at all in this repository; the MCP tool is tested against a local fake SOCKS5 proxy.

Billing note for every tool here: the public docs count a request per tunnel (one proxied connection), so page or request limits in a crawler bound the work, not the billed request count. A browser opens several connections per page; an HTTP client with keep-alive opens fewer.
