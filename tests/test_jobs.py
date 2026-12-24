"""Release matching, tracking mid-season, give-up clocks and replacements, with AniList, Nyaa
and the download engine faked."""
import time
from types import SimpleNamespace

import pytest

from anidash import db, files, jobs, nyaa, shows
from anidash.engine import File, Torrent

DAY = 86400
MID = 4242


def item(title, size=1.4e9, seeders=50, trusted=True, h=None):
    h = h or format(abs(hash(title)) % (16 ** 40), "040x")
    return nyaa.Item(title=title, infohash=h, seeders=seeders, size=int(size), trusted=trusted)


@pytest.fixture()
def show(home):
    m = {"id": MID, "title": {"english": "Test Show", "romaji": "Tesuto Sho"}, "episodes": 12, "status": "RELEASING"}
    shows.upsert_media(m)
    with db.tx() as c:
        c.execute("INSERT INTO preference VALUES(?,?,?,?)", (MID, 1, "SubsPlease", 1080))
        c.execute("INSERT INTO preference VALUES(?,?,?,?)", (MID, 2, "Erai-raws", 1080))
    return db.one("SELECT * FROM anime WHERE anilist_id=?", MID)


@pytest.fixture()
def fake_nyaa(monkeypatch):
    jobs._run_cache.clear()
    feed = {}
    calls = []

    def search(q):
        calls.append(q)
        return [it for key, items in feed.items() if key in q for it in items]
    monkeypatch.setattr(nyaa, "search", search)
    return SimpleNamespace(feed=feed, calls=calls)


@pytest.fixture()
def fake_qbit(monkeypatch, fake_engine):
    monkeypatch.setattr(jobs, "_disk_ok", lambda size: True)
    return fake_engine.added


def ep(n):
    return db.one("SELECT * FROM episode WHERE anilist_id=? AND number=?", MID, n)


def add_ep(n, airs_at, state="scheduled", **kw):
    cols = {"anilist_id": MID, "number": n, "airs_at": airs_at, "state": state, **kw}
    db.x(f"INSERT INTO episode({','.join(cols)}) VALUES({','.join('?' * len(cols))})", *cols.values())


def test_candidates_rank_and_filters(show, fake_nyaa):
    fake_nyaa.feed["SubsPlease"] = [
        item("[SubsPlease] Tesuto Sho - 05 (1080p) [A].mkv", seeders=10),
        item("[SubsPlease] Tesuto Sho - 05v2 (1080p) [B].mkv", seeders=5),
        item("[SubsPlease] Tesuto Sho - 05 (720p) [C].mkv"),                  # wrong resolution
        item("[SubsPlease] Tesuto Sho - 06 (1080p) [D].mkv"),                 # wrong episode
        item("[SubsPlease] Tesuto Sho - 05 (1080p) [E].mkv", trusted=False),  # untrusted
        item("[SubsPlease] Tesuto Sho - 05 (1080p) [F].mkv", size=10e6),      # too small
        item("[SubsPlease] Tesuto Sho - 05 (1080p) [G].exe"),                 # not a video
        item("[SubsPlease] Tesuto Sho - 04-05 (1080p) [H].mkv"),              # double episode
    ]
    fake_nyaa.feed["Erai-raws"] = [item("[Erai-raws] Tesuto Sho - 05 [1080p][Multiple Subtitle]", seeders=999)]
    c = jobs._candidates(show, 5, jobs._prefs(MID))
    assert [x[3].title for x in c] == ["[SubsPlease] Tesuto Sho - 05v2 (1080p) [B].mkv",
                                       "[SubsPlease] Tesuto Sho - 05 (1080p) [A].mkv",
                                       "[Erai-raws] Tesuto Sho - 05 [1080p][Multiple Subtitle]"]


def test_offset(show, fake_nyaa):
    db.x("UPDATE anime SET episode_offset=12 WHERE anilist_id=?", MID)
    a = db.one("SELECT * FROM anime WHERE anilist_id=?", MID)
    fake_nyaa.feed["SubsPlease"] = [item("[SubsPlease] Tesuto Sho - 13 (1080p) [A].mkv")]
    assert len(jobs._candidates(a, 1, jobs._prefs(MID))) == 1
    assert jobs._candidates(a, 13, jobs._prefs(MID)) == []


def test_fallback_only_after_24h(show, fake_nyaa, fake_qbit):
    now = time.time()
    add_ep(5, now - 3600)          # aired 1 h ago: preference 1 only
    fake_nyaa.feed["Erai-raws"] = [item("[Erai-raws] Tesuto Sho - 05 [1080p]")]
    jobs.poll_releases()
    assert ep(5)["state"] == "searching" and not fake_qbit
    db.x("UPDATE episode SET airs_at=? WHERE anilist_id=? AND number=5", now - 25 * 3600, MID)
    jobs.poll_releases()
    assert ep(5)["state"] == "queued" and ep(5)["chosen_group"] == "Erai-raws" and len(fake_qbit) == 1


def test_one_query_per_show_for_a_backlog(show, fake_nyaa, fake_qbit):
    now = time.time()
    for n in range(1, 6):
        add_ep(n, now - (8 - n) * DAY)
    fake_nyaa.feed["SubsPlease"] = [item(f"[SubsPlease] Tesuto Sho - {n:02d} (1080p) [{n}].mkv") for n in range(1, 6)]
    jobs.poll_releases()
    assert all(ep(n)["state"] == "queued" for n in range(1, 6))
    assert len([q for q in fake_nyaa.calls if q.startswith("SubsPlease")]) == 1


def test_give_up_clock_starts_at_tracking(show, fake_nyaa, fake_qbit):
    now = time.time()
    db.x("UPDATE anime SET added_at=? WHERE anilist_id=?", now - DAY, MID)  # tracked yesterday
    add_ep(1, now - 30 * DAY)   # aired a month ago: must not fail on the first poll
    jobs.poll_releases()
    assert ep(1)["state"] == "searching"
    db.x("UPDATE anime SET added_at=? WHERE anilist_id=?", now - 8 * DAY, MID)
    jobs.poll_releases()
    assert ep(1)["state"] == "failed"


def test_sync_schedule_skips_watched_and_respects_backlog(home, monkeypatch):
    now = time.time()
    shows.upsert_media({"id": MID, "title": {"romaji": "Tesuto"}, "episodes": 12}, progress=3)
    db.x("UPDATE anime SET added_at=? WHERE anilist_id=?", now, MID)
    nodes = [{"episode": n, "airingAt": int(now + (n - 6.5) * DAY)} for n in range(1, 9)]  # 1..6 aired, 7..8 upcoming
    monkeypatch.setattr(jobs.anilist, "schedules", lambda ids, after=None: [{"id": MID, "episodes": 12, "status": "RELEASING", "nodes": nodes}])
    jobs.sync_schedule([MID])
    states = {r["number"]: r["state"] for r in db.q("SELECT number, state FROM episode")}
    assert [states[n] for n in range(1, 9)] == ["skipped"] * 3 + ["scheduled"] * 5

    db.x("DELETE FROM episode")
    db.set_settings({"backlog": False})
    jobs.sync_schedule([MID])
    states = {r["number"]: r["state"] for r in db.q("SELECT number, state FROM episode")}
    assert [states[n] for n in range(1, 9)] == ["skipped"] * 6 + ["scheduled"] * 2


def test_lowering_anilist_progress_fetches_skipped_episodes(home, monkeypatch):
    # tracked with progress 2 (episodes 1-2 skipped), then progress set back to 0 on AniList
    now = time.time()
    shows.upsert_media({"id": MID, "title": {"romaji": "Tesuto"}, "episodes": 12, "status": "RELEASING"}, progress=2)
    db.x("UPDATE anime SET added_at=? WHERE anilist_id=?", now, MID)
    nodes = [{"episode": n, "airingAt": int(now + (n - 4.5) * DAY)} for n in range(1, 6)]  # 1..4 aired
    monkeypatch.setattr(jobs.anilist, "schedules", lambda ids, after=None: [{"id": MID, "episodes": 12, "status": "RELEASING", "nodes": nodes}])
    monkeypatch.setattr(jobs.anilist, "viewer", lambda: {"id": 1})
    progress = {"p": 2}
    monkeypatch.setattr(jobs.anilist, "current_list", lambda uid: [{"progress": progress["p"], "media": {"id": MID}}])
    jobs.sync_schedule()
    assert [ep(n)["state"] for n in range(1, 6)] == ["skipped"] * 2 + ["scheduled"] * 3
    add_ep(6, now - DAY, state="done")
    progress["p"] = 5  # higher progress (anidash pushes it as it downloads): nothing changes
    jobs.sync_schedule()
    assert [ep(n)["state"] for n in range(1, 3)] == ["skipped"] * 2
    progress["p"] = 0
    jobs.sync_schedule()
    assert [ep(n)["state"] for n in range(1, 6)] == ["scheduled"] * 5 and ep(6)["state"] == "done"
    assert ep(1)["search_from"] and db.one("SELECT skip_through FROM anime WHERE anilist_id=?", MID)["skip_through"] == 0
    assert "fetching 2 skipped episodes again" in db.one("SELECT message FROM event ORDER BY id DESC LIMIT 1 OFFSET 1")["message"]


def test_stalled_replacement_keeps_v1(show, monkeypatch, home):
    now = time.time()
    add_ep(5, now - DAY, state="done", infohash="b" * 40, old_hash="a" * 40, old_path=str(home / "Anime/x.mkv"),
           file_path=str(home / "Anime/x.mkv"), replacing=1, replace_started=now - 3600, version=2, downloaded_at=now - DAY)
    jobs.watch_downloads()  # the v2 is not in the engine
    r = ep(5)
    assert r["replacing"] == 0 and r["infohash"] == "a" * 40 and r["state"] == "done" and r["version"] == 1
    assert db.one("SELECT 1 FROM skipped WHERE infohash=?", "b" * 40)


def test_watch_downloads_moves_from_staging_and_syncs(show, monkeypatch, home, fake_engine):
    now = time.time()
    add_ep(5, now - DAY, state="downloading", infohash="c" * 40, queued_at=now - 600)
    src = "[SubsPlease] Tesuto Sho - 05 (1080p) [A].mkv"
    staging = files.incoming("c" * 40)
    staging.mkdir(parents=True)
    (staging / src).write_bytes(b"\0" * 1000)
    pushed = []
    db.set_settings({"progress_sync": "download"})
    fake_engine.items = [Torrent("c" * 40, src, "uploading", 1.0, str(staging), 0, files=[File(src, 1000)])]
    monkeypatch.setattr(jobs.anilist, "push_progress", lambda mid, n: pushed.append(n) or n)
    jobs.watch_downloads()
    r = ep(5)
    final = home / "Anime" / "Test Show" / "Test Show - 05.mkv"
    assert r["state"] == "done" and r["file_path"] == str(final.resolve()) and r["anilist_synced"] == 1
    assert final.read_bytes() == b"\0" * 1000 and not staging.exists()  # moved, staging folder gone
    assert fake_engine.removed == ["c" * 40] and fake_engine.renamed == [] and pushed == [5]
    assert r["delete_after"] - r["downloaded_at"] == pytest.approx(30 * DAY)


def test_season_spellings_are_all_searched(home, fake_nyaa):
    # AniList's "2nd Season" vs SubsPlease's "S2": both spellings must find the release
    assert nyaa.queries("Tensei Shitara Ken Deshita 2nd Season") == [
        "Tensei Shitara Ken Deshita 2nd Season", "Tensei Shitara Ken Deshita S2", "Tensei Shitara Ken Deshita Season 2"]
    assert nyaa.queries("Show:  Season 3") == ["Show: Season 3", "Show S3", "Show 3rd Season"]
    assert nyaa.queries("Hotaru no Yomeiri") == ["Hotaru no Yomeiri"]
    assert nyaa.queries("Mob Psycho 100") == ["Mob Psycho 100"]  # a number isn't a season
    shows.upsert_media({"id": MID, "title": {"english": "Sword 2", "romaji": "Ken Deshita 2nd Season"}, "episodes": 12,
                        "status": "RELEASING"})
    db.x("INSERT INTO preference VALUES(?,?,?,?)", MID, 1, "SubsPlease", 1080)
    a = db.one("SELECT * FROM anime WHERE anilist_id=?", MID)
    fake_nyaa.feed["Ken Deshita S2"] = [item("[SubsPlease] Ken Deshita S2 - 03 (1080p) [A].mkv")]
    c = jobs._candidates(a, 3, jobs._prefs(MID))
    assert [x[3].title for x in c] == ["[SubsPlease] Ken Deshita S2 - 03 (1080p) [A].mkv"]
    assert "SubsPlease Ken Deshita S2 1080p" in fake_nyaa.calls


def test_progress_is_not_pushed_on_download_by_default(show, monkeypatch, home, fake_engine):
    now = time.time()
    add_ep(5, now - DAY, state="downloading", infohash="d" * 40, queued_at=now - 600)
    src = "[SubsPlease] Tesuto Sho - 05 (1080p) [A].mkv"
    staging = files.incoming("d" * 40)
    staging.mkdir(parents=True)
    (staging / src).write_bytes(b"\0" * 1000)
    fake_engine.items = [Torrent("d" * 40, src, "uploading", 1.0, str(staging), 0, files=[File(src, 1000)])]
    monkeypatch.setattr(jobs.anilist, "push_progress", lambda mid, n: pytest.fail("pushed on download"))
    jobs.watch_downloads()
    assert ep(5)["state"] == "done" and ep(5)["anilist_synced"] == 1  # nothing owed, so retry_sync leaves it alone
    jobs.retry_sync()


def test_mark_watched_pushes_and_queues_on_failure(show, monkeypatch):
    add_ep(3, time.time() - DAY, state="done")
    db.x("UPDATE episode SET anilist_synced=1")

    def down(mid, n):
        raise jobs.anilist.AniListError("down")
    monkeypatch.setattr(jobs.anilist, "push_progress", down)
    assert jobs.mark_watched(MID, 3) is None and ep(3)["anilist_synced"] == 0  # owed: retry_sync will send it
    monkeypatch.setattr(jobs.anilist, "push_progress", lambda mid, n: max(n, 2))
    jobs.retry_sync()
    assert ep(3)["anilist_synced"] == 1 and db.one("SELECT progress FROM anime WHERE anilist_id=?", MID)["progress"] == 3


# -- picking the right release ---------------------------------------------------------------
def test_another_show_with_the_same_words_is_not_downloaded(show, fake_nyaa, fake_qbit):
    add_ep(5, time.time() - 3600)
    fake_nyaa.feed["SubsPlease"] = [item("[SubsPlease] Side Story - Tesuto Sho - 05 (1080p) [A].mkv", seeders=900),
                                    item("[SubsPlease] Tesuto Sho S2 - 05 (1080p) [B].mkv", seeders=800)]
    jobs.poll_releases()
    assert ep(5)["state"] == "searching" and not fake_qbit
    fake_nyaa.feed["SubsPlease"].append(item("[SubsPlease] Tesuto Sho - 05 (1080p) [C].mkv", seeders=3))
    jobs.poll_releases()
    assert [a[1] for a in fake_qbit] == ["[SubsPlease] Tesuto Sho - 05 (1080p) [C].mkv"]


def test_giving_up_names_what_was_seen_under_another_title(show, fake_nyaa, fake_qbit):
    db.x("UPDATE anime SET added_at=? WHERE anilist_id=?", time.time() - 30 * DAY, MID)
    add_ep(5, time.time() - 8 * DAY, state="searching")
    fake_nyaa.feed["SubsPlease"] = [item("[SubsPlease] Tesuto Sho Kai - 05 (1080p) [A].mkv")]
    jobs.poll_releases()
    assert ep(5)["state"] == "failed"
    assert "Tesuto Sho Kai" in db.one("SELECT message FROM event WHERE level='error'")["message"]


def test_searched_once_more_before_giving_up(show, fake_nyaa, fake_qbit):
    # the PC was off for longer than give_up_days: the release has been there all along
    db.x("UPDATE anime SET added_at=? WHERE anilist_id=?", time.time() - 30 * DAY, MID)
    add_ep(5, time.time() - 8 * DAY)
    fake_nyaa.feed["SubsPlease"] = [item("[SubsPlease] Tesuto Sho - 05 (1080p) [A].mkv")]
    jobs.poll_releases()
    assert ep(5)["state"] == "queued"


def test_no_release_group_yet_is_not_a_failure(show, fake_nyaa, fake_qbit):
    db.x("DELETE FROM preference")
    db.x("UPDATE anime SET added_at=? WHERE anilist_id=?", time.time() - 30 * DAY, MID)
    add_ep(5, time.time() - 20 * DAY)
    jobs.poll_releases()
    assert ep(5)["state"] != "failed" and not fake_nyaa.calls


def test_a_release_nobody_seeds_gives_way(show, fake_nyaa, fake_qbit, fake_engine):
    add_ep(5, time.time() - 2 * DAY, state="queued", infohash="a" * 40, torrent_name="dead", queued_at=time.time() - DAY, stalled_min=24 * 60)
    jobs.poll_releases()
    assert ep(5)["infohash"] == "a" * 40 and ep(5)["stalled_min"] == 0  # the only one: kept
    db.x("UPDATE episode SET stalled_min=?", 24 * 60)
    alive = item("[Erai-raws] Tesuto Sho - 05 [1080p]", seeders=20)
    fake_nyaa.feed["Erai-raws"] = [alive]
    jobs.poll_releases()
    assert "a" * 40 in fake_engine.removed and db.one("SELECT 1 FROM skipped WHERE infohash=?", "a" * 40)
    jobs.poll_releases()
    assert ep(5)["infohash"] == alive.infohash


def test_stall_minutes_count_only_when_it_could_have_moved(show, fake_engine):
    add_ep(5, time.time() - DAY, state="downloading", infohash="a" * 40, queued_at=time.time() - DAY)

    def tick(state, progress):
        fake_engine.items = [Torrent("a" * 40, "x", state, progress, "/x", 5)]
        jobs.watch_downloads()
        return ep(5)["stalled_min"]
    assert [tick("stalledDL", 0.1), tick("stalledDL", 0.1), tick("stoppedDL", 0.1), tick("queuedDL", 0.1)] == [0, 1, 1, 1]
    fake_engine.blocked = "VPN is down"
    assert tick("stalledDL", 0.1) == 1
    fake_engine.blocked = None
    assert [tick("stalledDL", 0.1), tick("downloading", 0.2)] == [2, 0]


def test_several_queued_episodes_share_the_free_space(show, monkeypatch):
    monkeypatch.setattr(jobs.shutil, "disk_usage", lambda p: SimpleNamespace(free=4e9))
    assert jobs._disk_ok(1.4e9)
    add_ep(5, 0, state="queued", size_bytes=1.4e9)
    add_ep(6, 0, state="downloading", size_bytes=1.4e9)
    assert not jobs._disk_ok(1.4e9)


# -- downloads -------------------------------------------------------------------------------
def test_one_broken_episode_does_not_stop_the_others(show, home, fake_engine):
    now = time.time()
    out = []
    for n, h in ((5, "a" * 40), (6, "b" * 40)):
        add_ep(n, now - DAY, state="downloading", infohash=h, queued_at=now)
        d = files.incoming(h) if n == 6 else home / "elsewhere"  # 5: outside the library, refused
        d.mkdir(parents=True, exist_ok=True)
        (d / "x.mkv").write_bytes(b"1234")
        out.append(Torrent(h, "x", "uploading", 1.0, str(d), 0, files=[File("x.mkv", 4)]))
    fake_engine.items = out
    for _ in range(3):
        jobs.watch_downloads()
    assert ep(6)["state"] == "done" and ep(5)["state"] == "downloading"
    assert db.one("SELECT COUNT(*) n FROM event WHERE level='error'")["n"] == 1  # logged once, not every minute


def test_a_batch_is_dropped_as_soon_as_its_files_are_known(show, fake_engine):
    add_ep(5, time.time() - DAY, state="downloading", infohash="a" * 40, queued_at=time.time())
    fake_engine.items = [Torrent("a" * 40, "x", "downloading", 0.01, str(files.incoming("a" * 40)), 9e9, files=[File("1.mkv", 1), File("2.mkv", 1)])]
    jobs.watch_downloads()
    assert ep(5)["state"] == "searching" and fake_engine.removed == ["a" * 40]
    assert db.one("SELECT 1 FROM skipped WHERE infohash=?", "a" * 40)


def test_a_show_removed_during_a_poll_is_not_queued(show, monkeypatch, fake_nyaa, fake_qbit):
    add_ep(5, time.time() - 3600)
    found = jobs._candidates

    def slow(*a, **kw):
        out = found(*a, **kw)
        jobs.remove_show(MID)  # from the dashboard, while Nyaa was answering
        return out
    monkeypatch.setattr(jobs, "_candidates", slow)
    fake_nyaa.feed["SubsPlease"] = [item("[SubsPlease] Tesuto Sho - 05 (1080p) [A].mkv")]
    jobs.poll_releases()
    assert not fake_qbit and not db.q("SELECT * FROM episode")


def test_removing_a_show_spares_a_folder_another_show_uses(show, monkeypatch, home):
    trashed = []
    monkeypatch.setattr(files, "send2trash", lambda p: (trashed.append(p), files.os.unlink(p)))
    monkeypatch.setattr(files.storage, "classify", lambda p: {"has_os_trash": True, "kind": "local"})
    shows.upsert_media({"id": 1, "title": {"english": "Other"}, "episodes": 12})
    d = files.library_root() / "Test Show"
    d.mkdir()
    for n, mid in ((1, MID), (2, 1)):
        (d / f"{n}.mkv").touch()
        db.x("INSERT INTO episode(anilist_id, number, state, file_path) VALUES(?,?,'done',?)", mid, n, str(d / f"{n}.mkv"))
    assert jobs.remove_show(MID) == []
    assert trashed == [str(d / "1.mkv")] and (d / "2.mkv").exists()


def test_a_removed_show_leaves_no_stray_torrents(show, fake_engine):
    mine = str(files.incoming("a" * 40))
    fake_engine.items = [Torrent("a" * 40, "x", "downloading", 0.5, mine, 5), Torrent("b" * 40, "users own", "uploading", 1.0, "/home/me", 0)]
    jobs.LIBRARY["cleaned"] = False
    jobs.check_library()
    assert fake_engine.removed == ["a" * 40]


def test_two_shows_never_share_a_folder_name(show):
    for mid, year in ((1, 2024), (2, 2024)):
        shows.upsert_media({"id": mid, "title": {"english": "Test Show"}, "seasonYear": year, "episodes": 12})
    assert [r["display_title"] for r in db.q("SELECT display_title FROM anime ORDER BY anilist_id")] == ["Test Show (2024)", "Test Show (2)", "Test Show"]


# -- AniList -------------------------------------------------------------------------------
def test_retry_sends_one_push_per_show_and_stops_when_anilist_is_down(show, monkeypatch):
    shows.upsert_media({"id": 1, "title": {"english": "Other"}, "episodes": 12})
    for n in range(1, 6):
        add_ep(n, 0, state="done", anilist_synced=0)
    db.x("INSERT INTO episode(anilist_id, number, state, anilist_synced) VALUES(1,3,'done',0)")
    sent = []

    def down(mid, n):
        sent.append((mid, n))
        raise jobs.anilist.Unavailable("down")
    monkeypatch.setattr(jobs.anilist, "push_progress", down)
    jobs.retry_sync()
    assert len(sent) == 1
    sent.clear()
    monkeypatch.setattr(jobs.anilist, "push_progress", lambda mid, n: sent.append((mid, n)) or n)
    jobs.retry_sync()
    assert sorted(sent) == [(1, 3), (MID, 5)] and not db.q("SELECT 1 FROM episode WHERE anilist_synced=0")


def test_an_entry_deleted_on_anilist_is_not_retried_forever(show, monkeypatch):
    add_ep(3, 0, state="done", anilist_synced=0)

    def gone(mid, n):
        raise jobs.anilist.NotFound("Not Found.")
    monkeypatch.setattr(jobs.anilist, "push_progress", gone)
    jobs.retry_sync()
    assert ep(3)["anilist_synced"] == 1


def test_only_a_successful_full_sync_counts_as_todays(show, monkeypatch):
    monkeypatch.setitem(jobs.LAST, "sync_schedule", 0)
    monkeypatch.setattr(jobs.anilist, "schedules", lambda ids, after=None: [])
    jobs.sync_schedule([MID])  # right after Track
    assert jobs.LAST["sync_schedule"] == 0

    def down():
        raise jobs.anilist.Unavailable("down")
    monkeypatch.setattr(jobs.anilist, "viewer", down)
    jobs.sync_schedule()
    assert jobs.LAST["sync_schedule"] == 0
