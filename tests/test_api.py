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
    monkeypatch.setattr(api.anilist, "viewer", lambda token=None, patient=True: {"name": "rafae", "id": 1, "mediaListOptions": {"scoreFormat": "POINT_10"}})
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


def _media(mid, **kw):
    return {"id": mid, "siteUrl": f"https://anilist.co/anime/{mid}", "title": {"english": None, "romaji": f"Show {mid}", "native": "ショー"},
            "synonyms": ["S"], "format": "TV", "episodes": 12, "status": "RELEASING", "season": "WINTER", "seasonYear": 2027,
            "genres": ["Drama"], "startDate": {"year": 2027, "month": 1, "day": 8}, "endDate": {"year": None, "month": None, "day": None},
            "description": "<i>Two</i> bakers.<br>", "coverImage": {"large": "https://img/x.jpg"},
            "studios": {"edges": [{"isMain": True, "node": {"name": "Studio N"}}, {"isMain": False, "node": {"name": "Label"}}]}, **kw}


def test_discover_maps_cards_filters_and_caches(client, monkeypatch):
    calls = []

    def gql(query, variables=None, token=None, auth=True, patient=True):
        calls.append((variables, auth))
        return {"Page": {"pageInfo": {"hasNextPage": True}, "media": [_media(5), _media(6, mediaListEntry={"status": "PLANNING"})]}}
    monkeypatch.setattr(api.anilist, "gql", gql)
    monkeypatch.setattr(api.anilist.vault, "get", lambda k: None)  # not logged in: public query
    api._cache.clear()
    db.x("INSERT INTO anime(anilist_id, display_title, search_alias, added_at) VALUES(5,'S','S',0)")
    r = client.get("/api/discover?q=bakers&format=TV&genre=Drama&sort=score").json()
    c = r["items"][0]
    assert r["has_next"] and c["en"] == "Show 5" and c["studios"] == ["Studio N"] and c["producers"] == ["Label"]
    assert c["start"] == "2027-01-08" and c["end"] is None and c["desc"] == "Two bakers." and c["tracked"] is True
    assert r["items"][1]["list_status"] == "PLANNING" and r["items"][1]["tracked"] is False
    v, auth = calls[0]
    assert auth is False and v["q"] == "bakers" and v["f"] == ["TV"] and v["g"] == ["Drama"] and v["sort"] == ["SEARCH_MATCH", "SCORE_DESC"]
    client.get("/api/discover?q=bakers&format=TV&genre=Drama&sort=score")
    assert len(calls) == 1  # cached
    assert client.get("/api/discover?format=VHS").status_code == 422
    assert client.get("/api/discover?sort=random").status_code == 422


def test_mylist_returns_every_entry_and_refreshes(client, monkeypatch):
    calls = []

    def gql(query, variables=None, token=None, auth=True, patient=True):
        calls.append(query)
        if "Viewer" in query:
            return {"Viewer": {"id": 9, "name": "you", "mediaListOptions": {"scoreFormat": "POINT_10"}}}
        chunk = variables["c"]
        entry = {"status": "COMPLETED" if chunk == 1 else "PLANNING", "score": 8, "progress": 12, "updatedAt": 1700000000,
                 "startedAt": {"year": 2025, "month": 1, "day": 2}, "completedAt": {"year": 2025, "month": 3, "day": None},
                 "media": _media(chunk)}
        return {"MediaListCollection": {"hasNextChunk": chunk == 1, "lists": [{"isCustomList": False, "entries": [entry]},
                                                                             {"isCustomList": True, "entries": [entry]}]}}
    monkeypatch.setattr(api.anilist, "gql", gql)
    api._cache.clear()
    r = client.get("/api/mylist").json()
    assert [(e["id"], e["list_status"]) for e in r] == [(1, "COMPLETED"), (2, "PLANNING")]  # custom lists not doubled
    assert r[0]["score"] == 8 and r[0]["progress"] == 12 and r[0]["started"] == "2025-01-02" and r[0]["completed"] == "2025-03"
    n = len(calls)
    client.get("/api/mylist")
    assert len(calls) == n  # cached
    client.get("/api/mylist?refresh=true")
    assert len(calls) == n + 2  # both chunks again (the viewer id stays cached)


def test_impatient_anilist_calls_fail_fast(monkeypatch):
    """Discover/My list: an AniList outage or rate limit comes back at once, not after minutes of backoff."""
    from anidash import anilist

    class R:
        def __init__(self, code, headers=None):
            self.status_code, self.headers, self.text = code, headers or {}, "oops"
    sleeps, codes = [], iter([500, 500, 429])
    monkeypatch.setattr(anilist.time, "sleep", lambda s: sleeps.append(s))
    monkeypatch.setattr(anilist._http, "post", lambda *a, **k: R(next(codes), {"Retry-After": "60"}))
    with pytest.raises(anilist.AniListError, match="trouble"):
        anilist.gql("q", auth=False, patient=False)
    assert sleeps == [1]
    monkeypatch.setattr(anilist, "_locked_until", 0.0)
    with pytest.raises(anilist.AniListError, match="rate limit"):
        anilist.gql("q", auth=False, patient=False)
    assert anilist._locked_until > 0
    monkeypatch.setattr(anilist, "_locked_until", 0.0)


# -- tracked shows and settings -----------------------------------------------------------
def _show(mid, title="Show", **ep):
    db.x("INSERT INTO anime(anilist_id, title_en, title_romaji, display_title, search_alias, added_at) VALUES(?,?,?,?,?,0)", mid, title, title, title, title)
    if ep:
        cols = {"anilist_id": mid, "number": 1, "airs_at": 1, "state": "done", **ep}
        db.x(f"INSERT INTO episode({','.join(cols)}) VALUES({','.join('?' * len(cols))})", *cols.values())


def test_other_sites_cannot_read_the_api(client):
    assert client.get("/api/anime", headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
    assert client.get("/api/anime", headers={"Sec-Fetch-Site": "same-origin"}).status_code == 200
    assert client.get("/").headers["X-Frame-Options"] == "DENY"


def test_the_show_list_asks_the_engine_once(client, monkeypatch, fake_engine):
    calls = []
    monkeypatch.setattr(fake_engine, "torrents", lambda: calls.append(1) or [])
    for mid in range(1, 6):
        _show(mid, f"S{mid}", state="downloading", infohash=f"{mid:040x}")
    assert len(client.get("/api/anime").json()) == 5
    client.get("/api/downloads")
    assert len(calls) == 1


def test_a_hung_engine_does_not_hold_up_the_dashboard(client, monkeypatch, fake_engine):
    calls = []

    def hung():
        calls.append(1)
        raise TimeoutError
    monkeypatch.setattr(fake_engine, "torrents", hung)
    _show(1, state="downloading", infohash="a" * 40)
    for _ in range(3):
        assert client.get("/api/anime").status_code == 200
    assert len(calls) == 1


def test_two_shows_cannot_share_a_folder(client):
    _show(1, "One")
    _show(2, "Two")
    body = {"alias": "Two", "display": "one", "offset": 0, "trusted": True, "prefs": []}
    assert client.patch("/api/anime/2", json=body, headers=H).status_code == 409
    assert client.patch("/api/anime/2", json={**body, "display": "Two!"}, headers=H).status_code == 200
    assert client.patch("/api/anime/2", json={**body, "display": "Two", "alias": "  "}, headers=H).status_code == 422


def test_removing_a_show_needs_its_drive(client, monkeypatch):
    _show(1, file_path="/x/a.mkv")
    monkeypatch.setattr(api.jobs, "check_library", lambda: "The library folder is not available.")
    monkeypatch.setattr(api.anilist, "save_entry", lambda *a, **k: pytest.fail("AniList changed"))
    r = client.request("DELETE", "/api/anime/1", json={"status": "DROPPED"}, headers=H)
    assert r.status_code == 409 and db.one("SELECT 1 FROM anime")


def test_settings_are_all_or_nothing(client):
    r = client.patch("/api/settings", json={"poll_minutes": 45, "engine": "nope"}, headers=H)
    assert r.status_code == 422 and db.setting("poll_minutes") == 20


def test_saving_settings_does_not_adopt_an_empty_mount_point(client, home, monkeypatch):
    """The drive is unplugged and the form still holds its path: that isn't "use the folder that is there now"."""
    lib = db.setting("library_path")
    db.set_settings({"library_fp": {"kind": "removable", "fs_type": "ntfs", "volume": "usb"}})
    assert client.patch("/api/settings", json={"library_path": lib, "give_up_days": 9}, headers=H).status_code == 200
    assert db.setting("library_fp")["kind"] == "removable" and db.setting("give_up_days") == 9
    client.patch("/api/settings", json={"library_path": lib, "library_confirm": True}, headers=H)
    assert db.setting("library_fp") != {"kind": "removable", "fs_type": "ntfs", "volume": "usb"}
    assert client.patch("/api/settings", json={"library_path": "relative/folder"}, headers=H).status_code == 422


def test_changing_the_library_folder(client, home, fake_engine):
    old = api.files.library_root()
    (old / "Show").mkdir()
    (old / "Show" / "1.mkv").touch()
    _show(1, file_path=str(old / "Show" / "1.mkv"))
    db.x("INSERT INTO episode(anilist_id, number, state, infohash, airs_at) VALUES(1, 2, 'downloading', ?, 1)", "a" * 40)
    assert client.patch("/api/settings", json={"library_path": str(home / "New")}, headers=H).status_code == 200
    assert fake_engine.removed == ["a" * 40]  # it was writing into the old folder
    assert db.one("SELECT state FROM episode WHERE number=2")["state"] == "searching"
    assert api.files.locate(old / "Show" / "1.mkv").exists()  # still plays and expires where it is


def test_a_longer_retention_reaches_existing_episodes(client):
    now = api.time.time()
    _show(1, downloaded_at=now - 10 * 86400, delete_after=now + 20 * 86400)
    client.patch("/api/settings", json={"retention_days": 90}, headers=H)
    assert db.one("SELECT delete_after d FROM episode")["d"] == pytest.approx(now + 80 * 86400, abs=5)
    client.patch("/api/settings", json={"retention_days": 5}, headers=H)  # already past it: a day's notice
    assert db.one("SELECT delete_after d FROM episode")["d"] == pytest.approx(now + 86400, abs=5)


def test_a_list_answer_from_before_a_change_is_not_kept(client, monkeypatch):
    api._cache.clear()
    answers = ["old", "new"]

    def fetch():
        if len(answers) == 2:
            api.forget_list()  # Track was pressed while AniList was answering
        return answers.pop(0)
    assert api._cached(("mylist", 1), fetch) == "old"
    assert api._cached(("mylist", 1), fetch) == "new"


def test_locked_wallet_is_explained(client, monkeypatch):
    def locked(*a):
        raise vault.Locked("Unlock it")
    monkeypatch.setattr(api.anilist, "viewer", lambda token=None, **k: {"name": "me", "mediaListOptions": {"scoreFormat": "POINT_10"}})
    monkeypatch.setattr(api.vault, "set", locked)
    r = client.post("/api/account/token", json={"token": "x" * 40}, headers=H)
    assert r.status_code == 503 and r.json()["detail"] == "Unlock it"
