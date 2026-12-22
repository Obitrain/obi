import json
import re
import shlex
from pathlib import Path

import pytest

from obitrain.api.schema import describe_operation
from obitrain.errors import EXIT_USAGE


def test_skill_list_and_show(run_cli):
    code, out, err = run_cli('skill', 'list', '--json')
    assert code == 0, err
    items = json.loads(out)
    assert [item['name'] for item in items] == ['obitrain-coach']

    code2, out2, err2 = run_cli('skill', 'show', 'obitrain-coach')
    assert code2 == 0, err2
    assert out2.startswith('---\nname: obitrain-coach\n')


def test_skill_unknown_name_exits_usage(run_cli):
    code, _, err = run_cli('skill', 'show', 'does-not-exist')
    assert code == EXIT_USAGE
    assert json.loads(err)['error'] == 'error'


@pytest.mark.parametrize(
    ('argv', 'expected_rels'),
    [
        pytest.param(
            ('skill', 'install', 'obitrain-coach', '--json'),
            ('.agents/skills/obitrain-coach/SKILL.md',),
            id='default-agents',
        ),
        pytest.param(
            ('skill', 'install', 'obitrain-coach', '--target', 'claude', '--json'),
            ('.claude/skills/obitrain-coach/SKILL.md',),
            id='claude',
        ),
        pytest.param(
            ('skill', 'install', 'obitrain-coach', '--target', 'codex', '--json'),
            ('.codex/skills/obitrain-coach/SKILL.md',),
            id='codex',
        ),
        pytest.param(
            ('skill', 'install', 'obitrain-coach', '--target', 'all', '--json'),
            (
                '.agents/skills/obitrain-coach/SKILL.md',
                '.claude/skills/obitrain-coach/SKILL.md',
                '.codex/skills/obitrain-coach/SKILL.md',
            ),
            id='all',
        ),
    ],
)
def test_skill_install_targets_and_idempotency(tmp_path, monkeypatch, run_cli, argv, expected_rels):
    monkeypatch.setenv('HOME', str(tmp_path))

    code, out, err = run_cli(*argv)
    assert code == 0, err
    expected = sorted(str((tmp_path / rel).resolve()) for rel in expected_rels)
    payload = json.loads(out)
    assert sorted(payload['installed']) == expected
    assert payload['skipped'] == []
    for path in expected:
        assert 'name: obitrain-coach' in Path(path).read_text(encoding='utf-8')

    # Re-running skips existing installs without --force, and overwrites with --force.
    code2, out2, _ = run_cli(*argv)
    assert code2 == 0
    assert json.loads(out2)['installed'] == []
    assert sorted(json.loads(out2)['skipped']) == expected

    code3, out3, _ = run_cli(*argv, '--force')
    assert code3 == 0
    assert sorted(json.loads(out3)['installed']) == expected


def test_skill_install_custom_dir(tmp_path, run_cli):
    custom = tmp_path / 'project-skills'
    code, out, err = run_cli('skill', 'install', 'obitrain-coach', '--dir', str(custom), '--json')
    assert code == 0, err
    dest = (custom / 'obitrain-coach' / 'SKILL.md').resolve()
    assert json.loads(out)['installed'] == [str(dest)]
    assert dest.exists()


def test_init_scaffolds_and_never_overwrites_athlete_profile(tmp_path, run_cli):
    target = tmp_path / 'my-coach'

    code, out, err = run_cli('init', str(target), '--json')
    assert code == 0, err
    payload = json.loads(out)
    assert payload['template'] == 'coach'
    assert sorted(payload['created']) == [
        '.agents/skills/obitrain-coach/SKILL.md',
        'AGENTS.md',
        'athlete.md',
    ]
    assert payload['skipped'] == []
    assert not (target / 'CLAUDE.md').exists()

    # User edits athlete.md and AGENTS.md; --force refreshes managed files only.
    (target / 'athlete.md').write_text('# My private notes\n', encoding='utf-8')
    (target / 'AGENTS.md').write_text('# Stale\n', encoding='utf-8')

    code2, out2, _ = run_cli('init', str(target), '--json')
    assert code2 == 0
    assert json.loads(out2)['created'] == []
    assert len(json.loads(out2)['skipped']) == 3

    code3, out3, _ = run_cli('init', str(target), '--force', '--json')
    assert code3 == 0
    payload3 = json.loads(out3)
    assert sorted(payload3['created']) == ['.agents/skills/obitrain-coach/SKILL.md', 'AGENTS.md']
    assert payload3['skipped'] == ['athlete.md']
    assert (target / 'athlete.md').read_text(encoding='utf-8') == '# My private notes\n'
    assert '# Obitrain Local Coach' in (target / 'AGENTS.md').read_text(encoding='utf-8')


def test_init_rejects_file_target(tmp_path, run_cli):
    blocker = tmp_path / 'not-a-dir'
    blocker.write_text('x', encoding='utf-8')

    code, _, err = run_cli('init', str(blocker), '--json')
    assert code == EXIT_USAGE
    assert json.loads(err)['error'] == 'error'


def test_coach_skill_api_examples_match_openapi_spec(run_cli):
    """Guards every `obi api ...` command in the bundled SKILL.md against the vendored OpenAPI spec."""
    code, skill_md, err = run_cli('skill', 'show', 'obitrain-coach')
    assert code == 0, err

    commands = re.findall(r'^\s*obi api\s+(.+)$', skill_md, flags=re.MULTILINE)
    assert len(commands) >= 6

    for line in commands:
        tokens = shlex.split(line)
        path = tokens[0]
        if '...' in tokens:
            continue
        method = 'GET'
        query_keys: set[str] = set()
        has_data = False
        i = 1
        while i < len(tokens):
            tok = tokens[i]
            if tok in ('-X', '--method'):
                method = tokens[i + 1].upper()
                i += 2
            elif tok in ('-q', '--query'):
                query_keys.add(tokens[i + 1].split('=', 1)[0])
                i += 2
            elif tok in ('-d', '--data'):
                has_data = True
                i += 2
            else:
                i += 1
        if has_data and '-X' not in tokens and '--method' not in tokens:
            method = 'POST'

        op = describe_operation(path, method)
        query_params = {p['name']: p for p in op['parameters'] if p.get('in') == 'query'}
        unknown = query_keys - set(query_params)
        assert not unknown, f'unknown query params {unknown} in: obi api {line}'
        required = {name for name, p in query_params.items() if p.get('required')}
        missing = required - query_keys
        assert not missing, f'missing required query params {missing} in: obi api {line}'
