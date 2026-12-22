# Changelog

## 0.7.0 (2026-12-22)

### Feat

- **mcp**: OAuth sign-in for the hosted server (`obi mcp --http`), off until `OBI_MCP_AUTH_SERVER` is set

## 0.6.0 (2026-12-22)

### Feat

- **mcp**: import COROS workouts from FIT links with `import_fit`, and check them with `fit_status`
- **api**: upload files with `obi api -F`
- **skills**: add `obi skill` and `obi init` to set up a local AI coach

## 0.5.0 (2026-12-17)

### Feat

- **auth**: sign in or sign up from the link obi prints

### Fix

- **docker**: apply Alpine security updates in the runtime image

### Refactor

- **mcp**: make LoginFlow a dataclass

## 0.4.0 (2026-12-13)

### Feat

- **mcp**: add the Obitrain icon to the registry entry

### Fix

- **mcp**: describe the api_call method argument
- **ci**: attach only the built packages to GitHub releases

## 0.3.1 (2026-12-13)

### Fix

- **mcp**: publish under the case-sensitive io.github.Obitrain registry namespace

## 0.3.0 (2026-12-13)

### Feat

- name the agent running obi in its User-Agent
- **mcp**: replace the mcp SDK with a minimal msgspec server
- **mcp**: ship the MCP server as the optional obitrain[mcp] extra
- obi mcp server (stdio + hostable HTTP)
- **schema**: surface operation descriptions and param deprecation

### Spec

- re-vendor the OpenAPI spec at obitrain-api v1.104.0; steer examples to scoped endpoints

### Fix

- **deps**: bump piou to 0.38.4 and drop the RichFormatter ty ignore
- correct type errors reported by ty

## 0.2.1 (2026-06-22)

### Fix

- derive __version__ from package metadata
- **codegen**: use ruff formatters and add `just refresh`

## 0.2.0

- **QR code login** — `obi auth login` renders a scannable QR code for the device-link URL,
  so you can authenticate from a phone without copy-pasting.
- **Rich login panel** — login flow uses a styled Rich panel with live status and clean Ctrl-C
  cancellation instead of plain text output.
- **OpenAPI spec refresh** — bundled spec updated to v1.95.0 with regenerated models.
- **Docs** — agent driving guide added to README and quickstart.
- **CI** — actions bumped to Node 24 SHA pins.

## 0.1.0

Initial release of `obi`, the command-line client for the Obitrain API.

- **Authentication** — device-code login (`obi auth login`), token storage (`auth set`/`auth clear`),
  per-profile `0600` credential files, and ephemeral `--token`/`OBI_TOKEN` for store-less use.
- **Generic requests** — one `obi api <PATH>` passthrough with `-X/-d/-q/-H/-o/--json/-n` instead of
  per-endpoint commands; bodies from inline JSON, files (`@file`), or stdin (`@-`).
- **Offline discovery** — `obi schema` searches a bundled OpenAPI contract and `obi schema show`
  renders parameters, payloads, responses, and referenced component schemas without network access.
- **Agent-friendly output** — bodies to stdout, one-line JSON diagnostics to stderr, stable exit
  codes (`0/1/4/5/6/7`), and `404/405/422` repair hints.
- **Docs** — published documentation site with user and agent quickstarts.
