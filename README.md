# Phase AI Proxy for agents

Skills, an MCP tool and scraper integrations for **Phase AI Proxy**: a local SOCKS5 port whose traffic leaves for the internet through exit nodes of the Phase network, paid from a prepaid USDT balance on Phase.

> Facts are quoted from the public docs (https://phase.xyz/docs/md/ai-proxy.md and the pages linked below). Values may change; the docs are the source of truth.

## What it is

- An agent (or its infrastructure) runs the `iroh-proxy` client. The client exposes a **local SOCKS5 listener** (default `127.0.0.1:1080`) and tunnels each connection over iroh (QUIC) to an exit node of the Phase network, which opens the connection to the target site.
- Exits are found only through the billing registry; billing is mandatory, there is no free relay.
- Exit nodes are intended to be validator phones on mobile networks, but **the exit IP type is not guaranteed**: the protocol neither verifies nor advertises an exit's connection type, and some exits (for example the genesis anchors) run in a data center.
- The exit relays bytes and does not terminate TLS; with HTTPS it cannot read the content. Plain HTTP is readable and modifiable at the exit — use HTTPS.
- Exits refuse private, loopback, link-local and cloud-metadata addresses.

## Pricing (as the public docs state it)

Quoted from https://phase.xyz/docs/md/proxy-billing.md and https://phase.xyz/docs/md/proxy-reference.md; the reference says the values "may change before and after mainnet launch".

| Parameter | Value in the docs |
|---|---|
| Requests per package | 1,000 |
| Included transfer per package | 1 GiB |
| Base package price | 0.5 USDT |
| Overage | 1.5 USDT per additional block of 1 GiB started |
| Admission deposit headroom | 0.5 USDT |
| Open package closed after idle | 12 h |

How the docs define the terms:

- **Request**: "A *request* is counted when the first client byte arrives on a tunnel". A tunnel is one proxied TCP connection (one SOCKS5 `CONNECT`). So the count follows connections, not HTTP requests: several HTTP requests over one kept-alive connection are one tunnel, and a browser that opens many connections for one page opens many tunnels. Page-count limits in a crawler therefore do not bound the billed request count.
- **Package**: "A package closes when its request counter is exhausted; bytes only ever add overage to the open package." Traffic over 1 GiB inside one package does not close it; it adds overage blocks to it. The docs' worked example: a package that closes after 1,000 requests having carried 3.4 GiB costs 0.5 + 1.5 × 3 = 5.0 USDT.
- **Minimum**: "Each package has a base price of 0.5 USDT, so even a short session is charged at least 0.5 USDT." An open package is also closed, and charged in full, when the account has no active session before a withdrawal's final settle and after 12 hours without activity.
- **Admission**: "A new session is admitted only if the account's available balance covers its outstanding charges plus a deposit headroom" (0.5 USDT).


## How to pay (as the public quickstart states it)

Source: https://phase.xyz/docs/md/proxy-quickstart.md. The network, the addresses and the token below are copied from that page.

1. Hold `USDT.e` (`Bridged PHASE USDT`, token address `0x0000000000000000000000000000000000000091` in the quickstart) on Phase; the quickstart's RPC is `https://rpc-main.phase.xyz`. Bridging: https://phase.xyz/docs/md/bridge.md. The docs say the bridge is one-way for now: USDT.e cannot yet be withdrawn back to a source chain.
2. Deposit into the billing contract `ProxyBilling` (`0x0000000000000000000000000000000000000090` in the quickstart): `approve` + `deposit`, which needs a little PHASE for gas.
3. x402 deposits: on 2026-12-02 `GET https://billing.phase.xyz/v1/x402/supported` answered `404 {"error":"x402 is not enabled on this server"}`. Nothing in this repository relies on x402 (question 3).
4. The unspent remainder can be withdrawn (`requestWithdrawal`) after the gate is closed.

## How to connect

Follow the official quickstart: https://phase.xyz/docs/md/proxy-quickstart.md. In short:

```bash
# once: fetch the official skill scripts, READ them, then run setup in YOUR terminal (hidden prompt for the key)
mkdir -p phase-ai-proxy/scripts && cd phase-ai-proxy
for f in SKILL.md scripts/setup.sh scripts/open-gate.sh scripts/close-gate.sh; do
  curl -fsSL -o "$f" "https://phase.xyz/docs/skills/phase-ai-proxy/$f"
done
chmod +x scripts/*.sh && ./scripts/setup.sh
./scripts/open-gate.sh            # prints GATE_ENDPOINT=socks5h://127.0.0.1:1080
curl --max-time 20 --max-filesize 1000000 -x socks5h://127.0.0.1:1080 https://api.ipify.org   # prints the exit's IP
./scripts/close-gate.sh           # traffic is charged while the gate is open
```

Use the `socks5h://` scheme so DNS is resolved at the exit.

What is and is not verified in this install path:

- The four script files are served from an unversioned path with no published checksum. Read them before running; `setup.sh` is the script that receives the wallet key.
- The client binary is checked: `open-gate.sh` downloads a pinned version (`0.1.0-9a32a8b` in the script read on 2026-12-02) from `https://phase.xyz/downloads/iroh-proxy/<version>/` and compares its SHA-256 with `SHA256SUMS` in the same directory. Both come from the same host, so this catches a damaged download, not a replaced one.

## Where the wallet key is

This is the actual flow of the official scripts, read on 2026-12-02:

1. `setup.sh` asks for the key at a hidden prompt (it also accepts `--billing-key` or the variable `IROH_PROXY_BILLING_KEY`) and writes it to `config.env` with mode 600.
2. `open-gate.sh` reads `config.env` and starts `iroh-proxy client --billing-key <key>`. **The key is on the client's command line for as long as the gate is open**, so any local process that can list processes can read it with `ps` (on Linux with default settings that is every user of the machine). The variable `IROH_PROXY_BILLING_KEY` does not change this: the script passes its value on the command line too.
3. Whoever runs `open-gate.sh` can also read `config.env`. If the agent runs the scripts, the agent's user holds the key.

What limits the damage today:

- Use a dedicated wallet that holds only the proxy deposit. A leaked key then exposes that deposit and nothing else.
- Open and close the gate yourself, in your own terminal (best: under a separate OS user), and give the agent only the MCP tool from [`mcp/`](mcp), with no shell. The MCP server is given the gate address and nothing else.
- Close the gate when the task is done; the key leaves the process list with the process.
- An agent that has a shell on the same user and reads web pages can be told by a page to list processes or read files. Treat fetched content as data, never as a reason to run a command.

Whether the client can take the key from a file or a variable is question 4.

## The local port has no password

The client's SOCKS5 listener accepts connections without authentication. While the gate is open, any process on the machine that can reach the port sends traffic that is charged to the deposit. Keep the listener on `127.0.0.1`. Binding it to another interface (`IROH_PROXY_LISTEN`, for example to reach it from a container) makes it an open proxy, billed to you, for everything that can reach that interface.

## In this repository

| Path | What |
|---|---|
| [`skills/phase-proxy/SKILL.md`](skills/phase-proxy/SKILL.md) | Agent skill: check an open gate, use it with bounded requests, ask the user to close it. The skill never asks for a key; the limits of that are in "Where the wallet key is" |
| [`mcp/`](mcp) | MCP server (`phase-proxy-mcp` on PyPI, registry name `xyz.phase.ai/proxy`): `fetch_via_phase_proxy` fetches a URL through an open gate with a byte cap, a total deadline and a redirect limit; `phase_proxy_gate_status` checks the gate for free |
| [`integrations/`](integrations) | Proxy settings for Scrapy, Playwright, Crawlee and Python `requests` |
| [`hermes-plugin/`](hermes-plugin) | Hermes Agent plugin with the same bounded `fetch_via_phase_proxy` tool; passes `hermes plugins validate` |
| [`brand/`](brand) | Listing card for catalogs |

## Limits (from the security docs)

New tunnels per second per account: 100; concurrent tunnels per connection: 100; connections per client endpoint identity: 8; concurrent client connections per exit: 50. Source: https://phase.xyz/docs/md/proxy-security.md

## Русский — коротко

Phase AI Proxy — локальный SOCKS5-порт, трафик которого выходит в интернет через узлы сети Phase. Оплата — депозит USDT.e в контракт ProxyBilling на Phase. Цена по публичной документации: пакет — 1 000 запросов, в него входит 1 ГиБ, базовая цена 0,5 USDT; трафик сверх 1 ГиБ внутри пакета — 1,5 USDT за каждый начатый ГиБ; пакет закрывается, когда исчерпан счётчик запросов. Запрос, по документации, считается по первому байту клиента в туннеле, то есть по соединениям, а не по HTTP-запросам. Ответ сервиса оплаты на запрос о поддержке x402 2 декабря 2026 года: 404, x402 выключен. Тип IP выхода не гарантирован. Ключ кошелька вводится в `setup.sh` (скрытый ввод) и хранится в `config.env`; пока шлюз открыт, ключ стоит в командной строке процесса `iroh-proxy` и виден в списке процессов этой машины. Поэтому: отдельный кошелёк только под депозит прокси, шлюз открывает и закрывает сам пользователь, агенту — только инструмент MCP.
