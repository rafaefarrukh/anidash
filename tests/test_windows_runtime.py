"""Phase 2: WebView2 detection + browser-fallback notice, `anidash forget`, `anidash quit --wait`."""
import contextlib
import json
import sys
import types

import psutil
import pytest

from anidash import cli, db, desktop, paths, runtime, vault

HKLM, HKCU = 1, 2
WOW64_32 = 0x200


def fake_winreg(values: dict):
    """values: {(root, subkey, view): pv}; anything else is a missing key."""
    m = types.SimpleNamespace(HKEY_LOCAL_MACHINE=HKLM, HKEY_CURRENT_USER=HKCU, KEY_READ=0x20019, KEY_WOW64_32KEY=WOW64_32)
    m.opened = []

    @contextlib.contextmanager
    def open_key(root, sub, reserved, access):
        k = (root, sub, access & WOW64_32)
        m.opened.append(k)
        if k not in values:
            raise FileNotFoundError(sub)
        yield k

    m.OpenKey = open_key
    m.QueryValueEx = lambda k, name: (values[k], 1)
    return m


LM = (HKLM, "SOFTWARE\\" + desktop.WV2_CLIENT, WOW64_32)
CU = (HKCU, "Software\\" + desktop.WV2_CLIENT, 0)


@pytest.mark.parametrize("values, expect", [
    ({LM: "130.0.2849.80"}, "130.0.2849.80"),            # per-machine (32-bit view = WOW6432Node on x64)
    ({CU: "129.0.1.2"}, "129.0.1.2"),                    # per-user
    ({LM: "0.0.0.0", CU: "131.0.0.1"}, "131.0.0.1"),     # one placeholder, one real
    ({LM: "", CU: "0.0.0.0"}, None),                     # Microsoft: empty or 0.0.0.0 = not installed
    ({LM: None}, None),
    ({}, None),
])
def test_webview2_detection(monkeypatch, values, expect):
    reg = fake_winreg(values)
    monkeypatch.setitem(sys.modules, "winreg", reg)
    assert desktop.webview2_version() == expect
    assert reg.opened[0] == LM and desktop.WV2_CLIENT.endswith("{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}")


def test_window_without_webview2_opens_browser_and_tells_service(monkeypatch):
    info = {"port": 8799, "token": "x"}
    calls, opened = [], []
    monkeypatch.setattr(desktop.sys, "platform", "win32")
    monkeypatch.setattr(desktop, "webview2_version", lambda: None)
    monkeypatch.setattr(runtime, "running", lambda: info)
    monkeypatch.setattr(runtime, "call", lambda method, path, i=None, **kw: calls.append((method, path)))
    monkeypatch.setattr(desktop.webbrowser, "open", opened.append)
    monkeypatch.setattr(desktop.webview, "create_window", lambda *a, **k: pytest.fail("must not use MSHTML"))
    desktop.main()
    assert calls == [("POST", "/api/ui/no-webview")] and opened == ["http://127.0.0.1:8799/"]


def test_no_webview_notice_is_one_time(home, monkeypatch):
    from fastapi.testclient import TestClient

    from anidash import api, scheduler
    monkeypatch.setattr(scheduler, "start", lambda: None)
    monkeypatch.setattr(scheduler, "stop", lambda: None)
    monkeypatch.setitem(api.STATE, "no_webview", False)
    api.configure(8787, "t" * 43)
    h = {"X-Anidash-Token": "t" * 43}
    with TestClient(api.app, base_url="http://127.0.0.1:8787") as c:
        assert c.get("/api/health").json()["no_webview"] is False
        assert c.post("/api/ui/no-webview").status_code == 403  # token required like every mutation
        assert c.post("/api/ui/no-webview", headers=h).status_code == 200
        assert c.get("/api/health").json()["no_webview"] is True
        assert c.post("/api/ui/no-webview/dismiss", headers=h).status_code == 200
        assert c.get("/api/health").json()["no_webview"] is False
        c.post("/api/ui/no-webview", headers=h)  # a later fallback, even after a restart, stays quiet
        assert c.get("/api/health").json()["no_webview"] is False


def test_forget_needs_yes(home):
    with pytest.raises(SystemExit) as e:
        cli.main(["forget"])
    assert "--yes" in str(e.value.code)


def test_forget_deletes_secrets_and_profile(home, monkeypatch):
    deleted = []
    monkeypatch.setattr(vault.keyring, "delete_password", lambda svc, key: deleted.append((svc, key)))
    monkeypatch.setattr(runtime, "running", lambda: None)
    paths.SECRETS_FILE.write_text(json.dumps({"anilist_token": "secret", "qbit_password": "pw"}))
    (paths.WEBVIEW_DIR / "EBWebView").mkdir(parents=True)
    with pytest.raises(SystemExit) as e:
        cli.main(["forget", "--yes"])
    assert e.value.code == 0
    assert sorted(deleted) == [("anidash", "anilist_token"), ("anidash", "qbit_password")]
    assert not paths.SECRETS_FILE.exists() and not paths.WEBVIEW_DIR.exists()
    assert paths.DB_PATH.exists()  # the uninstaller removes the folder; forget alone keeps settings


def test_forget_keeps_data_folder_when_library_is_inside(home, monkeypatch):
    monkeypatch.setattr(vault.keyring, "delete_password", lambda *a: None)
    monkeypatch.setattr(runtime, "running", lambda: None)
    monkeypatch.setattr(paths, "WEBVIEW_DIR", paths.DATA_DIR / "webview")
    db.set_settings({"library_path": str(paths.DATA_DIR / "Anime")})
    assert cli.forget() == 3


class FakeProc:
    """psutil.Process stand-in: `alive` says whether wait() times out."""
    def __init__(self, alive):
        self.alive = alive

    def wait(self, timeout=None):
        if self.alive:
            raise psutil.TimeoutExpired(timeout)


def test_forget_stops_the_running_instance_first(home, monkeypatch):
    info = {"port": 8799, "token": "x", "pid": 4242}
    state = {"up": True}
    monkeypatch.setattr(vault.keyring, "delete_password", lambda *a: None)
    monkeypatch.setattr(runtime, "running", lambda: info if state["up"] else None)
    monkeypatch.setattr(runtime, "call", lambda *a, **k: state.update(up=False))
    monkeypatch.setattr(psutil, "Process", lambda pid: FakeProc(alive=False))
    assert cli.forget() == 0 and state["up"] is False


def test_quit_wait_waits_for_the_process(monkeypatch):
    info = {"port": 8799, "token": "x", "pid": 4242}
    monkeypatch.setattr(runtime, "running", lambda: None)
    assert cli.quit_running(wait=True) == 1 and cli.quit_running() == 0
    monkeypatch.setattr(runtime, "running", lambda: info)
    monkeypatch.setattr(runtime, "call", lambda *a, **k: None)
    waited = []
    monkeypatch.setattr(psutil, "Process", lambda pid: waited.append(pid) or FakeProc(alive=False))
    assert cli.quit_running(wait=True) == 0 and waited == [4242]
    monkeypatch.setattr(psutil, "Process", lambda pid: FakeProc(alive=True))  # never exits
    assert cli.quit_running(wait=True, timeout=0) == 2

    def gone(pid):
        raise psutil.NoSuchProcess(pid)
    monkeypatch.setattr(psutil, "Process", gone)  # already exited
    assert cli.quit_running(wait=True) == 0


def test_orphaned_window_closes_itself(monkeypatch):
    destroyed = []
    win = types.SimpleNamespace(destroy=lambda: destroyed.append(True))
    monkeypatch.setattr(desktop.time, "sleep", lambda s: None)
    monkeypatch.setattr(desktop.httpx, "get", lambda *a, **k: (_ for _ in ()).throw(OSError("refused")))
    desktop._raise_loop(win, {"port": 8799}, gone_after=3)  # returns instead of polling forever
    assert destroyed == [True]


def test_close_window_waits_for_the_child(monkeypatch):
    from anidash import ui
    calls = []
    proc = types.SimpleNamespace(poll=lambda: None, terminate=lambda: calls.append("terminate"),
                                 wait=lambda timeout: calls.append(("wait", timeout)))
    monkeypatch.setattr(ui, "_proc", proc)
    ui.close_window()
    assert calls == ["terminate", ("wait", 5)]


def test_same_install_only_matches_this_exe(monkeypatch):
    me = types.SimpleNamespace(pid=cli.os.getpid(), info={"exe": "C:/A/anidash.exe"})
    win = types.SimpleNamespace(pid=11, info={"exe": "C:/A/anidash.exe"})
    other = types.SimpleNamespace(pid=12, info={"exe": "C:/B/anidash.exe"})  # another install: never touched
    denied = types.SimpleNamespace(pid=13, info={"exe": None})  # access denied reads as None
    monkeypatch.setattr(psutil, "process_iter", lambda attrs: [me, win, other, denied])
    monkeypatch.setattr(cli.sys, "executable", "C:/A/anidash.exe")
    assert cli._same_install() == []  # unfrozen: sys.executable is python, so never sweep
    monkeypatch.setattr(cli.sys, "frozen", True, raising=False)
    assert cli._same_install() == [win]


def test_quit_wait_terminates_leftover_windows(monkeypatch):
    terminated = []
    stuck = types.SimpleNamespace(terminate=lambda: terminated.append(True))
    monkeypatch.setattr(runtime, "running", lambda: None)
    monkeypatch.setattr(cli, "_same_install", lambda: [stuck])
    rounds = iter([([], [stuck]), ([stuck], [])])  # ignores the first wait, dies after terminate()
    monkeypatch.setattr(psutil, "wait_procs", lambda procs, timeout: next(rounds))
    assert cli.quit_running(wait=True) == 1 and terminated == [True]
    monkeypatch.setattr(psutil, "wait_procs", lambda procs, timeout: ([], list(procs)))  # unkillable
    assert cli.quit_running(wait=True) == 2


def test_window_skips_qt_when_it_is_not_installed(monkeypatch):
    # on KDE pywebview tries Qt first; without qtpy that logs a traceback before it falls back to GTK
    from anidash import desktop
    monkeypatch.setattr(desktop.sys, "platform", "linux")
    monkeypatch.setattr(desktop.importlib.util, "find_spec", lambda name: None)
    assert desktop._gui() == "gtk"
    monkeypatch.setattr(desktop.importlib.util, "find_spec", lambda name: object())
    assert desktop._gui() is None  # Qt installed ([qt] extra): pywebview chooses
    monkeypatch.setattr(desktop.sys, "platform", "win32")
    assert desktop._gui() is None


def test_second_launch_of_same_build_shows_window(monkeypatch):
    from anidash import service
    info = {"port": 1, "token": "t", "pid": 1, "build": runtime.build_id()}
    calls = []
    monkeypatch.setattr(runtime, "running", lambda: info)
    monkeypatch.setattr(runtime, "call", lambda method, path, i=None, **kw: calls.append(path))
    assert service._hand_over(open_window=True) == 0 and calls == ["/api/ui/show"]


def test_launch_of_new_code_replaces_the_old_instance(monkeypatch):
    """pipx --force/paru replaced the files while the old code kept running: the new launch takes over."""
    from anidash import service
    info = {"port": 1, "token": "t", "pid": 4242, "version": "2.0.0rc1"}  # rc1 wrote no build id
    calls, locks, alive = [], iter([False, True, True]), iter([True, False])  # rc1's lock was in another folder: ask for its pid too
    monkeypatch.setattr(service.psutil, "pid_exists", lambda pid: next(alive))
    monkeypatch.setattr(runtime, "running", lambda: info)
    monkeypatch.setattr(runtime, "call", lambda method, path, i=None, **kw: calls.append(path))
    monkeypatch.setattr(runtime, "acquire_lock", lambda: next(locks))
    monkeypatch.setattr(service.time, "sleep", lambda s: None)
    assert service._hand_over(open_window=True) is None and calls == ["/api/app/quit"]


def test_free_port_reuses_a_just_closed_port():
    import socket
    srv = socket.socket()
    if sys.platform != "win32":
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("127.0.0.1", 0))
    port = srv.getsockname()[1]
    srv.listen()
    cli_s = socket.create_connection(("127.0.0.1", port))
    conn, _ = srv.accept()
    conn.close()  # server side closes first: its end sits in TIME_WAIT
    cli_s.close()
    srv.close()
    if sys.platform != "win32":
        assert runtime.free_port(port) == port


def test_window_opens_https_and_configured_addresses_only(home, monkeypatch):
    opened = []
    monkeypatch.setattr(desktop.webbrowser, "open", opened.append)
    db.set_settings({"nyaa_base": "http://nyaa.lan", "qbit_url": "http://192.168.1.5:8080"})
    b = desktop.Bridge()
    ok = ["https://anilist.co/home", "http://127.0.0.1:8080", "http://192.168.1.5:8080/", "http://nyaa.lan/x"]
    assert all(b.open_url(u) for u in ok) and opened == ok
    assert not any(b.open_url(u) for u in ("http://evil.example", "file:///etc/passwd", "javascript:alert(1)")) and opened == ok


def test_requests_to_the_service_skip_a_system_proxy(home, monkeypatch):
    seen = []
    monkeypatch.setattr(runtime.httpx, "get", lambda url, **kw: seen.append(kw) or (_ for _ in ()).throw(runtime.httpx.ConnectError("x")))
    monkeypatch.setattr(runtime.httpx, "request", lambda *a, **kw: seen.append(kw))
    runtime.probe(8787)
    with contextlib.suppress(Exception):
        runtime.call("POST", "/api/ui/show", {"port": 8787, "token": "t"})
    assert len(seen) == 2 and all(kw["trust_env"] is False for kw in seen)
