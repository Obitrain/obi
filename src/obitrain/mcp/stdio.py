import asyncio
import contextlib
import signal
import sys
import threading
from collections.abc import AsyncIterable, AsyncIterator, Callable

import msgspec

from obitrain.mcp.protocol import McpServer, Message, Response, client_name, parse


async def serve_stdio(server: McpServer, lines: AsyncIterable[bytes], write: Callable[[bytes], None]) -> None:
    """Answers newline-delimited JSON-RPC `lines` concurrently until they end, one JSON line per reply."""

    # One client per process: its initialize name stands in for the User-Agent an HTTP client sends
    headers: dict[str, str] = {}

    async def answer(msg: Message | Response) -> None:
        reply = msg if isinstance(msg, Response) else await server.handle(msg, headers)
        if reply is not None:
            write(msgspec.json.encode(reply) + b'\n')

    async with asyncio.TaskGroup() as tg:
        async for line in lines:
            if not line.strip():
                continue
            msg = parse(line)
            if isinstance(msg, Message) and (name := client_name(msg)):
                headers['user-agent'] = name
            tg.create_task(answer(msg))


def run_stdio(server: McpServer) -> None:
    """Serves on stdin/stdout until EOF, SIGINT or SIGTERM."""
    out = sys.stdout.buffer

    def write(data: bytes) -> None:
        out.write(data)
        out.flush()

    signal.signal(signal.SIGTERM, signal.default_int_handler)
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(serve_stdio(server, _stdin_lines(), write))


async def _stdin_lines() -> AsyncIterator[bytes]:
    # blocking reads in a daemon thread: portable, and never holds up exit
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue[bytes] = asyncio.Queue()

    def pump() -> None:
        with contextlib.suppress(RuntimeError):  # loop closed during shutdown
            for line in sys.stdin.buffer:
                loop.call_soon_threadsafe(queue.put_nowait, line)
            loop.call_soon_threadsafe(queue.put_nowait, b'')

    threading.Thread(target=pump, daemon=True).start()
    while line := await queue.get():
        yield line
