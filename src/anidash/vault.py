"""Secrets: the OS keyring (Secret Service / KWallet on Linux, Credential Manager on Windows).
Headless Linux boxes often have no keyring at all; then secrets go to a mode-600 file and
Settings says so."""
import contextlib
import json
import logging
import os

import keyring
import keyring.backend
from keyring.errors import KeyringError, NoKeyringError, PasswordDeleteError

from . import paths

SERVICE = "anidash"
KEYS = ("anilist_token", "qbit_password")  # every key anidash stores; `anidash forget` deletes them all
log = logging.getLogger("anidash")
_file_mode = False


def _redetect() -> None:
    # keyring picks its backends once per process. Started at login, the service can come up
    # before KWallet/GNOME Keyring is reachable, and the keyring would read as empty for good.
    with contextlib.suppress(Exception):
        keyring.backend.get_all_keyring.reset()
    with contextlib.suppress(Exception):
        keyring.core.init_backend()


def _no_keyring() -> bool:
    kr = keyring.get_keyring()
    name = type(kr).__module__ + "." + type(kr).__name__
    return "fail" in name.lower() or "null" in name.lower()


def backend_name() -> str:
    if using_file():
        return f"file ({paths.SECRETS_FILE})"
    kr = keyring.get_keyring()
    return getattr(kr, "name", type(kr).__name__)


def using_file() -> bool:
    return _file_mode or (paths.SECRETS_FILE.exists() and _no_keyring())


def _file_read() -> dict:
    try:
        return json.loads(paths.SECRETS_FILE.read_text())
    except (OSError, ValueError):
        return {}


def _file_write(data: dict) -> None:
    paths.CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    fd = os.open(paths.SECRETS_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(data, f)


class Locked(Exception):
    """The wallet is there but refused; the message is shown to the user as is."""


def _with_keyring(fn):
    """Call the keyring; if there is none, look again once (it may have come up since) before saying so."""
    try:
        return fn()
    except NoKeyringError:
        _redetect()
        return fn()


def get(key: str):
    if _file_mode:
        return _file_read().get(key)
    try:
        v = _with_keyring(lambda: keyring.get_password(SERVICE, key))
        stored = _file_read().get(key)
        if stored is not None:  # saved while the keyring wasn't up, so it is the newer one: move it there
            with contextlib.suppress(KeyringError):
                keyring.set_password(SERVICE, key, stored)
                _file_forget(key)
            return stored
        if v is None:
            _redetect()
            v = keyring.get_password(SERVICE, key)
        return v
    except NoKeyringError:
        return _file_read().get(key)
    except KeyringError as e:
        log.error("keyring unavailable (%s): is your wallet unlocked?", e)
        return _file_read().get(key)


def set(key: str, value: str) -> None:
    global _file_mode
    if not _file_mode:
        try:
            _with_keyring(lambda: keyring.set_password(SERVICE, key, value))
            _file_forget(key)
            return
        except NoKeyringError:
            pass
        except KeyringError as e:
            raise Locked(f"Your system wallet didn't accept the login ({type(e).__name__}). Unlock it, then try again.") from e
    _file_mode = True
    log.warning("no system keyring found; storing secrets in %s (mode 600)", paths.SECRETS_FILE)
    data = _file_read()
    data[key] = value
    _file_write(data)


def _file_forget(key: str) -> None:
    data = _file_read()
    if key in data:
        del data[key]
        if data:
            _file_write(data)
        else:
            paths.SECRETS_FILE.unlink(missing_ok=True)


def delete(key: str) -> bool:
    """False if the wallet refused, so the login is still in it."""
    _file_forget(key)
    try:
        _with_keyring(lambda: keyring.delete_password(SERVICE, key))
    except (NoKeyringError, PasswordDeleteError):  # nothing stored there
        pass
    except Exception as e:
        log.error("could not delete %s from the keyring: %s", key, e)
        return False
    return True


def forget_all() -> bool:
    """Delete every stored secret, and the secrets file itself. False if some could not be deleted."""
    ok = all([delete(key) for key in KEYS])
    paths.SECRETS_FILE.unlink(missing_ok=True)
    return ok
