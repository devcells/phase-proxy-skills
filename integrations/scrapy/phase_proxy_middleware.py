"""Scrapy downloader middleware: send every request through Phase AI Proxy via a local HTTP bridge.

Settings / env:
  PHASE_PROXY_HTTP  HTTP proxy URL of the local HTTP->SOCKS5 bridge (default http://127.0.0.1:8118)
A request can opt out with request.meta["phase_proxy"] = False.
"""
import os


class PhaseProxyMiddleware:
    def __init__(self, proxy_url: str):
        if not proxy_url.startswith(("http://", "https://")):
            raise ValueError("PHASE_PROXY_HTTP must be an http(s) URL of the local bridge")
        self.proxy_url = proxy_url

    @classmethod
    def from_crawler(cls, crawler):
        url = crawler.settings.get("PHASE_PROXY_HTTP") or os.environ.get("PHASE_PROXY_HTTP", "http://127.0.0.1:8118")
        return cls(url)

    def process_request(self, request, spider=None):
        if request.meta.get("phase_proxy", True) and "proxy" not in request.meta:
            request.meta["proxy"] = self.proxy_url
