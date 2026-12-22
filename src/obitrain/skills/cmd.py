from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path
from typing import Literal

from piou import CommandGroup, Option
from rich.console import Console

from obitrain.errors import ObiError
from obitrain.options import OutputOpt
from obitrain.output import OutputFormat, agent_mode, render, render_confirm
from obitrain.runner import guard

skill_group = CommandGroup('skill', help='Inspect and install bundled agent skills.')

SkillTarget = Literal['agents', 'claude', 'codex', 'all']
InitTemplate = Literal['coach']

_DEFAULT_SKILL = 'obitrain-coach'
_SKILL_TARGETS: dict[str, tuple[str, ...]] = {
    'agents': ('.agents/skills',),
    'claude': ('.claude/skills',),
    'codex': ('.codex/skills',),
    'all': ('.agents/skills', '.claude/skills', '.codex/skills'),
}


@dataclass(frozen=True)
class SkillInfo:
    """Metadata for a skill bundled inside the obitrain package."""

    name: str
    description: str


_BUNDLED_SKILLS: tuple[SkillInfo, ...] = (
    SkillInfo(
        name='obitrain-coach',
        description='Personal training coach powered by Obitrain and the obi CLI.',
    ),
)
_SKILL_MAP: dict[str, SkillInfo] = {s.name: s for s in _BUNDLED_SKILLS}


def _template(skill_name: str, filename: str) -> str:
    return (files('obitrain.skills') / 'templates' / skill_name / filename).read_text(encoding='utf-8')


def _resolve_skill(name: str) -> SkillInfo:
    if name in _SKILL_MAP:
        return _SKILL_MAP[name]
    available = ', '.join(_SKILL_MAP)
    raise ObiError(f'unknown skill {name!r}; available skills: {available}')


def _pretty(output: OutputFormat) -> bool:
    return output == 'pretty' and not agent_mode()


def _write_file(path: Path, content: str, *, force: bool) -> bool:
    """Writes `content` to `path`, returning True when written and False when skipped."""
    if path.exists() and not force:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding='utf-8')
    return True


@skill_group.command('list', help='List bundled agent skills.')
def list_skills(output: OutputFormat = OutputOpt) -> None:
    items = [{'name': s.name, 'description': s.description} for s in _BUNDLED_SKILLS]
    render(items, output)


@skill_group.command('show', help='Print a bundled skill (SKILL.md) to stdout.')
def show_skill(
    name: str = Option(..., arg_name='name', help='Skill name to print (see `obi skill list`).'),
) -> None:
    with guard():
        info = _resolve_skill(name)
        print(_template(info.name, 'SKILL.md'), end='')


@skill_group.command('install', help='Install a bundled skill into an agent skills directory.')
def install_skill(
    name: str = Option(..., arg_name='name', help='Skill name to install (see `obi skill list`).'),
    target: SkillTarget | None = Option(
        None,
        '--target',
        help='User skill directory: agents (~/.agents/skills), claude, codex, or all (default: agents).',
    ),
    target_dir: str | None = Option(
        None, '--dir', help='Custom skills root directory (writes <dir>/<skill>/SKILL.md).'
    ),
    force: bool = Option(False, '-f', '--force', help='Overwrite an existing installed SKILL.md.'),
    output: OutputFormat = OutputOpt,
) -> None:
    with guard():
        info = _resolve_skill(name)
        content = _template(info.name, 'SKILL.md')

        roots: list[Path] = []
        effective_target = target if target is not None else (None if target_dir is not None else 'agents')
        if effective_target is not None:
            home = Path.home()
            roots.extend(home / rel for rel in _SKILL_TARGETS[effective_target])
        if target_dir is not None:
            roots.append(Path(target_dir).expanduser())

        installed: list[str] = []
        skipped: list[str] = []
        seen: set[Path] = set()
        for root in roots:
            dest = (root / info.name / 'SKILL.md').resolve()
            if dest in seen:
                continue
            seen.add(dest)
            if _write_file(dest, content, force=force):
                installed.append(str(dest))
            else:
                skipped.append(str(dest))

        result = {'skill': info.name, 'installed': installed, 'skipped': skipped}
        if _pretty(output):
            console = Console()
            for path in installed:
                render_confirm('installed', path, console=console)
            for path in skipped:
                console.print(f'[dim]• skipped (exists, pass --force to overwrite) · {path}[/dim]')
        else:
            render(result, output)


def init_cmd(
    directory: str = Option(..., arg_name='directory', help='Target directory to initialize (e.g. ./my-coach).'),
    template: InitTemplate = Option('coach', '--template', help='Workspace template to scaffold.'),
    force: bool = Option(
        False,
        '-f',
        '--force',
        help='Overwrite managed template files (AGENTS.md, SKILL.md); never overwrites athlete.md.',
    ),
    output: OutputFormat = OutputOpt,
) -> None:
    """Scaffold an offline local-agent workspace for Obitrain."""
    with guard():
        target = Path(directory)
        if target.exists() and not target.is_dir():
            raise ObiError(f'target path exists and is not a directory: {directory}')

        root = target.resolve()
        # Managed files may be refreshed with --force; user-owned files are never overwritten.
        managed: list[tuple[Path, str]] = [
            (root / 'AGENTS.md', _template(_DEFAULT_SKILL, 'AGENTS.md')),
            (root / '.agents' / 'skills' / _DEFAULT_SKILL / 'SKILL.md', _template(_DEFAULT_SKILL, 'SKILL.md')),
        ]
        user_owned: list[tuple[Path, str]] = [
            (root / 'athlete.md', _template(_DEFAULT_SKILL, 'athlete.md')),
        ]

        created: list[str] = []
        skipped: list[str] = []
        for path, content in managed:
            rel = str(path.relative_to(root))
            if _write_file(path, content, force=force):
                created.append(rel)
            else:
                skipped.append(rel)
        for path, content in user_owned:
            rel = str(path.relative_to(root))
            if _write_file(path, content, force=False):
                created.append(rel)
            else:
                skipped.append(rel)

        next_steps = [
            'obi auth login --description "coach-bot"  # if not already logged in',
            f'cd {directory}',
            'Launch your agent (e.g. `claude`, `codex`, or `vibe`) — it will interview you to fill athlete.md',
        ]
        payload = {
            'directory': str(root),
            'template': template,
            'created': created,
            'skipped': skipped,
            'next_steps': next_steps,
        }
        if _pretty(output):
            console = Console()
            render_confirm('workspace ready', payload['directory'], f'template {template}', console=console)
            if created:
                console.print(f'  [bold]created:[/bold] {", ".join(created)}')
            if skipped:
                console.print(f'  [dim]skipped (preserved): {", ".join(skipped)}[/dim]')
            console.print('  [bold]next:[/bold]')
            for step in next_steps:
                console.print(f'    • {step}')
        else:
            render(payload, output)
