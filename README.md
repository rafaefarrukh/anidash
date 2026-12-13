# anidash

anidash follows your AniList **Watching** list. When a new episode airs, it finds your preferred release on Nyaa, downloads it, names it `Title - 05.mkv` in your library, updates AniList and moves old episodes to the Trash after 30 days.

Linux and Windows 10/11. Everything runs on your computer; the dashboard is only reachable from it.

![anidash Watching page](design/screenshot-watching.png)

## Install

**Windows:** download `anidash-x.y.z-setup.exe` from [Releases](https://github.com/rafaefarrukh/anidash/releases) and run it. No admin rights or extra software needed. Until the installer is signed, SmartScreen warns you: choose *More info → Run anyway*.

**Arch / EndeavourOS / Manjaro:** `paru -S anidash` (or `yay -S anidash`).

**Other Linux:** install your distro's WebKitGTK bindings and pipx, then the wheel from the latest release:

```bash
sudo pacman -S python-gobject webkit2gtk-4.1 libayatana-appindicator python-pipx          # Arch, until the AUR package is out
sudo apt install python3-gi gir1.2-webkit2-4.1 gir1.2-ayatanaappindicator3-0.1 pipx    # Debian / Ubuntu
sudo dnf install python3-gobject webkit2gtk4.1 libayatana-appindicator-gtk3 pipx       # Fedora
pipx install --system-site-packages https://github.com/rafaefarrukh/anidash/releases/download/v2.0.0/anidash-2.0.0-py3-none-any.whl
anidash
```

On Python 3.14+, install your distro's libtorrent Python package (`libtorrent-rasterbar` on Arch, `python3-libtorrent` on Debian/Ubuntu), add `--python python3.13` to the pipx command, or pick qBittorrent during setup. No WebKitGTK? Install `"anidash[qt] @ <wheel URL>"` for a Qt window, or anidash opens in your browser.

## Get started

1. **Connect AniList:** press *Connect AniList* and approve.
2. **Downloads:** keep *Built-in*, or use your own qBittorrent. Optionally bind downloads to your VPN.
3. **Library:** pick a folder.

Then, for each show you track, press **Probe Nyaa**, choose a release group and resolution, and save. New episodes download from then on. Play them from the Library page.

## Update and uninstall

anidash checks for updates monthly. On Windows, *Update now* installs the new version; on Linux the banner shows the command to run. To uninstall on Windows, use *Settings → Apps*; on Linux, `pipx uninstall anidash`. Your anime library is never touched.

## More

- [User guide](docs/USER-GUIDE.md): how anidash picks releases, where files live, the command line, the Windows FAQ, troubleshooting and security.
- [Changelog](CHANGELOG.md) · [Developing anidash](docs/DEVELOPMENT.md) · [Code signing and privacy policy](docs/code-signing-policy.md)

MIT licence. Bundles React (MIT), Bootstrap Icons (MIT), and the Lexend, Ubuntu and Noto Sans Mono fonts (SIL OFL 1.1 / Ubuntu Font Licence).
