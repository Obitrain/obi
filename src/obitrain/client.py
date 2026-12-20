from collections.abc import Mapping
from typing import Any, Self

import niquests

from obitrain import agent
from obitrain.creds import Credentials

QueryValue = str | list[str]
# (file name, content, content type) of a multipart file field
FormFile = tuple[str, bytes, str]


def new_session(base_url: str) -> niquests.AsyncSession:
    """Factory for the async HTTP session; tests monkeypatch this to mount a stub adapter."""
    return niquests.AsyncSession(base_url=base_url.rstrip('/'))


def read_response(resp: niquests.Response) -> tuple[int, Any, str | None]:
    """Reads a response into (status_code, json-or-text body, request id from a trace header)."""
    request_id = resp.headers.get('x-request-id') or resp.headers.get('x-trace-id') or resp.headers.get('traceparent')
    try:
        body: Any = resp.json()
    except ValueError:
        body = resp.text
    return resp.status_code or 0, body, request_id


class ObiClient:
    """Async niquests wrapper: injects bearer auth and obi's User-Agent on every request.

    `user_agent` defaults to the CLI one, naming the agent found in the environment.
    """

    def __init__(self, base_url: str, creds: Credentials, *, user_agent: str | None = None) -> None:
        self._base_url = base_url.rstrip('/')
        self._creds = creds
        self._user_agent = user_agent or agent.user_agent('cli', agent.detect_agent())

    async def __aenter__(self) -> Self:
        self._http = new_session(self._base_url)
        return self

    async def __aexit__(self, *_: object) -> None:
        await self._http.close()

    def _auth_headers(self) -> dict[str, str]:
        token = self._creds.access_token
        return {'Authorization': f'Bearer {token}'} if token else {}

    async def request(
        self,
        method: str,
        path: str,
        *,
        params: Mapping[str, QueryValue] | None = None,
        json_body: Any = None,
        data: bytes | str | Mapping[str, str] | None = None,
        files: Mapping[str, FormFile] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> niquests.Response:
        """With `files`, sends multipart/form-data: `data` then holds the other form fields."""
        merged = {'User-Agent': self._user_agent, **self._auth_headers(), **(headers or {})}
        return await self._http.request(
            method.upper(),
            path,
            params=dict(params) if params else None,
            json=json_body,
            data=dict(data) if isinstance(data, Mapping) else data,
            files=dict(files) if files else None,
            headers=merged,
        )
