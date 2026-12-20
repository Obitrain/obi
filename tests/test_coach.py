import json
from contextlib import nullcontext
from pathlib import Path

import pytest

from obitrain.creds import Credentials
from obitrain.errors import EXIT_AUTH, EXIT_SERVER, EXIT_USAGE


def _seed_context_routes(stub, *, sessions=None, profiles_status=200, measurements_status=200, weekly_status=200):
    stub.add(
        'GET',
        '/v1/user',
        json_body={
            'user': {
                'username': 'julien',
                'tz': 'Europe/Paris',
                'lang': 'fr',
                'objective': 'Half Ironman 2027',
                'polar_status': 'connected',
                'garmin_status': 'disconnected',
            }
        },
    )
    stub.add(
        'GET',
        '/v1/training/sport-profiles',
        status=profiles_status,
        json_body=[{'id': 'p1', 'name': 'Bike', 'ftp': 277, 'pool_length': None, 'is_default': True}]
        if profiles_status == 200
        else {'detail': 'not found'},
    )
    stub.add(
        'GET',
        '/v1/stats/measurements',
        status=measurements_status,
        json_body={'stats': {'last': {'weight': 71.5, 'resting_hr': 48}}}
        if measurements_status == 200
        else {'detail': 'not found'},
    )
    stub.add(
        'GET',
        '/v1/training/sessions',
        json_body=sessions
        if sessions is not None
        else [
            {'id': 's-done', 'name': 'Easy run', 'status': 1, 'ts_start': '2026-12-18T08:00:00Z'},
            {'id': 's-plan', 'name': 'Tempo run', 'status': 0, 'ts_start': '2026-12-22T08:00:00Z'},
        ],
    )
    stub.add(
        'GET',
        '/v1/stats/activity/weekly',
        status=weekly_status,
        json_body=[{'date': '2026-12-14', 'calories': 4200, 'steps': 55000}]
        if weekly_status == 200
        else {'detail': 'not found'},
    )


def test_coach_context_fetches_and_splits_sessions(store, stub, run_cli):
    store.save(Credentials(access_token='obt_test', base_url='https://api.obitrain.com'))
    _seed_context_routes(stub)

    code, out, err = run_cli('coach', 'context', '--json')

    assert code == 0, err
    data = json.loads(out)
    assert data['user']['username'] == 'julien'
    assert data['sport_profiles'][0]['ftp'] == 277
    assert data['measurements'] == {'last': {'weight': 71.5, 'resting_hr': 48}}
    assert [s['id'] for s in data['recent_sessions']] == ['s-done']
    assert [s['id'] for s in data['upcoming_sessions']] == ['s-plan']
    assert len(data['weekly_activity']) == 1


@pytest.mark.parametrize(
    ('argv', 'logged_in', 'expected_code', 'err_kind'),
    [
        pytest.param(('coach', 'context', '--json'), False, EXIT_AUTH, 'auth_required', id='unauthenticated'),
        pytest.param(('coach', 'context', '--days', '-1', '--json'), True, EXIT_USAGE, 'error', id='negative-days'),
        pytest.param(
            ('coach', 'context', '--upcoming-days', '-2', '--json'), True, EXIT_USAGE, 'error', id='negative-upcoming'
        ),
        pytest.param(('coach', 'context', '--weeks', '0', '--json'), True, EXIT_USAGE, 'error', id='zero-weeks'),
    ],
)
def test_coach_context_validation_and_auth(store, run_cli, argv, logged_in, expected_code, err_kind):
    if logged_in:
        store.save(Credentials(access_token='obt_test', base_url='https://api.obitrain.com'))

    code, _, err = run_cli(*argv)

    assert code == expected_code
    assert json.loads(err)['error'] == err_kind


@pytest.mark.parametrize(
    ('profiles_status', 'measurements_status', 'weekly_status', 'user_status', 'expected_code'),
    [
        pytest.param(404, 404, 404, 200, 0, id='tolerates-optional-404'),
        pytest.param(200, 200, 200, 401, EXIT_AUTH, id='401-propagates-as-auth'),
        pytest.param(200, 200, 200, 500, EXIT_SERVER, id='500-propagates-as-server'),
    ],
)
def test_coach_context_error_handling(
    store, stub, run_cli, profiles_status, measurements_status, weekly_status, user_status, expected_code
):
    store.save(Credentials(access_token='obt_test', base_url='https://api.obitrain.com'))
    _seed_context_routes(
        stub,
        profiles_status=profiles_status,
        measurements_status=measurements_status,
        weekly_status=weekly_status,
    )
    if user_status != 200:
        stub.routes[('GET', '/v1/user')].clear()
        stub.add('GET', '/v1/user', status=user_status, json_body={'detail': 'boom'})

    code, out, _ = run_cli('coach', 'context', '--json')

    assert code == expected_code
    if expected_code == 0:
        data = json.loads(out)
        assert data['sport_profiles'] == []
        assert data['measurements'] is None
        assert data['weekly_activity'] == []


def test_coach_init_scaffolds_and_preserves_existing_files(cfg_dir, store, stub, tmp_path, run_cli):
    store.save(Credentials(access_token='obt_test', base_url='https://api.obitrain.com'))
    _seed_context_routes(stub)
    target = tmp_path / 'my-coach'

    code, out, err = run_cli('coach', 'init', str(target), '--json')

    assert code == 0, err
    payload = json.loads(out)
    assert payload['authenticated'] is True
    assert payload['fetched'] is True
    assert sorted(payload['created']) == [
        '.agents/skills/obitrain-coach/SKILL.md',
        'AGENTS.md',
        'CLAUDE.md',
        'athlete.md',
    ]
    assert payload['skipped'] == []

    athlete = (target / 'athlete.md').read_text(encoding='utf-8')
    assert '`julien`' in athlete
    assert 'FTP 277 W' in athlete
    assert 'weight=71.5' in athlete
    assert 'polar' in athlete
    assert (target / 'CLAUDE.md').read_text(encoding='utf-8') == '@AGENTS.md\n'

    # Re-running without --force must never clobber user edits.
    (target / 'athlete.md').write_text('my custom notes', encoding='utf-8')
    code2, out2, _ = run_cli('coach', 'init', str(target), '--no-fetch', '--json')
    assert code2 == 0
    payload2 = json.loads(out2)
    assert payload2['created'] == []
    assert len(payload2['skipped']) == 4
    assert (target / 'athlete.md').read_text(encoding='utf-8') == 'my custom notes'

    # --force overwrites when explicitly requested.
    code3, out3, _ = run_cli('coach', 'init', str(target), '--no-fetch', '--force', '--json')
    assert code3 == 0
    assert len(json.loads(out3)['created']) == 4
    assert 'Not fetched yet' in (target / 'athlete.md').read_text(encoding='utf-8')


def test_coach_init_logged_out_and_fetch_warning(cfg_dir, store, stub, tmp_path, run_cli):
    target_offline = tmp_path / 'offline-coach'
    code, out, _ = run_cli('coach', 'init', str(target_offline), '--json')
    assert code == 0
    payload = json.loads(out)
    assert payload['authenticated'] is False
    assert payload['fetched'] is False
    assert any('obi auth login' in step for step in payload['next_steps'])

    # Authenticated but API errors out -> still scaffolds and surfaces fetch_warning.
    store.save(Credentials(access_token='obt_test', base_url='https://api.obitrain.com'))
    stub.add('GET', '/v1/user', status=503, json_body={'detail': 'unavailable'})
    target_warn = tmp_path / 'warn-coach'
    code2, out2, _ = run_cli('coach', 'init', str(target_warn), '--json')
    assert code2 == 0
    payload2 = json.loads(out2)
    assert payload2['fetched'] is False
    assert 'fetch_warning' in payload2
    assert (target_warn / 'athlete.md').exists()


def test_coach_init_with_login_flag(cfg_dir, stub, tmp_path, run_cli, monkeypatch):
    async def fast_sleep(_: float) -> None:
        pass

    monkeypatch.setattr('obitrain.auth.asyncio.sleep', fast_sleep)
    stub.add(
        'POST',
        '/v2/user/device/code',
        json_body={
            'device_code': 'dev-1',
            'user_code': 'ABCD-EFGH',
            'expires_in': 300,
            'interval': 1,
            'verification_uri_complete': 'https://auth.obitrain.com/link-device?code=ABCD-EFGH',
        },
    )
    stub.add('POST', '/v2/user/device/token', json_body={'token': 'obt_fresh'})
    _seed_context_routes(stub)

    target = tmp_path / 'login-coach'
    code, out, _ = run_cli('coach', 'init', str(target), '--login', '--json')

    assert code == 0
    # Stdout must stay a single valid JSON object even when --login runs.
    payload = json.loads(out)
    assert payload['authenticated'] is True
    assert payload['fetched'] is True


def test_coach_init_rejects_file_target(cfg_dir, tmp_path, run_cli):
    blocker = tmp_path / 'not-a-dir'
    blocker.write_text('x', encoding='utf-8')

    code, _, err = run_cli('coach', 'init', str(blocker), '--json')

    assert code == EXIT_USAGE
    assert json.loads(err)['error'] == 'error'


@pytest.mark.parametrize(
    ('argv', 'expected_rels'),
    [
        pytest.param(
            ('coach', 'skill', '--install', 'agents', '--json'),
            ('.agents/skills/obitrain-coach/SKILL.md',),
            id='agents',
        ),
        pytest.param(
            ('coach', 'skill', '--install', 'claude', '--json'),
            ('.claude/skills/obitrain-coach/SKILL.md',),
            id='claude',
        ),
        pytest.param(
            ('coach', 'skill', '--install', 'codex', '--json'), ('.codex/skills/obitrain-coach/SKILL.md',), id='codex'
        ),
        pytest.param(
            ('coach', 'skill', '--install', 'all', '--json'),
            (
                '.agents/skills/obitrain-coach/SKILL.md',
                '.claude/skills/obitrain-coach/SKILL.md',
                '.codex/skills/obitrain-coach/SKILL.md',
            ),
            id='all',
        ),
    ],
)
def test_coach_skill_install_targets(tmp_path, monkeypatch, run_cli, argv, expected_rels):
    monkeypatch.setenv('HOME', str(tmp_path))

    code, out, err = run_cli(*argv)

    assert code == 0, err
    payload = json.loads(out)
    expected = sorted(str((tmp_path / rel).resolve()) for rel in expected_rels)
    assert sorted(payload['installed']) == expected
    assert payload['skipped'] == []
    for path in expected:
        assert 'name: obitrain-coach' in Path(path).read_text(encoding='utf-8')

    # Second run skips without --force.
    code2, out2, _ = run_cli(*argv)
    assert code2 == 0
    assert json.loads(out2)['installed'] == []
    assert sorted(json.loads(out2)['skipped']) == expected


def test_coach_skill_print_and_custom_dir(tmp_path, run_cli):
    code, out, err = run_cli('coach', 'skill')
    assert code == 0, err
    assert out.startswith('---\nname: obitrain-coach\n')

    custom = tmp_path / 'custom-skills'
    with nullcontext():
        code2, out2, err2 = run_cli('coach', 'skill', '--dir', str(custom), '--json')
    assert code2 == 0, err2
    dest = (custom / 'obitrain-coach' / 'SKILL.md').resolve()
    assert json.loads(out2)['installed'] == [str(dest)]
    assert dest.exists()
