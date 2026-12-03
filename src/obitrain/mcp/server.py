import json
import re
from collections.abc import Callable, Mapping, Sequence
from typing import Annotated, Any, Literal

from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.transport_security import TransportSecuritySettings
from mcp.types import ToolAnnotations
from pydantic import Field
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse

from obitrain import __version__
from obitrain.api.schema import describe_operation, hint_for, search_operations
from obitrain.client import ObiClient, read_response
from obitrain.creds import Credentials
from obitrain.errors import ObiError

INSTRUCTIONS = """\
Obitrain API (training sessions, activities, stats, measurements, social) for the authenticated user.
Workflow: `schema_search` to find an operation, `schema_show` for its parameters and body,
then `api_get` for reads or `api_call` for writes. Failed calls return the status and a `hint`
built from the spec (`obi schema list/show` there means `schema_search`/`schema_show`); fix the
request and retry. Dates are ISO 8601.
"""

# Bearer for stdio; None in HTTP mode, where each request must carry its own token.
CredsSource = Callable[[], Credentials]
WriteMethod = Literal['POST', 'PUT', 'PATCH', 'DELETE']

_SAFE_PATH = re.compile(r'^/(?!/)[^\s]*$')
_MAX_SEARCH_RESULTS = 200


def build_server(base_url: str, creds: CredsSource | None = None) -> MCPServer:
    """MCP server proxying the Obitrain API at `base_url`.

    With `creds` (stdio) calls use the local obi credentials; without it (HTTP) each request must carry
    `Authorization: Bearer <token>`, which is forwarded as is and never stored.
    """
    server = MCPServer(
        'obitrain',
        title='Obitrain',
        instructions=INSTRUCTIONS,
        website_url='https://obitrain.github.io/obi/',
        version=__version__,
    )

    async def request(
        ctx: Context,
        method: str,
        path: str,
        query: Mapping[str, str | list[str]] | None = None,
        body: Any = None,
    ) -> str:
        if not _SAFE_PATH.match(path):
            raise ToolError(f'path must be an API path starting with a single "/", got {path!r}')
        token = _token(ctx, creds)
        async with ObiClient(base_url, Credentials(access_token=token, base_url=base_url)) as client:
            resp = await client.request(method, path, params=query, json_body=body)
        status, payload, request_id = read_response(resp)
        if status >= 400:
            error: dict[str, Any] = {'status': status, 'method': method, 'path': path, 'body': payload}
            if status == 401:
                error['hint'] = 'token missing, expired or revoked; create a new one with `obi auth login`'
            elif status in (404, 405, 422):
                error['hint'] = hint_for(method, path, status)
            if request_id:
                error['request_id'] = request_id
            raise ToolError(_dump(error))
        return _dump(payload)

    @server.tool(
        title='Current user',
        annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
        structured_output=False,
    )
    async def whoami(ctx: Context) -> str:
        """Profile of the authenticated Obitrain user."""
        return await request(ctx, 'GET', '/v1/user')

    @server.tool(
        title='Search API operations',
        annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
        structured_output=False,
    )
    def schema_search(
        grep: Annotated[
            str | None,
            Field(description='Substring matched against paths, summaries, parameters and payload fields.'),
        ] = None,
        tag: Annotated[str | None, Field(description='Only operations with this exact tag.')] = None,
    ) -> str:
        """Find Obitrain API operations (method, path, summary) in the bundled OpenAPI spec."""
        ops = search_operations(tag=tag, grep=grep)
        if len(ops) > _MAX_SEARCH_RESULTS:
            ops = ops[:_MAX_SEARCH_RESULTS]
        return _dump(ops)

    @server.tool(
        title='Describe an API operation',
        annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
        structured_output=False,
    )
    def schema_show(
        path: Annotated[str, Field(description='Path template, concrete path or operation id.')],
        method: Annotated[str | None, Field(description='HTTP method, when the path has several.')] = None,
    ) -> str:
        """Parameters, request body, responses and referenced schemas of one API operation."""
        try:
            return _dump(describe_operation(path, method))
        except ObiError as exc:
            raise ToolError(str(exc)) from exc

    @server.tool(
        title='Read from the API',
        annotations=ToolAnnotations(read_only_hint=True, open_world_hint=False),
        structured_output=False,
    )
    async def api_get(
        ctx: Context,
        path: Annotated[str, Field(description='API path, e.g. /v1/training/sessions.')],
        query: Annotated[
            dict[str, str | list[str]] | None, Field(description='Query parameters; lists repeat the key.')
        ] = None,
    ) -> str:
        """GET any Obitrain API path and return the JSON response."""
        return await request(ctx, 'GET', path, query)

    @server.tool(
        title='Write to the API',
        annotations=ToolAnnotations(destructive_hint=True, idempotent_hint=False, open_world_hint=False),
        structured_output=False,
    )
    async def api_call(
        ctx: Context,
        method: WriteMethod,
        path: Annotated[str, Field(description='API path, e.g. /v1/training/session.')],
        body: Annotated[Any, Field(description='JSON request body, shaped as `schema_show` describes.')] = None,
        query: Annotated[
            dict[str, str | list[str]] | None, Field(description='Query parameters; lists repeat the key.')
        ] = None,
    ) -> str:
        """Create, update or delete through the Obitrain API; changes the user's data."""
        return await request(ctx, method, path, query, body)

    return server


def build_http_app(base_url: str, allowed_hosts: Sequence[str] = ()) -> Starlette:
    """Stateless streamable-HTTP app at `/mcp` plus a `/healthz` probe.

    `allowed_hosts` enables the Host allowlist for a public hostname; empty keeps the SDK's localhost-only
    DNS-rebinding protection.
    """
    server = build_server(base_url)

    @server.custom_route('/healthz', methods=['GET'], include_in_schema=False)
    async def healthz(_: Request) -> JSONResponse:
        return JSONResponse({'status': 'ok', 'version': __version__})

    security = None
    if allowed_hosts:
        hosts = [h for host in allowed_hosts for h in (host, f'{host}:*')]
        security = TransportSecuritySettings(
            allowed_hosts=hosts, allowed_origins=[f'https://{h}' for h in allowed_hosts]
        )
    return server.streamable_http_app(json_response=True, stateless_http=True, transport_security=security)


def _token(ctx: Context, creds: CredsSource | None) -> str:
    if creds is not None:
        token = creds().access_token
        if not token:
            raise ToolError('not authenticated; run `obi auth login` in a terminal, then retry')
        return token
    scheme, _, token = ((ctx.headers or {}).get('authorization') or '').partition(' ')
    if scheme.lower() != 'bearer' or not token.strip():
        raise ToolError(
            'missing `Authorization: Bearer <token>` header; get a token with `obi auth login` then '
            '`obi auth token`, and add it to this MCP server configuration'
        )
    return token.strip()


def _dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'))
