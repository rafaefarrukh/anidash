# anidash — Outline v2

v2 makes anidash usable by other people: Linux first, Windows second, with an in-app first-run setup. Rules and data model carry over from v1 unless noted. v1's outline is in git history (`v1` tag / commit `bc49977`).

## 1. Decisions locked
- **Platforms:** Linux (any desktop, plus headless) and Windows 10/11. macOS is not a target.
- **Distribution:** pipx from the wheel on each GitHub Release (not on PyPI; decided 2026-12-13), an AUR PKGBUILD, and a Windows per-user installer (PyInstaller onedir + Inno Setup). CI builds and tests on both OSes.
- **Torrent engine:** built-in libtorrent (`engine.LibtorrentEngine`, default); qBittorrent 4.4+/5.x stays available as an optional backend (`engine.QbitEngine`), set up automatically by the app.
- **Shell:** a background process with a tray icon (pystray). The dashboard is a separate pywebview window process. No systemd in the default path; autostart uses XDG autostart or the HKCU Run key.
- **Extras (MAL, other players, LAN access, other indexers):** out of scope for v2.
- Unchanged from v1: AniList is the source of truth, *watched = downloaded*, 30-day retention, fallback to preference 2 after 24 h, deletes go to the Trash only (or anidash's own `.anidash-trash` where the volume has none), no seeding.

## 2. Process model
```
anidash (launcher / autostart)
 ├─ single-instance lock ($RUNTIME/instance.lock); 2nd launch → POST /api/ui/show → exit (if runtime.json's build id differs, i.e. the code was reinstalled under a running copy: POST /api/app/quit, wait for the lock, take over)
 ├─ main thread: tray icon  (falls back to "headless" when no tray host)
 ├─ thread: uvicorn + FastAPI on 127.0.0.1:<8787 or next free>
 ├─ thread: APScheduler jobs + resume watchdog (the wall clock moved > 2 min more than the wait → catch-up; a failed or missed daily job is tried again hourly)
 ├─ thread: libtorrent session alerts (built-in engine: resume data, stop-on-finish, VPN binding check)
 └─ child process: `anidash window` (pywebview; WebKitGTK / Qt / WebView2; browser fallback; on Windows
                    WebView2 is checked in the registry first, since pywebview would fall back to MSHTML)
runtime.json (mode 600): {port, token, pid, version}: how the window and the CLI find the service
```
Why separate processes: GTK/WinForms and the tray each want the main thread, so mixing them in one process is fragile.

## 3. Paths (platformdirs)
| | Linux | Windows |
|---|---|---|
| data (DB, webview session) | `~/.local/share/anidash` | `%LOCALAPPDATA%\anidash` |
| config (secrets fallback, v1 import) | `~/.config/anidash` | `%LOCALAPPDATA%\anidash` |
| logs (rotating 3×2 MB) | `~/.local/state/anidash/log` | `%LOCALAPPDATA%\anidash\Logs` |
| runtime | `~/.local/share/anidash/run` (not `$XDG_RUNTIME_DIR`: it differs between a desktop session and cron or su, and two instances could then share one database) | `%LOCALAPPDATA%\anidash\run` (not `%TEMP%`: Storage Sense empties it) |
| library default | `~/Videos/Anime` | `Videos\Anime` |

`ANIDASH_HOME` puts everything under one folder (tests, portable use).

## 4. Data model changes (migration 1, `PRAGMA user_version`)
- `anime.skip_through`: AniList progress when the show was tracked. Episodes ≤ this are inserted as `skipped`. If AniList progress later goes *below* it (seen on the daily or manual sync), `skip_through` follows it down and those skipped episodes are searched again with a fresh give-up clock; higher progress changes nothing.
- `anime.progress`: AniList progress as last seen (full sync, or anidash's own push); the Library marks episodes ≤ it as watched. Setting `progress_sync` says when anidash pushes progress: `play` (default: Play in the dashboard), `download` (when the file lands) or `never`. The Library's *Mark watched* pushes in every mode. A push never lowers AniList's value; a failed push leaves `episode.anilist_synced=0` for `retry_sync`.
- `episode.replace_started`: timestamp for the v2-replacement timeout.
- New episode state `skipped` (never fetched, hidden).
- Settings: v1 `config.toml` (port, client ID, qBit user) is folded into the `settings` table. `seed_ratio` and `seed_hours` are dropped. Added: `backlog`, `vlc_path` (Phase 5: replaced by `player`), `qbit_username`, `anilist_client_id`, `token_expires`, `setup_done`.
- Migration 6: index `event_ts`; `episode.stalled_min` and `episode.last_progress` (minutes a download hasn't moved, see *Stalled releases*). Setting `library_past`: folders the library was in before.

## 5. First-run setup (in the dashboard)
1. **AniList:** implicit grant with redirect `…/oauth/pin`. In the app window, a child window opens the authorize URL; the token is read from the redirect fragment (`#access_token=…&expires_in=…`), with the pin page's textarea as a fallback. In a plain browser: new tab plus paste. Uses the built-in public client (`anilist.PUBLIC_CLIENT_ID` = 55203); setup step 1 only asks for an ID when the user opens *Use my own client* (or a build ships without one).
2. **Downloads:** *Built-in (recommended)*: nothing to configure; optional VPN interface. Or *Use my qBittorrent*:
   - *detect* finds: native (`~/.config/qBittorrent/qBittorrent.conf`), nox, Flatpak (`~/.var/app/org.qbittorrent.qBittorrent/…`), Windows (`%APPDATA%\qBittorrent\qBittorrent.ini`, exe from the registry or Program Files).
   - *wait until closed*: qBit rewrites its config on exit, so the page polls every 3 s.
   - *write `[Preferences]`*: `WebUI\Enabled=true`, `Address=127.0.0.1`, `Port`, `Username=anidash`, `Password_PBKDF2="@ByteArray(salt:dk)"` (PBKDF2-HMAC-SHA512, 100k iterations, 16-byte salt), `LocalHostAuth=true`, `HostHeaderValidation=true`, `CSRFProtection=true`. Also `[LegalNotice] Accepted=true`.
   - Line-based INI edit; a timestamped backup is kept.
   - *start* qBit, then log in.
   - Manual path for people who already use the Web UI.
   - Optional: bind to an interface via `app/setPreferences current_network_interface`.
   - The choice is the `engine` setting (`builtin` | `qbittorrent`); migration 2 keeps `qbittorrent` for installs that had finished setup.
3. **Library:** folder, backlog toggle, autostart toggle.

Finishing sets `setup_done` and runs `sync_schedule` (imports the Watching list).

## 6. Rules: v2 changes
- **Mid-season tracking:** new rows are `skipped` when `number ≤ skip_through`, or when backlog is off and the episode aired before tracking. Give-up clock = the latest of `airs_at`, `search_from` and (without `search_from`) `added_at`. An episode is searched once more before it is marked failed, and doesn't fail while its show has no release group.
- **Which release is this show (`parser.match_title`):** Nyaa matches words, so "Show" also finds "Show 2nd Season" and "Side Story - Show". A release's title (or a name it gives in brackets) must equal the search alias or one of AniList's titles, ignoring case, spacing, punctuation and how the season is spelled; `S02E05` counts as season 2. If the alias was changed by hand, other titles are accepted too, after exact ones, unless they name another season. When an episode fails, the log lists the near misses to use as an alias.
- **Stalled releases:** a download that hasn't moved for `max(6 h, fallback_hours)` while anidash runs (paused, queued, checking and VPN-blocked time doesn't count) is dropped and skipped if another seeded release fits; otherwise it is kept and looked at again after as long.
- **Query cache:** one Nyaa query per (group, alias spelling, resolution) per poll run, so a 10-episode backlog costs 1–2 requests. An alias ending in a season ("2nd Season", "Season 2", "S2") is also searched in the other two spellings (`nyaa.queries`): AniList and the release groups name seasons differently. The probe searches the same spellings, and when it finds nothing for a show that hasn't started airing it says so.
- **Download engine (`engine.py`):** jobs and the API only call `engine.get()` (`add`, `torrents`, `files`, `rename_file`, `stop`, `remove`, `finalize`, `interfaces`, `bind_interface`, `health`). Built-in: one libtorrent session in the service process; DHT, PEX, LSD, encryption on; a random high listen port picked once (`bt_port`); trackers as in `engine.TRACKERS`; resume data in `DATA_DIR/torrents/*.fastresume`, saved on add, on metadata, on finish, every minute if changed and at shutdown, restored at start. "Finished" is saved only once libtorrent confirms the data is on disk, and files are replaced atomically, so a crash can't leave an episode with holes. **No seeding:** a finished torrent is paused at once and removed after the rename. **VPN kill switch:** with `bt_interface` set, listen and outgoing sockets bind to that interface's IPv4 address (UPnP/NAT-PMP/LSD off); when the interface is down the session pauses, never falling back; it follows address changes and resumes when it's back. Bound at start, the session starts paused on loopback until the interface is checked.
- **Error isolation:** a failure on one episode is logged and the poll continues. `NyaaBusy` stops the run. `watch_downloads`, `purge` and the poll handle each episode on its own; an error is logged once, not every run. Network errors and answers that aren't the RSS feed back off 5 min; 429/403/503 back off 15 min; a new Nyaa address clears the back-off.
- **Replacement timeout:** if the v2 torrent vanishes for more than 10 min, or isn't finished within 24 h, keep v1, put the v2 hash in `skipped`, and log a warning.
- **Naming:** Windows-safe on every OS: `Title: Sub` → `Title - Sub`; `:"<>|?*` removed or replaced; no trailing dots or spaces; reserved device names get a `_` prefix; at most 150 characters (90 on Windows, for its 260-character paths) and 200 bytes. Two tracked shows never share a folder: an import gets the year or AniList id added, a rename is refused (409). Path confinement compares `normcase`d resolved paths.
- **Trash:** send2trash (freedesktop Trash, including the per-mount `.Trash-uid` on shared partitions; Recycle Bin on Windows) when `storage.classify(library).has_os_trash` (Windows: fixed drives; Linux: local and removable mounts); otherwise, or when send2trash refuses (`TrashPermissionError`), `<library>/.anidash-trash/<YYYY-MM-DD>/<relative path>` (name clashes get ` (2)`). `purge` empties dated folders older than `managed_trash_days` (default 14, 0 = never): the only permanent delete, confined to `.anidash-trash`, never following symlinks.
- **Library location (`storage.py`):** `classify(path)` → `kind` local|removable|network|cloud, `cloud_provider`, `fs_type`, `mount`, `free_bytes`, `has_os_trash`, `writable`, `exists`. Windows: `GetDriveTypeW`/`GetVolumeInformationW` (UNC → network; Google Drive's `GoogleDriveFS` volume → cloud). Linux: the longest matching mount in `/proc/self/mountinfo` (nfs/cifs/smb/sshfs/gvfs → network; rclone/onedriver → cloud) and `/sys/class/block` (removable flag or a USB parent → removable). Cloud folders by path on both: `%OneDrive*%`, Dropbox's `info.json`, iCloud Drive, and on Linux the sync clients' default folders. A cloud library needs `library_ack` = that path. Default library: `Videos/Anime`, or `~/Anime` if Videos is cloud-synced.
- **Staging:** torrents download into `<library>/.anidash-incoming/<infohash>/` (hidden on Windows). On completion `engine.finalize` makes the engine write out and release the file and drops the torrent (no seeding; libtorrent: `flush_cache` → `cache_flushed_alert`, then `remove_torrent`; not confirmed → retried next tick), jobs waits until the file on disk has the torrent's size, then the file is moved with `os.replace` (same volume ⇒ atomic) to `<Title>/<Title> - NN.ext`; an existing target goes to the trash first, never overwritten. Staging folders no torrent or waiting move uses go to the trash once per start.
- **Files in use:** a move or trash that hits `PermissionError` / winerror 5, 32, 33 becomes a `pending_op` row (migration 3), retried in order at every `watch_downloads`; later operations on the same file wait behind it. The episode is never failed for this; Activity shows "waiting: file in use". A finished download that can't be moved for another reason (disk full) waits the same way.
- **Library health:** the volume's fingerprint (`kind`, `fs_type`, `mount`) is recorded when the folder is chosen. Before each poll/download/purge job: folder missing on a different volume (unplugged drive, unmounted share, or an empty mount-point folder), different storage, or unwritable → those jobs skip and a banner explains; they resume on their own. The library folder is created only when the volume matches (never on the system disk in place of a missing drive). Meanwhile the built-in engine is held (`engine.hold`): the session is paused, and torrents aren't restored until the folder is there; if it was running, their files are hashed again afterwards. Different storage needs a confirmation (*Use this folder* on the banner → `library_confirm`); saving other settings never counts as one.
- **Changing the library folder or the engine:** unfinished downloads are taken out of the old place and searched again. Finished episodes stay where they are, and still play and expire there (`library_past`), or in the new folder if you move them over by hand.
- **Changing the retention** applies to episodes already in the library too, but never deletes one within a day.
- **Player (`player.py`):** setting `player` = auto | default | vlc | mpv | mpc-hc | mpc-be | custom (`player_path` + `player_args`; `{file}` marks the episode's place, else it's last). Auto = first found of VLC → mpv → MPC-HC → MPC-BE, else the system default (`os.startfile` / `xdg-open`). Detection: PATH; Windows registry (VLC's default value, MPC-HC/MPC-BE `ExePath`) and Program Files / `%LOCALAPPDATA%\Programs` / scoop and winget shims; Linux Flatpak (`org.videolan.VLC`, `io.mpv.Mpv`). Players get fullscreen arguments and `--` before the file (VLC, mpv). A chosen player that's missing is an error (409), not a silent fallback. When Auto falls back to Windows' own player, the dashboard suggests VLC once (`winget install -e --id VideoLAN.VLC` as an argument list in its own console, else the download page). Migration 4: `vlc_path` set → `custom` with `vlc_args`; otherwise `auto`.
- **Pause:** a tray or dashboard toggle; scheduled jobs skip while paused, and *Run now* still works.
- **v1 guard:** if v1's systemd unit is present and something non-v2 answers on :8787, start paused with a banner.

## 7. API additions
`GET /api/health` → `{app, version, setup_done, v1_conflict, paused, no_webview}` · `POST /api/ui/show`, `POST /api/ui/no-webview` (the Windows window process fell back to the browser; the dashboard shows a one-time WebView2 notice) and `/dismiss`, `GET /api/ui/seq` (the window raises itself when the seq changes) · `POST /api/app/quit`, `POST /api/app/pause` · `GET /api/setup` · `GET /api/setup/qbit` · `POST /api/setup/qbit/auto {index}` · `GET|POST /api/setup/qbit/interface(s)` · `POST /api/setup/finish` · `POST /api/settings/test-qbit {url, username, password}` (tests and saves) · `POST /api/account/token {token, expires_in}`. Other changes:
- `/api/*` refuses requests other sites make (`Sec-Fetch-Site`), and pages can't be framed. `PATCH /api/settings` checks everything before it changes anything and returns the result; the dashboard sends only changed fields. `DELETE /api/anime/{id}` answers 409 while the library is unavailable, and `{ok, kept}` with folders that couldn't be trashed. Requests someone waits for never retry AniList for minutes.
- 2.1 removed `/api/season`. `GET /api/discover?q&format&status&season&year&genre&sort&page` (AniList search, validated filters, `{items, has_next}`), `GET /api/mylist?refresh=1` (the user's whole list with status, score, progress and dates) and `GET /api/genres` replace it. AniList answers are cached in memory for 10 minutes; Track, remove and `refresh=1` drop the list cache. AniList auth errors give 401, other AniList errors 502.
- `/api/anime` returns `airs_at` (ms) instead of a server-formatted label; the browser formats it in local time.

## 8. Packaging
- `pyproject.toml` (hatchling): GUI entry point `anidash`, console `anidash-cli`; `[qt]` extra for a pip-only Linux window. `libtorrent` (2.0.11–2.1, wheels with OpenSSL linked in) is a dependency; the PyInstaller spec `collect_all`s it and `selftest` starts and stops a session.
- Linux pipx needs the distro's PyGObject + WebKitGTK 4.1 + Ayatana AppIndicator (`--system-site-packages`). The first run writes a per-user `.desktop` entry and icon; the entry names the icon by a path that changes with the picture, because KDE caches icons by name.
- AUR: `packaging/arch/PKGBUILD`. `python-pywebview`, `python-pystray` and `python-qbittorrent-api` are assumed to be AUR; verify before publishing.
- Windows: `packaging/windows/anidash.spec` (onedir, windowed, version resource) + `anidash.iss`: per-user install to `%LOCALAPPDATA%\Programs\anidash`, optional autostart (fresh installs only; upgrades keep the Run value as it is) and desktop icon, *Apps & features* name + version. Installs the WebView2 Runtime with the bundled Evergreen bootstrapper (`/silent /install`, per-user) when the registry shows none; if that fails, setup says the dashboard will open in the browser. Upgrades run `anidash quit --wait` first (then Restart Manager), and a silent upgrade restarts the instance it stopped. Uninstall stops anidash, removes the Run value and keeps user data unless the user answers yes to "Also remove my settings, database and saved logins" (or passes `/REMOVEDATA`): then `anidash forget --yes` (keyring entries, secrets file, webview profile) and `%LOCALAPPDATA%\anidash` is deleted, unless the library lives inside it. The library is never touched.
- CI (`.github/workflows/ci.yml`): pytest on Ubuntu + Windows × Python 3.11/3.13 (the Ubuntu job also runs the real-qbittorrent-nox integration test), plus `ruff check`, then the frozen exe runs `anidash selftest <out.json>` (imports the WebView2/pythonnet window backend, tray, keyring and trash backends, and runs the WebView2 registry check; hidden command) and a service smoke test, and the installer is built and exercised silently (`packaging/windows/ci_installer_test.ps1`: install, selftest from the install folder, upgrade over a running copy, uninstall keeping and removing data). `release.yml` on `v*` tags: Windows installer (after the same selftest), sdist/wheel and `SHA256SUMS.txt` attached to the GitHub Release (`rc` tags are pre-releases); PyPI upload only when the repo variable `PUBLISH_PYPI` is `true`. Release notes link the code signing policy.
- **Updates (`updates.py`):** a daily `check_updates` job asks `api.github.com/repos/rafaefarrukh/anidash/releases` at most once every 30 days (`update_check` = monthly | off; *Check now* forces it). The newest non-draft release wins; pre-releases only for people running one (`2.0.0rc1 < 2.0.0`). A newer version shows a banner (dismissable per version). Windows (frozen): *Update now* downloads the release's `-setup.exe` (only `github.com/rafaefarrukh/anidash/releases/download/…` URLs), checks it against the same release's `SHA256SUMS.txt`, runs it with `/SILENT` (argument list) and quits; the installer stops anidash and restarts it. Elsewhere: the command (`paru -Syu anidash` for installs under `/usr/lib`, else `pipx install --force --system-site-packages <the new release's wheel URL>`, since `pipx upgrade` can't move past a URL install). This verified installer is the only downloaded program anidash ever runs.
- **winget:** `packaging/winget/*.yaml.in` (manifest 1.12.0, `InstallerType: inno`, `Scope: user`); `packaging/winget/fill.py <version>` fills them from the release's `SHA256SUMS.txt` into the winget-pkgs layout.
- **Code signing:** `docs/code-signing-policy.md` (SignPath Foundation requirements: roles, MFA, privacy policy listing every service anidash contacts).

## 9. Before the first public release
1. ~~Register the public AniList client and set `PUBLIC_CLIENT_ID`.~~ Done: 55203.
2. Confirm the license (MIT assumed) and that bundling React (MIT), Bootstrap Icons (MIT) and the Plum fonts (Lexend and Noto Sans Mono, OFL; Ubuntu, Ubuntu Font Licence; licences in `web/plum/fonts/`) is noted.
3. Verify the AUR dependency names; fill in `sha256sums` with `updpkgsums`.
4. ~~PyPI trusted publisher.~~ Not used: Linux installs come from the release wheel. `release.yml` keeps the opt-in `PUBLISH_PYPI` job in case that changes.
5. Manual test on real desktops: KDE + GNOME (with and without the AppIndicator extension), and Windows 11 per the *manual Windows checks* of each phase in `docs/PLAN.md` (M5).
6. Code signing: apply to SignPath Foundation after v2.1.0 (M6); until then SmartScreen warns (README → Windows FAQ).
7. Submit the winget manifest (`packaging/winget/fill.py`, M7).

## 10. Known limits
- GNOME without the AppIndicator extension has no tray icon (the app still runs; use the launcher).
- The Windows installer is unsigned until SignPath signing lands; the in-app updater verifies checksums from the same GitHub release, which protects against corrupted or swapped downloads but not against a compromised GitHub account.
- qBittorrent running as a system service (`qbittorrent-nox@user`) must be stopped and started by the user around auto-setup.
- Auto-setup replaces an existing Web UI login, and the UI warns first. People who already use the Web UI should use the manual path.
- Nyaa can be ISP-blocked (a mirror is configurable). The RSS cap of 75 items per query still applies.
- PyPI has libtorrent wheels for CPython 3.9–3.13 only. On newer Pythons anidash installs without it (an environment marker) and setup explains the options: the distro's libtorrent bindings via `pipx --system-site-packages`, Python 3.13, or qBittorrent.
