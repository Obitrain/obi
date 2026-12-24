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

Every call runs as you: the server only sees what your account can see. Calls carry
`User-Agent: obi/<version> (mcp; agent=<client>)`, so the app can say which agent changed your sessions.

## Hosted server (no install)

Obitrain runs a public instance at `https://mcp.obitrain.com/mcp`. You sign in to Obitrain in your browser, so
there is no token to copy.

=== "Claude Code"

    ```bash
    claude mcp add --transport http obitrain https://mcp.obitrain.com/mcp
    claude mcp login obitrain   # opens the sign-in page
    ```

=== "Claude"

    1. Open [Connectors](https://claude.ai/customize/connectors), then **+ Add** → **Add custom connector**.
    2. Enter `https://mcp.obitrain.com/mcp`, select **Continue**, keep **OAuth** as the sign-in method, then
       select **Add**.
    3. Select **Connect** to open the sign-in page.

    On a Team or Enterprise plan, an owner adds the connector in the
    [organization settings](https://claude.ai/admin-settings/connectors), then each member selects **Connect**.

=== "ChatGPT"

    1. Open [Plugins](https://chatgpt.com/plugins), then the plus button → **Add custom MCP server**.
    2. Enter a name, `https://mcp.obitrain.com/mcp` as the **Server URL**, and **OAuth** as the authentication.
    3. Accept the warning, select **Create as a plugin**, then install the plugin.

=== "Codex"

    ```bash
    codex mcp add obitrain --url https://mcp.obitrain.com/mcp   # opens the sign-in page
    ```

### Sign in and choose the access

1. Sign in with your email or username and password, or create an account. If you signed up with Google or Apple,
   select **Approve with the app** and scan the QR code with your phone.
2. Check the name of the client that asks for access.
3. Choose whether it can make changes (log sessions and measurements) or only read your training data, and when
   the access expires: 7 days, 30 days, 90 days or 1 year.
4. Approve.

To check the connection, ask your assistant which Obitrain account it uses: it calls `whoami` and answers with your
username.

To remove the access, revoke it in the app under **Account → API access tokens**. The client loses it within
5 minutes.

### API tokens (deprecated)

The hosted server still accepts an API token (`obt_…`) in an `Authorization` header. This is deprecated: sign in
instead, or use the [local server](#local-server-stdio) on a machine without a browser. To switch a client that
sends a token, remove its server (`claude mcp remove obitrain` or `codex mcp remove obitrain`), then add it as above.

## Local server (stdio)

Runs on your machine with the credentials from `obi auth login`. Without them, ask your assistant to log in to
Obitrain: the `login` tool returns a link and a code to approve.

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

Clients send `Authorization: Bearer <token>` (`obi auth token` prints yours); the server never falls back to
credentials stored on the host. `GET /healthz` is the readiness probe.

### OAuth

With `OBI_MCP_AUTH_SERVER` set, the server is an OAuth 2.1 protected resource of that authorization server,
as the [MCP authorization spec](https://modelcontextprotocol.io/specification/2025-11-25/basic/authorization)
describes. It serves its metadata (RFC 9728) at `/.well-known/oauth-protected-resource` and at the path form
for its resource, answers a request without a valid token with `401` and a `WWW-Authenticate` challenge, and
answers `api_call` with a read-only token with `403 insufficient_scope`. It never forwards the client's
token: it exchanges each `obm_` access token at the authorization server (RFC 8693) for a short-lived API
token, cached until that token expires. The client secret comes from the authorization server's operator,
so this mode serves the Obitrain deployment.

| Setting | Purpose |
|---|---|
| `OBI_MCP_AUTH_SERVER` | Issuer of the authorization server, e.g. `https://auth.obitrain.com`; turns OAuth on |
| `OBI_MCP_RESOURCE` | This server's resource URL, e.g. `https://mcp.obitrain.com/mcp` (required) |
| `OBI_MCP_CLIENT_SECRET` | The server's client secret for the token exchange (required) |
| `OBI_MCP_CLIENT_ID` | Its client id (default `obi-mcp`) |
| `OBI_MCP_TOKEN_URL` | Token endpoint (default `<issuer>/oauth/token`) |
| `OBI_MCP_ACCEPT_API_TOKENS` | `0` refuses `obt_` API tokens; by default they are still forwarded as is |
