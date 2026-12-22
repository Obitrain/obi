import inspect
import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal, Protocol

import msgspec
from msgspec import UNSET, Struct, UnsetType

# Newest first: an initialize asking for anything else gets the newest.
PROTOCOL_VERSIONS = ('2025-11-25', '2025-06-18', '2025-03-26')

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603

log = logging.getLogger(__name__)

type Headers = Mapping[str, str]


class Handler[A](Protocol):
    __name__: str

    def __call__(self, args: A, headers: Headers, /) -> Awaitable[str]: ...


class ToolError(Exception):
    """A tool failure the model can act on, returned as an `isError` result."""


class RpcError(Exception):
    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


class Message(Struct):
    """Incoming JSON-RPC request, notification (no `id`) or client response (no `method`)."""

    jsonrpc: Literal['2.0']
    method: str | UnsetType = UNSET
    id: int | str | UnsetType = UNSET
    params: dict[str, Any] = {}


class Error(Struct):
    code: int
    message: str


class Response(Struct, kw_only=True):
    jsonrpc: Literal['2.0'] = '2.0'
    id: int | str | None
    result: Any = UNSET
    error: Error | UnsetType = UNSET


class ServerInfo(Struct, rename='camel'):
    name: str
    title: str
    version: str
    website_url: str


class ToolAnnotations(Struct, rename='camel', omit_defaults=True):
    read_only_hint: bool | None = None
    destructive_hint: bool | None = None
    idempotent_hint: bool | None = None
    open_world_hint: bool | None = None


class ToolSpec(Struct, rename='camel'):
    name: str
    title: str
    description: str
    input_schema: dict[str, Any]
    annotations: ToolAnnotations


class TextContent(Struct, kw_only=True):
    type: Literal['text'] = 'text'
    text: str


class CallToolResult(Struct, rename='camel'):
    content: list[TextContent]
    is_error: bool


class InitializeResult(Struct, rename='camel'):
    protocol_version: str
    capabilities: dict[str, Any]
    server_info: ServerInfo
    instructions: str


class _InitializeParams(Struct, rename='camel'):
    protocol_version: str


class _CallParams(Struct):
    name: str
    arguments: dict[str, Any] = {}


@dataclass(frozen=True)
class Tool[A: Struct]:
    spec: ToolSpec
    args: type[A]
    handler: Handler[A]

    async def call(self, arguments: dict[str, Any], headers: Headers) -> CallToolResult:
        # bad arguments are tool errors, so the model can retry (spec 2025-11-25)
        try:
            args = msgspec.convert(arguments, self.args)
        except msgspec.ValidationError as exc:
            return _result(f'invalid arguments: {exc}', is_error=True)
        try:
            return _result(await self.handler(args, headers))
        except ToolError as exc:
            return _result(str(exc), is_error=True)


class McpServer:
    """Tools-only MCP server answering decoded JSON-RPC messages, whatever the transport."""

    def __init__(self, info: ServerInfo, instructions: str) -> None:
        self.info = info
        self.instructions = instructions
        self.tools: dict[str, Tool[Any]] = {}

    def tool[A: Struct](
        self, args: type[A], *, title: str, annotations: ToolAnnotations, guide: str | None = None
    ) -> Callable[[Handler[A]], Handler[A]]:
        """Registers a coroutine as a tool named after it, described by its docstring then `guide`, taking `args`."""

        def register(fn: Handler[A]) -> Handler[A]:
            name = fn.__name__
            description = '\n\n'.join(part.strip() for part in (inspect.getdoc(fn), guide) if part)
            spec = ToolSpec(name, title, description, input_schema(args), annotations)
            self.tools[name] = Tool(spec, args, fn)
            return fn

        return register

    async def handle(self, msg: Message, headers: Headers) -> Response | None:
        """Answers a request; notifications and client responses get None."""
        if isinstance(msg.method, UnsetType) or isinstance(msg.id, UnsetType):
            return None
        try:
            return Response(id=msg.id, result=await self._dispatch(msg.method, msg.params, headers))
        except RpcError as exc:
            return error_response(msg.id, exc.code, str(exc))
        except Exception:
            log.exception('MCP %s failed', msg.method)
            return error_response(msg.id, INTERNAL_ERROR, 'internal error')

    async def _dispatch(self, method: str, params: dict[str, Any], headers: Headers) -> Any:
        match method:
            case 'initialize':
                requested = _params(params, _InitializeParams).protocol_version
                version = requested if requested in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
                return InitializeResult(version, {'tools': {'listChanged': False}}, self.info, self.instructions)
            case 'ping':
                return {}
            case 'tools/list':
                return {'tools': [tool.spec for tool in self.tools.values()]}
            case 'tools/call':
                call = _params(params, _CallParams)
                if (tool := self.tools.get(call.name)) is None:
                    raise RpcError(INVALID_PARAMS, f'unknown tool: {call.name}')
                return await tool.call(call.arguments, headers)
        raise RpcError(METHOD_NOT_FOUND, f'method not found: {method}')


def parse(raw: bytes) -> Message | Response:
    """Decodes one JSON-RPC message, or returns the error response to send back."""
    try:
        data = msgspec.json.decode(raw)
    except msgspec.DecodeError as exc:
        return error_response(None, PARSE_ERROR, f'parse error: {exc}')
    try:
        return msgspec.convert(data, Message)
    except msgspec.ValidationError as exc:
        rid = data.get('id') if isinstance(data, dict) else None
        return error_response(rid if isinstance(rid, int | str) else None, INVALID_REQUEST, f'invalid request: {exc}')


def error_response(rid: int | str | None, code: int, message: str) -> Response:
    return Response(id=rid, error=Error(code, message))


def input_schema(args: type[Struct]) -> dict[str, Any]:
    """JSON schema of `args` with its `$ref`s inlined: some clients reject `$defs`."""
    schema = msgspec.json.schema(args)
    defs = schema.pop('$defs', {})

    def inline(node: Any) -> Any:
        if isinstance(node, dict):
            if '$ref' in node:
                return inline(defs[node['$ref'].rpartition('/')[2]])
            return {k: inline(v) for k, v in node.items()}
        if isinstance(node, list):
            return [inline(v) for v in node]
        return node

    return inline(schema)


def client_name(msg: Message) -> str | None:
    """The client's name from an `initialize` request, or None for any other message."""
    if msg.method != 'initialize':
        return None
    info = msg.params.get('clientInfo')
    name = info.get('name') if isinstance(info, dict) else None
    return name if isinstance(name, str) and name.strip() else None


def _params[P: Struct](params: dict[str, Any], kind: type[P]) -> P:
    try:
        return msgspec.convert(params, kind)
    except msgspec.ValidationError as exc:
        raise RpcError(INVALID_PARAMS, f'invalid params: {exc}') from exc


def _result(text: str, *, is_error: bool = False) -> CallToolResult:
    return CallToolResult([TextContent(text=text)], is_error)
