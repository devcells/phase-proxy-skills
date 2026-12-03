# Phase AI Proxy: listing card

Machine-readable: [`card.json`](card.json).

| Field | Value |
|---|---|
| Name | Phase AI Proxy |
| One line | A paid SOCKS5 gate for AI agents: traffic exits through nodes of the Phase network, billed per package from a USDT balance. |
| Docs | https://phase.xyz/docs/md/proxy-quickstart.md |
| Pricing | As the public docs state it: a package covers 1,000 requests and includes 1 GiB of transfer, base price 0.5 USDT; transfer beyond the included volume is 1.5 USDT per additional 1 GiB block started. A request is counted per tunnel (a proxied connection), not per HTTP request. |
| Payment | USDT.e on Phase, deposit into ProxyBilling (network and addresses as in the public quickstart). x402 is not offered: the billing service answered 404 on 2026-12-02 |
| Protocol | SOCKS5 (local listener of the `iroh-proxy` client) |
| Contact | ai@phase.xyz |

Wording rules for catalogs: no "unrestricted access", no "bypass", no guaranteed mobile IP.
