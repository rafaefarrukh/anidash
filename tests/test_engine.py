"""Engine selection and the engine endpoints (the libtorrent engine itself: test_integration_libtorrent.py)."""
from types import SimpleNamespace

from fastapi.testclient import TestClient

from anidash import api, db, engine, scheduler

REAL_GET = engine.get  # captured at import, before the autouse fake replaces it
TOKEN = "t" * 43
H = {"X-Anidash-Token": TOKEN}


def test_get_follows_the_setting_and_closes_the_old_engine(home, monkeypatch):
    closed = []

    class Fake(SimpleNamespace):
        def close(self):
            closed.append(self.name)
    monkeypatch.setattr(engine, "LibtorrentEngine", lambda held: Fake(name="builtin"))
    monkeypatch.setattr(engine, "QbitEngine", lambda: Fake(name="qbittorrent"))
    monkeypatch.setattr(engine, "_current", None)
    assert REAL_GET().name == "builtin"  # default for new installs
    first = REAL_GET()
    assert REAL_GET() is first  # one session per process
    db.set_settings({"engine": "qbittorrent"})
    assert REAL_GET().name == "qbittorrent" and closed == ["builtin"]
    engine.close()
    assert closed == ["builtin", "qbittorrent"] and engine._current is None


def test_magnet_has_trackers():
    m = engine.magnet("ab" * 20, "[Group] Show - 01 (1080p).mkv")
    assert m.startswith("magnet:?xt=urn:btih:" + "ab" * 20 + "&dn=%5BGroup%5D%20Show")
    assert m.count("&tr=") == len(engine.TRACKERS)


def client(monkeypatch):
    monkeypatch.setattr(scheduler, "start", lambda: None)
    monkeypatch.setattr(scheduler, "stop", lambda: None)
    api.configure(8787, TOKEN)
    return TestClient(api.app, base_url="http://127.0.0.1:8787")


def test_setup_engine_choice(home, monkeypatch, fake_engine):
    with client(monkeypatch) as c:
        assert c.post("/api/setup/engine", json={"engine": "transmission"}, headers=H).status_code == 422
        r = c.post("/api/setup/engine", json={"engine": "qbittorrent"}, headers=H)
        assert r.status_code == 200 and db.setting("engine") == "qbittorrent"
        s = c.get("/api/setup").json()
        assert s["downloads"]["engine"] == "qbittorrent" and s["qbit"]["ok"] is True  # qbit mirrors the engine's health
        assert c.patch("/api/settings", json={"engine": "nope"}, headers=H).status_code == 422
        assert c.patch("/api/settings", json={"engine": "builtin"}, headers=H).json()["engine"] == "builtin"


def test_engine_interface_binding(home, monkeypatch, fake_engine):
    with client(monkeypatch) as c:
        r = c.get("/api/engine/interfaces").json()
        assert r["engine"] == "builtin" and r["list"][0]["value"] == "wg0"
        assert c.post("/api/engine/interface", json={"value": "eth9"}, headers=H).status_code == 422
        assert c.post("/api/engine/interface", json={"value": "wg0"}, headers=H).status_code == 200
        assert fake_engine.bound == "wg0"
        assert c.post("/api/engine/interface", json={"value": "wg0"}).status_code == 403  # token required


def test_downloads_lists_engine_progress(home, monkeypatch, fake_engine):
    fake_engine.items = [engine.Torrent("a" * 40, "x.mkv", "downloading", 0.5, "/tmp", 500, eta=3725, dlspeed=2_500_000),
                         engine.Torrent("b" * 40, "y.mkv", "uploading", 1.0, "/tmp", 0)]
    with client(monkeypatch) as c:
        assert c.get("/api/downloads").json() == [{"name": "x.mkv", "progress": 0.5, "speed": "2.5 MB/s", "eta": "1:02"}]


def test_builtin_engine_without_libtorrent_says_what_to_do(home, monkeypatch):
    # Python 3.14+ has no libtorrent wheel: setup must explain, not show a bare ImportError
    import sys
    monkeypatch.setitem(sys.modules, "libtorrent", None)  # makes `import libtorrent` raise ImportError
    monkeypatch.setattr(engine, "_current", None)
    monkeypatch.setattr(engine, "get", REAL_GET)
    try:
        engine.LibtorrentEngine()
    except engine.EngineUnavailable as e:
        assert "qBittorrent" in str(e) and "python3.13" in str(e)
    else:
        raise AssertionError("expected EngineUnavailable")
    with client(monkeypatch) as c:
        dl = c.get("/api/setup").json()["downloads"]
    assert dl["ok"] is False and dl["error"].startswith("The built-in engine needs libtorrent")


def test_settings_avoid_deprecated_libtorrent_names(monkeypatch):
    # Arch's libtorrent-rasterbar is built without deprecated functions: enc_policy.enabled / enc_level.both
    # don't exist there, only the pe_* names (the session then failed to start)
    from types import SimpleNamespace as NS
    lt = NS(__version__="2.1.3", alert_category=NS(error=1, status=2, storage=4),
            enc_policy=NS(pe_enabled=1), enc_level=NS(pe_both=3))
    eng = object.__new__(engine.LibtorrentEngine)
    eng.lt, eng.port, eng._overrides = lt, 50000, {}
    s = eng._settings(None)
    assert s["out_enc_policy"] == s["in_enc_policy"] == 1 and s["allowed_enc_level"] == 3


def test_alert_loop_survives_a_removed_torrent(monkeypatch):
    """A handle removed by finalize() (jobs thread) mid-save raised in the alert thread and killed it, so every
    later finalize waited forever for flush confirmations and episodes stuck at 100%."""
    import threading

    class Gone:
        def is_valid(self):
            return True

        def need_save_resume_data(self):
            raise RuntimeError("invalid torrent handle used")

    e = object.__new__(engine.LibtorrentEngine)
    e._stop = threading.Event()
    e.session = SimpleNamespace(get_torrents=lambda: [Gone()])
    e._save_all()  # must not raise

    ticks = []

    def tick():
        ticks.append(1)
        if len(ticks) == 1:
            raise RuntimeError("boom")
        e._stop.set()
    e._alert_tick = tick
    monkeypatch.setattr(engine.time, "sleep", lambda s: None)
    e._alert_loop()
    assert len(ticks) == 2  # kept going after the exception

    started = []
    e._thread = SimpleNamespace(is_alive=lambda: False)
    e._stop.clear()
    monkeypatch.setattr(engine.threading, "Thread", lambda **kw: SimpleNamespace(start=lambda: started.append(kw["name"])))
    e._ensure_alert_thread()
    assert started == ["libtorrent"]
