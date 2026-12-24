"""Scheduled jobs (Outline §5) and release matching (§6)."""
import contextlib
import functools
import logging
import os
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path

from . import anilist, db, engine, files, nyaa, shows, storage
from .parser import match_title, parse

log = logging.getLogger("anidash.jobs")
DAY, HOUR, MIN = 86400, 3600, 60
_locks: dict[str, threading.Lock] = {}
LAST: dict[str, float] = {}
RUNNING: set[str] = set()
MANUAL: set[str] = set()  # runs started from the dashboard; these get start/finish entries in the log
RERUN: set[str] = set()  # asked for while already running: the scheduler runs it once more right after
FINISHED: dict[str, tuple[float, str | None]] = {}  # name -> (end time, error or None)
_row_errors: dict[tuple, str] = {}  # (job, show, episode) -> its last error


def _row_failed(name: str, r, e: Exception) -> None:
    """One bad episode must not stop the others. Logged once per distinct error, not on every run."""
    key, msg = (name, r["anilist_id"], r["number"]), f"{type(e).__name__}: {e}"
    if _row_errors.get(key) != msg:
        _row_errors[key] = msg
        log.exception("%s failed for %s – %s", name, r["title_en"] or r["title_romaji"], r["number"])
        db.event("error", f"{r['title_en'] or r['title_romaji']} – {r['number']:02d}: {msg}", r["anilist_id"], r["number"])


def job(fn):
    name = fn.__name__
    _locks[name] = threading.Lock()

    @functools.wraps(fn)
    def run(*a, **kw):
        with _locks[name]:
            t0, err = time.time(), None
            RUNNING.add(name)
            manual, label = name in MANUAL, name.replace("_", " ").capitalize()
            MANUAL.discard(name)
            if manual:
                db.event("info", f"{label} started")
            try:
                return fn(*a, **kw)
            except anilist.AuthError as e:
                err = str(e)
                db.event("error", f"{name}: {e}")
            except nyaa.NyaaBusy as e:
                err = str(e)
                db.event("warn", f"{name}: {e}")
            except Exception as e:  # keep the scheduler alive, but surface it
                err = f"{type(e).__name__}: {e}"
                log.exception("%s failed", name)
                db.event("error", f"{name} failed: {err}")
            finally:
                RUNNING.discard(name)
                FINISHED[name] = (time.time(), err)
                if manual:
                    db.event("info", f"{label} {'ended with an error' if err else 'finished'} ({time.time() - t0:.0f} s)")
                # catch-up looks at this: a failed run, or a sync of one just-tracked show, isn't the daily run
                if not err and not (name == "sync_schedule" and (a or kw)):
                    LAST[name] = t0
                    db.set_settings({f"job_last_{name}": t0})
    return run


# -- sync_schedule ----------------------------------------------------------
@job
def sync_schedule(ids: list[int] | None = None) -> None:
    if ids is None:
        me = anilist.viewer()
        tracked = {r["anilist_id"] for r in db.q("SELECT anilist_id FROM anime")}
        for e in anilist.current_list(me["id"]):
            m = e["media"]
            if m["id"] in tracked:
                _lower_progress(m["id"], e.get("progress") or 0)
                db.x("UPDATE anime SET progress=? WHERE anilist_id=?", e.get("progress") or 0, m["id"])
            elif m["status"] in ("RELEASING", "NOT_YET_RELEASED"):
                shows.upsert_media(m, progress=e.get("progress") or 0)
                db.event("info", f"Imported {(m['title'] or {}).get('english') or m['title']['romaji']} from your AniList Watching list", m["id"])
        ids = [r["anilist_id"] for r in db.q("SELECT anilist_id FROM anime WHERE active=1")]
    if not ids:
        return
    upcoming, backlog = 0, bool(db.setting("backlog"))
    after = {r["anilist_id"]: r["skip_through"] for r in db.q("SELECT anilist_id, skip_through FROM anime")}
    for s in anilist.schedules(ids, after):
        a = db.one("SELECT skip_through, added_at FROM anime WHERE anilist_id=?", s["id"])
        if not a:
            continue
        with db.tx() as c:
            c.execute("UPDATE anime SET total_episodes=?, airing_status=? WHERE anilist_id=?", (s["episodes"], s["status"], s["id"]))
            for n in s["nodes"]:
                # New rows: already watched on AniList -> skipped; aired before you tracked the show ->
                # fetched only with the backlog setting on (its give-up clock starts at tracking time).
                skip = 0 < a["skip_through"] >= n["episode"] or (not backlog and n["airingAt"] < a["added_at"])
                c.execute("INSERT OR IGNORE INTO episode(anilist_id, number, airs_at, state) VALUES(?,?,?,?)",
                          (s["id"], n["episode"], n["airingAt"], "skipped" if skip else "scheduled"))
                c.execute("UPDATE episode SET airs_at=? WHERE anilist_id=? AND number=? AND state IN ('scheduled','searching')",
                          (n["airingAt"], s["id"], n["episode"]))
                upcoming += n["airingAt"] > time.time()
    db.event("info", f"Schedule synced · {len(ids)} shows, {upcoming} upcoming episodes")


def _lower_progress(mid: int, progress: int) -> None:
    """AniList is the source of truth: progress set back below what was skipped at tracking time means
    you want those episodes after all. They are searched again with a fresh give-up clock (as Retry does).
    Higher progress changes nothing here: anidash raises it itself as episodes download."""
    a = db.one("SELECT skip_through, added_at, title_en, title_romaji FROM anime WHERE anilist_id=?", mid)
    if not a or progress >= a["skip_through"]:
        return
    backlog = bool(db.setting("backlog"))  # off: episodes aired before tracking stay skipped, as at tracking time
    with db.tx() as c:
        c.execute("UPDATE anime SET skip_through=? WHERE anilist_id=?", (progress, mid))
        # a fresh give-up clock, but never one that starts before the episode airs
        n = c.execute("""UPDATE episode SET state='scheduled', search_from=MAX(?, airs_at) WHERE anilist_id=? AND state='skipped'
                         AND number > ? AND number <= ? AND (? OR airs_at >= ?)""",
                      (time.time(), mid, progress, a["skip_through"], backlog, a["added_at"])).rowcount
    if n:
        db.event("info", f"{a['title_en'] or a['title_romaji']}: AniList progress went back to {progress}; "
                         f"fetching {n} skipped episode{'s' if n != 1 else ''} again", mid)


# -- poll_releases ----------------------------------------------------------
def _prefs(mid: int):
    return db.q("SELECT rank, grp, resolution FROM preference WHERE anilist_id=? ORDER BY rank", mid)


_run_cache: dict[str, list] = {}


def _search(query: str) -> list:
    """Queries are per show (group + alias + resolution), not per episode: one request serves a
    whole backlog. The cache lives for one poll run."""
    if query not in _run_cache:
        _run_cache[query] = nyaa.search(query)
    return _run_cache[query]


def _titles(a) -> list[str]:
    return [t for t in (a["title_romaji"], a["title_en"]) if t]


def _candidates(a, number: int, prefs, min_version: int = 1, other_titles: set | None = None):
    """Best first. `other_titles` collects release titles that matched in everything but the show's name."""
    seen = {r["infohash"] for r in db.q("SELECT infohash FROM skipped WHERE anilist_id=? AND number=?", a["anilist_id"], number)}
    out = []
    for pr in prefs:
        for it in (it for q in nyaa.queries(a["search_alias"]) for it in _search(f"{pr['grp']} {q} {pr['resolution']}p")):
            if it.infohash in seen:
                continue
            seen.add(it.infohash)
            p = parse(it.title)
            if not p or p.episode_end is not None:  # batches and double episodes are skipped for weekly
                continue
            if p.episode - a["episode_offset"] != number or p.version < min_version:
                continue
            for r in prefs:
                if p.group.lower() == r["grp"].lower() and p.resolution == r["resolution"]:
                    ok = ((it.trusted or not a["trusted_only"]) and 50e6 <= it.size <= 3e9
                          and (p.ext is None or p.ext in (".mkv", ".mp4")))
                    fit = match_title(p, a["search_alias"], _titles(a)) if ok else None  # 0: this show, 1: could be
                    if fit is not None:
                        out.append((fit, r["rank"], -p.version, -it.seeders, it, p))
                    elif ok and other_titles is not None:
                        other_titles.add(p.title)
                    break
    out.sort(key=lambda c: c[:4])
    return [c[1:] for c in out]


def _disk_ok(size: int) -> bool:
    """Room for this one on top of what is already queued (it doesn't show as used until it's downloaded)."""
    queued = db.one("SELECT COALESCE(SUM(size_bytes),0) n FROM episode WHERE state IN ('queued','downloading')")["n"]
    return shutil.disk_usage(storage.existing(files.library_root())).free > queued + size * 1.2 + 1e9


# -- library health ------------------------------------------------------------
LIBRARY: dict = {"problem": None, "cleaned": False, "moved": False}  # moved: there, but on other storage than chosen


def check_library() -> str | None:
    """Is the library where it was chosen? An unplugged drive or unmounted share pauses downloads
    (instead of creating an empty Anime folder on the system disk); they resume by themselves once it's back."""
    root = files.library_root()
    info = storage.classify(root)
    fp, now_fp = db.setting("library_fp"), storage.fingerprint(info)
    had_files = db.one("SELECT 1 FROM episode WHERE file_path IS NOT NULL")
    problem, moved = None, False
    if not info["exists"] and (fp and fp != now_fp or not fp and had_files):
        problem = f"The library folder {root} is not available (drive unplugged or network share not mounted). Downloads are paused until it is back."
    elif fp and fp != now_fp:
        moved = True
        problem = (f"The library folder {root} is now on different storage ({fp['kind']} {fp['fs_type']} → {info['kind']} {info['fs_type']}). "
                   "Downloads are paused until you confirm that this is the right folder, or choose another one in Settings.")
    elif not info["writable"]:
        problem = f"anidash cannot write to the library folder {root}. Fix its permissions; downloads resume by themselves."
    else:
        try:
            root.mkdir(parents=True, exist_ok=True)
            if not fp:
                db.set_settings({"library_fp": now_fp})
        except OSError as e:  # e.g. a network mount whose connection dropped: still mounted, but every access fails
            problem = f"The library folder {root} is not available ({e.strerror or e}). Downloads are paused until it is back."
    if problem != LIBRARY["problem"]:
        db.event("error" if problem else "info", problem or "Library folder is available again; downloads resume")
        LIBRARY["problem"] = problem
    LIBRARY["moved"] = moved
    engine.hold(bool(problem))  # running torrents too: they'd write to the system disk in the drive's place
    if not problem and not LIBRARY["cleaned"]:
        LIBRARY["cleaned"] = True
        _clean_incoming()
    return problem


def _clean_incoming() -> None:
    """Once per start and after an engine change: torrents of ours that no episode waits for (the show was removed,
    or they are left from before a change) are dropped, and staging folders nothing uses go to the trash."""
    base = files.library_root() / files.INCOMING
    live = {r["infohash"].lower() for r in db.q("""SELECT infohash FROM episode WHERE infohash IS NOT NULL
                                                AND (state IN ('queued','downloading') OR replacing=1)""")}
    try:
        eng = engine.get()
        stray = [t.hash for t in eng.torrents() if t.hash not in live and Path(t.save_path).parent.name == files.INCOMING]
        if stray:
            eng.remove(stray)
            log.info("dropped %d torrents no episode is waiting for", len(stray))
    except Exception as e:  # not reachable now: they'd only waste bandwidth
        log.warning("could not look for leftover torrents: %s", e)
    waiting = [r["src"] for r in db.q("SELECT src FROM pending_op")]
    for d in base.iterdir() if base.is_dir() else []:
        if d.name.lower() not in live and not any(w == str(d) or w.startswith(str(d) + os.sep) for w in waiting):
            file_op("trash", d)


# -- file operations that can wait for a file in use ---------------------------
def _run_op(kind: str, src: str, dst: str | None) -> None:
    if kind == "move":
        files.move(Path(src), Path(dst))
    else:
        files.trash(Path(src))


def _nested(a: str, b: str) -> bool:
    """Is one of these paths inside the other? (a show's folder waiting for the trash, a new episode for that folder)"""
    return a.startswith(b.rstrip(os.sep) + os.sep) or b.startswith(a.rstrip(os.sep) + os.sep)


def file_op(kind: str, src, dst=None, mid=None, n=None, attempts: int = 1) -> bool:
    """Move or trash now; if the file is in use (a player has it open on Windows), queue it in pending_op
    and retry on every poll, in order. Never fails the episode. Returns True if done now."""
    src, dst = str(src), (str(dst) if dst else None)
    keys = [k for k in (src, dst) if k]
    marks = ",".join("?" * len(keys))
    waiting = db.one(f"SELECT 1 FROM pending_op WHERE src IN ({marks}) OR dst IN ({marks})", *keys, *keys) or any(
        _nested(k, r["src"]) for k in keys for r in db.q("SELECT src FROM pending_op"))
    err = "waiting for an earlier operation on this file"
    for i in range(0 if waiting else attempts):  # an earlier op on the same file goes first
        try:
            _run_op(kind, src, dst)
            return True
        except files.Locked as e:
            err = str(e)
            if i + 1 < attempts:
                time.sleep(0.25)
        except FileNotFoundError:
            raise
        except OSError as e:  # full disk, no permission: the download is complete, so keep it and try again later
            if kind != "move":
                raise
            err = f"{type(e).__name__}: {e}"
            db.x("INSERT INTO pending_op(kind, src, dst, anilist_id, number, created, last_error) VALUES(?,?,?,?,?,?,?)",
                 kind, src, dst, mid, n, time.time(), err)
            db.event("error", f"Could not move {Path(src).name} into the library ({err}); trying again every minute", mid, n)
            return False
    db.x("INSERT INTO pending_op(kind, src, dst, anilist_id, number, created, last_error) VALUES(?,?,?,?,?,?,?)",
         kind, src, dst, mid, n, time.time(), err)
    db.event("warn", f"Waiting: {Path(src).name} is in use; {'moving' if kind == 'move' else 'trashing'} it once it is free", mid, n)
    return False


def run_pending() -> None:
    blocked: set[str] = set()
    for op in db.q("SELECT * FROM pending_op ORDER BY id"):
        keys = {op["src"], op["dst"]} - {None}
        if keys & blocked or any(_nested(k, b) for k in keys for b in blocked):
            blocked |= keys
            continue
        try:
            _run_op(op["kind"], op["src"], op["dst"])
        except FileNotFoundError:
            pass  # gone meanwhile (moved or deleted by the user): nothing left to do
        except Exception as e:  # Locked, or anything else: keep it, retry next poll, keep later ops on it waiting
            blocked |= keys
            db.x("UPDATE pending_op SET tries=tries+1, last_error=? WHERE id=?", f"{type(e).__name__}: {e}", op["id"])
            continue
        db.x("DELETE FROM pending_op WHERE id=?", op["id"])
        db.event("info", f"{Path(op['src']).name}: {'moved into the library' if op['kind'] == 'move' else 'moved to the trash'}",
                 op["anilist_id"], op["number"])


@job
def poll_releases() -> None:
    if check_library():
        return
    _run_cache.clear()
    now = time.time()
    fb_h, give_up = float(db.setting("fallback_hours")), float(db.setting("give_up_days"))
    rows = db.q("""SELECT e.number, e.airs_at, e.state, e.search_from, a.* FROM episode e JOIN anime a USING(anilist_id)
                   WHERE a.active=1 AND e.state IN ('scheduled','searching') AND e.airs_at + 1800 <= ?
                   ORDER BY e.airs_at""", now)
    for r in rows:
        mid, n, title = r["anilist_id"], r["number"], r["title_en"] or r["title_romaji"]
        prefs = _prefs(mid)
        if not prefs:  # nothing to search for yet: not a failure, however long it takes to pick a group
            continue
        late = now > max(r["search_from"] or 0, r["airs_at"], r["added_at"] if not r["search_from"] else 0) + give_up * DAY
        others: set[str] = set()
        try:
            # searched once more before giving up: the PC may have been off, or Nyaa blocked, all that time
            if not _poll_one(r, now, prefs, 0 if late else fb_h, title, others) and late:
                hint = f" (seen under another title: {', '.join(sorted(others)[:3])}; if that is this show, use it as the search alias)" if others else ""
                db.x("UPDATE episode SET state='failed' WHERE anilist_id=? AND number=? AND state='searching'", mid, n)
                db.event("error", f"{title} – {n:02d}: no matching release after {give_up:g} days{hint}", mid, n)
        except nyaa.NyaaBusy:
            raise  # every later query would fail too
        except Exception as e:  # one bad show must not stop the others
            log.exception("poll failed for %s %s", title, n)
            db.event("error", f"{title} – {n:02d}: {type(e).__name__}: {e}", mid, n)
    _check_stalled(fb_h)
    _check_revisions()


def _poll_one(r, now: float, prefs, fb_h: float, title: str, others: set | None = None) -> bool:
    """Queue the best release. False if there is none yet."""
    mid, n = r["anilist_id"], r["number"]
    allowed = prefs if (r["search_from"] or now >= r["airs_at"] + fb_h * HOUR) else prefs[:1]
    if r["state"] == "scheduled":
        db.x("UPDATE episode SET state='searching' WHERE anilist_id=? AND number=? AND state='scheduled'", mid, n)
    cands = _candidates(r, n, allowed, other_titles=others)
    if not cands:
        return False
    rank, _, _, it, p = cands[0]
    if not _disk_ok(it.size):
        db.event("error", f"{title} – {n:02d}: disk nearly full, skipped", mid, n)
        return True
    files.show_dir(r["display_title"])  # confinement check for the final name
    with _locks["watch_downloads"]:  # a poll takes minutes: the show may have been removed, or the episode changed, since
        if not db.one("SELECT 1 FROM episode WHERE anilist_id=? AND number=? AND state='searching'", mid, n):
            return True
        engine.get().add(it.infohash, it.title, str(files.incoming(it.infohash)), mid)
        db.x("""UPDATE episode SET state='queued', chosen_group=?, version=?, infohash=?, torrent_name=?, size_bytes=?, queued_at=?,
                stalled_min=0, last_progress=NULL WHERE anilist_id=? AND number=?""",
             p.group, p.version, it.infohash, it.title, it.size, time.time(), mid, n)
    note = f" · fell back to preference {rank}" if rank > 1 else ""
    db.event("warn" if rank > 1 else "info", f"{title} – {n:02d}: queued {p.group} {p.resolution}p{note}", mid, n)
    return True


def _check_stalled(fb_h: float) -> None:
    """A release that hasn't moved for the fallback time (6 h at least, counted while anidash runs) gives way to another
    one, if there is one: with no seeders it would block its episode for good. The only release is kept."""
    limit = int(max(6, fb_h) * 60)
    for r in db.q("""SELECT e.number, e.infohash, a.* FROM episode e JOIN anime a USING(anilist_id)
                     WHERE e.state IN ('queued','downloading') AND e.replacing=0 AND e.stalled_min >= ?""", limit):
        mid, n = r["anilist_id"], r["number"]
        try:
            if any(c[3].infohash != r["infohash"] and c[3].seeders > 0 for c in _candidates(r, n, _prefs(mid))):
                cancel_episode(mid, n, f"no progress for {limit // 60} h, dropped")
            else:
                db.x("UPDATE episode SET stalled_min=0 WHERE anilist_id=? AND number=?", mid, n)  # look again after as long
        except nyaa.NyaaBusy:
            raise
        except Exception as e:
            _row_failed("poll_releases", r, e)


def _check_revisions() -> None:
    """A v2 for a done episode (within 3 days) replaces v1 silently and restarts the 30-day clock."""
    rows = db.q("""SELECT e.number, e.version, e.chosen_group, e.infohash, e.file_path, a.* FROM episode e JOIN anime a USING(anilist_id)
                   WHERE e.state='done' AND e.replacing=0 AND e.downloaded_at > ?""", time.time() - 3 * DAY)
    for r in rows:
        prefs = [p for p in _prefs(r["anilist_id"]) if p["grp"].lower() == (r["chosen_group"] or "").lower()]
        if not prefs:
            continue
        cands = _candidates(r, r["number"], prefs, min_version=(r["version"] or 1) + 1)
        if not cands:
            continue
        _, _, _, it, p = cands[0]
        if not _disk_ok(it.size):
            continue
        with _locks["watch_downloads"]:
            if not db.one("SELECT 1 FROM episode WHERE anilist_id=? AND number=? AND state='done' AND replacing=0", r["anilist_id"], r["number"]):
                continue
            engine.get().add(it.infohash, it.title, str(files.incoming(it.infohash)), r["anilist_id"])
            db.x("""UPDATE episode SET replacing=1, old_hash=infohash, old_path=file_path, infohash=?, torrent_name=?, version=?,
                    replace_started=? WHERE anilist_id=? AND number=?""", it.infohash, it.title, p.version, time.time(),
                 r["anilist_id"], r["number"])
        db.event("info", f"{r['title_en'] or r['title_romaji']} – {r['number']:02d}: v{p.version} found, replacing", r["anilist_id"], r["number"])


# -- watch_downloads --------------------------------------------------------
def _sync_progress(mid: int, n: int, title: str, why: str = "downloaded") -> int | None:
    """Push progress n (AniList keeps the higher of its value and n), which covers every earlier episode too.
    A failure leaves anilist_synced=0 for retry_sync."""
    try:
        p = anilist.push_progress(mid, n)
        db.x("UPDATE episode SET anilist_synced=1 WHERE anilist_id=? AND number<=?", mid, n)
        db.x("UPDATE anime SET progress=? WHERE anilist_id=?", p, mid)
        db.event("info", f"{title} – {n:02d} {why} · AniList progress → {p}", mid, n)
        return p
    except anilist.NotFound:  # the entry is gone from AniList: nothing to retry
        db.x("UPDATE episode SET anilist_synced=1 WHERE anilist_id=? AND number<=?", mid, n)
        db.event("warn", f"{title} – {n:02d} {why} · this show no longer exists on AniList, progress not sent", mid, n)
        return None
    except (anilist.AniListError, anilist.AuthError) as e:
        if isinstance(e, (anilist.Unavailable, anilist.AuthError)) and why == RETRY:
            raise  # every other push would fail too, and the log already says this one is queued
        db.event("warn", f"{title} – {n:02d} {why} · AniList update queued ({e})", mid, n)
        return None


RETRY = "retried"


def mark_watched(mid: int, n: int, why: str = "watched") -> int | None:
    """Play (with progress_sync=play) and the Library's Mark watched: owe AniList this episode, then push it."""
    r = db.one("SELECT title_en, title_romaji FROM anime WHERE anilist_id=?", mid)
    if not r:
        return None
    db.x("UPDATE episode SET anilist_synced=0 WHERE anilist_id=? AND number=?", mid, n)
    return _sync_progress(mid, n, r["title_en"] or r["title_romaji"], why)


@job
def watch_downloads() -> None:
    if check_library():
        return
    run_pending()
    rows = db.q("""SELECT e.*, a.display_title, a.total_episodes, a.title_en, a.title_romaji FROM episode e JOIN anime a USING(anilist_id)
                   WHERE e.infohash IS NOT NULL AND (e.state IN ('queued','downloading') OR e.replacing=1)""")
    if not rows:
        return
    eng = engine.get()
    infos = {t.hash: t for t in eng.torrents()}
    now = time.time()
    for r in rows:
        try:
            _watch_one(r, infos.get(r["infohash"]), eng, now)
        except Exception as e:
            _row_failed("watch_downloads", r, e)
        else:
            _row_errors.pop(("watch_downloads", r["anilist_id"], r["number"]), None)


def _discard(r, t, eng, why: str) -> None:
    """This torrent is no use: never pick it again, and trash what it left."""
    mid, n = r["anilist_id"], r["number"]
    if r["replacing"]:
        return _abort_replacement(r, t, why)
    eng.remove(r["infohash"])
    with db.tx() as c:
        c.execute("INSERT OR IGNORE INTO skipped VALUES(?,?,?)", (mid, n, r["infohash"]))
        c.execute("UPDATE episode SET state='searching', infohash=NULL WHERE anilist_id=? AND number=?", (mid, n))
    _trash_staging(r["infohash"], mid, n)
    db.event("error", f"{r['title_en'] or r['title_romaji']} – {n:02d}: {why}; trying another release", mid, n)


def _trash_staging(infohash: str, mid=None, n=None) -> None:
    for root in files.library_roots():
        d = root / files.INCOMING / infohash.lower()
        try:
            if d.exists():
                file_op("trash", d, mid=mid, n=n, attempts=8)
        except Exception as e:
            log.warning("could not trash %s: %s", d, e)


def _single_video(fl) -> bool:
    return len(fl) == 1 and files.is_video(fl[0].name)


def _watch_one(r, t, eng, now: float) -> None:
    mid, n, title = r["anilist_id"], r["number"], r["title_en"] or r["title_romaji"]
    complete = t is not None and t.progress >= 1 and t.amount_left <= 0
    if r["replacing"] and not complete and (t is None and now - (r["replace_started"] or now) > 10 * MIN
                                            or now - (r["replace_started"] or now) > DAY):
        _abort_replacement(r, t)
        return
    if t is None:
        if now - (r["queued_at"] or now) > 10 * MIN and not r["replacing"]:
            db.x("UPDATE episode SET state='searching', infohash=NULL WHERE anilist_id=? AND number=?", mid, n)
            db.event("warn", f"{title} – {n:02d}: torrent vanished from the download engine, searching again", mid, n)
        return
    if not complete:
        if t.files and not _single_video(t.files):  # known as soon as the metadata is here: don't download it all first
            _discard(r, t, eng, "the torrent is not a single .mkv/.mp4")
            return
        if r["state"] == "queued" and t.progress > 0:
            db.x("UPDATE episode SET state='downloading' WHERE anilist_id=? AND number=?", mid, n)
        moving = r["last_progress"] is None or t.progress != r["last_progress"]
        # paused by hand, by the VPN kill switch or by the engine's queue isn't the release's fault
        waits = t.state in ("stoppedDL", "pausedDL", "queuedDL", "checkingDL", "checkingResumeData", "error", "missingFiles")
        if moving or not (waits or getattr(eng, "blocked", None)):
            db.x("UPDATE episode SET stalled_min=?, last_progress=? WHERE anilist_id=? AND number=?",
                 0 if moving else r["stalled_min"] + 1, t.progress, mid, n)
        return
    fl = t.files or eng.files(t.hash)
    if not _single_video(fl):
        _discard(r, t, eng, "the torrent was not a single .mkv/.mp4")
        return
    src = files.confine(Path(t.save_path) / fl[0].name)
    final = files.show_dir(r["display_title"]) / files.episode_name(r["display_title"], n, r["total_episodes"], src.suffix)
    try:  # don't seed: the engine writes out and lets go of the file, drops the torrent; then the move
        if not eng.finalize(t.hash):
            return  # still writing: next tick (the torrent stays stopped)
    except Exception as e:
        log.warning("could not remove finished torrent %s: %s", t.hash, e)
    for _ in range(40):  # an engine may still be writing it out: don't move a short file
        if src.exists() and src.stat().st_size >= fl[0].size:
            break
        time.sleep(0.25)
    if not src.exists():  # e.g. an antivirus took it: before v1 is touched
        _discard(r, t, eng, "the finished file is missing from the download folder")
        return
    if r["replacing"]:
        if r["old_hash"]:
            with contextlib.suppress(Exception):
                eng.remove(r["old_hash"])
        if r["old_path"]:
            file_op("trash", r["old_path"], mid=mid, n=n)
    # the engine may hold the file for a moment after removal; queued (not failed) if it stays in use
    file_op("move", src, final, mid, n, attempts=8)
    if src.parent.parent.name == files.INCOMING:
        with contextlib.suppress(OSError):  # the staging folder is empty now (rmdir refuses otherwise)
            src.parent.rmdir()
    ret = float(db.setting("retention_days"))
    db.x("""UPDATE episode SET state='done', file_path=?, size_bytes=?, downloaded_at=?, delete_after=?, replacing=0,
            old_hash=NULL, old_path=NULL, replace_started=NULL WHERE anilist_id=? AND number=?""", str(final), fl[0].size, now, now + ret * DAY, mid, n)
    if r["replacing"]:
        db.event("info", f"{title} – {n:02d}: replaced with v{r['version']}, deletes in {ret:g} d", mid, n)
    elif db.setting("progress_sync") == "download":
        _sync_progress(mid, n, title)
    else:  # pushed when you play it (or never): nothing owed yet
        db.x("UPDATE episode SET anilist_synced=1 WHERE anilist_id=? AND number=?", mid, n)
        db.event("info", f"{title} – {n:02d} downloaded", mid, n)


def _abort_replacement(r, t, why: str = "it stalled", skip: bool = True) -> None:
    """The v2 vanished from the engine, never finished or is unusable: keep v1, and never try that v2 again."""
    mid, n = r["anilist_id"], r["number"]
    if t is not None:
        try:
            engine.get().remove(t.hash)
        except Exception as e:
            log.warning("could not remove stalled replacement %s: %s", t.hash, e)
    with db.tx() as c:
        if skip:
            c.execute("INSERT OR IGNORE INTO skipped VALUES(?,?,?)", (mid, n, r["infohash"]))
        c.execute("""UPDATE episode SET replacing=0, infohash=old_hash, file_path=COALESCE(old_path, file_path), old_hash=NULL,
                     old_path=NULL, replace_started=NULL, version=COALESCE(version, 2) - 1 WHERE anilist_id=? AND number=?""", (mid, n))
    _trash_staging(r["infohash"], mid, n)
    db.event("warn", f"{r['title_en'] or r['title_romaji']} – {n:02d}: replacement release dropped ({why}), keeping the current file", mid, n)


def drop_downloads(why: str) -> int:
    """Before the library folder or the engine changes: what is still downloading there is taken out and searched
    again, so nothing is left running in the old place. Returns how many."""
    with _locks["watch_downloads"]:
        rows = db.q("""SELECT e.*, a.title_en, a.title_romaji FROM episode e JOIN anime a USING(anilist_id)
                       WHERE e.infohash IS NOT NULL AND (e.state IN ('queued','downloading') OR e.replacing=1)""")
        if not rows:
            return 0
        try:
            engine.get().remove([r["infohash"] for r in rows])
        except Exception as e:  # the old engine is gone or unreachable: _clean_incoming gets them when it is back
            log.warning("could not remove torrents: %s", e)
        for r in rows:
            if r["replacing"]:
                _abort_replacement(r, None, why, skip=False)
                continue
            _trash_staging(r["infohash"], r["anilist_id"], r["number"])
            db.x("UPDATE episode SET state='searching', infohash=NULL, queued_at=NULL, search_from=? WHERE anilist_id=? AND number=?",
                 time.time(), r["anilist_id"], r["number"])
    db.event("info", f"{len(rows)} unfinished download{'s' if len(rows) != 1 else ''} start{'s' if len(rows) == 1 else ''} over: {why}")
    return len(rows)


# -- retry_sync / purge -----------------------------------------------------
@job
def retry_sync() -> None:
    """One push per show, the newest episode owed: it covers the earlier ones."""
    for r in db.q("""SELECT e.anilist_id, MAX(e.number) number, a.title_en, a.title_romaji FROM episode e JOIN anime a USING(anilist_id)
                     WHERE e.state='done' AND e.anilist_synced=0 GROUP BY e.anilist_id"""):
        try:
            _sync_progress(r["anilist_id"], r["number"], r["title_en"] or r["title_romaji"], RETRY)
        except (anilist.Unavailable, anilist.AuthError) as e:
            log.warning("AniList retry stopped: %s", e)
            return


@job
def purge() -> None:
    if check_library():
        return
    emptied = files.empty_managed_trash(int(db.setting("managed_trash_days")))
    if emptied:
        db.event("info", f"Emptied {emptied} day{'s' if emptied > 1 else ''} of anidash's trash folder ({files.TRASH})")
    rows = db.q("""SELECT e.*, a.title_en, a.title_romaji FROM episode e JOIN anime a USING(anilist_id)
                   WHERE e.state='done' AND e.replacing=0 AND e.delete_after < ?""", time.time())
    names = []
    for r in rows:
        try:
            path = files.locate(r["file_path"]) if r["file_path"] else None
            if path:
                file_op("trash", path, mid=r["anilist_id"], n=r["number"])  # waits if a player has it open
        except files.Unavailable:
            continue  # it is on a drive that isn't there: next time
        except Exception as e:
            _row_failed("purge", r, e)
            continue
        db.x("UPDATE episode SET state='deleted', file_path=NULL WHERE anilist_id=? AND number=?", r["anilist_id"], r["number"])
        names.append(f"{r['title_en'] or r['title_romaji']} – {r['number']:02d}")
    if names:
        db.event("info", f"Purged {len(names)} file{'s' if len(names) > 1 else ''} to Trash ({', '.join(names[:6])}{'…' if len(names) > 6 else ''})")


# -- manual retry -----------------------------------------------------------
def retry_episode(mid: int, n: int) -> bool:
    """Restart the give-up clock and allow every ranked preference immediately. False if it isn't waiting for a release."""
    return db.x("""UPDATE episode SET state='searching', infohash=NULL, search_from=?
            WHERE anilist_id=? AND number=? AND state IN ('failed','searching','scheduled')""", time.time(), mid, n).rowcount > 0


def remove_show(mid: int) -> list[str]:
    """Stop tracking: its torrents go, its episodes and folders go to the trash. A folder another show uses too stays,
    minus this show's own files. Returns the folders where something couldn't be trashed."""
    kept: set[str] = set()
    with _locks["watch_downloads"]:  # a download finishing right now would put a file back
        a = db.one("SELECT * FROM anime WHERE anilist_id=?", mid)
        eps = db.q("SELECT number, infohash, file_path, old_path FROM episode WHERE anilist_id=?", mid)
        hashes = [r["infohash"] for r in eps if r["infohash"]]
        try:
            engine.get().remove(hashes)
        except Exception as e:
            db.event("warn", f"Could not remove torrents for {a['title_en'] or a['title_romaji']}: {e}", mid)
        for r in db.q("SELECT infohash FROM episode WHERE anilist_id=? AND (state IN ('queued','downloading') OR replacing=1)", mid):
            _trash_staging(r["infohash"] or "", mid)
        paths = []
        for r in eps:
            for f in {r["file_path"], r["old_path"]} - {None}:
                try:
                    paths += [p for p in [files.locate(f)] if p]
                except (files.PathError, files.Unavailable):
                    kept.add(str(Path(f).parent))
        others = {files.show_dir(r["display_title"]) for r in db.q("SELECT display_title FROM anime WHERE anilist_id != ?", mid)}
        others |= {Path(r["file_path"]).parent for r in db.q("SELECT file_path FROM episode WHERE anilist_id != ? AND file_path IS NOT NULL", mid)}
        shared = {str(p).casefold() for p in others}
        folders = {files.show_dir(a["display_title"]), *(p.parent for p in paths)}  # the title may have changed since
        folders = {d for d in folders if str(d).casefold() not in shared and d not in files.library_roots()}
        for target in [*folders, *(p for p in paths if p.parent not in folders)]:
            try:
                if target.exists():
                    file_op("trash", target, mid=mid)  # waits if a player has an episode open
            except Exception as e:
                log.warning("could not trash %s: %s", target, e)
                kept.add(str(target if target in folders else target.parent))
        db.x("DELETE FROM anime WHERE anilist_id=?", mid)
    return sorted(kept)


def cancel_episode(mid: int, n: int, why: str = "cancelled") -> bool:
    """Drop the chosen release for good (it is skipped from now on), trash any partial file and search again
    with every ranked preference. Returns False if the episode is not queued or downloading."""
    with _locks["watch_downloads"]:  # don't race a download that is completing right now
        r = db.one("""SELECT e.infohash, e.state, e.replacing, e.torrent_name, a.title_en, a.title_romaji
                     FROM episode e JOIN anime a USING(anilist_id) WHERE e.anilist_id=? AND e.number=?""", mid, n)
        if not r or r["state"] not in ("queued", "downloading") or r["replacing"] or not r["infohash"]:
            return False
        h, eng = r["infohash"], engine.get()
        t = next((t for t in eng.torrents() if t.hash == h.lower()), None)
        partial = [Path(t.save_path) / f.name for f in (t.files or eng.files(h))] if t else []
        eng.remove(h)
        with db.tx() as x:
            x.execute("INSERT OR IGNORE INTO skipped VALUES(?,?,?)", (mid, n, h))
            x.execute("""UPDATE episode SET state='searching', infohash=NULL, chosen_group=NULL, version=NULL, torrent_name=NULL,
                         size_bytes=NULL, queued_at=NULL, search_from=? WHERE anilist_id=? AND number=?""", (time.time(), mid, n))
    for p in partial:
        for f in (p, p.with_name(p.name + ".!qB")):  # qBit's incomplete-file suffix, if enabled
            try:
                if f.exists():
                    file_op("trash", f, mid=mid, n=n, attempts=8)
            except Exception as e:
                log.warning("could not trash partial file %s: %s", f, e)
        if p.parent.name == h.lower():
            with contextlib.suppress(OSError):  # its staging folder, now empty
                p.parent.rmdir()
    db.event("warn", f"{r['title_en'] or r['title_romaji']} – {n:02d}: {why} {r['torrent_name']}, searching for another release", mid, n)
    return True


@job
def check_updates() -> None:
    """Daily tick; updates.check() itself only asks GitHub once a month (or never, if turned off)."""
    from . import updates
    before = (db.setting("update_latest") or {}).get("version")
    info = updates.check()
    if info and info["version"] != before and updates.available():
        db.event("info", f"anidash {info['version']} is available ({info['url']})")


JOBS = {"sync_schedule": sync_schedule, "poll_releases": poll_releases, "watch_downloads": watch_downloads,
        "retry_sync": retry_sync, "purge": purge, "check_updates": check_updates}


def last_run(name: str) -> float:
    return LAST.get(name) or float(db.setting(f"job_last_{name}") or 0)


def stamp(ts: float | None) -> str:
    return datetime.fromtimestamp(ts).strftime("%H:%M") if ts else "—"
