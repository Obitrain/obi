import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from piou import Option

from obitrain.client import FormFile, ObiClient, read_response
from obitrain.config import Config
from obitrain.errors import EXIT_AUTH, EXIT_CLIENT, EXIT_OK, EXIT_SERVER, ObiError
from obitrain.options import ConfigArg, OutputOpt
from obitrain.output import OutputFormat, agent_mode, render, render_error


def api_cmd(
    path: str = Option(..., arg_name='path'),
    config: Config = ConfigArg,
    method: str | None = Option(None, '-X', '--method', help='HTTP method (default GET, or POST when -d is set).'),
    data: str | None = Option(None, '-d', '--data', help='Request body; @file or @- / - for stdin. Implies POST.'),
    form: list[str] = Option(
        None, '-F', '--form', help='Multipart fields: k=v or k=@file [...] (file sent as is). Implies POST.'
    ),
    query: list[str] = Option(None, '-q', '--query', help='Query params: k=v [k=v ...].'),
    header: list[str] = Option(None, '-H', '--header', help='Headers: k:v [k:v ...].'),
    output: OutputFormat = OutputOpt,
    dry_run: bool = Option(False, '-n', '--dry-run', help='Print the resolved request without sending it.'),
):
    """Make an authenticated request to any Obitrain API path (e.g. `obi api /v1/training/sessions -q limit=1`)."""
    from obitrain.runner import execute

    execute(_run(config, path, method, data, form or [], query or [], header or [], output, dry_run))


async def _run(
    config: Config,
    path: str,
    method: str | None,
    data: str | None,
    form: Sequence[str],
    query: Sequence[str],
    header: Sequence[str],
    output: OutputFormat,
    dry_run: bool,
) -> int:
    params = _parse_pairs(query, '=', 'query')
    headers = _parse_headers(header)
    if data is not None and form:
        raise ObiError('use either -d (body) or -F (multipart form), not both')
    body, is_json = _read_body(data)
    fields, files = _read_form(form)
    resolved_method = (method or ('POST' if data is not None or form else 'GET')).upper()

    if dry_run:
        render(
            {
                'method': resolved_method,
                'url': _display_url(config.base_url, path),
                'query': params,
                'headers': _redact({**({'Authorization': 'Bearer …'} if config.creds.access_token else {}), **headers}),
                'body': body,
                **(
                    {'form': {**fields, **{k: f'@{name} ({len(raw)} bytes)' for k, (name, raw, _) in files.items()}}}
                    if form
                    else {}
                ),
            },
            output,
        )
        return EXIT_OK

    async with ObiClient(config.base_url, config.creds) as client:
        resp = await client.request(
            resolved_method,
            _target(path),
            params=params or None,
            json_body=body if is_json else None,
            data=fields if form else None if is_json else body,
            files=files or None,
            headers=headers or None,
        )
        status, payload, request_id = read_response(resp)
        retry_after = resp.headers.get('retry-after')

    if status < 400 and output == 'pretty' and not agent_mode():
        from obitrain.api.schema import annotate_enums

        payload = annotate_enums(payload, resolved_method, path)
    _render_payload(payload, output)
    if status < 400:
        return EXIT_OK
    fields: dict[str, Any] = {'status': status, 'method': resolved_method, 'path': path, 'request_id': request_id}
    if status == 401:
        render_error('auth_required', detail='not authenticated; run `obi auth login`', **fields)
        return EXIT_AUTH
    if status in (404, 405, 422):
        from obitrain.api.schema import hint_for

        fields['hint'] = hint_for(resolved_method, path, status)
    render_error('http_error', retry_after=retry_after, **fields)
    return EXIT_SERVER if status >= 500 else EXIT_CLIENT


def _parse_pairs(items: Sequence[str], sep: str, kind: str) -> dict[str, str | list[str]]:
    out: dict[str, str | list[str]] = {}
    for item in items:
        key, found, value = item.partition(sep)
        if not found:
            raise ObiError(f'invalid {kind} {item!r}; expected key{sep}value')
        key, value = key.strip(), value.strip()
        if key in out:
            existing = out[key]
            out[key] = [*existing, value] if isinstance(existing, list) else [existing, value]
        else:
            out[key] = value
    return out


def _parse_headers(items: Sequence[str]) -> dict[str, str]:
    headers: dict[str, str] = {}
    for item in items:
        key, found, value = item.partition(':')
        if not found:
            raise ObiError(f'invalid header {item!r}; expected key:value')
        headers[key.strip()] = value.strip()
    return headers


def _read_body(data: str | None) -> tuple[Any, bool]:
    """Returns (body, is_json): reads @file / stdin, parsing JSON when possible to set the content type."""
    if data is None:
        return None, False
    if data in ('-', '@-'):
        raw = sys.stdin.read()
    elif data.startswith('@'):
        raw = Path(data[1:]).read_text()
    else:
        raw = data
    try:
        return json.loads(raw), True
    except ValueError:
        return raw, False


def _read_form(items: Sequence[str]) -> tuple[dict[str, str], dict[str, FormFile]]:
    """Splits -F pairs into plain fields and files (`k=@path`, read as bytes)."""
    fields: dict[str, str] = {}
    files: dict[str, FormFile] = {}
    for item in items:
        key, found, value = item.partition('=')
        if not found or not key.strip():
            raise ObiError(f'invalid form field {item!r}; expected key=value or key=@file')
        if value.startswith('@'):
            path = Path(value[1:]).expanduser()
            try:
                files[key.strip()] = (path.name, path.read_bytes(), 'application/octet-stream')
            except OSError as exc:
                raise ObiError(f'cannot read {path}: {exc.strerror}') from exc
        else:
            fields[key.strip()] = value
    return fields, files


def _target(path: str) -> str:
    if path.startswith(('http://', 'https://')):
        return path
    return path if path.startswith('/') else f'/{path}'


def _display_url(base_url: str, path: str) -> str:
    if path.startswith(('http://', 'https://')):
        return path
    return f'{base_url.rstrip("/")}{_target(path)}'


def _redact(headers: dict[str, str]) -> dict[str, str]:
    return {k: ('Bearer …' if k.lower() == 'authorization' else v) for k, v in headers.items()}


def _render_payload(payload: Any, output: OutputFormat) -> None:
    if output == 'raw' and not isinstance(payload, str):
        render(payload, 'json')
    else:
        render(payload, output)
