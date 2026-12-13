from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from anidash import api, db, scheduler, vault

TOKEN = "t" * 43


@pytest.fixture()
def client(home, monkeypatch):
    monkeypatch.setattr(scheduler, "start", lambda: None)
    monkeypatch.setattr(scheduler, "stop", lambda: None)
    monkeypatch.setattr(scheduler, "set_poll_minutes", lambda m: None)
    monkeypatch.setattr(api.autostart, "is_enabled", lambda: False)
    monkeypatch.setattr(api.autostart, "set_enabled", lambda on: None)
    api.configure(8787, TOKEN)
    with TestClient(api.app, base_url="http://127.0.0.1:8787") as c:
        yield c


H = {"X-Anidash-Token": TOKEN}


def test_health_and_index_token(client):
    h = client.get("/api/health").json()
    assert h["app"] == "anidash" and h["setup_done"] is False
    html = client.get("/").text
    assert f'<meta name="anidash-token" content="{TOKEN}">' in html
    assert "vendor/react.production.min.js" in html and "unpkg.com" not in html
    assert TOKEN in client.get("/Dashboard.dc.html").text  # the direct file path also gets the token


def test_mutations_need_token_and_origin(client):
    assert client.patch("/api/settings", json={"poll_minutes": 30}).status_code == 403
    assert client.patch("/api/settings", json={"poll_minutes": 30}, headers={"X-Anidash-Token": "nope"}).status_code == 403
    r = client.patch("/api/settings", json={"poll_minutes": 30}, headers={**H, "Origin": "http://evil.example"})
    assert r.status_code == 403
    r = client.patch("/api/settings", json={"poll_minutes": 30}, headers={**H, "Origin": "http://127.0.0.1:8787"})
    assert r.status_code == 200 and r.json()["poll_minutes"] == 30


def test_dns_rebinding_host_check(client):
    assert client.get("/api/health", headers={"Host": "attacker.example:8787"}).status_code == 403


def test_settings_validation(client):
    bad = [{"poll_minutes": 1}, {"retention_days": 0}, {"nyaa_base": "ftp://x"}, {"anilist_client_id": "abc"}, {"poll_minutes": "x"}]
    for body in bad:
        assert client.patch("/api/settings", json=body, headers=H).status_code == 422, body
    r = client.patch("/api/settings", json={"backlog": "false", "seed_ratio": 5}, headers=H).json()
    assert r["backlog"] is False and "seed_ratio" not in r


def test_setup_status_shape(client):
    s = client.get("/api/setup").json()
    assert set(s) >= {"done", "anilist", "downloads", "qbit", "library", "autostart", "backlog"}
    assert s["downloads"] == {"engine": "builtin", "ok": True, "version": "fake", "error": None}
    assert s["qbit"]["ok"] is False and s["library"]["writable"] is True


def test_token_endpoint_validates_with_anilist(client, monkeypatch):
    monkeypatch.setattr(api.anilist, "viewer", lambda token=None: {"name": "rafae", "id": 1, "mediaListOptions": {"scoreFormat": "POINT_10"}})
    stored = {}
    monkeypatch.setattr(vault, "set", lambda k, v: stored.__setitem__(k, v))
    r = client.post("/api/account/token", json={"token": "x" * 40, "expires_in": 86400}, headers=H)
    assert r.json() == {"user": "rafae"} and stored == {"anilist_token": "x" * 40}


@pytest.mark.parametrize("date,expect", [((2026, 1, 5), ("WINTER", 2026)), ((2026, 4, 1), ("SPRING", 2026)),
                                         ((2026, 10, 25), ("FALL", 2026)), ((2026, 12, 20), ("WINTER", 2027))])
def test_current_season(date, expect):
    assert api.current_season(datetime(*date)) == expect


def test_storage_and_cloud_library_needs_consent(client, home, monkeypatch):
    from anidash import jobs, storage
    real = storage.classify
    cloud = home / "OneDrive" / "Anime"
    monkeypatch.setattr(storage, "classify", lambda p: {**real(p), "kind": "cloud", "cloud_provider": "OneDrive"}
                        if "OneDrive" in str(p) else real(p))
    info = client.get("/api/storage", params={"path": str(cloud)}).json()
    assert info["kind"] == "cloud" and info["needs_ack"] and "synced by OneDrive" in info["warnings"][0]
    r = client.patch("/api/settings", json={"library_path": str(cloud)}, headers=H)
    assert r.status_code == 422 and "I understand" in r.json()["detail"] and not cloud.exists()
    jobs.LIBRARY["problem"] = "stale"
    r = client.patch("/api/settings", json={"library_path": str(cloud), "library_ack": str(cloud)}, headers=H)
    assert r.status_code == 200 and cloud.is_dir()
    assert db.setting("library_fp") == {"kind": "cloud", "fs_type": real(cloud)["fs_type"], "mount": real(cloud)["mount"]}
    assert jobs.LIBRARY["problem"] is None
    assert client.get("/api/storage").json()["needs_ack"] is False  # the saved one is acknowledged


def test_downloads_lists_files_waiting_to_move(client, home):
    db.x("INSERT INTO pending_op(kind, src, created) VALUES('move', '/lib/.anidash-incoming/x/ep.mkv', 0)")
    assert client.get("/api/downloads").json() == [{"name": "ep.mkv", "progress": 1.0, "speed": "waiting: file in use", "eta": "—"}]


def test_health_reports_library_problem(client, monkeypatch):
    from anidash import jobs
    monkeypatch.setitem(jobs.LIBRARY, "problem", "The library folder /x is not available")
    assert "not available" in client.get("/api/health").json()["library_problem"]


def test_probe_merges_season_spellings_and_explains_unaired(client, monkeypatch):
    from anidash import nyaa, shows
    shows.upsert_media({"id": 7, "title": {"english": "Sword 2", "romaji": "Ken Deshita 2nd Season"}, "episodes": 12,
                        "status": "NOT_YET_RELEASED"})
    feed = {"Ken Deshita S2": ["[SubsPlease] Ken Deshita S2 - 01 (1080p) [A].mkv", "[SubsPlease] Ken Deshita S2 - 01 (720p) [B].mkv"],
            "Ken Deshita 2nd Season": ["[Erai-raws] Ken Deshita 2nd Season - 01 [1080p][Multiple Subtitle]"]}
    monkeypatch.setattr(nyaa, "search", lambda q: [nyaa.Item(t, "0" * 40, 1, 1, True) for t in feed.get(q, [])])
    assert client.post("/api/anime/7/probe", headers=H).json() == {"SubsPlease": [720, 1080], "Erai-raws": [1080]}
    feed.clear()
    assert client.post("/api/anime/7/probe", headers=H).json() == {}
    assert "hasn't started airing" in db.one("SELECT message FROM event ORDER BY id DESC LIMIT 1")["message"]


def test_progress_setting_and_mark_watched(client, monkeypatch):
    assert client.get("/api/settings").json()["progress_sync"] == "play"
    assert client.patch("/api/settings", json={"progress_sync": "sometimes"}, headers=H).status_code == 422
    assert client.patch("/api/settings", json={"progress_sync": "never"}, headers=H).json()["progress_sync"] == "never"
    db.x("INSERT INTO anime(anilist_id, display_title, search_alias, added_at) VALUES(7,'S','S',0)")
    assert client.post("/api/watched/7/2", headers=H).status_code == 404  # not downloaded
    db.x("INSERT INTO episode(anilist_id, number, state) VALUES(7,2,'done')")
    monkeypatch.setattr(api.jobs.anilist, "push_progress", lambda mid, n: n)
    assert client.post("/api/watched/7/2", headers=H).json()["progress"] == 2  # works even with "never"
    assert client.get("/api/anime").json()[0]["progress"] == 2


def test_theme_setting_and_open_library(client, monkeypatch, home):
    assert client.get("/api/settings").json()["theme"] == "light"  # Plum: light unless asked
    assert client.patch("/api/settings", json={"theme": "neon"}, headers=H).status_code == 422
    assert client.patch("/api/settings", json={"theme": "system"}, headers=H).json()["theme"] == "system"
    opened = []
    monkeypatch.setattr(api.player, "open_folder", opened.append)
    lib = home / "Lib"
    db.set_settings({"library_path": str(lib)})
    assert client.post("/api/library/open", headers=H).status_code == 404  # not created yet
    lib.mkdir()
    assert client.post("/api/library/open", headers=H).json()["ok"] and opened == [lib]
    html = client.get("/").text
    assert "plum/tokens.css" in html and "_ds/" not in html
    assert client.get("/plum/fonts/Lexend-Variable.woff2").status_code == 200
