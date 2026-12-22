import asyncio
import hashlib
import json
import re
import sys
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import nullcontext
from typing import Any
from urllib.parse import parse_qsl

import msgspec
import niquests
import pytest
from padwan_ai.mcp import McpStdio

from obitrain import __version__
from obitrain import client as client_mod
from obitrain.creds import CredentialStore, Credentials
from obitrain.errors import ObiError
from obitrain.fit_import import FitImportError, FitSource, download
from obitrain.mcp.asgi import MAX_BODY, App
from obitrain.mcp.oauth import OAuthConfig, oauth_from_env
from obitrain.mcp.protocol import McpServer
from obitrain.mcp.server import build_http_app, build_server
from obitrain.mcp.stdio import serve_stdio

BASE_URL = 'https://api.test'
HOST = 'mcp.test'
INIT = {'protocolVersion': '2025-11-25', 'capabilities': {}, 'clientInfo': {'name': 't', 'version': '0'}}


def rpc(method: str, params: Mapping[str, Any] | None = None, id: int | None = 1) -> dict[str, Any]:
    msg: dict[str, Any] = {'jsonrpc': '2.0', 'method': method}
    if id is not None:
        msg['id'] = id
    if params is not None:
        msg['params'] = params
    return msg


async def http(
    message: Any = None,
    *,
    headers: Mapping[str, str | None] | None = None,
    method: str = 'POST',
    path: str = '/mcp',
    raw: bytes | None = None,
    allowed_hosts: Sequence[str] = (HOST,),
    app: App | None = None,
) -> tuple[int, Any]:
    """Calls the HTTP app once; returns (status, JSON body or None). A None header value drops that header."""
    status, _, body = await http_full(
        message, headers=headers, method=method, path=path, raw=raw, allowed_hosts=allowed_hosts, app=app
    )
    return status, body


async def http_full(
    message: Any = None,
    *,
    headers: Mapping[str, str | None] | None = None,
    method: str = 'POST',
    path: str = '/mcp',
    raw: bytes | None = None,
    allowed_hosts: Sequence[str] = (HOST,),
    app: App | None = None,
) -> tuple[int, dict[str, str], Any]:
    """`http`, also returning the response headers."""
    base = {'host': HOST, 'accept': 'application/json, text/event-stream', 'content-type': 'application/json'}
    sent = {k: v for k, v in (base | dict(headers or {})).items() if v is not None}
    body = raw if raw is not None else msgspec.json.encode(message)
    scope = {
        'type': 'http',
        'method': method,
        'path': path,
        'headers': [(k.encode(), v.encode()) for k, v in sent.items()],
    }
    replies: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        return {'type': 'http.request', 'body': body, 'more_body': False}

    async def send(event: dict[str, Any]) -> None:
        replies.append(event)

    await (app or build_http_app(BASE_URL, allowed_hosts))(scope, receive, send)
    start, end = replies
    sent_headers = {k.decode(): v.decode() for k, v in start['headers']}
    return start['status'], sent_headers, json.loads(end['body']) if end['body'] else None


async def call_tool(name: str, arguments: Mapping[str, Any], auth: str | None = 'Bearer t') -> dict[str, Any]:
    status, reply = await http(
        rpc('tools/call', {'name': name, 'arguments': arguments}), headers={'authorization': auth}
    )
    assert status == 200
    return reply['result']


async def stdio(server: McpServer, *messages: Mapping[str, Any] | bytes) -> list[dict[str, Any]]:
    """Runs the stdio loop over `messages`; returns the replies in completion order."""
    out: list[bytes] = []

    async def lines() -> AsyncIterator[bytes]:
        for m in messages:
            yield m if isinstance(m, bytes) else msgspec.json.encode(m) + b'\n'

    await serve_stdio(server, lines(), out.append)
    return [json.loads(line) for line in out]


def text(result: Mapping[str, Any]) -> str:
    return result['content'][0]['text']


@pytest.mark.parametrize(
    'version', [pytest.param('2025-11-25', id='version-header'), pytest.param(None, id='no-version-header')]
)
async def test_http_forwards_caller_bearer(stub, version):
    stub.add('GET', '/v1/user', json_body={'id': 7})
    status, reply = await http(
        rpc('tools/call', {'name': 'whoami'}),
        headers={'authorization': 'Bearer user-tok', 'mcp-protocol-version': version},
    )
    assert (status, reply['result']['isError']) == (200, False)
    assert json.loads(text(reply['result'])) == {'id': 7}
    assert stub.requests[0].headers['Authorization'] == 'Bearer user-tok'


@pytest.mark.parametrize(
    ('client_ua', 'expected'),
    [
        pytest.param('claude-code/2.1.345 (darwin)', f'obi/{__version__} (mcp; agent=claude-code)', id='agent'),
        pytest.param(None, f'obi/{__version__} (mcp)', id='no-user-agent'),
    ],
)
async def test_http_names_the_mcp_client(stub, client_ua, expected):
    stub.add('GET', '/v1/user', json_body={})
    await http(rpc('tools/call', {'name': 'whoami'}), headers={'authorization': 'Bearer t', 'user-agent': client_ua})
    assert stub.requests[0].headers['User-Agent'] == expected


async def test_stdio_names_the_client_from_initialize(stub):
    stub.add('GET', '/v1/user', json_body={})
    server = build_server(BASE_URL, lambda: Credentials(access_token='tok'))
    init = INIT | {'clientInfo': {'name': 'codex-mcp-client', 'version': '1'}}
    await stdio(server, rpc('initialize', init, id=1), rpc('tools/call', {'name': 'whoami', 'arguments': {}}, id=2))
    assert stub.requests[0].headers['User-Agent'] == f'obi/{__version__} (mcp; agent=codex)'


@pytest.mark.parametrize(
    'auth',
    [
        pytest.param(None, id='no-header'),
        pytest.param('Basic abc', id='wrong-scheme'),
        pytest.param('Bearer  ', id='empty-token'),
    ],
)
async def test_http_requires_caller_token_and_ignores_host_creds(stub, store, monkeypatch, auth):
    monkeypatch.setenv('OBI_TOKEN', 'operator-tok')
    store.save(Credentials(access_token='operator-stored', base_url=BASE_URL))
    result = await call_tool('api_get', {'path': '/v1/user'}, auth)
    assert result['isError'] is True
    assert 'Authorization: Bearer' in text(result)
    assert stub.requests == []


@pytest.mark.parametrize(
    'path',
    [
        pytest.param('https://evil.test/x', id='absolute-url'),
        pytest.param('//evil.test/x', id='protocol-relative'),
        pytest.param('v1/user', id='no-leading-slash'),
    ],
)
async def test_rejects_paths_leaving_the_api(stub, path):
    assert (await call_tool('api_get', {'path': path}))['isError'] is True
    assert stub.requests == []


@pytest.mark.parametrize(
    'status, expected',
    [
        pytest.param(401, 'obi auth login', id='unauthorized'),
        pytest.param(422, 'required params: range_type', id='validation-hint'),
    ],
)
async def test_api_errors_carry_status_and_hint(stub, status, expected):
    stub.add(
        'GET', '/v1/stats/activity/weekly', status=status, json_body={'detail': 'x'}, headers={'x-request-id': 'r1'}
    )
    result = await call_tool('api_get', {'path': '/v1/stats/activity/weekly'})
    assert result['isError'] is True
    error = json.loads(text(result))
    assert (error['status'], error['request_id']) == (status, 'r1')
    assert expected in error['hint']


async def test_api_call_sends_method_query_and_json_body(stub):
    stub.add('PATCH', '/v1/user', json_body={'lang': 'fr'})
    args = {'method': 'PATCH', 'path': '/v1/user', 'body': {'lang': 'fr'}, 'query': {'a': ['1', '2']}}
    assert (await call_tool('api_call', args))['isError'] is False
    sent = stub.requests[0]
    assert sent.method == 'PATCH'
    assert json.loads(sent.body or b'') == {'lang': 'fr'}
    assert sent.url.endswith('/v1/user?a=1&a=2')


async def test_tools_list_hints_and_flat_schemas():
    [reply] = await stdio(build_server(BASE_URL), rpc('tools/list'))
    tools = {t['name']: t for t in reply['result']['tools']}
    assert list(tools) == ['whoami', 'schema_search', 'schema_show', 'api_get', 'api_call']
    assert tools['api_get']['annotations'] == {'readOnlyHint': True, 'openWorldHint': False}
    assert tools['api_call']['annotations'] == {
        'destructiveHint': True,
        'idempotentHint': False,
        'openWorldHint': False,
    }
    assert all(t['inputSchema']['type'] == 'object' and '$ref' not in json.dumps(t) for t in tools.values())
    assert tools['api_call']['inputSchema']['required'] == ['method', 'path']
    # registry scorers check that every argument is described
    assert all(a.get('description') for t in tools.values() for a in t['inputSchema'].get('properties', {}).values())


@pytest.mark.parametrize(
    'token, is_error',
    [pytest.param('local-tok', False, id='logged-in'), pytest.param(None, True, id='logged-out')],
)
async def test_stdio_uses_local_creds(stub, token, is_error):
    stub.add('GET', '/v1/user', json_body={'id': 1})
    server = build_server(BASE_URL, lambda: Credentials(access_token=token))
    [reply] = await stdio(server, rpc('tools/call', {'name': 'whoami', 'arguments': {}}))
    assert reply['result']['isError'] is is_error
    if token:
        assert stub.requests[0].headers['Authorization'] == f'Bearer {token}'
    else:
        assert 'obi auth login' in text(reply['result'])


@pytest.mark.parametrize(
    'message, check',
    [
        pytest.param(rpc('initialize', INIT), lambda r: r['result']['protocolVersion'] == '2025-11-25', id='init'),
        pytest.param(
            rpc('initialize', INIT | {'protocolVersion': '2025-03-26'}),
            lambda r: r['result']['protocolVersion'] == '2025-03-26',
            id='init-older-version',
        ),
        pytest.param(
            rpc('initialize', INIT | {'protocolVersion': '2099-01-01'}),
            lambda r: r['result']['protocolVersion'] == '2025-11-25',
            id='init-unknown-version-gets-latest',
        ),
        pytest.param(rpc('initialize', {}), lambda r: r['error']['code'] == -32602, id='init-without-version'),
        pytest.param(rpc('ping'), lambda r: r['result'] == {}, id='ping'),
        pytest.param(rpc('resources/list'), lambda r: r['error']['code'] == -32601, id='unknown-method'),
        pytest.param(rpc('tools/call', {}), lambda r: r['error']['code'] == -32602, id='call-without-name'),
        pytest.param(rpc('tools/call', {'name': 'nope'}), lambda r: r['error']['code'] == -32602, id='unknown-tool'),
        pytest.param(
            rpc('tools/call', {'name': 'api_get', 'arguments': {'path': 5}}),
            lambda r: r['result']['isError'] and 'Expected `str`' in text(r['result']),
            id='bad-arguments-are-tool-errors',
        ),
        pytest.param(
            rpc('tools/call', {'name': 'schema_show', 'arguments': {'path': '/v1/stats/activity/weekly'}}),
            lambda r: json.loads(text(r['result']))['path'] == '/v1/stats/activity/{range_type}',
            id='schema-show-concrete-path',
        ),
        pytest.param(
            rpc('tools/call', {'name': 'schema_show', 'arguments': {'path': '/v1/nope'}}),
            lambda r: r['result']['isError'],
            id='schema-show-unknown',
        ),
        pytest.param(
            {'jsonrpc': '1.0', 'id': 4, 'method': 'ping'}, lambda r: r['error']['code'] == -32600, id='bad-jsonrpc'
        ),
        pytest.param(b'{not json\n', lambda r: (r['id'], r['error']['code']) == (None, -32700), id='parse-error'),
    ],
)
async def test_rpc_replies(message, check: Callable[[dict[str, Any]], bool]):
    [reply] = await stdio(build_server(BASE_URL), message)
    assert check(reply)


async def test_stdio_answers_requests_only():
    replies = await stdio(
        build_server(BASE_URL),
        rpc('initialize', INIT, id=1),
        rpc('notifications/initialized', id=None),
        b'\n',
        {'jsonrpc': '2.0', 'id': 9, 'result': {}},
        rpc('ping', id=2),
    )
    assert sorted(r['id'] for r in replies) == [1, 2]


@pytest.mark.parametrize(
    'kwargs, status',
    [
        pytest.param({}, 200, id='ok'),
        pytest.param({'message': rpc('notifications/initialized', id=None)}, 202, id='notification'),
        pytest.param({'message': {'jsonrpc': '2.0', 'id': 1, 'result': {}}}, 202, id='client-response'),
        pytest.param({'headers': {'host': f'{HOST}:8443', 'origin': f'https://{HOST}'}}, 200, id='allowed-origin'),
        pytest.param({'headers': {'accept': '*/*'}}, 200, id='wildcard-accept'),
        pytest.param(
            {'message': rpc('initialize', INIT), 'headers': {'mcp-protocol-version': '2026-07-28'}},
            200,
            id='initialize-ignores-version-header',
        ),
        pytest.param({'allowed_hosts': (), 'headers': {'host': 'localhost:8000'}}, 200, id='localhost-by-default'),
        pytest.param({'allowed_hosts': ()}, 421, id='public-host-rejected-by-default'),
        pytest.param({'headers': {'host': 'evil.test'}}, 421, id='bad-host'),
        pytest.param({'headers': {'host': None}}, 421, id='no-host'),
        pytest.param({'headers': {'origin': 'https://evil.test'}}, 403, id='bad-origin'),
        pytest.param({'method': 'GET'}, 405, id='get'),
        pytest.param({'method': 'DELETE'}, 405, id='delete'),
        pytest.param({'headers': {'accept': 'text/event-stream'}}, 406, id='no-json-accept'),
        pytest.param({'headers': {'content-type': 'text/plain'}}, 415, id='bad-content-type'),
        pytest.param({'raw': b' ' * (MAX_BODY + 1)}, 413, id='oversized-body'),
        pytest.param({'headers': {'content-length': str(MAX_BODY + 1)}}, 413, id='oversized-content-length'),
        pytest.param({'headers': {'mcp-protocol-version': '2026-07-28'}}, 400, id='unsupported-version'),
        pytest.param({'raw': b'{'}, 400, id='parse-error'),
        pytest.param({'raw': b'[]'}, 400, id='batch'),
        pytest.param({'path': '/other'}, 404, id='unknown-path'),
        pytest.param({'method': 'GET', 'path': '/healthz', 'headers': {'host': '10.0.0.5:8000'}}, 200, id='healthz'),
        pytest.param(
            {'method': 'GET', 'path': '/.well-known/oauth-protected-resource/mcp'}, 404, id='no-metadata-without-oauth'
        ),
    ],
)
async def test_http_status(kwargs, status):
    assert (await http(**{'message': rpc('ping')} | kwargs))[0] == status


async def test_padwan_stdio_round_trip(cfg_dir):
    client = McpStdio(sys.executable, ['-m', 'obitrain', 'mcp'])
    async with client:
        process = client._process  # private: to check the exit code after EOF
        assert [t.name for t in client.tools] == [
            'whoami',
            'schema_search',
            'schema_show',
            'api_get',
            'api_call',
            'import_fit',
            'fit_status',
            'login',
        ]
        result = await client.tools[1].handler({'grep': '/v1/user'})
    assert result['isError'] is False
    assert any(op['path'] == '/v1/user' for op in json.loads(text(result)))
    assert process is not None and process.returncode == 0


DEVICE_INIT = {'device_code': 'dc-secret', 'user_code': 'BCDF-2345', 'expires_in': 600, 'interval': 5}
WEB_URL = 'https://app.obitrain.com/link-device?code=BCDF-2345'
PENDING = {'error_code': 'authorization_pending', 'reason': 'Authorization pending'}
TOKEN_OK = {'token': 'obt_new', 'description': 'obi MCP on host', 'created_at': '2026-01-01T00:00:00Z'}


@pytest.fixture
def login_server(stub, store, monkeypatch) -> McpServer:
    """Stdio server with a credential store; polling sleeps only yield to the event loop."""
    real_sleep = asyncio.sleep

    async def _yield(_delay):
        await real_sleep(0)

    monkeypatch.setattr(asyncio, 'sleep', _yield)
    return build_server(BASE_URL, store.load, store)


async def call_login(server: McpServer, name: str = 'login') -> dict[str, Any]:
    [reply] = await stdio(server, rpc('tools/call', {'name': name, 'arguments': {}}))
    return reply['result']


async def wait_for(condition: Callable[[], bool]) -> None:
    for _ in range(100):
        if condition():
            return
        await asyncio.sleep(0)
    raise AssertionError('condition not met')


@pytest.mark.parametrize(
    'init, link',
    [
        pytest.param(DEVICE_INIT | {'verification_uri_complete': WEB_URL}, WEB_URL, id='web-link'),
        pytest.param(DEVICE_INIT, 'obitrain://link-device?code=BCDF-2345', id='old-api-deep-link'),
    ],
)
async def test_login_tool_links_the_profile(stub, store: CredentialStore, login_server, init, link):
    stub.add('POST', '/v2/user/device/code', json_body=init)
    stub.add('POST', '/v2/user/device/token', status=400, json_body=PENDING)
    stub.add('POST', '/v2/user/device/token', json_body=TOKEN_OK)
    stub.add('GET', '/v1/user', json_body={'id': 1})

    result = await call_login(login_server)
    assert result['isError'] is False
    assert link in text(result) and 'BCDF-2345' in text(result)
    assert json.loads(stub.calls('POST', '/v2/user/device/code')[0].body)['description'].startswith('obi MCP on ')

    await wait_for(lambda: store.load().access_token == 'obt_new')
    assert store.load().base_url == BASE_URL
    assert (await call_login(login_server, 'whoami'))['isError'] is False
    assert stub.calls('GET', '/v1/user')[0].headers['Authorization'] == 'Bearer obt_new'


@pytest.mark.parametrize('together', [pytest.param(False, id='one-after-the-other'), pytest.param(True, id='at-once')])
async def test_pending_login_is_reused_and_blocks_other_tools(stub, login_server, together):
    stub.add('POST', '/v2/user/device/code', json_body=DEVICE_INIT | {'verification_uri_complete': WEB_URL})
    stub.add('POST', '/v2/user/device/token', status=400, json_body=PENDING)

    if together:
        first, second = await asyncio.gather(call_login(login_server), call_login(login_server))
    else:
        first = await call_login(login_server)
        second = await call_login(login_server)
    blocked = await call_login(login_server, 'whoami')

    assert text(first) == text(second)
    assert len(stub.calls('POST', '/v2/user/device/code')) == 1
    assert blocked['isError'] is True
    assert text(blocked) == f'not linked yet: open {WEB_URL} and approve code BCDF-2345'
    assert stub.calls('GET', '/v1/user') == []


async def test_denied_login_is_reported_then_can_be_retried(stub, store, login_server):
    stub.add('POST', '/v2/user/device/code', json_body=DEVICE_INIT)
    stub.add('POST', '/v2/user/device/token', status=400, json_body={'error_code': 'access_denied', 'reason': 'x'})

    await call_login(login_server)
    for _ in range(20):
        await asyncio.sleep(0)  # let the background poll fail
    failed = await call_login(login_server, 'whoami')

    assert failed['isError'] is True
    assert 'denied' in text(failed) and '`login`' in text(failed)
    assert store.load().access_token is None
    await call_login(login_server)
    assert len(stub.calls('POST', '/v2/user/device/code')) == 2


@pytest.mark.parametrize(
    'user_status, expected',
    [
        pytest.param(200, 'already logged in', id='working-token'),
        pytest.param(401, 'approve code BCDF-2345', id='revoked-token-logs-in-again'),
    ],
)
async def test_login_with_a_stored_token(stub, store, login_server, user_status, expected):
    store.save(Credentials(access_token='tok', base_url=BASE_URL))
    stub.add('GET', '/v1/user', status=user_status, json_body={})
    stub.add('POST', '/v2/user/device/code', json_body=DEVICE_INIT)
    stub.add('POST', '/v2/user/device/token', status=400, json_body=PENDING)

    result = await call_login(login_server)

    assert result['isError'] is False
    assert expected in text(result)
    assert len(stub.calls('POST', '/v2/user/device/code')) == (user_status == 401)


# OAuth

OAUTH = OAuthConfig(
    resource=f'https://{HOST}/mcp',
    auth_server='https://auth.test',
    client_id='obi-mcp',
    client_secret='s3cret',
    token_url='https://auth.test/oauth/token',
)
CHALLENGE = f'Bearer resource_metadata="https://{HOST}/.well-known/oauth-protected-resource/mcp", '


def oauth_app(**changes: Any) -> App:
    return build_http_app(BASE_URL, (HOST,), OAuthConfig(**vars(OAUTH) | changes))


def exchanged(token: str = 'api-jwt', scope: str = 'read write', expires_in: int = 300) -> dict[str, Any]:
    return {'access_token': token, 'token_type': 'Bearer', 'expires_in': expires_in, 'scope': scope}


@pytest.mark.parametrize('path', ['/.well-known/oauth-protected-resource', '/.well-known/oauth-protected-resource/mcp'])
async def test_oauth_serves_resource_metadata(path):
    status, headers, body = await http_full(method='GET', path=path, headers={'host': '10.0.0.5'}, app=oauth_app())
    assert (status, headers['access-control-allow-origin']) == (200, '*')
    assert body == {
        'resource': f'https://{HOST}/mcp',
        'authorization_servers': ['https://auth.test'],
        'scopes_supported': ['read', 'write'],
        'bearer_methods_supported': ['header'],
        'resource_name': 'Obitrain',
        'resource_documentation': 'https://obitrain.github.io/obi/',
    }


@pytest.mark.parametrize(
    ('auth', 'exchange', 'changes', 'status', 'challenge'),
    [
        pytest.param(None, None, {}, 401, 'scope="read write"', id='no-token'),
        pytest.param('Basic abc', None, {}, 401, 'scope="read write"', id='wrong-scheme'),
        pytest.param('Bearer app-jwt', None, {}, 401, 'error="invalid_token", scope="read write"', id='unknown-token'),
        pytest.param(
            'Bearer obt_x',
            None,
            {'allow_api_tokens': False},
            401,
            'error="invalid_token", scope="read write"',
            id='api-token-after-grace',
        ),
        pytest.param(
            'Bearer obm_x',
            (400, {'error': 'invalid_request'}),
            {},
            401,
            'error="invalid_token", scope="read write"',
            id='expired-access-token',
        ),
        pytest.param(
            'Bearer obm_x',
            (400, {'error': 'invalid_grant'}),
            {},
            401,
            'error="invalid_token", scope="read write"',
            id='revoked-grant',
        ),
        pytest.param('Bearer obm_x', (401, {'error': 'invalid_client'}), {}, 502, None, id='bad-server-secret'),
        pytest.param('Bearer obm_x', (200, {'token_type': 'Bearer'}), {}, 502, None, id='no-access-token'),
    ],
)
async def test_oauth_refuses_without_calling_the_api(stub, auth, exchange, changes, status, challenge):
    if exchange:
        stub.add('POST', '/oauth/token', status=exchange[0], json_body=exchange[1])
    got, headers, body = await http_full(
        rpc('tools/call', {'name': 'whoami', 'arguments': {}}),
        headers={'authorization': auth},
        app=oauth_app(**changes),
    )
    assert (got, headers.get('www-authenticate')) == (status, challenge and CHALLENGE + challenge)
    assert body['error']['message']
    assert stub.calls('GET', '/v1/user') == []


@pytest.mark.parametrize(
    ('token', 'expires_in', 'later', 'exchanges', 'forwarded'),
    [
        pytest.param('obm_a', 300, 290, 1, 'Bearer api-jwt', id='exchanged-then-cached'),
        pytest.param('obm_a', 300, 296, 2, 'Bearer api-jwt', id='cache-expires-with-the-token'),
        pytest.param('obm_a', 5, 0, 2, 'Bearer api-jwt', id='about-to-expire-not-cached'),
        pytest.param('obt_a', None, 0, 0, 'Bearer obt_a', id='api-token-in-grace'),
    ],
)
async def test_oauth_forwards_an_api_token_never_the_callers(
    stub, monkeypatch, token, expires_in, later, exchanges, forwarded
):
    stub.add('POST', '/oauth/token', json_body=exchanged(expires_in=expires_in or 0))
    stub.add('GET', '/v1/user', json_body={'id': 7})
    app = oauth_app()
    for now in (1000.0, 1000.0 + later):
        monkeypatch.setattr('obitrain.mcp.oauth.monotonic', lambda now=now: now)
        status, reply = await http(
            rpc('tools/call', {'name': 'whoami', 'arguments': {}}),
            headers={'authorization': f'Bearer {token}'},
            app=app,
        )
        assert (status, reply['result']['isError']) == (200, False)
    calls = stub.calls('POST', '/oauth/token')
    assert len(calls) == exchanges
    assert [r.headers['Authorization'] for r in stub.calls('GET', '/v1/user')] == [forwarded, forwarded]
    if calls:
        assert calls[0].headers['Authorization'] == 'Basic b2JpLW1jcDpzM2NyZXQ='
        body = calls[0].body
        assert dict(parse_qsl(body.decode() if isinstance(body, bytes) else str(body))) == {
            'grant_type': 'urn:ietf:params:oauth:grant-type:token-exchange',
            'subject_token': token,
            'subject_token_type': 'urn:ietf:params:oauth:token-type:access_token',
        }


@pytest.mark.parametrize(
    ('scope', 'tool', 'arguments', 'status'),
    [
        pytest.param('read', 'api_get', {'path': '/v1/user'}, 200, id='read-reads'),
        pytest.param('read', 'api_call', {'method': 'POST', 'path': '/v1/x'}, 403, id='read-cannot-write'),
        pytest.param('write', 'api_call', {'method': 'POST', 'path': '/v1/x'}, 200, id='write-writes'),
        pytest.param('write', 'api_get', {'path': '/v1/user'}, 200, id='write-includes-read'),
    ],
)
async def test_oauth_checks_the_scope(stub, scope, tool, arguments, status):
    stub.add('POST', '/oauth/token', json_body=exchanged(scope=scope))
    stub.add('GET', '/v1/user', json_body={})
    stub.add('POST', '/v1/x', json_body={})
    got, headers, _ = await http_full(
        rpc('tools/call', {'name': tool, 'arguments': arguments}),
        headers={'authorization': 'Bearer obm_a'},
        app=oauth_app(),
    )
    assert got == status
    if status == 403:
        assert headers['www-authenticate'] == CHALLENGE + 'error="insufficient_scope", scope="read write"'
        assert stub.calls('POST', '/v1/x') == []


@pytest.mark.parametrize(
    ('env', 'expected'),
    [
        pytest.param({}, None, id='off'),
        pytest.param(
            {
                'OBI_MCP_AUTH_SERVER': 'https://auth.test/',
                'OBI_MCP_RESOURCE': f'https://{HOST}/mcp',
                'OBI_MCP_CLIENT_SECRET': 's3cret',
            },
            OAUTH,
            id='defaults',
        ),
        pytest.param(
            {
                'OBI_MCP_AUTH_SERVER': 'https://auth.test',
                'OBI_MCP_RESOURCE': f'https://{HOST}/mcp',
                'OBI_MCP_CLIENT_SECRET': 's3cret',
                'OBI_MCP_CLIENT_ID': 'other',
                'OBI_MCP_TOKEN_URL': 'http://api.internal/oauth/token',
                'OBI_MCP_ACCEPT_API_TOKENS': 'false',
            },
            OAuthConfig(
                resource=f'https://{HOST}/mcp',
                auth_server='https://auth.test',
                client_id='other',
                client_secret='s3cret',
                token_url='http://api.internal/oauth/token',
                allow_api_tokens=False,
            ),
            id='overrides',
        ),
        pytest.param(
            {'OBI_MCP_AUTH_SERVER': 'https://auth.test', 'OBI_MCP_RESOURCE': f'https://{HOST}/mcp'},
            'OBI_MCP_CLIENT_SECRET must',
            id='no-secret',
        ),
        pytest.param({'OBI_MCP_AUTH_SERVER': 'https://auth.test'}, 'OBI_MCP_RESOURCE and', id='nothing-else'),
    ],
)
def test_oauth_from_env(env, expected):
    with pytest.raises(ObiError, match=expected) if isinstance(expected, str) else nullcontext():
        assert oauth_from_env(env) == expected


# Import FIT

FIT = bytes([14, 0x10, 0, 0, 10, 0, 0, 0]) + b'.FIT' + b'\x00\x00' + b'ride data'
MD5 = hashlib.md5(FIT).hexdigest()
FIT_PATH = f'/fit/v2/123/456789_{MD5[-10:]}.fit'
FIT_URL = f'https://s3eu.coros.com{FIT_PATH}'
UPLOAD = '/v1/third-party/fit/upload'
SESSION = '0199e7a2-0000-7000-8000-000000000001'


async def import_fit(arguments: dict[str, Any], token: str | None = 'tok') -> tuple[bool, Any]:
    server = build_server(BASE_URL, lambda: Credentials(access_token=token))
    [reply] = await stdio(server, rpc('tools/call', {'name': 'import_fit', 'arguments': arguments}))
    result = reply['result']
    return result['isError'], text(result) if result['isError'] else json.loads(text(result))


@pytest.mark.parametrize(
    'download, upload, expected',
    [
        pytest.param(
            {'content': FIT, 'headers': {'ETag': f'"{MD5}"'}},
            {'status': 201, 'json_body': {'status': 'Session created', 'session_id': SESSION}},
            {'status': 'imported', 'session_id': SESSION},
            id='imported',
        ),
        pytest.param(
            {'content': FIT},
            {'status': 201, 'json_body': {'session_id': SESSION}},
            {'status': 'imported', 'session_id': SESSION},
            id='no-etag-name-checksum-enough',
        ),
        pytest.param(
            {'content': FIT, 'headers': {'ETag': f'"{MD5}"'}},
            {'status': 409, 'json_body': {'reason': 'Fit file already exists', 'session_id': SESSION}},
            {'status': 'already_imported', 'session_id': SESSION},
            id='already-imported',
        ),
        pytest.param(
            {'content': FIT},
            {'status': 422, 'json_body': {'reason': 'The file uploaded was not a valid fit file'}},
            {'status': 'failed', 'reason': 'Obitrain answered HTTP 422: The file uploaded was not a valid fit file'},
            id='rejected-by-obitrain',
        ),
        pytest.param(
            {'content': FIT[:-3], 'headers': {'ETag': f'"{MD5}"'}},
            None,
            {'status': 'failed', 'reason': 'download incomplete or altered: checksum mismatch, retry later'},
            id='truncated-checksum-mismatch',
        ),
        pytest.param(
            {'content': FIT, 'headers': {'Content-Length': str(len(FIT) + 10)}},
            None,
            {'status': 'failed', 'reason': 'download incomplete: size differs from what COROS announced, retry later'},
            id='truncated-shorter-than-announced',
        ),
        pytest.param(
            {'content': FIT, 'headers': {'Content-Length': str(200 * 1024 * 1024)}},
            None,
            {'status': 'failed', 'reason': 'file larger than 100 MB'},
            id='too-large',
        ),
        pytest.param(
            {'status': 302, 'headers': {'Location': 'http://169.254.169.254/'}},
            None,
            {'status': 'failed', 'reason': 'COROS answered with a redirect, which is refused'},
            id='redirect-refused',
        ),
        pytest.param(
            {'status': 403, 'text': '<Error>AccessDenied</Error>'},
            None,
            {'status': 'failed', 'reason': 'COROS answered HTTP 403 (an expired or already used link?)'},
            id='coros-error',
        ),
    ],
)
async def test_import_fit(stub, download, upload, expected):
    stub.add('GET', FIT_PATH, **download)
    if upload:
        stub.add('POST', UPLOAD, **upload)

    is_error, results = await import_fit({'urls': [FIT_URL], 'names': ['Morning ride']})

    assert not is_error
    assert results == [{'index': 0, 'name': 'Morning ride', **expected}]
    [fetch] = stub.calls('GET', FIT_PATH)
    assert 'Authorization' not in fetch.headers
    sent = stub.calls('POST', UPLOAD)
    assert len(sent) == (1 if upload else 0)
    if sent:
        body = sent[0].body if isinstance(sent[0].body, bytes) else b''
        assert sent[0].headers['Authorization'] == 'Bearer tok'
        assert sent[0].headers['Content-Type'].startswith('multipart/form-data')
        assert b'name="source"\r\n\r\nupload' in body and b'name="name"\r\n\r\nMorning ride' in body
        assert FIT in body


@pytest.mark.parametrize(
    'url',
    [
        pytest.param(FIT_URL.replace('s3eu.coros.com', 'evil.test'), id='other-host'),
        pytest.param(FIT_URL.replace('https://', 'http://'), id='plain-http'),
        pytest.param(f'{FIT_URL}?x=1', id='query-string'),
        pytest.param(f'{FIT_URL}\n', id='trailing-newline'),
        pytest.param(FIT_URL.replace('/fit/v2/123/', '/fit/v2/123/../../'), id='path-traversal'),
        pytest.param(FIT_URL.replace(f'456789_{MD5[-10:]}.fit', 'ride.gpx'), id='not-fit-name'),
    ],
)
async def test_import_fit_rejects_other_links(stub, url):
    is_error, results = await import_fit({'urls': [url]})

    assert not is_error
    assert results == [{'index': 0, 'name': 'link 1', 'status': 'failed', 'reason': results[0]['reason']}]
    assert 'COROS FIT link' in results[0]['reason'] and url not in json.dumps(results)
    assert stub.requests == []


async def test_import_fit_description_carries_the_coros_rules():
    [reply] = await stdio(build_server(BASE_URL, lambda: Credentials(access_token='tok')), rpc('tools/list'))
    [tool] = [t for t in reply['result']['tools'] if t['name'] == 'import_fit']

    assert 'already_imported' in tool['description']
    assert 'export only when the user explicitly asks' in tool['description']


@pytest.mark.parametrize(
    'headers, expectation',
    [
        pytest.param({'ETag': f'"{MD5}"'}, nullcontext(), id='etag-checked'),
        pytest.param({}, pytest.raises(FitImportError, match='no checksum from Acme'), id='nothing-to-check'),
    ],
)
async def test_download_from_a_source_without_name_checksum(stub, headers, expectation):
    source = FitSource(
        name='Acme',
        storage='https://fit.acme.test',
        link=re.compile(r'https://fit\.acme\.test/(?P<file>\w+\.fit)'),
        link_format='https://fit.acme.test/….fit',
    )
    stub.add('GET', '/ride.fit', content=FIT, headers=headers)

    async with client_mod.new_session(source.storage) as session:
        with expectation:
            assert await download(session, source, 'https://fit.acme.test/ride.fit') == FIT


async def test_import_fit_keeps_going_after_a_failed_link(stub, monkeypatch):
    stub.add('GET', FIT_PATH, content=FIT)
    stub.add('POST', UPLOAD, status=201, json_body={'session_id': SESSION})
    real_send, sent = stub.send, []

    async def flaky_send(request, *args, **kwargs):
        if request.method == 'POST' and not sent:
            sent.append(request)
            raise niquests.exceptions.ConnectionError('reset')
        return await real_send(request, *args, **kwargs)

    monkeypatch.setattr(stub, 'send', flaky_send)

    _, results = await import_fit({'urls': ['https://evil.test/a.fit', FIT_URL, FIT_URL]})

    assert [(r['index'], r['status']) for r in results] == [(0, 'failed'), (1, 'failed'), (2, 'imported')]
    assert results[1]['reason'] == 'could not reach Obitrain (ConnectionError), retry'


@pytest.mark.parametrize(
    'token, upload_status, expected',
    [
        pytest.param(None, None, 'obi auth login', id='logged-out'),
        pytest.param('tok', 401, 'token missing, expired or revoked', id='token-revoked'),
    ],
)
async def test_import_fit_needs_a_valid_login(stub, token, upload_status, expected):
    stub.add('GET', FIT_PATH, content=FIT)
    if upload_status:
        stub.add('POST', UPLOAD, status=upload_status, json_body={'detail': 'Not authenticated'})

    is_error, message = await import_fit({'urls': [FIT_URL]}, token=token)

    assert is_error and expected in message


@pytest.mark.parametrize(
    'urls',
    [pytest.param([], id='none'), pytest.param([FIT_URL] * 11, id='more-than-10')],
)
async def test_import_fit_link_count(stub, urls):
    is_error, _ = await import_fit({'urls': urls})

    assert is_error and stub.requests == []


async def test_fit_status_forwards_session_ids(stub):
    rows = [{'session_id': SESSION, 'indexed_at': None, 'error': None}]
    stub.add('GET', '/v1/third-party/fit/files', json_body=rows)
    server = build_server(BASE_URL, lambda: Credentials(access_token='tok'))

    [reply] = await stdio(
        server, rpc('tools/call', {'name': 'fit_status', 'arguments': {'session_ids': [SESSION, SESSION[:-1] + '2']}})
    )

    assert json.loads(text(reply['result'])) == rows
    [sent] = stub.calls('GET', '/v1/third-party/fit/files')
    assert (sent.url or '').count('session_id=') == 2
