import os
from collections.abc import Callable

from piou import Option

from obitrain.config import Config, resolve_config
from obitrain.creds import Credentials
from obitrain.errors import ObiError
from obitrain.options import ConfigArg
from obitrain.runner import guard


def mcp_cmd(
    config: Config = ConfigArg,
    http: bool = Option(False, '--http', help='Serve streamable HTTP at /mcp instead of stdio.'),
    host: str = Option('127.0.0.1', '--host', help='HTTP bind address.'),
    port: int = Option(8000, '--port', help='HTTP port.'),
    allowed_host: list[str] = Option(
        None,
        '--allowed-host',
        help='Public hostname(s) to accept in HTTP mode (env OBI_MCP_ALLOWED_HOSTS, comma-separated).',
    ),
):
    """Run the Obitrain MCP server: stdio with your obi login, or HTTP where each client sends its own token."""
    with guard():
        from obitrain.mcp.oauth import oauth_from_env
        from obitrain.mcp.server import build_http_app, build_server

        if not http:
            from obitrain.mcp.stdio import run_stdio

            run_stdio(build_server(config.base_url, _stdio_creds(config), config.store))
            return

        try:
            import uvicorn
        except ModuleNotFoundError as exc:
            raise ObiError(
                "`obi mcp --http` needs the `mcp` extra: `uv tool install 'obitrain[mcp]'` "
                "or `uvx 'obitrain[mcp]' mcp --http`"
            ) from exc

        hosts = allowed_host or [h.strip() for h in os.environ.get('OBI_MCP_ALLOWED_HOSTS', '').split(',') if h.strip()]
        app = build_http_app(config.base_url, hosts, oauth_from_env())
        uvicorn.run(app, host=host, port=port, proxy_headers=True, lifespan='off')


def _stdio_creds(config: Config) -> Callable[[], Credentials]:
    """Stored creds are re-read per call so a later `obi auth login` applies without restarting the client."""
    if config.store is None:
        return lambda: config.creds
    return lambda: resolve_config(profile=config.profile, base_url=config.base_url).creds
