# Scrapy through Phase AI Proxy

Scrapy's built-in proxy support (`HttpProxyMiddleware`, `request.meta["proxy"]`) handles HTTP(S) proxies, and the Phase gate is SOCKS5. Bridge it locally, then point Scrapy at the bridge:

1. Open the gate (official `open-gate.sh`) → `socks5h://127.0.0.1:1080`.
2. Run a local HTTP→SOCKS5 bridge, for example [gost](https://github.com/go-gost/gost):

   ```bash
   gost -L http://127.0.0.1:8118 -F socks5://127.0.0.1:1080
   ```

3. Enable the middleware in `settings.py`:

   ```python
   DOWNLOADER_MIDDLEWARES = {"phase_proxy_middleware.PhaseProxyMiddleware": 350}
   PHASE_PROXY_HTTP = "http://127.0.0.1:8118"   # or env PHASE_PROXY_HTTP
   CONCURRENT_REQUESTS = 8                      # the gate allows up to 100 new tunnels per second per account
   ```

All traffic through the gate is charged, so set `CLOSESPIDER_PAGECOUNT`, `DOWNLOAD_MAXSIZE` and `DOWNLOAD_TIMEOUT`. These bound pages, size and time, not the billed request count: the docs count a request per tunnel (proxied connection), and how many tunnels the bridge opens for a crawl depends on its connection reuse. Pricing: see the repository README.

Keep the bridge on `127.0.0.1`: it has no password, and anything that can reach it spends the deposit.
