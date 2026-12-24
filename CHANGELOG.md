# Changelog

## 2.1.0 — unreleased (2.1.0rc1 and rc2 are test pre-releases)

2.0.0 was never released: 2.1.0 is the first v2 release and includes everything below, from the 2.0.0 section on.

- New setting *Update AniList progress*: when you play an episode in anidash (new default), when it downloads (the old behaviour), or never. The Library marks watched episodes and has a *Mark watched* button for episodes you played elsewhere.
- New look: the dashboard uses the Plum design system, in Light (default) or Dark (moon button in the top bar, or Settings → General → Theme, which can also follow your system). Every state shows an icon and a word.
- New pages: **Discover** (search AniList for any anime, airing or old, with filters, and Track from there) and **My list** (your whole AniList list with status, score, progress and dates). Both show row cards with a search bar and filters.
- Pages are renamed and get icons: Watching (was Season), Library, Discover, My list, Activity, Settings. The top bar's middle holds each page's actions: Sync AniList and Probe all on Watching, Open folder on Library, Poll releases and Sync AniList on Activity.
- Sync AniList is one action: it re-reads your Watching list and schedules, then resends failed progress updates (it replaces Sync schedule and AniList retry).
- Watching: Remove mode is gone (each row has ✕), and so are the season selector and the Not tracked list.
- Activity: the per-job Run now buttons are gone; the schedule is shown for information. Check for updates lives in Settings → About.
- Settings is split into sections (General, Library, Downloads, Releases, AniList, About), with rarely used fields under Advanced and a Save bar that appears only when something changed.
- Starting anidash after reinstalling it while the old copy still runs replaces the old copy instead of showing its window; restarts keep port 8787.
- Discover and My list show AniList errors and rate limits at once instead of waiting minutes; My list is fetched in the background at start and kept for an hour (Refresh re-reads it).
- **Bug review (after 2.1.0rc1)** of the whole code. The main fixes:
  - *Wrong episodes:* another show or season with the same words in its title is no longer downloaded, nor is a recap ("24.5") as episode 24.
  - *Stuck episodes:* one broken episode no longer stops all others; a release nobody seeds gives way to another; an episode is searched once more before it is marked failed, and not failed while no release group is chosen; a finished download waits when the disk is full.
  - *Corrupt episodes:* a crash or power cut right after a download could leave a file with holes that counted as complete.
  - *Library:* with its drive unplugged, running torrents no longer write to the system disk, and saving any setting no longer adopts the empty folder. Changing the folder keeps old episodes playable and expiring. Two shows can't share a folder and overwrite each other. Removing a show no longer takes another show's files with it.
  - *AniList:* long-running shows (One Piece) get their new episodes; an expired login no longer blocks Discover; a rewatch stays a rewatch when you press Track; retries send one update per show.
  - *Settings:* a longer retention applies to episodes you already have; saving sends only what you changed; a rejected save changes nothing.
  - *Dashboard:* shows Offline instead of demo data when the service is down, reconnects by itself, no longer loses what you typed when a save fails, and a slow AniList no longer blocks the page. Dialogs and the show list work from the keyboard.
  - *Starting and quitting:* the window reopens after it was closed; Quit followed by a start works; a system proxy, a late or locked wallet and a second session no longer break it.
  - *qBittorrent:* a changed password no longer gets this PC banned; hybrid (v1+v2) torrents are recognised.
  - *Faster:* the show list asks the download engine once instead of once per show, and the log is indexed.
- Discover: searches send AniList only the filters you set (in 2.1.0rc1 every search without a format got "HTTP 500").
- Linux: the title bar and the app list show the new icon (KDE kept the old one, or none).
- The README is short; details moved to `docs/USER-GUIDE.md` and `docs/DEVELOPMENT.md`.

## 2.0.0 — not released (tested as 2.0.0rc1; shipped in 2.1.0)

v2 makes anidash installable by other people, on Linux and Windows.

### Pre-release fixes
- Installs on Python 3.14+ (no libtorrent wheel there yet): the built-in engine then says how to get libtorrent or to use qBittorrent (#9).
- Releases fail early when the tag isn't exactly `v` + the app version (#10).
- Runtime dependencies are capped below their next breaking release (#11).
- Linux installs come from the release wheel, not PyPI; the README and the update banner say so (#17).
- The built-in engine starts with distro libtorrent builds that lack deprecated names (Arch's `libtorrent-rasterbar`): it used `enc_policy.enabled` / `enc_level.both` instead of the `pe_*` names.
- Season-numbered shows are searched in every season spelling ("2nd Season", "S2", "Season 2"), so SubsPlease-style "S2" releases are found; the probe says when a show simply hasn't aired yet.
- The Season page reloads once AniList is connected, instead of keeping the "AniList is not connected" error from before setup.
- Setting AniList progress back below where it was when you tracked a show now fetches the skipped episodes (on the next sync).
- Finished downloads no longer stay at 100% forever: the built-in engine's background thread crashed when a torrent was removed during its periodic save, and nothing could finish after that. It now survives errors and is restarted if it ever stops.
- Linux window: no Qt traceback when Qt isn't installed, and no `main.native…` warnings from the JS bridge.

### New
- **Windows 10/11** support: per-user installer (no admin; installs WebView2 if missing), Recycle Bin, Credential Manager, players found in Program Files/registry.
- **Packaging:** pipx (from the wheel on each GitHub Release), AUR PKGBUILD, Windows installer (PyInstaller + Inno Setup), GitHub Actions CI on Linux + Windows.
- **Tray icon** (open, check now, pause, quit) replaces the systemd service; **start at login** via XDG autostart / the Run key. `anidash install-systemd` remains for headless boxes.
- **First-run setup in the app** (was a terminal wizard):
  - AniList login in a child window with the token captured automatically (no copy-paste). A built-in public client ID can be shipped; users can still use their own.
  - qBittorrent auto-setup: finds the install (native, nox, Flatpak, Windows), enables the Web UI on 127.0.0.1 with a random PBKDF2 login, backs up the config, restarts qBittorrent.
  - Optional VPN interface binding (kill switch).
- **Backlog handling:** tracking mid-season skips episodes up to your AniList progress and fetches the aired rest; their give-up clock starts when you track.
- Pause automation; quit from the dashboard; secrets fall back to a mode-600 file when there is no keyring.
- Falls back to the browser when no webview backend exists (see *Player choice* for players).

### Updates
- anidash checks GitHub Releases once a month (Settings → *Check for updates*: monthly / off) and on *Check now*; a banner names the new version. Pre-releases are only offered to people running one.
- Windows: *Update now* downloads the new installer, checks it against the release's `SHA256SUMS.txt`, installs it silently and restarts anidash. Linux shows the command (a pipx reinstall from the new release's wheel, or `paru -Syu anidash`).
- Code signing policy and privacy policy: [docs/code-signing-policy.md](docs/code-signing-policy.md). winget manifest templates in `packaging/winget/`.

### Player choice

- Settings → Player: *Auto* (VLC → mpv → MPC-HC → MPC-BE, else the system default), a specific player, the system default, or a custom program with arguments (`{file}` places the episode). Installed players are listed with their paths; missing ones are greyed out.
- Detection covers PATH, the Windows registry, Program Files, scoop/winget shims, and Flatpak on Linux.
- If Auto falls back to Windows' own player, a one-time hint offers to install VLC (winget, or the VideoLAN page).
- Your VLC settings carry over (database migration 4): a VLC path you set becomes a custom player with your arguments; otherwise Auto.

### Library location & file routing

- Setup and Settings show where the library lives (local disk, removable drive, network share, cloud-synced folder) with free space. A OneDrive/Dropbox/Google Drive/iCloud folder needs an explicit "I understand this will upload every episode"; network and removable folders get a warning; under 10 GB free gets a warning.
- The default library avoids a cloud-synced Videos folder (`~/Anime` instead).
- Downloads go to a hidden `.anidash-incoming` folder in the library and are moved into place when finished (one rename, no half-written files in the library). Leftover staging folders are cleaned up at start.
- Where there is no Recycle Bin/Trash (network shares, cloud folders), deleted episodes go to a hidden `.anidash-trash` folder in the library, emptied after 14 days (Settings, 0 = never).
- A file that is in use (e.g. open in a player when it's due for deletion) no longer causes errors: the move or deletion waits and retries on every check (database migration 3).
- If the library's drive is unplugged, its share isn't mounted, or it becomes unwritable, downloads pause with a banner and resume by themselves once it's back. anidash no longer recreates a missing library folder on the system disk.

### Built-in download engine

- **No qBittorrent needed:** anidash now downloads with its own BitTorrent engine (libtorrent: DHT, peer exchange, local discovery, encryption). Setup step 2 is *Downloads*: *Built-in (recommended)* or *Use my qBittorrent* (the old flow, unchanged). Switch any time in Settings → Downloads.
- Existing installs that finished setup keep using qBittorrent (database migration 2).
- Same rules as before: no seeding (a finished torrent stops at once and is removed after the rename), v2 replacement and its timeouts, renaming into the library.
- Torrents resume after a restart (resume data in the data folder).
- VPN kill switch for the built-in engine: bind to an interface; if it goes down, transfers pause and never fall back to another connection.
- `anidash selftest` starts and stops a libtorrent session; the Windows build bundles libtorrent.

### Windows installer & runtime

- The installer installs the Microsoft Edge WebView2 Runtime when it is missing (Evergreen bootstrapper, per-user, no admin). If that fails it says so and anidash uses the browser.
- Windows without WebView2: anidash now detects that itself (pywebview would fall back to Internet Explorer's engine), opens the dashboard in the browser and shows a one-time notice on how to get the window and one-click AniList login.
- Uninstall asks "Also remove my settings, database and saved logins?" (default no; `/REMOVEDATA` for silent uninstalls) and always removes the autostart entry. The library folder is never touched.
- Upgrades stop a running anidash first (and restart it after a silent upgrade), keep your autostart choice, and *Apps & features* shows "anidash" with its version.
- New CLI: `anidash forget --yes` (delete saved logins and the window profile) and `anidash quit --wait`.
- CI builds the installer on every push and installs, upgrades and uninstalls it silently on Windows.

### Release plumbing
- AniList login works out of the box with the built-in public client (ID 55203). Setup only asks for a client ID under *Use my own client*.
- Windows: the runtime folder (lock + `runtime.json`) moved from `%TEMP%` to `%LOCALAPPDATA%\anidash\run`, so Storage Sense can't delete it while anidash runs.
- Hidden `anidash selftest [out.json]` checks the window, tray, keyring and trash backends; CI and releases run it on the frozen exe. The PyInstaller spec now bundles pythonnet/clr_loader.
- Releases: GitHub Release no longer waits on PyPI (opt-in via repo variable `PUBLISH_PYPI=true`), ships `SHA256SUMS.txt`, and marks `rc` tags as pre-releases.
- Ruff config in `pyproject.toml` and a lint job in CI.

### Fixed (v1 issues)
- Tracking mid-season no longer marks old episodes failed or re-downloads watched ones.
- One slow AniList call no longer flips the whole dashboard to demo data; every panel loads on its own, and *Track* returns at once.
- A v2 replacement that vanishes from qBittorrent or stalls for a day is abandoned (v1 kept) instead of looping forever.
- The season defaults to the current one instead of FALL 2026.
- The UI works offline: React and the Archivo font are bundled (v1 loaded them from unpkg and Google Fonts).
- Nyaa is no longer polled twice per interval (the systemd kick timer is gone; a resume watchdog catches up after sleep), and one query now serves a whole backlog.
- Per-episode errors no longer abort the whole poll; Nyaa network errors back off for 5 minutes instead of logging an error every poll.
- Leftover seeding settings removed; `anitomy-ng` dropped in favour of the tested regex parser (22 fixtures).
- Names are Windows-safe everywhere (reserved names, `:"<>|?*`, trailing dots).
- Only one instance can run; a second launch focuses the first.

### Migration
- On Linux the v1 database and `config.toml` are imported from `~/.local/share/anime-dl` on first start. If the v1 systemd service is still running, v2 pauses itself and says how to stop v1.
