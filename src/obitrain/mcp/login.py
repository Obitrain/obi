import asyncio
import logging
import socket
from collections.abc import Callable
from dataclasses import dataclass

import niquests

from obitrain.api.models import DeviceInitResp
from obitrain.auth import device_link, poll_device_token, request_device_code
from obitrain.client import ObiClient
from obitrain.creds import CredentialStore, Credentials
from obitrain.errors import ObiError
from obitrain.mcp.protocol import ToolError

log = logging.getLogger(__name__)


@dataclass
class _Pending:
    url: str
    user_code: str
    task: asyncio.Task[None]


class LoginFlow:
    """Device-code login run from an MCP tool: one flow at a time, polled in the background and saved to `store`."""

    def __init__(self, base_url: str, store: CredentialStore, creds: Callable[[], Credentials]) -> None:
        self._base_url = base_url
        self._store = store
        self._creds = creds
        self._pending: _Pending | None = None
        self._failure: str | None = None
        self._lock = asyncio.Lock()

    def waiting_message(self) -> str | None:
        """The error for calls that need a token while a login is pending, None when none is."""
        if (pending := self._pending) is None:
            return None
        return f'not linked yet: open {pending.url} and approve code {pending.user_code}'

    def failure_message(self) -> str | None:
        """Why the last login attempt ended without a token, if it did."""
        return self._failure

    async def start(self, user_agent: str) -> str:
        """Starts a login, or reports the pending one or a working login; returns the text for the user."""
        async with self._lock:  # concurrent calls share one flow
            if (pending := self._pending) is not None:
                return _instructions(pending.url, pending.user_code)
            if self._creds().access_token and await self._token_works(user_agent):
                return 'already logged in; nothing to do'
            return await self._begin(user_agent)

    async def _token_works(self, user_agent: str) -> bool:
        """False once the API refuses the stored token (expired or revoked), so a new login replaces it."""
        creds = Credentials(access_token=self._creds().access_token, base_url=self._base_url)
        try:
            async with ObiClient(self._base_url, creds, user_agent=user_agent) as client:
                resp = await client.request('GET', '/v1/user')
        except niquests.exceptions.RequestException as exc:
            raise ToolError(f'could not check the stored login: {exc}') from exc
        return resp.status_code != 401

    async def _begin(self, user_agent: str) -> str:
        description = f'obi MCP on {socket.gethostname()}'
        try:
            async with ObiClient(self._base_url, Credentials(), user_agent=user_agent) as client:
                data = await request_device_code(client, description)
        except (ObiError, niquests.exceptions.RequestException) as exc:
            raise ToolError(f'could not start the login: {exc}') from exc
        url, user_code = device_link(data), data['user_code']
        self._failure = None
        task = asyncio.create_task(self._finish(data, user_agent))
        self._pending = _Pending(url, user_code, task)
        return _instructions(url, user_code)

    async def _finish(self, data: DeviceInitResp, user_agent: str) -> None:
        try:
            async with ObiClient(self._base_url, Credentials(), user_agent=user_agent) as client:
                token = await poll_device_token(client, data['device_code'], data['expires_in'], data['interval'])
            self._store.save(Credentials(access_token=token, base_url=self._base_url))
        except (ObiError, niquests.exceptions.RequestException) as exc:
            self._failure = str(exc)
            log.warning('MCP login failed: %s', exc)
        finally:
            self._pending = None


def _instructions(url: str, user_code: str) -> str:
    return (
        f'Open {url} to sign in or create an Obitrain account, and approve code {user_code}. '
        'Tools work once approved; until then they report "not linked yet".'
    )
