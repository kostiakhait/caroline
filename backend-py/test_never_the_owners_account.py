"""No test signs in to the owner's account (conftest._never_the_owners_account)."""

from pathlib import Path

from app import login_api
from app.plugins import sw_api


def test_a_test_finds_nobody_signed_in_and_never_the_machines_login_file():
    assert sw_api.load_credentials() is None and not login_api.is_logged_in()
    assert sw_api.CREDENTIALS_PATH != Path.home() / ".mcp-notes" / "credentials.json"


def test_a_sign_out_in_a_test_never_deletes_the_machines_login():
    real = Path.home() / ".mcp-notes" / "credentials.json"
    existed = real.exists()
    login_api.clear_credentials()
    assert real.exists() == existed
