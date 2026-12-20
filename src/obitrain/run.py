from piou import Cli
from piou.formatter import RichFormatter

from obitrain import __version__
from obitrain.api import api_cmd
from obitrain.api.schema import schema_group
from obitrain.auth import auth_group
from obitrain.events import events_cmd, watch_cmd
from obitrain.mcp.cmd import mcp_cmd
from obitrain.skills import init_cmd, skill_group

cli = Cli(
    description='Command-line client for the Obitrain API.',
    formatter=RichFormatter(show_default=True),
    show_help_on_error=True,
)

cli.add_command('api', api_cmd, help='Make an authenticated request to any API path.')
cli.add_command('events', events_cmd, help='Fetch cursor-paginated domain events from Obitrain.')
cli.add_command('init', init_cmd, help='Scaffold a local-agent workspace for Obitrain.')
cli.add_command('mcp', mcp_cmd, help='Run the Obitrain MCP server (stdio, or HTTP with --http).')
cli.add_command('watch', watch_cmd, help='Watch Obitrain events with a persistent cursor and optional --exec.')
cli.add_command_group(auth_group)
cli.add_command_group(schema_group)
cli.add_command_group(skill_group)


@cli.command('version', help='Show the obi version.')
def _version() -> None:
    print(__version__)


@cli.command('quickstart', help='Print the agent quickstart: discovery, auth, calling, error repair.')
def _quickstart() -> None:
    from importlib.resources import files

    print((files('obitrain') / 'quickstart.md').read_text(), end='')


def run() -> None:
    cli.run()
