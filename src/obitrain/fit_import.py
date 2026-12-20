import hashlib
import re
from collections.abc import Sequence
from typing import Literal

import niquests
from msgspec import Struct

from obitrain import client as client_mod
from obitrain.client import ObiClient, read_response

# Only COROS's EU FIT storage; other regions are added once their host is seen
COROS_FIT_URL = re.compile(r'^https://s3eu\.coros\.com/fit/v2/\d+/(?P<file>[A-Za-z0-9_.-]+\.fit)$')
COROS_STORAGE = 'https://s3eu.coros.com'
UPLOAD_PATH = '/v1/third-party/fit/upload'
MAX_FIT_BYTES = 100 * 1024 * 1024
DOWNLOAD_TIMEOUT = (5, 60)  # connect, read
_CHUNK = 64 * 1024

_MD5 = re.compile(r'^[0-9a-f]{32}$')
_NAME_MD5_TAIL = re.compile(r'_(?P<tail>[0-9a-f]{10})\.fit$')

ImportStatus = Literal['imported', 'already_imported', 'failed']


class ImportResult(Struct, omit_defaults=True):
    index: int
    name: str
    status: ImportStatus
    session_id: str | None = None
    reason: str | None = None


class FitImportError(Exception):
    """A rejected link or download; the message never contains the link."""


class NotAuthenticated(Exception):
    pass


def file_name(url: str) -> str:
    """File name of an allowlisted COROS link; raises for any other URL."""
    match = COROS_FIT_URL.match(url)
    if match is None:
        raise FitImportError('not a COROS FIT link (https://s3eu.coros.com/fit/v2/…/….fit)')
    return match['file']


def check_complete(body: bytes, etag: str | None, name: str) -> None:
    """Raises unless the bytes match COROS's checksums: the S3 ETag and the md5 tail in the file name."""
    md5 = hashlib.md5(body, usedforsecurity=False).hexdigest()
    checks: list[bool] = []
    tag = (etag or '').strip().strip('"').lower()
    if _MD5.match(tag):
        checks.append(tag == md5)
    if tail := _NAME_MD5_TAIL.search(name):
        checks.append(tail['tail'] == md5[-10:])
    if not checks:
        raise FitImportError('cannot check the download is complete: no checksum from COROS')
    if not all(checks):
        raise FitImportError('download incomplete or altered: checksum mismatch, retry later')


async def download(session: niquests.AsyncSession, url: str) -> bytes:
    """Downloads one allowlisted COROS FIT file and checks it is complete and a FIT file."""
    name = file_name(url)
    try:
        resp = await session.get(url, allow_redirects=False, timeout=DOWNLOAD_TIMEOUT, stream=True)
        status = resp.status_code or 0
        if 300 <= status < 400:
            raise FitImportError('COROS answered with a redirect, which is refused')
        if status != 200:
            raise FitImportError(f'COROS answered HTTP {status} (an expired or already used link?)')
        length = resp.headers.get('content-length')
        announced = int(length) if length is not None and length.isdigit() else None
        body = await _read_capped(resp, announced)
    except niquests.exceptions.RequestException as exc:
        raise FitImportError(f'download failed ({type(exc).__name__}), retry later') from None
    if announced is not None and announced != len(body):
        raise FitImportError('download incomplete: size differs from what COROS announced, retry later')
    check_complete(body, resp.headers.get('etag'), name)
    if body[8:12] != b'.FIT':
        raise FitImportError('not a FIT file')
    return body


async def _read_capped(resp: niquests.AsyncResponse, announced: int | None) -> bytes:
    too_big = FitImportError(f'file larger than {MAX_FIT_BYTES // (1024 * 1024)} MB')
    if announced is not None and announced > MAX_FIT_BYTES:
        raise too_big
    body = bytearray()
    async for chunk in await resp.iter_content(_CHUNK):
        body += chunk if isinstance(chunk, bytes) else chunk.encode()
        if len(body) > MAX_FIT_BYTES:
            raise too_big
    return bytes(body)


async def upload(client: ObiClient, body: bytes, name: str | None) -> tuple[ImportStatus, str | None, str | None]:
    """Uploads one FIT file as the generic `upload` source; returns (status, session id, reason)."""
    resp = await client.request(
        'POST',
        UPLOAD_PATH,
        data={'source': 'upload', **({'name': name} if name else {})},
        files={'file': ('coros.fit', body, 'application/octet-stream')},
    )
    status, payload, _ = read_response(resp)
    session_id = payload.get('session_id') if isinstance(payload, dict) else None
    if status == 401:
        raise NotAuthenticated
    if status == 201:
        return 'imported', session_id, None
    if status == 409:
        return 'already_imported', session_id, None
    reason = payload.get('reason') if isinstance(payload, dict) else None
    return 'failed', None, f'Obitrain answered HTTP {status}: {reason or "no reason given"}'


async def import_fit_urls(
    client: ObiClient, urls: Sequence[str], names: Sequence[str] | None = None
) -> list[ImportResult]:
    """Downloads each COROS link without Obitrain credentials, then uploads it; one result per link, in order."""
    results: list[ImportResult] = []
    async with client_mod.new_session(COROS_STORAGE) as downloads:
        for index, url in enumerate(urls):
            given = names[index] if names and index < len(names) else None
            label = given or f'link {index + 1}'
            try:
                body = await download(downloads, url)
            except FitImportError as exc:
                results.append(ImportResult(index, label, 'failed', reason=str(exc)))
                continue
            try:
                status, session_id, reason = await upload(client, body, given)
            except niquests.exceptions.RequestException as exc:
                status, session_id, reason = 'failed', None, f'could not reach Obitrain ({type(exc).__name__}), retry'
            results.append(ImportResult(index, label, status, session_id=session_id, reason=reason))
    return results
