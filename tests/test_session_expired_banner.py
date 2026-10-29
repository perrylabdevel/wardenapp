"""An expired session must never send an unattended tab into Microsoft sign-in.

Navigating to /auth/login on any 401 took a tab nobody was watching through
Microsoft sign-in after every idle timeout, where anything holding a stale
password for the account failed on its own and counted towards lockout. The
interceptor now shows a banner; signing in again is the operator's click.
"""

from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "app" / "static"


def test_a_401_shows_the_banner_and_does_not_navigate():
    source = (STATIC / "js" / "security.js").read_text(encoding="utf-8")
    assert "location.assign" not in source
    assert "location.href =" not in source
    assert "showSessionExpired()" in source


def test_the_banner_and_its_sign_in_link_are_in_the_page():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    assert 'id="session-expired-banner"' in html
    assert 'id="session-expired-signin"' in html
