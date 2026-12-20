import asyncio
import json
import os
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import niquests
from piou import Option

from obitrain.client import ObiClient, read_response
from obitrain.config import Config
from obitrain.creds import config_dir, validate_profile
from obitrain.errors import EXIT_CLIENT, EXIT_OK, EXIT_USAGE, ApiError, AuthError, ObiError
from obitrain.options import ConfigArg, OutputOpt
from obitrain.output import OutputFormat, render, render_error
from obitrain.runner import execute

_EVENTS_PATH = '/v1/events'
_MAX_BACKOFF_S = 300.0


def cursor_path(profile: str) -> Path:
    """Default cursor file path for one credential profile."""
    return config_dir() / 'cursors' / f'{validate_profile(profile)}.json'


class CursorStore:
    """Loads and atomically persists a watcher's last processed event id as a 0600 JSON file."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self, *, base_url: str) -> int | None:
        try:
            data = json.loads(self.path.read_text(encoding='utf-8'))
        except OSError, ValueError:
            return None
        if not isinstance(data, dict) or data.get('base_url') != base_url:
            return None
        cursor = data.get('cursor')
        return cursor if isinstance(cursor, int) and not isinstance(cursor, bool) and cursor >= 0 else None

    def save(self, cursor: int, *, base_url: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix='.cursor-', suffix='.tmp')
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                json.dump({'cursor': cursor, 'base_url': base_url}, f, indent=2)
            os.replace(tmp, self.path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise


def events_cmd(
    after: int | None = Option(None, '--after', help='Return events with id strictly greater than this cursor.'),
    tail: bool = Option(False, '--tail', help='Anchor next_cursor at the latest event id without returning events.'),
    event_types: list[str] = Option(None, '-t', '--type', help='Filter by event type (repeatable).'),
    exclude_agent: bool = Option(False, '--exclude-agent', help='Exclude events triggered by API tokens.'),
    limit: int = Option(50, '--limit', help='Maximum number of events to return (1-200).'),
    config: Config = ConfigArg,
    output: OutputFormat = OutputOpt,
) -> None:
    """Fetch a page of per-user domain events from `/v1/events`."""
    execute(
        _events(
            config,
            output,
            after=after,
            tail=tail,
            event_types=event_types or [],
            exclude_agent=exclude_agent,
            limit=limit,
        )
    )


def watch_cmd(
    exec_cmd: str | None = Option(
        None,
        '--exec',
        help='Shell command run for each event (event JSON on stdin + OBI_EVENT_* env vars).',
    ),
    event_types: list[str] = Option(None, '-t', '--type', help='Filter by event type (repeatable).'),
    exclude_agent: bool = Option(False, '--exclude-agent', help='Exclude events triggered by API tokens.'),
    after: int | None = Option(None, '--after', help='Start strictly after this event id instead of the saved cursor.'),
    interval: float = Option(30.0, '--interval', help='Seconds between polls when running continuously.'),
    cursor_file: str | None = Option(None, '--cursor-file', help='Custom path to store the last processed event id.'),
    once: bool = Option(False, '--once', help='Drain available events once and exit (ideal for cron/timers).'),
    config: Config = ConfigArg,
) -> None:
    """Watch Obitrain domain events with a persistent cursor and at-least-once delivery."""
    execute(
        _watch(
            config,
            exec_cmd=exec_cmd,
            event_types=event_types or [],
            exclude_agent=exclude_agent,
            after=after,
            interval=interval,
            cursor_file=Path(cursor_file).expanduser() if cursor_file else cursor_path(config.profile),
            once=once,
        )
    )


async def _fetch_page(
    client: ObiClient,
    *,
    after: int | None = None,
    tail: bool = False,
    event_types: Sequence[str] = (),
    exclude_agent: bool = False,
    limit: int = 50,
) -> dict[str, Any]:
    params: dict[str, Any] = {'limit': str(limit)}
    if after is not None:
        params['after'] = str(after)
    if tail:
        params['tail'] = 'true'
    if event_types:
        params['types'] = list(event_types)
    if exclude_agent:
        params['exclude_agent'] = 'true'

    resp = await client.request('GET', _EVENTS_PATH, params=params)
    status, payload, request_id = read_response(resp)
    if status == 401:
        raise AuthError('not authenticated; run `obi auth login`', status=status)
    if status >= 400:
        raise ApiError(
            f'GET {_EVENTS_PATH} failed',
            status=status,
            body=payload,
            request_id=request_id,
            retry_after=resp.headers.get('retry-after'),
        )
    if not isinstance(payload, dict):
        raise ObiError('unexpected /v1/events response shape')
    return payload


async def _events(
    config: Config,
    output: OutputFormat,
    *,
    after: int | None,
    tail: bool,
    event_types: Sequence[str],
    exclude_agent: bool,
    limit: int,
) -> int:
    if after is not None and after < 0:
        raise ObiError('--after must be >= 0')
    if not 1 <= limit <= 200:
        raise ObiError('--limit must be between 1 and 200')
    if not config.creds.logged_in:
        raise AuthError('not logged in; run `obi auth login` (or `obi auth set <token>`)')

    async with ObiClient(config.base_url, config.creds) as client:
        data = await _fetch_page(
            client,
            after=after,
            tail=tail,
            event_types=event_types,
            exclude_agent=exclude_agent,
            limit=limit,
        )
    render(data, output)
    return EXIT_OK


async def _run_exec(cmd: str, event: dict[str, Any]) -> int:
    env = {
        **os.environ,
        'OBI_EVENT_ID': str(event.get('id', '')),
        'OBI_EVENT_TYPE': str(event.get('event_type', '')),
        'OBI_EVENT_ENTITY_TYPE': str(event.get('entity_type', '')),
        'OBI_EVENT_ENTITY_ID': str(event.get('entity_id', '')),
    }
    proc = await asyncio.create_subprocess_shell(
        cmd,
        stdin=asyncio.subprocess.PIPE,
        env=env,
    )
    payload = (json.dumps(event, ensure_ascii=False) + '\n').encode('utf-8')
    await proc.communicate(payload)
    return proc.returncode or 0


async def _deliver_event(event: dict[str, Any], exec_cmd: str | None) -> int:
    if exec_cmd is None:
        print(json.dumps(event, ensure_ascii=False), flush=True)
        return 0
    return await _run_exec(exec_cmd, event)


async def _watch(
    config: Config,
    *,
    exec_cmd: str | None,
    event_types: Sequence[str],
    exclude_agent: bool,
    after: int | None,
    interval: float,
    cursor_file: Path,
    once: bool,
) -> int:
    if after is not None and after < 0:
        raise ObiError('--after must be >= 0')
    if interval <= 0:
        raise ObiError('--interval must be > 0')
    if not config.creds.logged_in:
        raise AuthError('not logged in; run `obi auth login` (or `obi auth set <token>`)')

    store = CursorStore(cursor_file)
    cursor = after if after is not None else store.load(base_url=config.base_url)
    backoff = interval

    async with ObiClient(config.base_url, config.creds) as client:
        if cursor is None:
            tip = await _fetch_page(client, tail=True)
            cursor = int(tip.get('next_cursor', 0))
            store.save(cursor, base_url=config.base_url)
            if once:
                return EXIT_OK

        while True:
            try:
                had_exec_failure = False
                while True:
                    page = await _fetch_page(
                        client,
                        after=cursor,
                        event_types=event_types,
                        exclude_agent=exclude_agent,
                    )
                    events = page.get('events') or []
                    if not events:
                        next_cursor = int(page.get('next_cursor', cursor))
                        if next_cursor > cursor:
                            cursor = next_cursor
                            store.save(cursor, base_url=config.base_url)
                        break

                    for event in events:
                        rc = await _deliver_event(event, exec_cmd)
                        if rc != 0:
                            render_error(
                                'exec_failed',
                                detail=f'command exited with status {rc}',
                                event_id=event.get('id'),
                                event_type=event.get('event_type'),
                                returncode=rc,
                            )
                            had_exec_failure = True
                            break
                        cursor = int(event['id'])
                        store.save(cursor, base_url=config.base_url)

                    if had_exec_failure or not page.get('has_more'):
                        break

                if had_exec_failure:
                    if once:
                        return EXIT_USAGE
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 2, _MAX_BACKOFF_S)
                    continue

                backoff = interval
                if once:
                    return EXIT_OK
                await asyncio.sleep(interval)

            except AuthError:
                raise
            except (ApiError, niquests.exceptions.RequestException) as exc:
                if once or (isinstance(exc, ApiError) and exc.exit_code == EXIT_CLIENT):
                    raise
                render_error('watch_retry', detail=str(exc), retry_in=backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, _MAX_BACKOFF_S)
