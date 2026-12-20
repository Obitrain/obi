import json
import sys
from urllib.parse import parse_qs, urlsplit

import pytest

from obitrain.creds import Credentials
from obitrain.errors import EXIT_AUTH, EXIT_SERVER, EXIT_USAGE
from obitrain.events import CursorStore, cursor_path


def _ev(eid: int, etype: str = 'session.synced') -> dict:
    return {
        'id': eid,
        'event_type': etype,
        'entity_type': 'session',
        'entity_id': f'sess-{eid}',
        'actor_user_id': 'u-1',
        'actor_kind': 'system',
        'payload': {'session_id': f'sess-{eid}'},
        'occurred_at': '2026-12-20T22:00:00Z',
    }


def test_events_query_params_and_output(store, stub, run_cli):
    store.save(Credentials(access_token='obt_test', base_url='https://api.obitrain.com'))
    stub.add(
        'GET',
        '/v1/events',
        json_body={'events': [_ev(11)], 'next_cursor': 11, 'has_more': False},
    )

    code, out, err = run_cli(
        'events',
        '--after',
        '10',
        '-t',
        'session.synced',
        '-t',
        'session.completed',
        '--exclude-agent',
        '--limit',
        '25',
        '--json',
    )

    assert code == 0, err
    assert json.loads(out)['next_cursor'] == 11
    qs = parse_qs(urlsplit(stub.calls('GET', '/v1/events')[0].url or '').query)
    assert qs == {
        'limit': ['25'],
        'after': ['10'],
        'types': ['session.synced', 'session.completed'],
        'exclude_agent': ['true'],
    }


@pytest.mark.parametrize(
    ('argv', 'logged_in', 'status', 'expected_code'),
    [
        pytest.param(('events', '--json'), False, 200, EXIT_AUTH, id='unauthenticated'),
        pytest.param(('events', '--after', '-1', '--json'), True, 200, EXIT_USAGE, id='negative-after'),
        pytest.param(('events', '--limit', '0', '--json'), True, 200, EXIT_USAGE, id='zero-limit'),
        pytest.param(('events', '--limit', '201', '--json'), True, 200, EXIT_USAGE, id='limit-over-max'),
        pytest.param(('events', '--json'), True, 401, EXIT_AUTH, id='401-from-api'),
        pytest.param(('events', '--json'), True, 500, EXIT_SERVER, id='500-from-api'),
    ],
)
def test_events_validation_and_errors(store, stub, run_cli, argv, logged_in, status, expected_code):
    if logged_in:
        store.save(Credentials(access_token='obt_test', base_url='https://api.obitrain.com'))
        stub.add('GET', '/v1/events', status=status, json_body={'detail': 'err'})

    code, _, err = run_cli(*argv)
    assert code == expected_code
    assert json.loads(err)['error']


def test_watch_anchors_on_first_run_then_drains_pages(cfg_dir, store, stub, run_cli):
    store.save(Credentials(access_token='obt_test', base_url='https://api.obitrain.com'))
    # First run: no cursor -> tail=true anchors at 40 without replaying history.
    stub.add('GET', '/v1/events', json_body={'events': [], 'next_cursor': 40, 'has_more': False})
    code, out, err = run_cli('watch', '--once')
    assert code == 0, err
    assert out == ''
    cpath = cursor_path('default')
    assert CursorStore(cpath).load(base_url='https://api.obitrain.com') == 40
    assert (cpath.stat().st_mode & 0o777) == 0o600

    # Second run: drains two pages (41, 42) as JSONL and saves cursor=42.
    stub.routes[('GET', '/v1/events')].clear()
    stub.add('GET', '/v1/events', json_body={'events': [_ev(41)], 'next_cursor': 41, 'has_more': True})
    stub.add(
        'GET', '/v1/events', json_body={'events': [_ev(42, 'session.completed')], 'next_cursor': 42, 'has_more': False}
    )

    code2, out2, err2 = run_cli('watch', '--once')
    assert code2 == 0, err2
    lines = [json.loads(line) for line in out2.strip().splitlines()]
    assert [e['id'] for e in lines] == [41, 42]
    assert CursorStore(cpath).load(base_url='https://api.obitrain.com') == 42


def test_watch_exec_at_least_once_stops_cursor_on_failure(cfg_dir, store, stub, tmp_path, run_cli):
    store.save(Credentials(access_token='obt_test', base_url='https://api.obitrain.com'))
    cfile = tmp_path / 'cursor.json'
    CursorStore(cfile).save(100, base_url='https://api.obitrain.com')

    log_file = tmp_path / 'seen.jsonl'
    script = tmp_path / 'handler.py'
    script.write_text(
        'import json, os, sys\n'
        'ev = json.loads(sys.stdin.read())\n'
        f'with open({str(log_file)!r}, "a") as f:\n'
        '    f.write(json.dumps({"id": os.environ["OBI_EVENT_ID"], "type": os.environ["OBI_EVENT_TYPE"], "body_id": ev["id"]}) + "\\n")\n'
        'sys.exit(2 if ev["id"] == 102 else 0)\n',
        encoding='utf-8',
    )

    stub.add('GET', '/v1/events', json_body={'events': [_ev(101), _ev(102)], 'next_cursor': 102, 'has_more': False})

    code, _, err = run_cli(
        'watch',
        '--once',
        '--cursor-file',
        str(cfile),
        '--exec',
        f'{sys.executable} {script}',
    )

    assert code == EXIT_USAGE
    assert json.loads(err)['error'] == 'exec_failed'
    # Event 101 succeeded and saved cursor=101; event 102 failed and must NOT advance cursor past 101.
    assert CursorStore(cfile).load(base_url='https://api.obitrain.com') == 101
    seen = [json.loads(line) for line in log_file.read_text(encoding='utf-8').splitlines()]
    assert seen == [
        {'id': '101', 'type': 'session.synced', 'body_id': 101},
        {'id': '102', 'type': 'session.synced', 'body_id': 102},
    ]
