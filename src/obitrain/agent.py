import os
import re
from collections.abc import Mapping
from typing import Literal

from obitrain import __version__

Via = Literal['cli', 'mcp']

# Agents named by their slug; client names starting with one map to it (codex-mcp-client -> codex)
KNOWN_AGENTS = ('claude-code', 'codex', 'cursor', 'copilot', 'gemini', 'amazon-q')

# Variables an agent sets in the commands it runs; `AI_AGENT` (e.g. claude-code_2-1-345_agent) is read first
AGENT_ENV = (
    ('CLAUDECODE', 'claude-code'),
    ('CLAUDE_CODE', 'claude-code'),
    ('CODEX_THREAD_ID', 'codex'),
    ('CODEX_SANDBOX', 'codex'),
    ('CURSOR_AGENT', 'cursor'),
    ('GITHUB_COPILOT', 'copilot'),
    ('AMAZON_Q', 'amazon-q'),
)
_NON_SLUG = re.compile(r'[^a-z0-9]+')
_MAX_SLUG = 32


def agent_slug(name: str | None) -> str | None:
    """Short lowercase slug of a client name (`AI_AGENT`, MCP clientInfo name, User-Agent), or None if empty.

    Only the product part is kept (`claude-code_2-1_agent`, `claude-code/2.1` -> `claude-code`); a name starting
    with a known agent becomes that agent.
    """
    if not name:
        return None
    product = re.split(r'[_/\s(]', name.strip().lower(), maxsplit=1)[0]
    slug = _NON_SLUG.sub('-', product).strip('-')[:_MAX_SLUG].strip('-')
    if not slug:
        return None
    return next((known for known in KNOWN_AGENTS if slug == known or slug.startswith(f'{known}-')), slug)


def detect_agent(environ: Mapping[str, str] = os.environ) -> str | None:
    """The agent running obi, from the variables it sets in its commands, or None for a person or a script."""
    if slug := agent_slug(environ.get('AI_AGENT')):
        return slug
    return next((agent for var, agent in AGENT_ENV if environ.get(var)), None)


def user_agent(via: Via, agent: str | None = None) -> str:
    """User-Agent naming obi, how it was reached and the agent behind it, e.g. `obi/0.3.0 (mcp; agent=codex)`."""
    return f'obi/{__version__} ({via}; agent={agent})' if agent else f'obi/{__version__} ({via})'
