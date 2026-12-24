"""Linux menu entry for pip/pipx installs."""
from anidash import autostart, paths


def test_desktop_entry_refreshes_a_stale_icon(tmp_path, monkeypatch):
    monkeypatch.setattr(autostart, "IS_WIN", False)
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    real_exists = autostart.Path.exists  # pretend no system-wide (AUR) entry is installed
    monkeypatch.setattr(autostart.Path, "exists", lambda p: str(p) != "/usr/share/applications/anidash.desktop" and real_exists(p))
    icon = tmp_path / "icons/hicolor/512x512/apps/anidash.png"
    icon.parent.mkdir(parents=True)
    icon.write_bytes(b"old icon")
    autostart.install_desktop_entry()
    assert icon.read_bytes() == (paths.ASSETS_DIR / "icon.png").read_bytes()
    assert (tmp_path / "applications/anidash.desktop").exists()


def test_an_entry_switched_off_by_the_desktop_is_off(tmp_path, monkeypatch):
    monkeypatch.setattr(autostart, "IS_WIN", False)
    f = tmp_path / "autostart" / "anidash.desktop"
    f.parent.mkdir()
    monkeypatch.setattr(autostart, "_desktop_file", lambda: f)
    assert not autostart.is_enabled()
    f.write_text("[Desktop Entry]\nExec=anidash service\n")
    assert autostart.is_enabled()
    for line in ("Hidden=true", "X-GNOME-Autostart-enabled=false"):
        f.write_text(f"[Desktop Entry]\nExec=anidash service\n{line}\n")
        assert not autostart.is_enabled()


def test_autostart_follows_a_reinstall(tmp_path, monkeypatch):
    monkeypatch.setattr(autostart, "IS_WIN", False)
    f = tmp_path / "anidash.desktop"
    monkeypatch.setattr(autostart, "_desktop_file", lambda: f)
    wrote = []
    monkeypatch.setattr(autostart, "enable", lambda: wrote.append(1))
    monkeypatch.setattr(autostart.os.path, "isabs", lambda p: p.startswith("/"))  # same answer on Windows CI
    f.write_text(f"[Desktop Entry]\nExec={tmp_path.as_posix()}/gone/anidash service\n")
    monkeypatch.setattr(autostart.os.path, "exists", lambda p: False)
    autostart.refresh()
    assert len(wrote) == (1 if tmp_path.as_posix().startswith("/") else 0)
    monkeypatch.setattr(autostart.os.path, "exists", lambda p: True)
    autostart.refresh()
    assert len(wrote) == (1 if tmp_path.as_posix().startswith("/") else 0)
