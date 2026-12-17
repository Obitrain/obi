import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Generator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from playwright.sync_api import Page

type Decision = Literal['approve', 'deny']

_LINK = re.compile(r'https?://\S+/link-device\?code=[\w-]+')
# a developer's own obi settings must not leak into the runs
_CLEARED_ENV = ('OBI_TOKEN', 'OBI_PROFILE', 'OBI_BASE_URL')


def find_link(text: str) -> str:
    """The link-device URL in `text`; fails when obi printed none."""
    if (match := _LINK.search(text)) is None:
        raise AssertionError(f'no link-device URL in: {text!r}')
    return match.group(0)


@dataclass(frozen=True)
class Account:
    """A web account created for the run."""

    username: str
    password: str

    @property
    def email(self) -> str:
        return f'{self.username}@test.test'


@dataclass(frozen=True)
class ToolResult:
    is_error: bool
    text: str


@dataclass
class Login:
    """A running `obi auth login`, read up to the link it prints."""

    proc: subprocess.Popen[str]
    link: str
    printed: str

    def wait(self) -> tuple[int, str]:
        """Waits for obi to finish polling; returns its exit code and everything it printed."""
        rest, _ = self.proc.communicate(timeout=60)
        return self.proc.returncode, self.printed + rest


@dataclass
class Mcp:
    """`obi mcp` on stdio, spoken to in newline-delimited JSON-RPC."""

    proc: subprocess.Popen[str]
    last_id: int = 0

    def send(self, message: dict[str, Any]) -> None:
        if self.proc.stdin is None:
            raise RuntimeError('obi mcp has no stdin')
        self.proc.stdin.write(json.dumps({'jsonrpc': '2.0', **message}) + '\n')
        self.proc.stdin.flush()

    def rpc(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        if self.proc.stdout is None:
            raise RuntimeError('obi mcp has no stdout')
        self.last_id += 1
        self.send({'id': self.last_id, 'method': method, 'params': params or {}})
        while line := self.proc.stdout.readline():
            if (reply := json.loads(line)).get('id') == self.last_id:
                return reply
        raise RuntimeError('obi mcp exited')

    def call(self, tool: str, arguments: dict[str, Any] | None = None) -> ToolResult:
        result = self.rpc('tools/call', {'name': tool, 'arguments': arguments or {}})['result']
        return ToolResult(bool(result.get('isError')), result['content'][0]['text'])

    def wait_linked(self, timeout: float = 60) -> ToolResult:
        """Calls `whoami` until the background login has saved a token."""
        deadline = time.monotonic() + timeout
        while (result := self.call('whoami')).is_error and time.monotonic() < deadline:
            time.sleep(2)
        return result


@dataclass
class Obi:
    """This checkout's obi, run against `base_url` with its credentials kept in `config_dir`."""

    base_url: str
    config_dir: Path

    def _env(self) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if k not in _CLEARED_ENV}
        return env | {'OBI_CONFIG_DIR': str(self.config_dir), 'PYTHONUNBUFFERED': '1'}

    def _argv(self, *args: str) -> list[str]:
        return [sys.executable, '-m', 'obitrain', *args, '--base-url', self.base_url]

    def run(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(self._argv(*args), env=self._env(), capture_output=True, text=True, timeout=60)

    def logged_in(self) -> bool:
        return json.loads(self.run('auth', 'status', '-o', 'json').stdout)['logged_in']

    def login(self) -> Login:
        """Starts `obi auth login` and returns once it has printed the link."""
        argv = self._argv('auth', 'login', '--description', 'obi e2e')
        proc = subprocess.Popen(argv, env=self._env(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if proc.stdout is None:
            raise RuntimeError('obi auth login has no stdout')
        printed = ''
        while line := proc.stdout.readline():
            printed += line
            if _LINK.search(line):
                return Login(proc, find_link(line), printed)
        proc.wait()
        raise AssertionError(f'obi auth login printed no link: {printed!r}')

    @contextmanager
    def mcp(self) -> Generator[Mcp]:
        """`obi mcp`, initialized, stopped on exit."""
        pipe = subprocess.PIPE
        proc = subprocess.Popen(
            self._argv('mcp'), env=self._env(), stdin=pipe, stdout=pipe, stderr=subprocess.DEVNULL, text=True
        )
        mcp = Mcp(proc)
        try:
            client = {'name': 'obi-e2e', 'version': '0'}
            mcp.rpc('initialize', {'protocolVersion': '2025-06-18', 'capabilities': {}, 'clientInfo': client})
            mcp.send({'method': 'notifications/initialized'})
            yield mcp
        finally:
            proc.terminate()
            proc.wait(timeout=10)


@dataclass
class Web:
    """The link-device pages, used as a person would."""

    page: Page

    def sign_up(self, link: str, account: Account) -> None:
        """Creates `account` from a link, ending on the approve page."""
        self.page.goto(link)
        self.page.click('a.btn.alt[href^="/web/signup"]')
        self.page.fill('input[name=email]', account.email)
        self.page.fill('input[name=username]', account.username)
        self.page.fill('input[name=password]', account.password)
        self.page.check('#privacy')
        self.page.click('form button[type=submit]')
        self.page.wait_for_selector('input[name=days]')

    def sign_in(self, link: str, account: Account) -> None:
        """Signs in from a link, ending on the approve page."""
        self.page.goto(link)
        self.page.click('a.btn[href^="/web/login"]')
        self.page.fill('input[name=identifier]', account.username)
        self.page.fill('input[name=password]', account.password)
        self.page.click('form button[type=submit]')
        self.page.wait_for_selector('input[name=days]')

    def decide(self, decision: Decision) -> None:
        if decision == 'approve':
            self.page.click('label[for=d7]')
            self.page.click('form[action="/link-device/approve"] button.btn:not([formaction])')
            self.page.wait_for_selector('.icon.ok')
        else:
            self.page.click('button[formaction="/link-device/deny"]')
            self.page.wait_for_selector('.icon.bad')
