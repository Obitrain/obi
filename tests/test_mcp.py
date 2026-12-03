import json
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

import httpx2
import pytest
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import CallToolResult, TextContent, ToolAnnotations

from obitrain.creds import Credentials
from obitrain.mcp.server import build_http_app, build_server

BASE_URL = 'https://api.test'
HOST = 'mcp.test'


@asynccontextmanager
async def http_client(headers: dict[str, str] | None = None, mode: str = 'auto') -> AsyncGenerator[Client]:
    app = build_http_app(BASE_URL, [HOST])
    async with (
        app.router.lifespan_context(app),
        httpx2.ASGITransport(app) as transport,
        httpx2.AsyncClient(transport=transport, headers=headers) as http,
        Client(streamable_http_client(f'http://{HOST}/mcp', http_client=http), mode=mode) as client,  # type: ignore[arg-type]
    ):
        yield client


def text(result: CallToolResult) -> str:
    content = result.content[0]
    assert isinstance(content, TextContent)
    return content.text


@pytest.mark.parametrize('mode', [pytest.param('auto', id='modern'), pytest.param('legacy', id='legacy')])
async def test_http_forwards_caller_bearer(stub, mode):
    stub.add('GET', '/v1/user', json_body={'id': 7})
    async with http_client({'Authorization': 'Bearer user-tok'}, mode) as client:
        result = await client.call_tool('whoami', {})
    assert not result.is_error
    assert json.loads(text(result)) == {'id': 7}
    assert stub.requests[0].headers['Authorization'] == 'Bearer user-tok'


@pytest.mark.parametrize(
    'headers',
    [
        pytest.param(None, id='no-header'),
        pytest.param({'Authorization': 'Basic abc'}, id='wrong-scheme'),
        pytest.param({'Authorization': 'Bearer  '}, id='empty-token'),
    ],
)
async def test_http_requires_caller_token_and_ignores_host_creds(stub, store, monkeypatch, headers):
    monkeypatch.setenv('OBI_TOKEN', 'operator-tok')
    store.save(Credentials(access_token='operator-stored', base_url=BASE_URL))
    async with http_client(headers) as client:
        result = await client.call_tool('api_get', {'path': '/v1/user'})
    assert result.is_error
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
    async with http_client({'Authorization': 'Bearer t'}) as client:
        result = await client.call_tool('api_get', {'path': path})
    assert result.is_error
    assert stub.requests == []


@pytest.mark.parametrize(
    'status, expected',
    [
        pytest.param(401, 'obi auth login', id='unauthorized'),
        pytest.param(422, 'required params: range_type', id='validation-hint'),
    ],
)
async def test_api_errors_carry_status_and_hint(stub, status, expected):
    stub.add('GET', '/v1/stats/activity/weekly', status=status, json_body={'detail': 'x'})
    async with http_client({'Authorization': 'Bearer t'}) as client:
        result = await client.call_tool('api_get', {'path': '/v1/stats/activity/weekly'})
    assert result.is_error
    error = json.loads(text(result).partition(': ')[2])  # SDK prefixes 'Error executing tool <name>: '
    assert error['status'] == status
    assert expected in error['hint']


async def test_api_call_sends_method_query_and_json_body(stub):
    stub.add('PATCH', '/v1/user', json_body={'lang': 'fr'})
    async with http_client({'Authorization': 'Bearer t'}) as client:
        result = await client.call_tool(
            'api_call', {'method': 'PATCH', 'path': '/v1/user', 'body': {'lang': 'fr'}, 'query': {'a': ['1', '2']}}
        )
    assert not result.is_error
    sent = stub.requests[0]
    assert sent.method == 'PATCH'
    assert json.loads(sent.body or b'') == {'lang': 'fr'}
    assert sent.url.endswith('/v1/user?a=1&a=2')


async def test_tool_hints_mark_writes():
    async with Client(build_server(BASE_URL)) as client:
        tools = {t.name: t.annotations or ToolAnnotations() for t in (await client.list_tools()).tools}
    assert tools['api_get'].read_only_hint is True
    assert tools['api_call'].destructive_hint is True
    assert tools['api_call'].read_only_hint is not True


@pytest.mark.parametrize(
    'token, is_error',
    [pytest.param('local-tok', False, id='logged-in'), pytest.param(None, True, id='logged-out')],
)
async def test_stdio_uses_local_creds(stub, token, is_error):
    stub.add('GET', '/v1/user', json_body={'id': 1})
    server = build_server(BASE_URL, lambda: Credentials(access_token=token))
    async with Client(server) as client:
        result = await client.call_tool('whoami', {})
    assert result.is_error is is_error
    if token:
        assert stub.requests[0].headers['Authorization'] == f'Bearer {token}'
    else:
        assert 'obi auth login' in text(result)


@pytest.mark.parametrize(
    'args, check',
    [
        pytest.param(
            {'path': '/v1/stats/activity/weekly'},
            lambda r: json.loads(text(r))['path'] == '/v1/stats/activity/{range_type}',
            id='concrete-path',
        ),
        pytest.param({'path': '/v1/nope'}, lambda r: r.is_error, id='unknown'),
    ],
)
async def test_schema_show(args: dict[str, Any], check):
    async with Client(build_server(BASE_URL)) as client:
        assert check(await client.call_tool('schema_show', args))


def test_healthz():
    from starlette.testclient import TestClient

    with TestClient(build_http_app(BASE_URL, [HOST]), base_url=f'http://{HOST}') as client:
        assert client.get('/healthz').json()['status'] == 'ok'
