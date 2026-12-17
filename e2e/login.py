import pytest

from e2e.drivers import Account, Decision, Obi, Web, find_link


@pytest.mark.parametrize(
    ('decision', 'exit_code', 'logged_in'),
    [
        pytest.param('approve', 0, True, id='approve'),
        pytest.param('deny', 4, False, id='deny'),
    ],
)
def test_cli_login(obi: Obi, web: Web, account: Account, decision: Decision, exit_code: int, logged_in: bool):
    login = obi.login()
    assert login.link.startswith(f'{obi.base_url}/link-device?code=')

    web.sign_in(login.link, account)
    web.decide(decision)

    code, printed = login.wait()
    assert code == exit_code, printed
    assert obi.logged_in() is logged_in
    assert (account.username in obi.run('auth', 'whoami', '-o', 'json').stdout) is logged_in


def test_mcp_login(obi: Obi, web: Web, account: Account):
    with obi.mcp() as mcp:
        signed_out = mcp.call('whoami')
        assert signed_out.is_error and 'call the `login` tool' in signed_out.text

        started = mcp.call('login')
        link = find_link(started.text)
        pending = mcp.call('whoami')
        assert pending.is_error and pending.text.startswith('not linked yet')
        assert mcp.call('login') == started  # one flow at a time

        web.sign_in(link, account)
        web.decide('approve')

        assert account.username in mcp.wait_linked().text
        assert mcp.call('login').text == 'already logged in; nothing to do'
    assert obi.logged_in()
