# Manual release checks

What CI can't check: real desktops, real downloads, real Windows UI. Run these on the **v2.1.0rc1 pre-release** before tagging v2.1.0 (2.0.0 was skipped) (PLAN M5, issue #15). Tick as you go; note anything odd under the item.

Get the builds from the [v2.1.0rc1 release](https://github.com/rafaefarrukh/anidash/releases/tag/v2.1.0rc1): `anidash-2.1.0rc1-setup.exe` (Windows) and `anidash-2.1.0rc1-py3-none-any.whl` (Linux). For a clean slate on Linux, `ANIDASH_HOME=/tmp/ad anidash` keeps everything in one folder.

## Every platform (once per OS)
- [ ] First run: setup opens; *Connect AniList* logs in without copy-paste.
- [ ] Downloads: *Built-in (recommended)* shows "Built-in engine running (libtorrent …)".
- [ ] Library: default folder is `Videos/Anime` (or `~/Anime` if Videos is cloud-synced); free space shows.
- [ ] Finishing setup imports the Watching list; set preferences on one airing show and a real episode downloads, lands as `<Library>/<Title>/<Title> - NN.mkv`.
- [ ] **Play** opens it in the expected player (Auto: VLC → mpv → MPC-HC → MPC-BE, else the system player).
- [ ] Remove a show: AniList updates first, files go to the Trash / Recycle Bin (not deleted).
- [ ] Tray: open, check now, pause, quit all work. Closing the window leaves the tray icon.
- [ ] *Start at login*: log out and in; anidash is in the tray.
- [ ] VPN kill switch (if you use one): bind to the VPN interface, disconnect the VPN, transfers stop; reconnect, they resume.
- [ ] Settings → *Check now* finds no newer release (or the rc banner, see *Update flow*).

## Linux — KDE Plasma (EndeavourOS)
- [ ] Install: `pipx install --system-site-packages <the .whl link of the newest rc>` (README *Any Linux*). `anidash` opens a native window (WebKitGTK), not the browser.
- [ ] App menu entry and icon appear after the first launch; the window's title bar shows the same icon (upgrading from rc1 too, without logging out).
- [ ] Tray icon appears in the system tray.
- [ ] Trash goes to the KDE Trash (`~/.local/share/Trash`), restorable from Dolphin.
- [ ] Python 3.14 (if your system Python is 3.14): with `libtorrent-rasterbar` installed, the built-in engine runs; without it, setup shows the "needs libtorrent" message instead of crashing.
- [ ] PKGBUILD (after the v2.1.0 tag): `paru -Si python-pywebview python-pystray python-qbittorrent-api` all exist; `updpkgsums && makepkg -si` builds and installs; `check()` passes (issue #12).

## Linux — GNOME (a VM or live USB is fine, e.g. Fedora Workstation or Ubuntu)
- [ ] Install via pipx as above, with the distro packages from the README table.
- [ ] **Without** the AppIndicator extension: no tray icon, but the app runs and the launcher reopens the dashboard.
- [ ] **With** the AppIndicator extension (`gnome-shell-extension-appindicator`): tray icon appears and works.
- [ ] Trash goes to GNOME's Trash (Files → Trash).

## Windows 11 (and Windows 10 if you can borrow one)
Install & uninstall (Phase 2)
- [ ] Install on a clean user profile: SmartScreen shows "More info → Run anyway" (unsigned); no admin prompt.
- [ ] Apps & features shows "anidash" with the version; Start-menu shortcut exists.
- [ ] With WebView2 removed (or a VM without it): setup installs it. With WebView2 missing *and* offline: setup says it couldn't install it, the dashboard opens in the browser with a one-time notice, and *Dismiss* hides it for good.
- [ ] Upgrade over a running install (interactive): anidash closes without a Restart Manager prompt and restarts; the autostart checkbox isn't offered again, and a Settings choice survives.
- [ ] Uninstall answering **No** to "remove my settings": `%LOCALAPPDATA%\anidash` stays. Reinstall, uninstall answering **Yes**: the folder and the Credential Manager entries are gone. The library folder is never touched.

Downloads (Phase 3)
- [ ] First listen: note exactly what Windows Firewall shows (if anything) and whether "Allow" is needed for downloads to work.
- [ ] A real episode downloads with the built-in engine.

Library location (Phase 4) — try each:
- [ ] On C:.
- [ ] On a second internal drive.
- [ ] On a USB stick (warning: no Recycle Bin; deletes go to `.anidash-trash`).
- [ ] On a mapped network drive (same warning).
- [ ] Inside OneDrive: blocked until you tick "I understand this will upload every episode".
- [ ] USB library with the stick **unplugged** at start: banner, and no `Anime` folder appears on C:. Plug it back in: downloads resume.
- [ ] Play an episode while it's due for purge: it waits ("waiting: file in use" in Activity) and goes to the Recycle Bin after you close the player.

Players (Phase 5)
- [ ] Play with each installed player (VLC, mpv, MPC-HC, MPC-BE). For **MPC-BE**, check it's detected; if not, tell Claude where it lives in the registry (`HKCU\Software\MPC-BE` → `ExePath` is a guess).
- [ ] With no player installed: Auto uses Windows' player and shows the "Install VLC" hint once. *Install VLC* runs winget in a console window (or opens videolan.org without winget); *Dismiss* keeps it away.
- [ ] A library path with spaces and non-ASCII characters (e.g. `D:\Anime Ünïcode`) plays fine.

Update flow (Phase 6)
- [ ] With 2.1.0rc1 installed and v2.1.0 published as a release: *Check now* shows the 2.1.0 banner; *Update now* downloads, installs silently and restarts anidash at 2.1.0.
