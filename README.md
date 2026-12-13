# anidash

anidash follows your AniList **Watching** list. When a new episode airs, it finds the release you prefer on Nyaa, downloads it with its built-in BitTorrent engine (or your qBittorrent, if you prefer), saves it as `<Library>/<Title>/<Title> - 05.mkv`, updates your AniList progress and moves the file to the Trash after 30 days. Watch from the dashboard (VLC, mpv, MPC-HC, MPC-BE or any player you choose) or however you like.

It runs on **Linux** (any desktop; headless works too) and **Windows 10/11**. Everything stays on your computer: the dashboard is served on `127.0.0.1` only.

![anidash Season page](design/screenshot-season.png)

## Install

### Windows
Download `anidash-x.y.z-setup.exe` from [Releases](https://github.com/rafaefarrukh/anidash/releases) and run it. No admin rights are needed and nothing else has to be installed: downloads use anidash's built-in engine, and the installer adds Microsoft's WebView2 runtime if your PC lacks it. VLC (or mpv) is recommended for playback because of anime subtitles. Until the installer is signed, Windows shows a SmartScreen warning; see the [Windows FAQ](#windows-faq). [Code signing policy](docs/code-signing-policy.md).

Prefer winget? Once the package is published: `winget install RafaeFarrukh.anidash`.

### Arch / EndeavourOS / Manjaro
```bash
paru -S anidash          # or yay -S anidash
```
(The AUR package follows the first public release.)

### Any Linux (pipx)
anidash isn't on PyPI: pipx installs the wheel attached to the [latest release](https://github.com/rafaefarrukh/anidash/releases/latest). The window uses your distro's WebKitGTK, so install that first:

| Distro | System packages |
|---|---|
| Arch | `sudo pacman -S python-gobject webkit2gtk-4.1 libayatana-appindicator python-pipx` |
| Debian / Ubuntu / Mint | `sudo apt install python3-gi gir1.2-webkit2-4.1 gir1.2-ayatanaappindicator3-0.1 pipx` |
| Fedora | `sudo dnf install python3-gobject webkit2gtk4.1 libayatana-appindicator-gtk3 pipx` |

```bash
pipx install --system-site-packages https://github.com/rafaefarrukh/anidash/releases/download/v2.0.0/anidash-2.0.0-py3-none-any.whl
anidash
```
On Python 3.14 or newer, pip has no libtorrent yet: install your distro's libtorrent Python bindings (Arch: `libtorrent-rasterbar`, Debian/Ubuntu: `python3-libtorrent`) so `--system-site-packages` picks them up, or add `--python python3.13`, or use qBittorrent in setup.

The first launch adds anidash to your app menu. No WebKitGTK? `pipx install "anidash[qt] @ https://github.com/rafaefarrukh/anidash/releases/download/v2.0.0/anidash-2.0.0-py3-none-any.whl"` uses Qt instead, and if neither is available the dashboard opens in your browser.

## First run

anidash opens a three-step setup:

1. **AniList.** Press *Connect AniList*, approve anidash in the window that opens, and you're done. The token lasts a year; Settings warns you two weeks before it expires.
2. **Downloads.** *Built-in (recommended)* needs nothing: anidash downloads with its own BitTorrent engine (libtorrent, with DHT, peer exchange and encryption). Already run qBittorrent? Choose *Use my qBittorrent*: quit qBittorrent, then press *Configure automatically*. anidash turns on qBittorrent's Web UI for this computer only, with a private random login, keeps a backup of qBittorrent's settings, and starts it again. Already use the Web UI (Sonarr, a phone app…)? Choose *I already have a Web UI login* instead, so your existing login keeps working. You can switch later in Settings → Downloads.
   - Optional, either way: bind downloads to your VPN interface. That's the kill switch: if the VPN drops, transfers stop instead of using your real IP, and they resume when it's back. Keep the rest of the computer off the VPN if you can, because Nyaa blocks many VPN exit IPs.
3. **Library.** Pick the folder. Tick *Start at login* to keep anidash in the tray.

Finishing imports the shows on your AniList Watching list.

## Use

- **Season:** browse a season and **Track** shows (this sets them to Watching on AniList). For each show, press **Probe Nyaa** to see which groups and resolutions exist, pick preference 1 and 2, then **Save**. Nothing downloads for a show until it has a preference.
- **Library:** *Today* lists the last 24 hours. **Play** opens the newest episode. Each episode shows how many days are left before it goes to the Trash.
- **Activity:** downloads in progress, the scheduled jobs (with **Run now**) and the log.
- **Remove a show:** turn on *Remove mode*, press ✕, then choose an AniList status and score. AniList is updated first, and if that fails nothing is deleted.
- **Player:** Settings → Player picks what opens episodes: *Auto* (the first of VLC, mpv, MPC-HC, MPC-BE that's installed, else your default player), one of those, your system default, or any program with your own arguments. On Windows, if Auto has to use Windows' own player, anidash suggests installing VLC once, since that player shows anime subtitles badly.
- **Updates:** anidash checks GitHub Releases once a month (Settings → *Check for updates*, or *Check now*). On Windows, *Update now* downloads the installer, verifies it against the release checksums, installs it and restarts anidash; on Linux the banner shows the command to run (for pipx, a reinstall from the new release's wheel).
- **Tray icon:** open the dashboard, check for episodes now, pause automation, quit. Closing the window leaves anidash running in the tray.

## How it decides

- Only preference 1 for the first 24 h after airing, then preference 2 as well. After 7 days with nothing found, the episode is marked failed; **Retry** restarts the clock.
- A release is accepted only if it's a single `.mkv`/`.mp4` of 50 MB–3 GB, from a trusted uploader when *Trusted only* is on, and its episode number (after the offset) matches.
- If a v2 appears within 3 days, it replaces v1 (v1 goes to the Trash) and the 30-day clock restarts.
- **Tracking mid-season:** episodes up to your AniList progress are never downloaded. Aired episodes after it are fetched once (turn this off in Settings → *Already-aired episodes*).
- Nothing is deleted outright: purge and removal use the Trash / Recycle Bin, and only inside the library folder. On a network share or cloud folder (no Recycle Bin there), files go to a hidden `.anidash-trash` folder in the library instead, emptied after 14 days (Settings; 0 = never).
- Downloads land in a hidden `.anidash-incoming` folder inside the library and are moved into place when complete, so the library never has half-written files. If a file is in use (you're watching it while it's due for deletion), anidash waits and retries; nothing fails.
- **Where the library lives matters:** Setup and Settings show whether the folder is on a local disk, a removable drive, a network share or a cloud-synced folder (OneDrive, Dropbox, Google Drive, iCloud). A cloud-synced folder needs an explicit OK, since every episode would be uploaded. If the drive is unplugged or the share isn't mounted, downloads pause with a banner and resume by themselves when it's back.
- No seeding: a finished torrent is stopped at once and removed as soon as its file is in place.
- File names are Windows-safe on every OS (`Re:Zero` → `ReZero`, `Title: Sub` → `Title - Sub`), so a library on a partition shared between Linux and Windows works from both.

## Where things are

| | Linux | Windows |
|---|---|---|
| Database (settings, shows, episodes, log) | `~/.local/share/anidash/` | `%LOCALAPPDATA%\anidash\` |
| Logs | `~/.local/state/anidash/log/` | `%LOCALAPPDATA%\anidash\Logs\` |
| Secrets (AniList token; qBittorrent password if you use it) | system keyring (GNOME Keyring / KWallet) | Windows Credential Manager |
| Library (default) | `~/Videos/Anime` (`~/Anime` if Videos is cloud-synced) | `Videos\Anime` (`%USERPROFILE%\Anime` if Videos is in OneDrive) |

With no keyring at all (headless servers), secrets go to a private file in the config folder, and Settings says so.

## Command line

```bash
anidash                    # open the dashboard (starts it in the tray if needed)
anidash status             # running? where are its files?
anidash quit [--wait]
anidash forget --yes       # delete saved logins and the window profile (the uninstaller's "remove my settings")
anidash autostart on|off
anidash service --no-tray  # run without a tray (servers)
anidash install-systemd    # headless Linux: a systemd user unit; then `loginctl enable-linger $USER`
```

On a headless machine, open `http://127.0.0.1:8787` through an SSH tunnel (`ssh -L 8787:127.0.0.1:8787 server`).

## Upgrading from v1

v2 imports v1's database and settings on first start (Linux). **Stop the v1 service first**. anidash refuses to download while v1 is still running, to avoid fetching everything twice:

```bash
systemctl --user disable --now anidash.service anidash-kick.timer
rm ~/.config/systemd/user/anidash{,-kick}.{service,timer} ~/.local/share/applications/anidash.desktop
rm -r ~/.local/share/anime-dl/app ~/.local/share/anime-dl/venv   # the old code; your data was copied
```

## Windows FAQ

- **"Windows protected your PC" (SmartScreen):** the installer isn't code-signed yet (anidash is applying to the free [SignPath Foundation](https://signpath.org) program; see the [code signing policy](docs/code-signing-policy.md)). Choose *More info → Run anyway*. You can check the download against `SHA256SUMS.txt` on the release page: `Get-FileHash anidash-x.y.z-setup.exe`.
- **WebView2:** the anidash window uses Microsoft Edge WebView2, which Windows 11 and most Windows 10 PCs already have. If it's missing, the installer installs it (per user, no admin). If that fails (offline), the dashboard opens in your browser and tells you how to get the window back; everything works there, only AniList login asks you to paste a token.
- **Firewall prompt:** the first time the built-in engine downloads, Windows Firewall may ask whether anidash may communicate on networks. Allow it so other peers can connect to you. If you cancel, downloads still work through the connections anidash makes itself, but usually more slowly.
- **Where files go:** episodes in your library folder (default `Videos\Anime`, or `%USERPROFILE%\Anime` if Videos is in OneDrive); downloads in progress in a hidden `.anidash-incoming` folder inside it; settings, database and logs in `%LOCALAPPDATA%\anidash`; the program in `%LOCALAPPDATA%\Programs\anidash`; your AniList login in Windows Credential Manager.
- **Uninstalling:** *Settings → Apps → anidash → Uninstall*. It asks whether to remove your settings and saved logins too; your anime library is never touched.
- **Subtitles look wrong:** Windows' built-in player doesn't render anime (ASS) subtitles properly. Install VLC (anidash offers to) or mpv, and choose it in Settings → Player, or leave it on *Auto*.

## Troubleshooting

- **No tray icon on GNOME:** install the *AppIndicator and KStatusNotifierItem Support* extension. anidash still runs without it; open it from the app menu.
- **"Nyaa unreachable" / 429 in the log:** your ISP blocks Nyaa, or you're on a VPN exit IP. Set a mirror in Settings → *Nyaa base URL*.
- **qBittorrent "banned 127.0.0.1":** too many failed logins. Restart qBittorrent, then fix the login in Settings.
- **Keyring errors right after login:** your wallet unlocked late. anidash retries on the next job.

## Security

See also the [code signing policy and privacy policy](docs/code-signing-policy.md): what anidash connects to, and what it sends.

- Listens on `127.0.0.1` only and checks the `Host` header against DNS rebinding.
- Every API call that changes something needs a per-start random token (injected into the dashboard page, and in `runtime.json` with mode 600 for the CLI) and a same-origin request.
- Players, winget, qBittorrent and the Trash are called with argument lists, never a shell. Downloaded files are never executed; only `.mkv`/`.mp4` are accepted.
- The qBittorrent Web UI is configured for `127.0.0.1` with localhost authentication **on**.

## Development

```bash
git clone https://github.com/rafaefarrukh/anidash && cd anidash
python -m venv --system-site-packages .venv && . .venv/bin/activate
pip install -e ".[dev]"
pytest -q                       # includes an offline libtorrent download; the qBittorrent test runs when qbittorrent-nox is installed
anidash service --no-tray       # then open http://127.0.0.1:8787
```
The dashboard is `src/anidash/web/Dashboard.dc.html`. Opened as a plain file (no service), it shows demo data.

Windows build: `python packaging/windows/make_version.py && pyinstaller packaging/windows/anidash.spec`, download the WebView2 bootstrapper to `packaging/windows/MicrosoftEdgeWebview2Setup.exe` (https://go.microsoft.com/fwlink/p/?LinkId=2124703), then `iscc packaging\windows\anidash.iss`. CI builds and tests the installer on every push.

## License

MIT. Bundles React (MIT) and the Archivo font (SIL OFL 1.1).
