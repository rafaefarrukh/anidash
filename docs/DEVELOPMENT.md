# Developing anidash

```bash
git clone https://github.com/rafaefarrukh/anidash && cd anidash
python -m venv --system-site-packages .venv && . .venv/bin/activate
pip install -e ".[dev]"
pytest -q                       # includes an offline libtorrent download; the qBittorrent test runs when qbittorrent-nox is installed
anidash service --no-tray       # then open http://127.0.0.1:8787
```
The dashboard is `src/anidash/web/Dashboard.dc.html`. Opened as a plain file (no service), it shows demo data.

Windows build: `python packaging/windows/make_version.py && pyinstaller packaging/windows/anidash.spec`, download the WebView2 bootstrapper to `packaging/windows/MicrosoftEdgeWebview2Setup.exe` (https://go.microsoft.com/fwlink/p/?LinkId=2124703), then `iscc packaging\windows\anidash.iss`. CI builds and tests the installer on every push.

Release and packaging notes: [PLAN.md](PLAN.md) and [MANUAL-TESTS.md](MANUAL-TESTS.md). The Windows installer is built by `packaging/windows/`, the AUR package by `packaging/arch/PKGBUILD`.
