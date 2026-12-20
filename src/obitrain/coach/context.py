import asyncio
import datetime as dt
from collections.abc import Mapping
from typing import Any

from obitrain.client import ObiClient, read_response
from obitrain.config import Config
from obitrain.errors import ApiError, AuthError, ObiError

_USER_PATH = '/v1/user'
_SPORT_PROFILES_PATH = '/v1/training/sport-profiles'
_MEASUREMENTS_PATH = '/v1/stats/measurements'
_SESSIONS_PATH = '/v1/training/sessions'
_WEEKLY_ACTIVITY_PATH = '/v1/stats/activity/weekly'


async def _get_json(
    client: ObiClient,
    path: str,
    *,
    params: Mapping[str, Any] | None = None,
    allow_not_found: bool = False,
) -> Any:
    resp = await client.request('GET', path, params=params)
    status, payload, request_id = read_response(resp)
    if status == 401:
        raise AuthError('not authenticated; run `obi auth login`', status=status)
    if allow_not_found and status == 404:
        return None
    if status >= 400:
        raise ApiError(f'GET {path} failed', status=status, body=payload, request_id=request_id)
    return payload


def _split_sessions(sessions: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Splits a `/v1/training/sessions` list into (recent_sessions, upcoming_sessions).

    Sessions with `status == 0` are planned; everything else (completed `status == 1` or untagged)
    lands in `recent_sessions`.
    """
    if not isinstance(sessions, list):
        return [], []
    recent: list[dict[str, Any]] = []
    upcoming: list[dict[str, Any]] = []
    for item in sessions:
        if not isinstance(item, dict):
            continue
        if item.get('status') == 0:
            upcoming.append(item)
        else:
            recent.append(item)
    return recent, upcoming


async def fetch_context(
    config: Config,
    *,
    days: int = 14,
    upcoming_days: int = 14,
    weeks: int = 4,
    today: dt.date | None = None,
) -> dict[str, Any]:
    """Fetches a single-turn athlete snapshot concurrently over one `ObiClient` session."""
    if days < 0 or upcoming_days < 0:
        raise ObiError('--days and --upcoming-days must be >= 0')
    if weeks < 1:
        raise ObiError('--weeks must be >= 1')
    if not config.creds.logged_in:
        raise AuthError('not logged in; run `obi auth login` (or `obi auth set <token>`)')

    anchor = today or dt.date.today()
    from_date = (anchor - dt.timedelta(days=days)).isoformat()
    to_date = (anchor + dt.timedelta(days=upcoming_days)).isoformat()
    weekly_from = (anchor - dt.timedelta(days=weeks * 7)).isoformat()
    today_str = anchor.isoformat()

    async with ObiClient(config.base_url, config.creds) as client:
        try:
            async with asyncio.TaskGroup() as group:
                user_t = group.create_task(_get_json(client, _USER_PATH))
                profiles_t = group.create_task(_get_json(client, _SPORT_PROFILES_PATH, allow_not_found=True))
                measurements_t = group.create_task(_get_json(client, _MEASUREMENTS_PATH, allow_not_found=True))
                sessions_t = group.create_task(
                    _get_json(
                        client,
                        _SESSIONS_PATH,
                        params={'from_date': from_date, 'to_date': to_date, 'scope': 'me', 'limit': '200'},
                    )
                )
                weekly_t = group.create_task(
                    _get_json(
                        client,
                        _WEEKLY_ACTIVITY_PATH,
                        params={'from_date': weekly_from, 'to_date': today_str},
                        allow_not_found=True,
                    )
                )
        except* AuthError as eg:
            raise eg.exceptions[0] from eg
        except* ApiError as eg:
            raise eg.exceptions[0] from eg

    user_resp = user_t.result()
    user = (
        user_resp.get('user') if isinstance(user_resp, dict) and isinstance(user_resp.get('user'), dict) else user_resp
    )
    recent, upcoming = _split_sessions(sessions_t.result())
    measurements_resp = measurements_t.result()
    measurements = (
        measurements_resp.get('stats')
        if isinstance(measurements_resp, dict) and 'stats' in measurements_resp
        else measurements_resp
    )

    return {
        'window': {
            'today': today_str,
            'from_date': from_date,
            'to_date': to_date,
            'weekly_from': weekly_from,
        },
        'user': user,
        'sport_profiles': profiles_t.result() or [],
        'measurements': measurements,
        'weekly_activity': weekly_t.result() or [],
        'recent_sessions': recent,
        'upcoming_sessions': upcoming,
    }


_OBJECTIVE_LABELS = {0: 'gain weight', 1: 'lose weight', 2: 'improve health'}


def format_athlete_snapshot(context: Mapping[str, Any] | None) -> str:
    """Renders a compact Markdown summary of live Obitrain settings for `athlete.md`."""
    if not context:
        return (
            '_Not fetched yet. Run `obi auth login --description "coach-bot"` and '
            '`obi coach context --json` (or re-run `obi coach init --force`) to populate._'
        )

    lines: list[str] = []
    window = context.get('window')
    if isinstance(window, Mapping) and window.get('today'):
        lines.append(f'_Synced from Obitrain on {window["today"]}._')
        lines.append('')

    user = context.get('user')
    if isinstance(user, Mapping):
        if username := user.get('username'):
            lines.append(f'- Username: `{username}`')
        if tz := user.get('tz'):
            lines.append(f'- Timezone: `{tz}`')
        if lang := user.get('lang'):
            lines.append(f'- App language: `{lang}`')
        if (objective := user.get('objective')) is not None:
            label = _OBJECTIVE_LABELS.get(objective, str(objective)) if isinstance(objective, int) else str(objective)
            lines.append(f'- Obitrain objective: {label}')
        connected = [
            key.removesuffix('_status')
            for key, val in user.items()
            if key.endswith('_status') and (val == 1 or str(val).lower() == 'connected')
        ]
        if connected:
            lines.append(f'- Connected platforms: {", ".join(sorted(connected))}')

    profiles = context.get('sport_profiles')
    if isinstance(profiles, list) and profiles:
        lines.append('')
        lines.append('### Sport profiles')
        for prof in profiles:
            if not isinstance(prof, Mapping):
                continue
            name = prof.get('name') or 'Default'
            bits: list[str] = []
            if prof.get('ftp') is not None:
                bits.append(f'FTP {prof["ftp"]} W')
            if prof.get('pool_length') is not None:
                bits.append(f'pool {prof["pool_length"]} m')
            if prof.get('is_default'):
                bits.append('default')
            suffix = f' ({", ".join(bits)})' if bits else ''
            lines.append(f'- **{name}**{suffix}')

    measurements = context.get('measurements')
    last = measurements.get('last') if isinstance(measurements, Mapping) else None
    if isinstance(last, Mapping):
        metrics = [f'{k}={v}' for k, v in last.items() if v is not None and not k.endswith('_at') and k != 'id']
        if metrics:
            lines.append('')
            lines.append('### Latest measurements')
            lines.append(f'- {", ".join(metrics)}')

    return '\n'.join(lines) if lines else '_Connected to Obitrain (no profile details returned)._'
