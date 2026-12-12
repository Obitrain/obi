from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from http import HTTPStatus
from typing import Any
from urllib.parse import urlsplit

import msgspec
from msgspec import UnsetType

from obitrain.mcp.protocol import INVALID_REQUEST, PROTOCOL_VERSIONS, McpServer, Response, error_response, parse

type Receive = Callable[[], Awaitable[Any]]
type Send = Callable[[Any], Awaitable[None]]
type App = Callable[[Mapping[str, Any], Receive, Send], Awaitable[None]]
type Reply = tuple[int, bytes, Sequence[tuple[bytes, bytes]]]

MAX_BODY = 4 * 1024 * 1024
LOCALHOSTS = frozenset({'localhost', '127.0.0.1', '::1'})
_JSON_TYPES = frozenset({'application/json', 'application/*', '*/*'})


def asgi_app(server: McpServer, allowed_hosts: Iterable[str] = ()) -> App:
    """Stateless streamable HTTP: JSON-RPC over `POST /mcp` with JSON replies, plus `GET /healthz`.

    `Host` and `Origin` must name one of `allowed_hosts` (localhost when empty), against DNS rebinding.
    """
    hosts = frozenset(h for h in (_hostname(f'//{host}') for host in allowed_hosts) if h) or LOCALHOSTS
    health = msgspec.json.encode({'status': 'ok', 'version': server.info.version})

    async def respond(scope: Mapping[str, Any], receive: Receive) -> Reply:
        headers = {k.decode('latin-1'): v.decode('latin-1') for k, v in scope['headers']}
        path, method = scope['path'], scope['method']
        if path == '/healthz' and method == 'GET':
            return HTTPStatus.OK, health, ()
        if path != '/mcp':
            return _reject(HTTPStatus.NOT_FOUND, 'not found')
        if _hostname(f'//{headers.get("host", "")}') not in hosts:
            return _reject(HTTPStatus.MISDIRECTED_REQUEST, 'invalid Host header')
        if 'origin' in headers and _hostname(headers['origin']) not in hosts:
            return _reject(HTTPStatus.FORBIDDEN, 'invalid Origin header')
        if method != 'POST':
            return _reject(HTTPStatus.METHOD_NOT_ALLOWED, 'only POST is supported', [(b'allow', b'POST')])
        if not {t.partition(';')[0].strip().lower() for t in headers.get('accept', '').split(',')} & _JSON_TYPES:
            return _reject(HTTPStatus.NOT_ACCEPTABLE, 'Accept must include application/json')
        if headers.get('content-type', '').partition(';')[0].strip().lower() != 'application/json':
            return _reject(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, 'Content-Type must be application/json')
        if (body := await _read_body(receive, headers.get('content-length', ''))) is None:
            return _reject(HTTPStatus.CONTENT_TOO_LARGE, f'body over {MAX_BODY} bytes')
        msg = parse(body)
        if isinstance(msg, Response):
            return HTTPStatus.BAD_REQUEST, msgspec.json.encode(msg), ()
        # initialize negotiates in its body; later requests must carry a version we speak
        version = headers.get('mcp-protocol-version')
        if version and version not in PROTOCOL_VERSIONS and msg.method != 'initialize':
            rid = None if isinstance(msg.id, UnsetType) else msg.id
            error = error_response(rid, INVALID_REQUEST, f'unsupported MCP-Protocol-Version {version!r}')
            return HTTPStatus.BAD_REQUEST, msgspec.json.encode(error), ()
        if (reply := await server.handle(msg, headers)) is None:
            return HTTPStatus.ACCEPTED, b'', ()
        return HTTPStatus.OK, msgspec.json.encode(reply), ()

    async def app(scope: Mapping[str, Any], receive: Receive, send: Send) -> None:
        if scope['type'] != 'http':
            return
        status, body, extra = await respond(scope, receive)
        headers = [(b'content-length', b'%d' % len(body)), *extra]
        if body:
            headers.append((b'content-type', b'application/json'))
        await send({'type': 'http.response.start', 'status': status, 'headers': headers})
        await send({'type': 'http.response.body', 'body': body})

    return app


def _reject(status: int, message: str, extra: Sequence[tuple[bytes, bytes]] = ()) -> Reply:
    return status, msgspec.json.encode(error_response(None, INVALID_REQUEST, message)), extra


def _hostname(url: str) -> str | None:
    try:
        return urlsplit(url).hostname
    except ValueError:
        return None


async def _read_body(receive: Receive, length: str) -> bytes | None:
    """Request body, or None past MAX_BODY."""
    if length.isdigit() and int(length) > MAX_BODY:
        return None
    body = bytearray()
    more = True
    while more:
        event = await receive()
        body += event.get('body', b'')
        if len(body) > MAX_BODY:
            return None
        more = event.get('more_body', False)
    return bytes(body)
