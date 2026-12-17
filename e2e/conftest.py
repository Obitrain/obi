import os
from collections.abc import Iterator
from pathlib import Path
from uuid import uuid4

import niquests
import pytest
from playwright.sync_api import Browser, sync_playwright

from e2e.drivers import Account, Obi, Web

STAGING = 'http://obitrain-api-stg'


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption(
        '--base-url',
        default=os.environ.get('OBI_E2E_BASE_URL', STAGING),
        help=f'Obitrain API to run against (default: $OBI_E2E_BASE_URL, else {STAGING} on the tailnet)',
    )
    parser.addoption('--channel', default='chrome', help="Playwright browser channel; '' for its bundled Chromium")


@pytest.fixture(scope='session')
def base_url(pytestconfig: pytest.Config) -> str:
    url = str(pytestconfig.getoption('base_url')).rstrip('/')
    try:
        niquests.get(f'{url}/link-device', timeout=10).raise_for_status()
    except niquests.exceptions.RequestException as exc:
        pytest.fail(f'{url} is unreachable ({exc}); staging needs the tailnet, or pass --base-url')
    return url


@pytest.fixture(scope='session')
def browser(pytestconfig: pytest.Config) -> Iterator[Browser]:
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=pytestconfig.getoption('channel') or None)
        yield browser
        browser.close()


@pytest.fixture
def web(browser: Browser) -> Iterator[Web]:
    context = browser.new_context(locale='en-US')
    yield Web(context.new_page())
    context.close()


@pytest.fixture(scope='session')
def account(base_url: str, browser: Browser) -> Account:
    """One new web account per run, signed up from a link-device page; the API has no account deletion."""
    account = Account(username=f'obie2e{uuid4().hex[:8]}', password=f'e2e-{uuid4().hex}')
    resp = niquests.post(f'{base_url}/v2/user/device/code', json={'description': 'obi e2e signup'}, timeout=10)
    resp.raise_for_status()
    context = browser.new_context(locale='en-US')
    Web(context.new_page()).sign_up(resp.json()['verification_uri_complete'], account)
    context.close()
    return account


@pytest.fixture
def obi(base_url: str, tmp_path: Path) -> Obi:
    return Obi(base_url, tmp_path / 'obi')
