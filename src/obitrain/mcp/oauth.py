import base64
import hashlib
import os
from collections.abc import Mapping
from dataclasses import dataclass
from http import HTTPStatus
from time import monotonic
from typing import Any
from urllib.parse import quote, urlsplit

import niquests

from obitrain import client
from obitrain.errors import ObiError
from obitrain.mcp.protocol import Message

__all__ = ('Admitted', 'Gate', 'OAuthConfig', 'Refused', 'oauth_from_env')

SCOPES = ('read', 'write')
API_TOKEN_PREFIX = 'obt_'
ACCESS_TOKEN_PREFIX = 'obm_'
TOKEN_EXCHANGE = 'urn:ietf:params:oauth:grant-type:token-exchange'
ACCESS_TOKEN_TYPE = 'urn:ietf:params:oauth:token-type:access_token'
DOCS_URL = 'https://obitrain.github.io/obi/'
# exchanged tokens are dropped this long before they expire, so the API never sees a stale one
CACHE_MARGIN = 5.0
MAX_CACHE = 10_000
_OFF = frozenset({'0', 'false', 'no', 'off'})


@dataclass(frozen=True)
class OAuthConfig:
    """The hosted MCP as an OAuth protected resource of the Obitrain authorization server."""

    resource: str
    auth_server: str
    client_id: str
    client_secret: str
    token_url: str
    allow_api_tokens: bool = True

    @property
    def metadata_url(self) -> str:
        """RFC 9728 §3.1 location: the well-known prefix inserted before the resource path."""
        parts = urlsplit(self.resource)
        return f'{parts.scheme}://{parts.netloc}/.well-known/oauth-protected-resource{parts.path.rstrip("/")}'

    @property
    def metadata_paths(self) -> frozenset[str]:
        return frozenset({'/.well-known/oauth-protected-resource', urlsplit(self.metadata_url).path})

    def metadata(self) -> dict[str, Any]:
        return {
            'resource': self.resource,
            'authorization_servers': [self.auth_server],
            'scopes_supported': list(SCOPES),
            'bearer_methods_supported': ['header'],
            'resource_name': 'Obitrain',
            'resource_documentation': DOCS_URL,
        }


@dataclass(frozen=True)
class Admitted:
    """A caller let through: the bearer to send the API and the scopes it holds."""

    token: str
    scopes: frozenset[str]


@dataclass(frozen=True)
class Refused:
    status: int
    message: str
    challenge: str | None = None


@dataclass(frozen=True)
class _Cached:
    admitted: Admitted
    until: float


class Gate:
    """Checks each `/mcp` request's bearer and swaps an `obm_` token for an API token (RFC 8693).

    Exchanged tokens are cached by the `obm_` token's hash until they expire, so an expired access token
    is refused on time and a revoked grant stops working within the exchanged token's lifetime (5 min).
    """

    def __init__(self, config: OAuthConfig) -> None:
        self.config = config
        self._cache: dict[bytes, _Cached] = {}

    async def admit(self, authorization: str | None) -> Admitted | Refused:
        scheme, _, token = (authorization or '').partition(' ')
        token = token.strip()
        if scheme.lower() != 'bearer' or not token:
            return self._unauthorized('authorization required')
        if token.startswith(API_TOKEN_PREFIX):
            if self.config.allow_api_tokens:
                return Admitted(token, frozenset(SCOPES))
            return self._unauthorized('API tokens are no longer accepted here; connect with OAuth', 'invalid_token')
        if not token.startswith(ACCESS_TOKEN_PREFIX):
            return self._unauthorized('unknown token', 'invalid_token')
        key = hashlib.sha256(token.encode()).digest()
        if (hit := self._cache.get(key)) is not None and hit.until > monotonic():
            return hit.admitted
        return await self._exchange(key, token)

    def forbidden(self, msg: Message, admitted: Admitted) -> Refused | None:
        """403 with a step-up challenge when the request needs a scope the token lacks."""
        needed = 'write' if msg.method == 'tools/call' and msg.params.get('name') == 'api_call' else 'read'
        if needed in admitted.scopes:
            return None
        return Refused(
            HTTPStatus.FORBIDDEN,
            f'this call needs the {needed} scope',
            self._challenge(f'error="insufficient_scope", scope="{" ".join(SCOPES)}"'),
        )

    async def _exchange(self, key: bytes, token: str) -> Admitted | Refused:
        form = {'grant_type': TOKEN_EXCHANGE, 'subject_token': token, 'subject_token_type': ACCESS_TOKEN_TYPE}
        # RFC 6749 §2.3.1: id and secret are form-urlencoded before the base64
        basic = base64.b64encode(f'{quote(self.config.client_id)}:{quote(self.config.client_secret)}'.encode())
        headers = {'Authorization': f'Basic {basic.decode()}', 'Accept': 'application/json'}
        session = client.new_session(self.config.token_url)
        try:
            resp = await session.post(self.config.token_url, data=form, headers=headers)
        except niquests.exceptions.RequestException:
            return Refused(HTTPStatus.BAD_GATEWAY, 'the authorization server is unreachable')
        finally:
            await session.close()
        body = _json(resp)
        if resp.status_code == HTTPStatus.BAD_REQUEST and body.get('error') in ('invalid_request', 'invalid_grant'):
            return self._unauthorized('access token expired, revoked or not for this server', 'invalid_token')
        if resp.status_code != HTTPStatus.OK or not isinstance(body.get('access_token'), str):
            return Refused(HTTPStatus.BAD_GATEWAY, f'token exchange failed ({resp.status_code})')
        granted = set(str(body.get('scope', '')).split()) & set(SCOPES)
        if 'write' in granted:
            granted.add('read')
        admitted = Admitted(body['access_token'], frozenset(granted))
        expires_in = body.get('expires_in')
        if isinstance(expires_in, int | float) and expires_in > CACHE_MARGIN:
            self._remember(key, _Cached(admitted, monotonic() + expires_in - CACHE_MARGIN))
        return admitted

    def _remember(self, key: bytes, entry: _Cached) -> None:
        if len(self._cache) >= MAX_CACHE:
            now = monotonic()
            self._cache = {k: v for k, v in self._cache.items() if v.until > now}
            while len(self._cache) >= MAX_CACHE:
                del self._cache[next(iter(self._cache))]
        self._cache[key] = entry

    def _unauthorized(self, message: str, error: str | None = None) -> Refused:
        params = f'error="{error}", ' if error else ''
        return Refused(HTTPStatus.UNAUTHORIZED, message, self._challenge(f'{params}scope="{" ".join(SCOPES)}"'))

    def _challenge(self, params: str) -> str:
        return f'Bearer resource_metadata="{self.config.metadata_url}", {params}'


def oauth_from_env(env: Mapping[str, str] = os.environ) -> OAuthConfig | None:
    """OAuth settings of `obi mcp --http`, on when `OBI_MCP_AUTH_SERVER` is set."""
    auth_server = env.get('OBI_MCP_AUTH_SERVER', '').strip().rstrip('/')
    if not auth_server:
        return None
    resource = env.get('OBI_MCP_RESOURCE', '').strip()
    secret = env.get('OBI_MCP_CLIENT_SECRET', '').strip()
    missing = [name for name, value in (('OBI_MCP_RESOURCE', resource), ('OBI_MCP_CLIENT_SECRET', secret)) if not value]
    if missing:
        raise ObiError(f'OBI_MCP_AUTH_SERVER is set, so {" and ".join(missing)} must be too')
    return OAuthConfig(
        resource=resource,
        auth_server=auth_server,
        client_id=env.get('OBI_MCP_CLIENT_ID', '').strip() or 'obi-mcp',
        client_secret=secret,
        token_url=env.get('OBI_MCP_TOKEN_URL', '').strip() or f'{auth_server}/oauth/token',
        allow_api_tokens=env.get('OBI_MCP_ACCEPT_API_TOKENS', '1').strip().lower() not in _OFF,
    )


def _json(resp: niquests.Response) -> dict[str, Any]:
    try:
        body = resp.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}
