"""Secrets: the wallet, and the private file while there is none. The keyring is faked."""
import keyring
import pytest
from keyring.errors import KeyringLocked, NoKeyringError, PasswordDeleteError

from anidash import paths, vault


@pytest.fixture()
def wallet(home, monkeypatch):
    """state: up, none (not started yet) or locked"""
    w = {"state": "up", "data": {}}

    def check():
        if w["state"] == "none":
            raise NoKeyringError("none")
        if w["state"] == "locked":
            raise KeyringLocked("locked")

    def get(service, key):
        check()
        return w["data"].get(key)

    def put(service, key, value):
        check()
        w["data"][key] = value

    def delete(service, key):
        check()
        if key not in w["data"]:
            raise PasswordDeleteError("not found")
        del w["data"][key]
    monkeypatch.setattr(keyring, "get_password", get)
    monkeypatch.setattr(keyring, "set_password", put)
    monkeypatch.setattr(keyring, "delete_password", delete)
    monkeypatch.setattr(vault, "_redetect", lambda: None)
    monkeypatch.setattr(vault, "_file_mode", False)
    return w


def test_a_login_saved_without_a_wallet_moves_into_it(wallet):
    wallet["state"] = "none"  # anidash started before the desktop's wallet
    vault.set("anilist_token", "tok")
    assert paths.SECRETS_FILE.exists() and vault.get("anilist_token") == "tok"
    wallet["state"] = "up"
    vault._file_mode = False
    assert vault.get("anilist_token") == "tok" and wallet["data"] == {"anilist_token": "tok"}
    assert not paths.SECRETS_FILE.exists()


def test_a_locked_wallet_is_an_error_not_a_plain_file(wallet):
    wallet["state"] = "locked"
    with pytest.raises(vault.Locked):
        vault.set("anilist_token", "tok")
    assert not paths.SECRETS_FILE.exists()


def test_forget_says_when_the_wallet_refused(wallet):
    vault.set("anilist_token", "tok")
    wallet["state"] = "locked"
    assert vault.forget_all() is False
    wallet["state"] = "up"
    assert vault.forget_all() is True and wallet["data"] == {}
    assert vault.forget_all() is True  # nothing there is fine
