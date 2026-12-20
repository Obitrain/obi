# MCP server

`obi` includes an [MCP](https://modelcontextprotocol.io) server, so Claude, Codex and other MCP clients can
use the Obitrain API as tools: read your sessions and stats, look up endpoints, and log or edit data.

| Tool | What it does |
|---|---|
| `whoami` | Profile of the authenticated user |
| `schema_search` | Find operations in the bundled OpenAPI spec |
| `schema_show` | Parameters, body and responses of one operation |
| `api_get` | `GET` any API path (read-only) |
| `api_call` | `POST`/`PUT`/`PATCH`/`DELETE` any API path, marked destructive so clients ask first |
| `import_fit` | Local server only: downloads COROS FIT links on your computer and uploads them as sessions ([Import from COROS](coros.md)) |
| `fit_status` | Local server only: whether imported FIT files were parsed into their sessions |
| `login` | Local server only: returns a link and code to link your account, then saves the token (no `obi auth login` needed) |

Every call runs as you, with your token: the server only sees what your account can see. Calls carry
`User-Agent: obi/<version> (mcp; agent=<client>)`, so the app can say which agent changed your sessions.

## Get a token

```bash
uv tool install obitrain
obi auth login        # approve the code in the app: Account → Link a device
obi auth token        # prints the token, for the hosted server below
```

## Hosted server (no install)

Obitrain runs a public instance at `https://mcp.obitrain.com/mcp`. It forwards your token to the API on
each request and stores nothing.

=== "Claude Code"

    ```bash
    claude mcp add --transport http obitrain https://mcp.obitrain.com/mcp \
      --header "Authorization: Bearer $(obi auth token)"
    ```

=== "Codex"

    ```bash
    codex mcp add obitrain --url https://mcp.obitrain.com/mcp --bearer-token-env-var OBI_TOKEN
    ```

    or in the config file:

    ```toml title="~/.codex/config.toml"
    [mcp_servers.obitrain]
    url = "https://mcp.obitrain.com/mcp"
    bearer_token_env_var = "OBI_TOKEN"
    ```

    Then start Codex with the token in its environment: `OBI_TOKEN=$(obi auth token) codex`.

## Local server (stdio)

Runs on your machine with the credentials from `obi auth login`, nothing to paste.

=== "Claude Code"

    ```bash
    claude mcp add obitrain -- uvx obitrain mcp
    ```

=== "Codex"

    ```bash
    codex mcp add obitrain -- uvx obitrain mcp
    ```

=== "Claude Desktop"

    ```json title="claude_desktop_config.json"
    {
      "mcpServers": {
        "obitrain": { "command": "uvx", "args": ["obitrain", "mcp"] }
      }
    }
    ```

`--profile`, `--base-url` and `--token` (or `OBI_PROFILE`, `OBI_BASE_URL`, `OBI_TOKEN`) work as for every
other `obi` command.

## Self-hosting

The HTTP server is stateless (streamable HTTP with JSON responses, no sessions or SSE); run as many replicas
as you like behind any load balancer. Without Docker it needs the `mcp` extra, which adds uvicorn.

```bash
docker run -p 8000:8000 -e OBI_MCP_ALLOWED_HOSTS=mcp.example.com ghcr.io/obitrain/obi
# or, without Docker:
uv tool install 'obitrain[mcp]'
obi mcp --http --host 0.0.0.0 --port 8000 --allowed-host mcp.example.com
```

| Setting | Purpose |
|---|---|
| `OBI_MCP_ALLOWED_HOSTS` / `--allowed-host` | Public hostname(s) accepted in the `Host` and `Origin` headers; without it only `localhost` is accepted |
| `OBI_BASE_URL` / `--base-url` | API to forward to (default `https://api.obitrain.com`) |

It speaks MCP protocol versions `2025-11-25`, `2025-06-18` and `2025-03-26`, and accepts request bodies up to 4 MiB.

Clients send `Authorization: Bearer <token>`; the server never falls back to credentials stored on the
host. `GET /healthz` is the readiness probe.

!!! note
    claude.ai and ChatGPT web connectors require an OAuth sign-in flow, which the server does not offer
    yet. Use the clients above.
