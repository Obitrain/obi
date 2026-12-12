import pytest

from obitrain import __version__
from obitrain.agent import agent_slug, detect_agent, user_agent


@pytest.mark.parametrize(
    ('name', 'expected'),
    [
        pytest.param('claude-code_2-1-345_agent', 'claude-code', id='ai-agent-value'),
        pytest.param('claude-code/2.1.345 (darwin)', 'claude-code', id='user-agent'),
        pytest.param('codex-mcp-client', 'codex', id='known-prefix'),
        pytest.param('codex_cli_rs/0.77.0', 'codex', id='known-product'),
        pytest.param('codexy', 'codexy', id='not-a-known-prefix'),
        pytest.param('Goose Desktop', 'goose', id='unknown-kept'),
        pytest.param('  ', None, id='blank'),
        pytest.param(None, None, id='missing'),
    ],
)
def test_agent_slug(name, expected):
    assert agent_slug(name) == expected


@pytest.mark.parametrize(
    ('environ', 'expected'),
    [
        pytest.param({'AI_AGENT': 'claude-code_2-1_agent', 'CODEX_THREAD_ID': 't'}, 'claude-code', id='ai-agent-first'),
        pytest.param({'CODEX_THREAD_ID': 't'}, 'codex', id='codex'),
        pytest.param({'CLAUDECODE': '1'}, 'claude-code', id='claude-code'),
        pytest.param({'OBI_AGENT_MODE': '1', 'TERM': 'xterm'}, None, id='no-agent'),
    ],
)
def test_detect_agent(environ, expected):
    assert detect_agent(environ) == expected


@pytest.mark.parametrize(
    ('via', 'agent', 'expected'),
    [
        pytest.param('cli', None, f'obi/{__version__} (cli)', id='person-or-script'),
        pytest.param('mcp', 'codex', f'obi/{__version__} (mcp; agent=codex)', id='agent'),
    ],
)
def test_user_agent(via, agent, expected):
    assert user_agent(via, agent) == expected
