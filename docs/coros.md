# Import from COROS

Ask your AI assistant to import your COROS workouts into Obitrain: it lists them with COROS's MCP
server, and the local Obitrain MCP server downloads each FIT file on your computer and uploads it as an
Obitrain session.

You need:

- a COROS account and an Obitrain account;
- an MCP client that runs on your computer: Claude Code, Codex or Claude Desktop;
- [uv](https://docs.astral.sh/uv/), to run `uvx obitrain mcp`.

## Set up

1. Add COROS's MCP server and sign in to COROS.

    === "Claude Code"

        ```bash
        claude mcp add --transport http coros https://mcpeu.coros.com/mcp
        ```

        Then run `/mcp` in Claude Code, pick `coros` and sign in.

    === "Codex"

        ```bash
        codex mcp add coros --url https://mcpeu.coros.com/mcp
        codex mcp login coros
        ```

    === "Claude Desktop"

        Settings → Connectors → Add custom connector, URL `https://mcpeu.coros.com/mcp`, then sign in.

2. Add the [local Obitrain server](mcp.md#local-server-stdio). The hosted server at
   `mcp.obitrain.com` has no import tools: the files have to go through your computer.
3. Log in to Obitrain: run `obi auth login`, or ask your assistant to call the `login` tool.

## Import

Ask in plain words, with the dates you want:

```text
Import my COROS workouts from the last 7 days into Obitrain.
```

The assistant skips workouts Obitrain already has, imports the rest, then reports each one as
imported, already in Obitrain, or failed with the reason. Imported sessions appear in your Obitrain
journal within 5 minutes.

## Limits

- **On request only.** COROS allows exports only when you ask; nothing syncs in the background, so ask
  again for new workouts.
- **50 FIT files a day per COROS account**, at most 10 per request. COROS counts a file when it creates
  the download link. Once the limit is reached, ask again the next day.
- **COROS's European file storage only**: obi downloads from `https://s3eu.coros.com/fit/…` and refuses
  any other link.
- **One copy per file.** Importing the same FIT file again returns the session that already holds it.
  If COROS also reaches Obitrain through Health Connect, Obitrain merges the Health Connect copy into the
  imported session when both start within 2 minutes and you haven't edited, commented on or shared the
  Health Connect one.

The FIT files go from COROS to your computer, then to Obitrain. obi never logs, stores or returns the
download links.

## Troubleshooting

| Reported reason | Cause | Remedy |
|---|---|---|
| `not a COROS FIT link` | The link is not on `s3eu.coros.com` | None yet: other COROS regions are not supported |
| `checksum mismatch` or `size differs from what COROS announced` | The download was cut short | Ask the assistant to retry the same links |
| `COROS answered HTTP 403` | The link no longer works | Ask the assistant for new links; they count toward the daily limit |
| `not authenticated` or `token missing, expired or revoked` | No valid Obitrain login | Run `obi auth login`, then retry |
