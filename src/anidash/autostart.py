"""Start anidash at login: an XDG autostart entry on Linux, the HKCU Run key on Windows.
Starting at login (instead of a boot-time system service) also means the keyring is unlocked
by the time anidash asks for secrets."""
import hashlib
import os
import shlex
import shutil
import sys
from pathlib import Path

from . import APP

IS_WIN = sys.platform == "win32"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
APPROVED_KEY = r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run"


SYSTEM_ENTRY = Path("/usr/share/applications/anidash.desktop")


def launch_command(*args: str) -> list[str]:
    """How to start this same installation again (frozen exe, pipx shim, or python -m)."""
    if getattr(sys, "frozen", False):
        return [sys.executable, *args]
    exe = shutil.which(APP)
    if exe:
        return [exe, *args]
    return [sys.executable, "-m", "anidash", *args]


def _desktop_file() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "autostart" / f"{APP}.desktop"


def is_enabled() -> bool:
    if IS_WIN:
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as k:
                winreg.QueryValueEx(k, APP)
        except OSError:
            return False
        try:  # switched off in Task Manager → Startup apps: the first byte is odd
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APPROVED_KEY) as k:
                return not winreg.QueryValueEx(k, APP)[0][0] & 1
        except (OSError, IndexError, TypeError):
            return True
    try:  # desktops switch an entry off by editing it
        lines = {line.strip().replace(" ", "").lower() for line in _desktop_file().read_text(encoding="utf-8").splitlines()}
    except (OSError, ValueError):
        return False
    return not lines & {"hidden=true", "x-gnome-autostart-enabled=false"}


def refresh() -> None:
    """anidash moved (pipx → AUR package): an autostart entry whose program is gone gets this install's."""
    if IS_WIN or not is_enabled():
        return
    try:
        line = next(x for x in _desktop_file().read_text(encoding="utf-8").splitlines() if x.startswith("Exec="))
        exe = shlex.split(line[5:])[0]
    except (OSError, ValueError, StopIteration, IndexError):
        return
    if os.path.isabs(exe) and not os.path.exists(exe):
        enable()


def enable() -> None:
    cmd = launch_command("service")
    if IS_WIN:
        import subprocess
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(k, APP, 0, winreg.REG_SZ, subprocess.list2cmdline(cmd))
        try:  # undo Task Manager's off switch, or this would have no effect
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, APPROVED_KEY, 0, winreg.KEY_SET_VALUE) as k:
                winreg.DeleteValue(k, APP)
        except OSError:
            pass
        return
    f = _desktop_file()
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("[Desktop Entry]\nType=Application\nName=anidash\nComment=Anime episode automation (tray)\n"
                 f"Exec={shlex.join(cmd)}\nIcon=anidash\nTerminal=false\nX-GNOME-Autostart-enabled=true\n"
                 "X-GNOME-Autostart-Delay=10\n")


def disable() -> None:
    if IS_WIN:
        import winreg
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as k:
                winreg.DeleteValue(k, APP)
        except OSError:
            pass
        return
    _desktop_file().unlink(missing_ok=True)


def set_enabled(on: bool) -> None:
    enable() if on else disable()


SYSTEMD_UNIT = """[Unit]
Description=anidash (headless) — anime episode automation
After=network-online.target

[Service]
Type=simple
ExecStart={exec}
Restart=on-failure
RestartSec=15
NoNewPrivileges=yes
PrivateTmp=yes

[Install]
WantedBy=default.target
"""


def install_systemd() -> Path:
    """For servers/NAS boxes without a desktop session: a user unit running without the tray.
    Run `loginctl enable-linger $USER` so it starts at boot."""
    unit = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "systemd/user/anidash-headless.service"
    unit.parent.mkdir(parents=True, exist_ok=True)
    unit.write_text(SYSTEMD_UNIT.format(exec=shlex.join(launch_command("service", "--no-tray"))))
    return unit


def install_desktop_entry() -> None:
    """pip/pipx installs don't ship a menu entry; add one (and the icon) for the current user.
    Skipped when a package (AUR, distro) already installed one system-wide."""
    if IS_WIN or getattr(sys, "frozen", False):
        return
    from . import paths
    data = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share"))
    entry = data / "applications" / f"{APP}.desktop"
    if SYSTEM_ENTRY.exists():
        try:  # our own entry from an earlier pipx install would still win over the package's
            text = entry.read_text(encoding="utf-8")
            if "StartupWMClass=anidash" in text and f"Exec={shlex.join(launch_command())}\n" not in text:
                entry.unlink()
        except OSError:
            pass
        return
    icon = data / "icons/hicolor/512x512/apps" / f"{APP}.png"
    try:
        src = paths.ASSETS_DIR / "icon.png"
        if not icon.exists() or icon.read_bytes() != src.read_bytes():  # refresh after an icon change
            icon.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, icon)
        # KDE finds no theme icon whose folder is newer than the session, and keeps showing the old picture of one that
        # changed (across restarts too). A path of its own per picture avoids both.
        own = data / "icons" / f"{APP}-{hashlib.sha256(src.read_bytes()).hexdigest()[:8]}.png"
        if not own.exists():
            shutil.copyfile(src, own)
        text = ("[Desktop Entry]\nType=Application\nName=anidash\nGenericName=Anime episode automation\n"
                "Comment=Follow your AniList list: new episodes download, get named and synced\n"
                f"Exec={shlex.join(launch_command())}\nIcon={own}\nTerminal=false\n"
                "Categories=AudioVideo;Video;Network;\nStartupWMClass=anidash\n")
        if not entry.exists() or entry.read_text() != text:
            entry.parent.mkdir(parents=True, exist_ok=True)
            entry.write_text(text)
        for old in own.parent.glob(f"{APP}-????????.png"):  # only after the entry stopped pointing at it
            if old != own:
                old.unlink()
    except OSError:
        pass
