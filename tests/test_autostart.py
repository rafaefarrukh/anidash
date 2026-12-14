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
