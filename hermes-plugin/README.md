# phase-proxy: Hermes Agent plugin

A [Hermes Agent](https://github.com/NousResearch/hermes-agent) plugin with one tool, `fetch_via_phase_proxy`: it fetches an http(s) URL through an **already open** Phase AI Proxy gate, the local SOCKS5 port that the official `phase-ai-proxy` scripts open (see the repository README). GET and HEAD only; nothing is stored.

Traffic through the gate is charged to the user's prepaid USDT balance, so every call is bounded. The bounds are the same as in the MCP server in [`../mcp`](../mcp):

| Bound | Setting (default) | Behaviour |
|---|---|---|
| Time of one call | `timeout` (30 s) | One deadline for connect, all redirect hops, headers and body. It is checked between socket reads, and one read waits at most 10 s, so a call ends no later than 10 s after the deadline |
| Body bytes read from the gate | `max_bytes` (262144) | Reading stops at the cap and the connection is closed. A response whose `Content-Length` is over the cap is refused before any body is read |
| Decoded size | same cap | Only `Accept-Encoding: gzip` is requested, and gzip is inflated with the cap on the output |
| Redirects | `max_redirects` (5) | Followed by the plugin; bodies of redirect responses are not read. A redirect from https to http, or to another scheme, is refused. Caller headers are dropped when a redirect leaves the origin |
| Text returned to the model | `max_body` (20000 chars) | Trims the returned string only |

Not bounded: request and response headers, TLS and SOCKS handshakes, and bytes already on their way when the connection is closed. The exit meters what it relays, so those bytes count. The caps limit the download; they are not a spending limit.

## What the plugin does and does not touch

- **Network:** connects only to the configured gate address (`proxy_url`, default `socks5h://127.0.0.1:1080`); through it, to the URL the model asked for. No other network calls, no telemetry.
- **Files and credentials:** reads no files, no `config.env`, no wallet key and no environment variables. It is given the gate address and nothing else.
- **Processes:** starts no process and no background job. The user opens and closes the gate in their own terminal.
- **Hermes surfaces:** `ctx.register_tool` (one tool in the `phase_proxy` toolset) and `ctx.get_config` for the settings above. No hooks, no middleware.
- **Dependencies:** none beyond Hermes itself (`httpx[socks]` is a Hermes core dependency).

The wallet key is still on the command line of the `iroh-proxy` process while the gate is open (see "Where the wallet key is" in the repository README). The safest setup: the user opens the gate under a separate OS user, and the agent gets this tool and no shell.

## Install

Open the gate first with the official scripts (repository README, "How to connect"). Then:

```bash
hermes plugins install devcells/phase-proxy-skills#hermes-plugin --ref <40-character commit sha> --enable
```

`--ref` pins the install to one commit you have read. Copying this folder to `~/.hermes/plugins/phase-proxy` and running `hermes plugins enable phase-proxy` works too.

Settings live under `plugins.entries.phase-proxy.settings` in Hermes's `config.yaml` (`proxy_url`, `timeout`, `max_bytes`, `max_body`, `max_redirects`). Keep `proxy_url` on `127.0.0.1`: the gate has no password and its traffic is billed to you.

## Check and test

```bash
hermes plugins validate hermes-plugin --install-deps
pip install "httpx[socks]" pytest && pytest --import-mode=importlib hermes-plugin/tests
```

The tests use a local fake SOCKS5 proxy and a local HTTP server: no real network and no charges. The plugin has not been run against a live gate.
