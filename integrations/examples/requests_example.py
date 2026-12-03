"""Fetch a page through an open Phase AI Proxy gate with requests (pip install "requests[socks]")."""
import os

import requests

GATE = os.environ.get("PHASE_PROXY_URL", "socks5h://127.0.0.1:1080")  # socks5h: DNS at the exit
proxies = {"http": GATE, "https": GATE}

print(requests.get("https://api.ipify.org", proxies=proxies, timeout=30).text)  # the exit's IP
print(requests.get("https://example.com", proxies=proxies, timeout=30).status_code)
