#!/usr/bin/env bash
set -euo pipefail

# DESCRIPTION: Publish server.json to the MCP Registry at <version>, with a cosign-verified mcp-publisher.
#              Logs in with GitHub OIDC, so it only publishes from GitHub Actions (id-token: write).
# USAGE: bin/publish-mcp-registry.sh <version>
# EXAMPLES:
#   MCP_PUBLISHER_VERSION=v1.8.16 bin/publish-mcp-registry.sh 0.3.0

version="${1:?usage: $0 <version>}"
publisher_version="${MCP_PUBLISHER_VERSION:-v1.8.16}"

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT

os="$(uname -s | tr '[:upper:]' '[:lower:]')"
arch="$(uname -m)"
case "$arch" in
  x86_64) arch=amd64 ;;
  aarch64) arch=arm64 ;;
esac
archive="mcp-publisher_${os}_${arch}.tar.gz"
base_url="https://github.com/modelcontextprotocol/registry/releases/download/${publisher_version}"

cd "$work"
curl --fail --location --silent --show-error --output "$archive" "$base_url/$archive"
curl --fail --location --silent --show-error --output "$archive.sigstore.json" "$base_url/$archive.sigstore.json"
cosign verify-blob \
  --bundle "$archive.sigstore.json" \
  --certificate-identity "https://github.com/modelcontextprotocol/registry/.github/workflows/release.yml@refs/tags/${publisher_version}" \
  --certificate-oidc-issuer "https://token.actions.githubusercontent.com" \
  "$archive"
tar xzf "$archive" mcp-publisher

jq --arg v "$version" '.version = $v | .packages[0].version = $v' "$ROOT/server.json" > server.json
./mcp-publisher login github-oidc
./mcp-publisher publish
