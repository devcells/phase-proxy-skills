"""Open a page through an open Phase AI Proxy gate with Playwright (pip install playwright)."""
import os

from playwright.sync_api import sync_playwright

GATE = os.environ.get("PHASE_PROXY_BROWSER_URL", "socks5://127.0.0.1:1080")  # Chromium does remote DNS for socks5

with sync_playwright() as p:
    browser = p.chromium.launch(
        proxy={"server": GATE},
        # Keep WebRTC from sending UDP outside the proxy, which would show the host's own IP to the page.
        args=["--force-webrtc-ip-handling-policy=disable_non_proxied_udp"],
    )
    page = browser.new_page()
    page.goto("https://api.ipify.org")
    print(page.inner_text("body"))  # the exit's IP
    browser.close()
