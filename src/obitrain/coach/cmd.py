from dataclasses import replace
from importlib.resources import files
from pathlib import Path
from typing import Any, Literal

import niquests
from piou import CommandGroup, Option
from rich.console import Console

from obitrain.auth import authenticate_device
from obitrain.coach.context import fetch_context, format_athlete_snapshot
from obitrain.config import Config
from obitrain.errors import ApiError, AuthError, ObiError
from obitrain.options import ConfigArg, OutputOpt
from obitrain.output import OutputFormat, agent_mode, render, render_confirm
from obitrain.runner import execute, guard

coach_group = CommandGroup('coach', help='Set up and run a local AI coach agent with Obitrain.')

SkillTarget = Literal['agents', 'claude', 'codex', 'all']

_SKILL_NAME = 'obitrain-coach'
_SKILL_TARGETS: dict[str, tuple[str, ...]] = {
    'agents': ('.agents/skills',),
    'claude': ('.claude/skills',),
    'codex': ('.codex/skills',),
    'all': ('.agents/skills', '.claude/skills', '.codex/skills'),
}


def _template(name: str) -> str:
    return (files('obitrain.coach') / 'templates' / name).read_text(encoding='utf-8')


def _pretty(output: OutputFormat) -> bool:
    return output == 'pretty' and not agent_mode()


def _write_file(path: Path, content: str, *, force: bool) -> bool:
    """Writes `content` to `path`, returning True when written and False when skipped."""
    if path.exists() and not force:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding='utf-8')
    return True


@coach_group.command('init', help='Scaffold a local AI coach workspace (AGENTS.md, athlete.md, skill).')
def init_cmd(
    directory: str = Option('obitrain-coach', arg_name='directory', help='Target directory to initialize.'),
    force: bool = Option(False, '-f', '--force', help='Overwrite existing files.'),
    no_fetch: bool = Option(False, '--no-fetch', help='Skip fetching live Obitrain profile data into athlete.md.'),
    login: bool = Option(False, '--login', help='Run device-code login first when not yet authenticated.'),
    config: Config = ConfigArg,
    output: OutputFormat = OutputOpt,
) -> None:
    execute(_init(Path(directory), config, output, force=force, no_fetch=no_fetch, login=login))


@coach_group.command('skill', help='Print or install the bundled obitrain-coach agent skill (SKILL.md).')
def skill_cmd(
    install: SkillTarget | None = Option(
        None, '--install', help='Install into user skill directory: agents, claude, codex, or all.'
    ),
    target_dir: str | None = Option(
        None, '--dir', help='Custom skills root directory (writes <dir>/obitrain-coach/SKILL.md).'
    ),
    force: bool = Option(False, '-f', '--force', help='Overwrite an existing installed SKILL.md.'),
    output: OutputFormat = OutputOpt,
) -> None:
    with guard():
        skill_text = _template('SKILL.md')
        if install is None and target_dir is None:
            print(skill_text, end='')
            return

        roots: list[Path] = []
        if install is not None:
            home = Path.home()
            roots.extend(home / rel for rel in _SKILL_TARGETS[install])
        if target_dir is not None:
            roots.append(Path(target_dir).expanduser())

        installed: list[str] = []
        skipped: list[str] = []
        seen: set[Path] = set()
        for root in roots:
            dest = (root / _SKILL_NAME / 'SKILL.md').resolve()
            if dest in seen:
                continue
            seen.add(dest)
            if _write_file(dest, skill_text, force=force):
                installed.append(str(dest))
            else:
                skipped.append(str(dest))

        result = {'skill': _SKILL_NAME, 'installed': installed, 'skipped': skipped}
        if _pretty(output):
            console = Console()
            for path in installed:
                render_confirm('installed', path, console=console)
            for path in skipped:
                console.print(f'[dim]• skipped (exists, pass --force to overwrite) · {path}[/dim]')
        else:
            render(result, output)


@coach_group.command('context', help='Fetch an athlete snapshot (profile, zones, measurements, recent & upcoming).')
def context_cmd(
    days: int = Option(14, '--days', help='Past days of sessions to include.'),
    upcoming_days: int = Option(14, '--upcoming-days', help='Future days of planned sessions to include.'),
    weeks: int = Option(4, '--weeks', help='Weeks of weekly activity stats to include.'),
    config: Config = ConfigArg,
    output: OutputFormat = OutputOpt,
) -> None:
    execute(_context(config, output, days=days, upcoming_days=upcoming_days, weeks=weeks))


async def _context(
    config: Config,
    output: OutputFormat,
    *,
    days: int,
    upcoming_days: int,
    weeks: int,
) -> int:
    snapshot = await fetch_context(config, days=days, upcoming_days=upcoming_days, weeks=weeks)
    render(snapshot, output)
    return 0


async def _init(
    directory: Path,
    config: Config,
    output: OutputFormat,
    *,
    force: bool,
    no_fetch: bool,
    login: bool,
) -> int:
    if directory.exists() and not directory.is_dir():
        raise ObiError(f'target path exists and is not a directory: {directory}')

    creds = config.creds
    if login and not creds.logged_in:
        creds = await authenticate_device(config, 'obi coach')
        config = replace(config, creds=creds)

    fetched_context: dict[str, Any] | None = None
    fetch_warning: str | None = None
    if creds.logged_in and not no_fetch:
        try:
            fetched_context = await fetch_context(config, days=7, upcoming_days=7, weeks=2)
        except (AuthError, ApiError, niquests.exceptions.RequestException) as exc:
            fetch_warning = str(exc)

    root = directory.resolve()
    files_to_write: list[tuple[Path, str]] = [
        (root / 'AGENTS.md', _template('AGENTS.md')),
        (root / 'CLAUDE.md', '@AGENTS.md\n'),
        (root / 'athlete.md', _template('athlete.md').format(snapshot=format_athlete_snapshot(fetched_context))),
        (root / '.agents' / 'skills' / _SKILL_NAME / 'SKILL.md', _template('SKILL.md')),
    ]

    created: list[str] = []
    skipped: list[str] = []
    for path, content in files_to_write:
        rel = str(path.relative_to(root))
        if _write_file(path, content, force=force):
            created.append(rel)
        else:
            skipped.append(rel)

    next_steps: list[str] = []
    if not creds.logged_in:
        next_steps.append('obi auth login --description "coach-bot"')
    next_steps.append(f'cd {directory}')
    next_steps.append('Edit athlete.md with your goals, schedule, and guardrails')
    next_steps.append('Launch your agent (e.g. `claude`, `codex`, or `vibe`)')

    payload: dict[str, Any] = {
        'directory': str(root),
        'authenticated': creds.logged_in,
        'fetched': fetched_context is not None,
        'created': created,
        'skipped': skipped,
        'next_steps': next_steps,
    }
    if fetch_warning is not None:
        payload['fetch_warning'] = fetch_warning

    if _pretty(output):
        _render_init_pretty(payload)
    else:
        render(payload, output)
    return 0


def _render_init_pretty(payload: dict[str, Any], *, console: Console | None = None) -> None:
    console = console or Console()
    render_confirm('coach workspace ready', payload['directory'], console=console)
    if payload['created']:
        console.print(f'  [bold]created:[/bold] {", ".join(payload["created"])}')
    if payload['skipped']:
        console.print(f'  [dim]skipped (use --force to overwrite): {", ".join(payload["skipped"])}[/dim]')
    if warning := payload.get('fetch_warning'):
        console.print(f'  [yellow3]! could not fetch Obitrain snapshot:[/yellow3] {warning}')
    console.print('  [bold]next:[/bold]')
    for step in payload['next_steps']:
        console.print(f'    • {step}')
