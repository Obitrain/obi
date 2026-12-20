import re
from collections.abc import Callable, Mapping, Sequence
from typing import Annotated, Any, Literal

import msgspec
import niquests
from msgspec import Meta, Struct

from obitrain import __version__, agent
from obitrain.api.schema import describe_operation, hint_for, search_operations
from obitrain.client import ObiClient, read_response
from obitrain.creds import CredentialStore, Credentials
from obitrain.errors import ObiError
from obitrain.fit_import import NotAuthenticated, import_fit_urls
from obitrain.mcp.asgi import App, asgi_app
from obitrain.mcp.login import LoginFlow
from obitrain.mcp.protocol import Headers, McpServer, ServerInfo, ToolAnnotations, ToolError

INSTRUCTIONS = """\
Obitrain API (training sessions, activities, stats, measurements, social) for the authenticated user.
Workflow: `schema_search` to find an operation, `schema_show` for its parameters and body,
then `api_get` for reads or `api_call` for writes. Failed calls return the status and a `hint`
built from the spec (`obi schema list/show` there means `schema_search`/`schema_show`); fix the
request and retry. Dates are ISO 8601.
"""

# Bearer for stdio; None in HTTP mode, where each request must carry its own token.
CredsSource = Callable[[], Credentials]

_SAFE_PATH = re.compile(r'^/(?!/)[^\s]*$')
FIT_STATUS_PATH = '/v1/third-party/fit/files'
_MAX_SEARCH_RESULTS = 200
_READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)
_LOGIN = ToolAnnotations(destructive_hint=False, idempotent_hint=True, open_world_hint=True)
_WRITE = ToolAnnotations(destructive_hint=True, idempotent_hint=False, open_world_hint=False)
_IMPORT = ToolAnnotations(destructive_hint=False, idempotent_hint=True, open_world_hint=True)
MAX_FIT_LINKS = 10

Query = Annotated[dict[str, str | list[str]] | None, Meta(description='Query parameters; lists repeat the key.')]


class NoArgs(Struct):
    pass


class SearchArgs(Struct, kw_only=True):
    grep: Annotated[
        str | None, Meta(description='Substring matched against paths, summaries, parameters and payload fields.')
    ] = None
    tag: Annotated[str | None, Meta(description='Only operations with this exact tag.')] = None


class ShowArgs(Struct, kw_only=True):
    path: Annotated[str, Meta(description='Path template, concrete path or operation id.')]
    method: Annotated[str | None, Meta(description='HTTP method, when the path has several.')] = None


class GetArgs(Struct, kw_only=True):
    path: Annotated[str, Meta(description='API path, e.g. /v1/training/sessions.')]
    query: Query = None


class ImportFitArgs(Struct, kw_only=True):
    urls: Annotated[
        list[str],
        Meta(
            min_length=1,
            max_length=MAX_FIT_LINKS,
            description='COROS FIT download links (https://s3eu.coros.com/fit/v2/…), at most 10.',
        ),
    ]
    names: Annotated[
        list[str] | None,
        Meta(description='Label per link, same order, e.g. "Morning ride 2026-12-19"; stored as the file name.'),
    ] = None


class FitStatusArgs(Struct, kw_only=True):
    session_ids: Annotated[
        list[str],
        Meta(min_length=1, max_length=50, description='Session ids returned by `import_fit`.'),
    ]


class CallArgs(Struct, kw_only=True):
    method: Annotated[Literal['POST', 'PUT', 'PATCH', 'DELETE'], Meta(description='HTTP method of the change.')]
    path: Annotated[str, Meta(description='API path, e.g. /v1/training/session.')]
    body: Annotated[Any, Meta(description='JSON request body, shaped as `schema_show` describes.')] = None
    query: Query = None


def build_server(base_url: str, creds: CredsSource | None = None, store: CredentialStore | None = None) -> McpServer:
    """MCP server proxying the Obitrain API at `base_url`.

    With `creds` (stdio) calls use the local obi credentials; without it (HTTP) each request must carry
    `Authorization: Bearer <token>`, which is forwarded as is and never stored. With `store` as well, a
    `login` tool links the profile through the device-code flow and saves the token there.
    """
    server = McpServer(ServerInfo('obitrain', 'Obitrain', __version__, 'https://obitrain.github.io/obi/'), INSTRUCTIONS)

    login_flow = LoginFlow(base_url, store, creds) if store is not None and creds is not None else None

    def user_agent(headers: Headers) -> str:
        return agent.user_agent('mcp', agent.agent_slug(headers.get('user-agent')))

    def api_client(headers: Headers) -> ObiClient:
        if login_flow is not None and creds is not None and not creds().access_token:
            if waiting := login_flow.waiting_message():
                raise ToolError(waiting)
            failed = f' (the last login failed: {login_flow.failure_message()})' if login_flow.failure_message() else ''
            raise ToolError(f'not authenticated{failed}; call the `login` tool to link your Obitrain account')
        token = _token(headers, creds)
        return ObiClient(base_url, Credentials(access_token=token, base_url=base_url), user_agent=user_agent(headers))

    async def request(
        headers: Headers,
        method: str,
        path: str,
        query: Mapping[str, str | list[str]] | None = None,
        body: Any = None,
    ) -> str:
        if not _SAFE_PATH.match(path):
            raise ToolError(f'path must be an API path starting with a single "/", got {path!r}')
        try:
            async with api_client(headers) as client:
                resp = await client.request(method, path, params=query, json_body=body)
        except niquests.exceptions.RequestException as exc:
            raise ToolError(f'network error: {exc}') from exc
        status, payload, request_id = read_response(resp)
        if status >= 400:
            error: dict[str, Any] = {'status': status, 'method': method, 'path': path, 'body': payload}
            if status == 401:
                fix = 'call the `login` tool' if login_flow is not None else 'create a new one with `obi auth login`'
                error['hint'] = f'token missing, expired or revoked; {fix}'
            elif status in (404, 405, 422):
                error['hint'] = hint_for(method, path, status)
            if request_id:
                error['request_id'] = request_id
            raise ToolError(_dump(error))
        return _dump(payload)

    @server.tool(NoArgs, title='Current user', annotations=_READ)
    async def whoami(_: NoArgs, headers: Headers) -> str:
        """Profile of the authenticated Obitrain user."""
        return await request(headers, 'GET', '/v1/user')

    @server.tool(SearchArgs, title='Search API operations', annotations=_READ)
    async def schema_search(args: SearchArgs, _: Headers) -> str:
        """Find Obitrain API operations (method, path, summary) in the bundled OpenAPI spec."""
        return _dump(search_operations(tag=args.tag, grep=args.grep)[:_MAX_SEARCH_RESULTS])

    @server.tool(ShowArgs, title='Describe an API operation', annotations=_READ)
    async def schema_show(args: ShowArgs, _: Headers) -> str:
        """Parameters, request body, responses and referenced schemas of one API operation."""
        try:
            return _dump(describe_operation(args.path, args.method))
        except ObiError as exc:
            raise ToolError(str(exc)) from exc

    @server.tool(GetArgs, title='Read from the API', annotations=_READ)
    async def api_get(args: GetArgs, headers: Headers) -> str:
        """GET any Obitrain API path and return the JSON response."""
        return await request(headers, 'GET', args.path, args.query)

    @server.tool(CallArgs, title='Write to the API', annotations=_WRITE)
    async def api_call(args: CallArgs, headers: Headers) -> str:
        """Create, update or delete through the Obitrain API; changes the user's data."""
        return await request(headers, args.method, args.path, args.query, args.body)

    if creds is not None:  # stdio only: the file moves through this machine, never through a hosted server

        @server.tool(ImportFitArgs, title='Import COROS FIT files', annotations=_IMPORT)
        async def import_fit(args: ImportFitArgs, headers: Headers) -> str:
            """Import the user's COROS workouts into Obitrain from FIT links given by the COROS MCP.

            Downloads each link on this computer (only https://s3eu.coros.com/fit/…, checksum-verified), then
            uploads it as a new Obitrain session. Per link: `imported` (session_id), `already_imported`
            (session_id of the existing copy) or `failed` (reason); never retry an `already_imported`.
            COROS rules: export only when the user explicitly asks, only the range they named; never poll,
            schedule or resume later on your own. COROS allows 50 FIT files per user per day and counts a file
            when it hands out the link. Recipe:
            1. List the COROS activities for the range (querySportRecords) and the Obitrain sessions for the same
               dates (api_get /v1/training/sessions with from_date/to_date).
            2. Skip an activity when an Obitrain session whose source is not `healthconnect` starts within
               2 minutes of it; one only from Health Connect still gets imported, Obitrain merges the copies.
            3. Ask COROS for links only for the rest (queryActivityFitFileDownloadUrls, ≤10 per call), then call
               this tool with those links and a name per link.
            4. After a minute, check `fit_status`; report imported, already there, failed and what's left for
               another day. A link is a secret download URL: don't repeat it in your answer.
            """
            try:
                async with api_client(headers) as client:
                    results = await import_fit_urls(client, args.urls, args.names)
            except NotAuthenticated:
                raise ToolError('token missing, expired or revoked; run `obi auth login` in a terminal') from None
            except niquests.exceptions.RequestException as exc:
                raise ToolError(f'network error reaching Obitrain ({type(exc).__name__})') from None
            return _dump(results)

        @server.tool(FitStatusArgs, title='FIT import status', annotations=_READ)
        async def fit_status(args: FitStatusArgs, headers: Headers) -> str:
            """Indexing status of imported FIT files: `indexed_at` once parsed into the session, `error` when it
            could not be (e.g. a multisport file: the raw file is kept, the session stays empty). Both null means
            still waiting; indexing usually takes seconds, at most a few minutes."""
            return await request(headers, 'GET', FIT_STATUS_PATH, {'session_id': args.session_ids})

    if login_flow is not None:

        @server.tool(NoArgs, title='Log in', annotations=_LOGIN)
        async def login(_: NoArgs, headers: Headers) -> str:
            """Link obi to an Obitrain account: returns a URL to open (sign in or sign up) and the code to approve."""
            return await login_flow.start(user_agent(headers))

    return server


def build_http_app(base_url: str, allowed_hosts: Sequence[str] = ()) -> App:
    """Stateless streamable-HTTP app at `/mcp` plus a `/healthz` probe.

    `allowed_hosts` lists the public hostname(s) accepted in `Host`/`Origin`; empty accepts localhost only.
    """
    return asgi_app(build_server(base_url), allowed_hosts)


def _token(headers: Headers, creds: CredsSource | None) -> str:
    if creds is not None:
        token = creds().access_token
        if not token:
            raise ToolError('not authenticated; run `obi auth login` in a terminal, then retry')
        return token
    scheme, _, token = headers.get('authorization', '').partition(' ')
    if scheme.lower() != 'bearer' or not token.strip():
        raise ToolError(
            'missing `Authorization: Bearer <token>` header; get a token with `obi auth login` then '
            '`obi auth token`, and add it to this MCP server configuration'
        )
    return token.strip()


def _dump(value: Any) -> str:
    return msgspec.json.encode(value).decode()
