"""FastAPI app: JSON API for the dashboard + the static dashboard. Bound to 127.0.0.1 only.

configure(port, token) must be called before the app starts serving."""
import hmac
import json
import logging
import secrets
import shutil
import threading
import time
from contextlib import asynccontextmanager, suppress
from datetime import datetime
from pathlib import Path

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import (
    APP,
    __version__,
    anilist,
    autostart,
    db,
    engine,
    files,
    jobs,
    nyaa,
    paths,
    player,
    qbit,
    qbit_setup,
    scheduler,
    shows,
    storage,
    ui,
    updates,
    vault,
)
from .parser import parse

log = logging.getLogger("anidash")
TOKEN = ""
PORT = 0
ALLOWED_ORIGINS: set[str] = set()
ALLOWED_HOSTS = {"127.0.0.1", "localhost"}
_account_cache: dict = {}  # user, score_format, next: when to ask AniList again
_account_lock = threading.Lock()
STATE = {"v1_conflict": False, "no_webview": False}  # no_webview: the window process fell back to the browser


def configure(port: int, token: str) -> None:
    global TOKEN, PORT, ALLOWED_ORIGINS
    TOKEN, PORT = token, port
    ALLOWED_ORIGINS = {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}


@asynccontextmanager
async def lifespan(app):
    db.init()
    scheduler.start()
    db.event("info", f"anidash {__version__} started")
    yield
    scheduler.stop()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


@app.exception_handler(vault.Locked)
async def wallet_locked(request: Request, e: vault.Locked):
    return JSONResponse({"detail": str(e)}, 503)


@app.middleware("http")
async def guard(request: Request, call_next):
    if request.headers.get("host", "").rsplit(":", 1)[0] not in ALLOWED_HOSTS:  # DNS-rebinding guard
        return JSONResponse({"detail": "bad host"}, 403)
    # other websites can't read answers, but a GET they trigger still runs (AniList requests, a look at any path)
    if request.url.path.startswith("/api/") and request.headers.get("sec-fetch-site", "none") not in ("same-origin", "none"):
        return JSONResponse({"detail": "cross-site request"}, 403)
    if request.url.path.startswith("/api/") and request.method not in ("GET", "HEAD"):
        if not TOKEN or not hmac.compare_digest(request.headers.get("x-anidash-token", "").encode(), TOKEN.encode()):
            return JSONResponse({"detail": "missing or bad token"}, 403)
        origin = request.headers.get("origin")
        if origin and origin not in ALLOWED_ORIGINS:
            return JSONResponse({"detail": "bad origin"}, 403)
    resp = await call_next(request)
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["X-Frame-Options"] = "DENY"  # no other page may put the dashboard's buttons under its own
    return resp


def ms(t):
    return int(t * 1000) if t else None


def _bg(fn, *a):
    threading.Thread(target=fn, args=a, daemon=True).start()


def current_season(now: datetime | None = None) -> tuple[str, int]:
    now = now or datetime.now()
    return ("WINTER", "WINTER", "SPRING", "SPRING", "SPRING", "SUMMER", "SUMMER", "SUMMER", "FALL", "FALL", "FALL",
            "WINTER")[now.month - 1], now.year + (1 if now.month == 12 else 0)


# -- app / window -----------------------------------------------------------
@app.get("/api/health")
def health():
    return {"app": APP, "version": __version__, "setup_done": bool(db.setting("setup_done")),
            "v1_conflict": STATE["v1_conflict"], "paused": scheduler.paused.is_set(),
            "no_webview": STATE["no_webview"] and not db.setting("webview_notice_dismissed"),
            "library_problem": jobs.LIBRARY["problem"], "library_moved": jobs.LIBRARY["moved"], "update": updates.available()}


@app.post("/api/ui/show")
def ui_show():
    ui.open_window()
    return {"ok": True}


@app.post("/api/ui/no-webview")
def ui_no_webview():
    STATE["no_webview"] = True
    return {"ok": True}


@app.post("/api/ui/no-webview/dismiss")
def ui_no_webview_dismiss():
    db.set_settings({"webview_notice_dismissed": True})  # one-time: never shown again
    return {"ok": True}


@app.get("/api/ui/seq")
def ui_seq():
    return {"seq": ui.raise_seq()}


@app.post("/api/app/quit")
def app_quit():
    _bg(ui.request_quit)
    return {"ok": True}


@app.post("/api/app/pause")
def app_pause(body: dict):
    (scheduler.paused.set if body.get("paused") else scheduler.paused.clear)()
    db.event("info", "Automation paused" if scheduler.paused.is_set() else "Automation resumed")
    return {"paused": scheduler.paused.is_set()}


# -- tracked shows ----------------------------------------------------------
_torrents_at = (0.0, {})  # (good until, snapshot)
_torrents_lock = threading.Lock()


def _torrents() -> dict:
    """The engine's torrents by hash, shared by the panels that refresh together. An engine that doesn't answer (a
    hung qBittorrent takes a minute to time out) is left alone for a minute, so the dashboard keeps updating."""
    global _torrents_at
    with _torrents_lock:
        if time.monotonic() < _torrents_at[0]:
            return _torrents_at[1]
        try:
            _torrents_at = (time.monotonic() + 1, {t.hash: t for t in engine.get().torrents()})
        except Exception as e:
            log.warning("download engine not answering: %s", e)
            _torrents_at = (time.monotonic() + 60, {})
        return _torrents_at[1]


def _forget_torrents() -> None:
    """The engine or its login changed: ask it again now."""
    global _torrents_at
    _torrents_at = (0.0, {})


def anime_view(a, now, prefs, eps, torrents) -> dict:
    mid = a["anilist_id"]
    aired = [e for e in eps if e["airs_at"] and e["airs_at"] <= now]
    nxt = next((e for e in eps if e["airs_at"] and e["airs_at"] > now), None)
    ref = nxt["airs_at"] if nxt else (aired[-1]["airs_at"] if aired else None)
    visible = []
    for e in eps:
        if e["state"] in ("deleted", "skipped") or not (e["airs_at"] and e["airs_at"] <= now or e["state"] != "scheduled"):
            continue
        t = torrents.get(e["infohash"] or "")
        visible.append({"number": e["number"], "state": "searching" if e["state"] == "scheduled" else e["state"],
                        "file_path": e["file_path"], "size_bytes": e["size_bytes"], "downloaded_at": ms(e["downloaded_at"]),
                        "delete_after": ms(e["delete_after"]), "progress": t.progress if t else 0, "qbit_state": t.state if t else None})
    return {"id": mid, "en": a["title_en"] or a["title_romaji"], "romaji": a["title_romaji"], "desc": a["description"],
            # the number, not a count: a long-running show's watched episodes have no rows
            "airs_at": ms(ref), "total": a["total_episodes"], "aired": max((e["number"] for e in aired), default=0), "skip_through": a["skip_through"],
            "progress": a["progress"],
            "next_ep": nxt["number"] if nxt else None, "next_at": ms(nxt["airs_at"]) if nxt else None,
            "alias": a["search_alias"], "display": a["display_title"], "offset": a["episode_offset"],
            "trusted": bool(a["trusted_only"]), "prefs": [{"group": p["grp"], "res": p["resolution"]} for p in prefs],
            "url": a["site_url"] or f"https://anilist.co/anime/{mid}",
            "probe": json.loads(a["probe_json"]) if a["probe_json"] else None, "episodes": visible}


def _by_show(rows) -> dict[int, list]:
    out: dict[int, list] = {}
    for r in rows:
        out.setdefault(r["anilist_id"], []).append(r)
    return out


@app.get("/api/anime")
def list_anime():
    now = time.time()
    prefs = _by_show(db.q("SELECT * FROM preference ORDER BY anilist_id, rank"))
    rows = db.q("SELECT * FROM episode ORDER BY anilist_id, number")
    torrents = _torrents() if any(e["state"] in ("downloading", "queued") for e in rows) else {}
    eps = _by_show(rows)
    return [anime_view(a, now, prefs.get(a["anilist_id"], []), eps.get(a["anilist_id"], []), torrents)
            for a in db.q("SELECT * FROM anime WHERE active=1 ORDER BY title_en COLLATE NOCASE")]


@app.post("/api/anime/{mid}")
def track(mid: int):
    try:
        shows.track(mid)
    except anilist.AuthError as e:
        raise HTTPException(401, str(e))
    except anilist.AniListError as e:
        raise HTTPException(502, str(e))
    _bg(jobs.sync_schedule, [mid])  # rate-limited AniList calls; don't hold the request open
    forget_list()  # its status is Watching now
    return {"ok": True}


class Pref(BaseModel):
    group: str = Field(min_length=1, max_length=60)
    res: int


class AnimePatch(BaseModel):
    alias: str = Field(min_length=1, max_length=200)
    display: str = Field(min_length=1, max_length=200)
    offset: int = Field(ge=-2000, le=2000)
    trusted: bool
    prefs: list[Pref] = Field(max_length=2)  # empty until a group is picked


@app.patch("/api/anime/{mid}")
def patch_anime(mid: int, body: AnimePatch):
    if not db.one("SELECT 1 FROM anime WHERE anilist_id=?", mid):
        raise HTTPException(404)
    if any(p.res not in (480, 720, 1080) for p in body.prefs):
        raise HTTPException(422, "resolution must be 480, 720 or 1080")
    display = files.sanitize(body.display)
    files.show_dir(display)  # validates confinement
    now = db.one("SELECT display_title FROM anime WHERE anilist_id=?", mid)["display_title"]
    other = shows.title_taken(display, mid) if display.casefold() != now.casefold() else None
    if other:
        raise HTTPException(409, f"{other} already uses the folder name “{display}”; two shows in one folder would overwrite each other")
    if not body.alias.strip():
        raise HTTPException(422, "The search alias can't be empty")
    with db.tx() as c:
        c.execute("UPDATE anime SET search_alias=?, display_title=?, episode_offset=?, trusted_only=? WHERE anilist_id=?",
                  (body.alias.strip(), display, body.offset, int(body.trusted), mid))
        c.execute("DELETE FROM preference WHERE anilist_id=?", (mid,))
        for rank, p in enumerate(body.prefs, 1):
            c.execute("INSERT INTO preference VALUES(?,?,?,?)", (mid, rank, p.group.strip(), p.res))
    return {"ok": True}


@app.post("/api/anime/{mid}/probe")
def probe(mid: int):
    a = db.one("SELECT search_alias, title_en, title_romaji, airing_status FROM anime WHERE anilist_id=?", mid)
    if not a:
        raise HTTPException(404)
    title = a["title_en"] or a["title_romaji"]
    try:
        items = [it for q in nyaa.queries(a["search_alias"]) for it in nyaa.search(q)]
    except nyaa.NyaaBusy as e:
        db.event("warn", f"Probe for {title} stopped: {e}", mid)
        raise HTTPException(503, str(e))
    found: dict[str, set] = {}
    for it in items:
        p = parse(it.title)
        if p and p.group and p.resolution in (480, 720, 1080):
            found.setdefault(p.group, set()).add(p.resolution)
    out = {g: sorted(r) for g, r in sorted(found.items(), key=lambda kv: -len(kv[1]))}
    shows.save_probe(mid, out)
    why = " (it hasn't started airing; probe again after episode 1)" if not out and a["airing_status"] == "NOT_YET_RELEASED" else ""
    db.event("info", f"Probe for {title} finished · {len(out)} group{'' if len(out) == 1 else 's'} found{why}", mid)
    return out


class Removal(BaseModel):
    status: str
    score: float | None = None


@app.delete("/api/anime/{mid}")
def remove(mid: int, body: Removal):
    a = db.one("SELECT * FROM anime WHERE anilist_id=?", mid)
    if not a:
        raise HTTPException(404)
    if body.status not in ("COMPLETED", "DROPPED", "PAUSED", "PLANNING"):
        raise HTTPException(422, "bad status")
    has_files = db.one("SELECT 1 FROM episode WHERE anilist_id=? AND file_path IS NOT NULL", mid)
    problem = jobs.check_library() if has_files else None
    if problem:  # its files can't be trashed now, and nothing would remember them afterwards
        raise HTTPException(409, f"{problem} Its episodes can only be removed when the folder is there.")
    try:  # AniList first; if it fails nothing is deleted. Someone is waiting: no minutes of retries
        anilist.save_entry(mid, status=body.status, score=body.score, patient=False)
    except (anilist.AniListError, anilist.AuthError) as e:
        raise HTTPException(502, str(e))
    kept = jobs.remove_show(mid)
    where = f"some files could not be moved to the Trash and are still in {', '.join(kept)}" if kept else "files moved to Trash"
    db.event("warn" if kept else "info", f"Removed {a['title_en'] or a['title_romaji']} · AniList → {body.status.title()}, {where}")
    forget_list()
    return {"ok": True, "kept": kept}


@app.post("/api/anime/{mid}/episodes/{n}/retry")
def retry(mid: int, n: int):
    if not jobs.retry_episode(mid, n):
        raise HTTPException(409, "This episode isn't waiting for a release any more")
    scheduler.run_now("poll_releases")
    return {"ok": True}


@app.post("/api/anime/{mid}/episodes/{n}/cancel")
def cancel(mid: int, n: int):
    try:
        ok = jobs.cancel_episode(mid, n)
    except Exception as e:
        raise HTTPException(502, f"Download engine: {type(e).__name__}: {e}")
    if not ok:
        raise HTTPException(409, "Episode is not queued or downloading")
    scheduler.run_now("poll_releases")
    return {"ok": True}


# -- Discover / My list ----------------------------------------------------
CACHE_TTL = 600
LIST_TTL = 3600  # My list changes only through AniList: Track/remove/Refresh drop it, and it is prefetched at start
_cache: dict[tuple, tuple[float, object]] = {}  # key -> (good until, answer)
_cache_lock = threading.Lock()
_flights: dict[tuple, threading.Lock] = {}  # one request per question, however many panels ask it at once
_cache_gen = 0  # bumped by forget_list: an answer asked for before that is not kept
MEDIA_FORMATS = ("TV", "TV_SHORT", "MOVIE", "SPECIAL", "OVA", "ONA", "MUSIC")
MEDIA_STATUSES = ("RELEASING", "FINISHED", "NOT_YET_RELEASED", "CANCELLED", "HIATUS")


def _cached(key: tuple, fn, ttl: int = CACHE_TTL):
    """AniList is rate-limited (shared with the background jobs): the same query within `ttl` is answered locally."""
    def hit():
        c = _cache.get(key)
        return c if c and c[0] > time.time() else None
    with _cache_lock:
        if c := hit():
            return c[1]
        flight = _flights.setdefault(key, threading.Lock())
    with flight:
        with _cache_lock:
            if c := hit():  # someone else just asked
                return c[1]
            gen = _cache_gen
        try:
            answer = fn()
        except anilist.AuthError as e:
            raise HTTPException(401, str(e))
        except anilist.AniListError as e:
            log.warning("%s: %s", key[0], e)
            raise HTTPException(502, str(e))
        finally:
            with _cache_lock:
                _flights.pop(key, None)
        with _cache_lock:
            if gen == _cache_gen:
                now = time.time()
                for k in [k for k, c in _cache.items() if c[0] <= now]:
                    del _cache[k]
                _cache[key] = (now + ttl, answer)
        return answer


def _my_entries() -> list[dict]:
    uid = _cached(("viewer",), lambda: anilist.viewer(patient=False)["id"], ttl=86400)
    return _cached(("mylist", uid), lambda: anilist.full_list(uid), ttl=LIST_TTL)


def prefetch_mylist() -> None:
    """Warm My list in the background at start, so the page opens at once (it is one big AniList query)."""
    if vault.get("anilist_token"):
        with suppress(HTTPException):
            _my_entries()


def forget_list(everything: bool = False) -> None:
    """My list changed. `everything`: another account logged in, so no answer holds."""
    global _cache_gen
    with _cache_lock:
        _cache_gen += 1
        for k in [k for k in _cache if everything or k[0] == "mylist"]:
            del _cache[k]


def _date(d: dict | None) -> str | None:
    if not d or not d.get("year"):
        return None
    return "-".join(f"{v:02d}" for v in (d["year"], d.get("month"), d.get("day")) if v)


def card(m: dict, tracked: set) -> dict:
    t, edges = m.get("title") or {}, (m.get("studios") or {}).get("edges") or []
    return {"id": m["id"], "en": t.get("english") or t.get("romaji"), "romaji": t.get("romaji"), "native": t.get("native"),
            "synonyms": m.get("synonyms") or [], "format": m.get("format"), "episodes": m.get("episodes"), "status": m.get("status"),
            "season": m.get("season"), "year": m.get("seasonYear"), "start": _date(m.get("startDate")), "end": _date(m.get("endDate")),
            "studios": [e["node"]["name"] for e in edges if e.get("isMain")], "producers": [e["node"]["name"] for e in edges if not e.get("isMain")],
            "genres": m.get("genres") or [], "desc": anilist.clean_desc(m.get("description")), "cover": (m.get("coverImage") or {}).get("large"),
            "url": m.get("siteUrl") or f"https://anilist.co/anime/{m['id']}", "tracked": m["id"] in tracked,
            "list_status": (m.get("mediaListEntry") or {}).get("status")}


def _tracked() -> set:
    return {r["anilist_id"] for r in db.q("SELECT anilist_id FROM anime")}


@app.get("/api/discover")
def discover(q: str = "", page: int = 1, format: str | None = None, status: str | None = None, season: str | None = None,
             year: int | None = None, genre: str | None = None, sort: str = "popularity"):
    if (format and format not in MEDIA_FORMATS) or (status and status not in MEDIA_STATUSES) or \
            (season and season not in ("WINTER", "SPRING", "SUMMER", "FALL")) or sort not in anilist.SORTS or not 1 <= page <= 50:
        raise HTTPException(422, "bad filter")
    q = q.strip()[:100]
    args = dict(q=q, page=page, format=format, status=status, season=season, year=year, genre=genre, sort=sort)
    r = _cached(("discover", *args.values()), lambda: anilist.search(**args))
    tracked = _tracked()
    return {"items": [card(m, tracked) for m in r["media"]], "has_next": r["has_next"]}


@app.get("/api/mylist")
def mylist(refresh: bool = False):
    if refresh:
        forget_list()
    entries = _my_entries()
    tracked = _tracked()
    return [{**card(e["media"], tracked), "list_status": e["status"], "score": e.get("score"), "progress": e.get("progress") or 0,
             "started": _date(e.get("startedAt")), "completed": _date(e.get("completedAt")), "updated": ms(e.get("updatedAt"))}
            for e in entries]


@app.get("/api/genres")
def genre_list():
    return _cached(("genres",), anilist.genres)


# -- playback ---------------------------------------------------------------
@app.post("/api/play/{mid}/{n}")
def play(mid: int, n: int):
    e = db.one("SELECT file_path FROM episode WHERE anilist_id=? AND number=? AND state='done'", mid, n)
    if not e or not e["file_path"]:
        raise HTTPException(404, "episode not on disk")
    try:
        path = files.locate(e["file_path"])
    except (files.PathError, files.Unavailable) as err:
        raise HTTPException(409, str(err))
    if not path or not files.is_video(path.name):
        raise HTTPException(404, "file missing")
    try:
        used = player.play(path)
    except FileNotFoundError as e:  # the chosen player is gone: say so instead of a bare 500
        raise HTTPException(409, str(e))
    except OSError as e:
        raise HTTPException(500, str(e))
    if db.setting("progress_sync") == "play":
        _bg(jobs.mark_watched, mid, n, "played")  # AniList may be slow or rate-limited: don't hold up playback
    return {"ok": True, "player": used, "label": player.LABELS.get(used, used), "hint": player.wants_hint(used)}


@app.post("/api/library/open")
def open_library():
    path = Path(db.setting("library_path")).expanduser()
    if not path.is_dir():
        raise HTTPException(404, f"{path} doesn't exist yet")
    try:
        player.open_folder(path)
    except OSError as e:
        raise HTTPException(500, str(e))
    return {"ok": True}


@app.post("/api/watched/{mid}/{n}")
def watched(mid: int, n: int):
    """Library's Mark watched: for episodes played outside anidash. Works whatever progress_sync says."""
    if not db.one("SELECT 1 FROM episode WHERE anilist_id=? AND number=? AND state='done'", mid, n):
        raise HTTPException(404, "episode not in the library")
    p = jobs.mark_watched(mid, n)
    if p is None:
        raise HTTPException(502, "AniList didn't take it; it will retry in a few minutes")
    return {"ok": True, "progress": p}


@app.get("/api/update")
def update_status():
    return {"current": __version__, "checked_at": ms(float(db.setting("update_checked_at") or 0)),
            "latest": db.setting("update_latest"), "available": updates.available(), "how": updates.how_to_update(updates.available())}


@app.post("/api/update/check")
def update_check_now():
    try:
        updates.check(force=True)
    except (httpx.HTTPError, ValueError) as e:
        raise HTTPException(502, f"Could not reach GitHub: {e}")
    db.set_settings({"update_dismissed": ""})  # asked on purpose: show it again
    return update_status()


@app.post("/api/update/dismiss")
def update_dismiss():
    info = db.setting("update_latest")
    db.set_settings({"update_dismissed": info["version"] if info else ""})
    return {"ok": True}


@app.post("/api/update/install")
def update_install():
    info = updates.available()
    if not info:
        raise HTTPException(409, "No newer version to install")
    if info["how"]["kind"] != "installer":
        raise HTTPException(409, f"Update with: {info['how']['command']}")
    try:
        setup = updates.install(info)
    except (httpx.HTTPError, ValueError, OSError) as e:
        raise HTTPException(502, f"Update failed, nothing was installed: {e}")
    db.event("info", f"Updating to {info['version']} ({setup.name} verified against SHA256SUMS.txt); anidash restarts by itself")
    # not quitting here: the installer stops us itself, and starts again only what it found running
    return {"ok": True}


@app.get("/api/player")
def players():
    """Settings → Player: what is installed (with paths) and what Auto would pick."""
    found = player.detect()
    auto = next((k for k in player.AUTO_ORDER if found[k]), "default")
    return {"choice": db.setting("player"), "auto": auto,
            "players": [{"key": k, "label": player.LABELS[k], "path": " ".join(found[k]) if found[k] else None,
                         "command": found[k]} for k in player.AUTO_ORDER]}


@app.post("/api/player/hint/dismiss")
def player_hint_dismiss():
    db.set_settings({"player_hint_dismissed": True})
    return {"ok": True}


@app.post("/api/player/install-vlc")
def player_install_vlc():
    r = player.install_vlc()
    if r["started"]:
        db.event("info", "Installing VLC with winget (a console window shows its progress)")
    return r


# -- activity ---------------------------------------------------------------
@app.get("/api/downloads")
def downloads():
    labels = {r["infohash"]: f"{r['title_en'] or r['title_romaji']} – {r['number']:02d} · {r['chosen_group']}"
              for r in db.q("""SELECT e.infohash, e.number, e.chosen_group, a.title_en, a.title_romaji FROM episode e
                               JOIN anime a USING(anilist_id) WHERE e.infohash IS NOT NULL AND (e.state IN ('queued','downloading') OR e.replacing=1)""")}
    out = [{"name": Path(o["src"]).name, "progress": 1.0, "speed": "waiting: file in use", "eta": "—"}
           for o in db.q("SELECT src FROM pending_op ORDER BY id")]
    for t in _torrents().values():
        if t.progress >= 1:
            continue
        eta = t.eta
        out.append({"name": labels.get(t.hash.lower(), t.name), "progress": t.progress,
                    "speed": f"{t.dlspeed / 1e6:.1f} MB/s", "eta": f"{eta // 3600}:{eta % 3600 // 60:02d}" if eta is not None else "∞"})
    return out


@app.get("/api/jobs")
def list_jobs():
    return scheduler.describe()


@app.post("/api/jobs/{name}/run")
def run_job(name: str):
    at = time.time()
    try:
        if name in jobs.JOBS:
            jobs.MANUAL.add(name)
        scheduler.run_now(name)
    except KeyError:
        raise HTTPException(404, "unknown job")
    return {"ok": True, "at": at * 1000}


@app.get("/api/events")
def events(level: str | None = None, limit: int = 200):
    rows = db.q("""SELECT v.*, e.state FROM event v LEFT JOIN episode e ON e.anilist_id=v.anilist_id AND e.number=v.episode
                   WHERE (? IS NULL OR v.level=?) ORDER BY v.ts DESC LIMIT ?""", level, level, max(0, min(limit, 1000)))
    return [{"ts": ms(r["ts"]), "level": r["level"], "anilist_id": r["anilist_id"], "episode": r["episode"],
             "message": r["message"], "action": "retry" if r["level"] == "error" and r["state"] in ("failed", "searching") else None} for r in rows]


# -- settings & account -----------------------------------------------------
def _bool(v) -> bool:
    if isinstance(v, str):
        return v.strip().lower() in ("1", "true", "yes", "on")
    return bool(v)


EDITABLE = {"library_path": str, "retention_days": int, "fallback_hours": int, "poll_minutes": int, "give_up_days": int,
            "backlog": _bool, "engine": str, "managed_trash_days": int, "library_ack": str, "nyaa_base": str, "qbit_url": str, "qbit_username": str, "player": str, "player_path": str, "player_args": str, "update_check": str,
            "anilist_client_id": str, "progress_sync": str, "theme": str}
PROGRESS_SYNC = ("play", "download", "never")
RANGES = {"managed_trash_days": (0, 365), "retention_days": (1, 365), "fallback_hours": (0, 168), "poll_minutes": (5, 720), "give_up_days": (1, 60)}


@app.get("/api/settings")
def get_settings():
    s = db.settings_all()
    out = {k: s[k] for k in EDITABLE}
    out["autostart"] = autostart.is_enabled()
    return out


@app.patch("/api/settings")
def patch_settings(body: dict):
    """Everything is checked before anything is changed. `library_confirm`: "yes, this is my library folder" when it
    is on other storage than before; just sending the same path again never means that."""
    clean = {}
    for k, v in body.items():
        if k not in EDITABLE:
            continue
        try:
            clean[k] = EDITABLE[k](v)
        except (TypeError, ValueError):
            raise HTTPException(422, f"{k}: bad value")
        if k in RANGES and not RANGES[k][0] <= clean[k] <= RANGES[k][1]:
            raise HTTPException(422, f"{k} must be between {RANGES[k][0]} and {RANGES[k][1]}")
    for k in ("nyaa_base", "qbit_url"):
        if k in clean and not clean[k].startswith(("http://", "https://")):
            raise HTTPException(422, f"{k} must be an http(s) URL")
    if "update_check" in clean and clean["update_check"] not in ("monthly", "off"):
        raise HTTPException(422, "update_check must be monthly or off")
    if "theme" in clean and clean["theme"] not in ("light", "dark", "system"):
        raise HTTPException(422, "theme must be light, dark or system")
    if "progress_sync" in clean and clean["progress_sync"] not in PROGRESS_SYNC:
        raise HTTPException(422, f"progress_sync must be one of {', '.join(PROGRESS_SYNC)}")
    if "player" in clean and clean["player"] not in player.CHOICES:
        raise HTTPException(422, f"player must be one of {', '.join(player.CHOICES)}")
    if "engine" in clean and clean["engine"] not in engine.ENGINES:
        raise HTTPException(422, f"engine must be one of {', '.join(engine.ENGINES)}")
    if "anilist_client_id" in clean and clean["anilist_client_id"] and not clean["anilist_client_id"].isdigit():
        raise HTTPException(422, "AniList client ID is a number")
    if "library_path" in clean:
        p = Path(clean["library_path"].strip() or paths.default_library()).expanduser()
        if not p.is_absolute():
            raise HTTPException(422, "The library folder must be a full path")
        if p.resolve() == files.library_root() and not body.get("library_confirm"):
            del clean["library_path"]  # not a change: an unplugged drive must not be replaced by a new empty folder
    if "library_path" in clean:
        info = storage.classify(p)
        if info["kind"] == "cloud" and clean.get("library_ack", db.setting("library_ack")) != str(p):
            raise HTTPException(422, f"Library folder is synced by {info['cloud_provider'] or 'a cloud client'}: every episode "
                                     "would be uploaded. Tick “I understand” to use it anyway.")
        try:
            p.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            raise HTTPException(422, f"Library folder: {e}")
        clean["library_path"] = str(p)
        clean["library_fp"] = storage.fingerprint(storage.classify(p))  # "the same place" from now on
        now, new = files.library_root(), p.resolve()
        if new != now:
            jobs.drop_downloads("the library folder changed")
            past = [str(now), *(db.setting("library_past") or [])] if db.one("SELECT 1 FROM episode WHERE file_path IS NOT NULL") else db.setting("library_past") or []
            clean["library_past"] = [x for x in dict.fromkeys(past) if x != str(new)]
    if clean.get("engine", db.setting("engine")) != db.setting("engine"):
        jobs.drop_downloads("the download engine changed")
        jobs.LIBRARY["cleaned"] = False
    if "retention_days" in clean and clean["retention_days"] != db.setting("retention_days"):
        # existing episodes too, but never sooner than a day from now
        db.x("UPDATE episode SET delete_after=MAX(downloaded_at + ?, MIN(delete_after, ?)) WHERE state='done' AND downloaded_at IS NOT NULL",
             clean["retention_days"] * 86400, time.time() + 86400)
    if "nyaa_base" in clean and clean["nyaa_base"] != db.setting("nyaa_base"):
        nyaa.reset_backoff()
    db.set_settings(clean)
    _forget_torrents()
    if "autostart" in body:
        autostart.set_enabled(_bool(body["autostart"]))
    if "library_path" in clean:
        jobs.LIBRARY.update(problem=None, moved=False, cleaned=False)
        engine.hold(False)
    if "poll_minutes" in clean:
        scheduler.set_poll_minutes(clean["poll_minutes"])
    if {"qbit_url", "qbit_username"} & clean.keys():
        qbit.reset()
    return get_settings()


class QbitLogin(BaseModel):
    url: str | None = None
    username: str | None = None
    password: str | None = Field(default=None, max_length=500)


def _qbit_error(e: Exception, user: str) -> HTTPException:
    import qbittorrentapi
    if isinstance(e, qbittorrentapi.Forbidden403Error):
        return HTTPException(502, "qBittorrent has banned 127.0.0.1 after failed logins. Restart qBittorrent, then try again.")
    if isinstance(e, (qbittorrentapi.LoginFailed, qbittorrentapi.Unauthorized401Error)):
        return HTTPException(502, f"Wrong username or password for '{user}'.")
    if isinstance(e, qbittorrentapi.APIConnectionError):
        return HTTPException(502, "No qBittorrent Web UI answers at that address. Is qBittorrent running with the Web UI on?")
    return HTTPException(502, f"{type(e).__name__}: {e}")


@app.post("/api/settings/test-qbit")
def test_qbit(body: QbitLogin):
    """Test (and, with a password, save) a qBittorrent login."""
    url = body.url or db.setting("qbit_url")
    user = body.username or db.setting("qbit_username")
    try:
        c = qbit.make(url, user, body.password)
        v = c.app.version.lstrip("v")
    except Exception as e:
        raise _qbit_error(e, user)
    if body.password:
        vault.set("qbit_password", body.password)
    db.set_settings({"qbit_url": url, "qbit_username": user})
    qbit.reset()
    _forget_torrents()
    return {"version": v}


@app.get("/api/storage")
def storage_info(path: str | None = None):
    """Classification of a library folder (the saved one by default), for the folder picker."""
    p = Path(path or db.setting("library_path")).expanduser()
    info = storage.classify(p)
    return {"path": str(p), **info, "warnings": storage.warnings(info),
            "needs_ack": info["kind"] == "cloud" and db.setting("library_ack") != str(p)}


@app.get("/api/account")
def account():
    root = files.library_root()
    used = db.one("SELECT COALESCE(SUM(size_bytes),0) n FROM episode WHERE state='done'")["n"]
    try:
        free = shutil.disk_usage(storage.existing(root)).free
    except OSError:  # a network folder that just went away
        free = None
    out = {"client_id": anilist.client_id(), "public_client": bool(anilist.PUBLIC_CLIENT_ID), "disk_used": used,
           "disk_free": free, "user": None, "score_format": "POINT_100",
           "token_expires": None, "secrets": vault.backend_name(), "secrets_in_file": vault.using_file(),
           "version": __version__, "data_dir": str(paths.DATA_DIR), "log_dir": str(paths.LOG_DIR)}
    exp = float(db.setting("token_expires") or 0) or (float(db.setting("token_issued") or 0) + 365 * 86400)
    if exp > 365 * 86400:
        out["token_expires"] = ms(exp)
    if vault.get("anilist_token"):
        # asked by one request at a time, and after a failure not for a minute: the setup page asks every 3 s, and
        # requests waiting on a failing AniList would use up the server's threads
        if time.time() > _account_cache.get("next", 0) and _account_lock.acquire(blocking=False):
            try:
                v = anilist.viewer(patient=False)
                _account_cache.update(next=time.time() + 3600, user=v["name"], score_format=v["mediaListOptions"]["scoreFormat"])
            except Exception as e:
                log.warning("AniList account: %s", e)
                _account_cache["next"] = time.time() + 60
            finally:
                _account_lock.release()
        out.update({k: _account_cache[k] for k in ("user", "score_format") if k in _account_cache})
    return out


class TokenIn(BaseModel):
    token: str = Field(min_length=20, max_length=4000)
    expires_in: int | None = Field(default=None, ge=0, le=10 * 365 * 86400)


@app.post("/api/account/token")
def set_token(body: TokenIn):
    try:
        v = anilist.viewer(token=body.token, patient=False)
    except (anilist.AniListError, anilist.AuthError) as e:
        raise HTTPException(400, f"AniList rejected the token: {e}")
    vault.set("anilist_token", body.token)
    now = time.time()
    db.set_settings({"token_issued": now, "token_expires": now + (body.expires_in or 365 * 86400)})
    with _account_lock:
        _account_cache.clear()
    forget_list(everything=True)
    db.event("info", f"AniList connected as @{v['name']}")
    return {"user": v["name"]}


# -- first-run setup ----------------------------------------------------------
@app.get("/api/setup")
def setup_status():
    a = account()
    eng = db.setting("engine")
    try:
        dl = engine.get().health()
    except engine.EngineUnavailable as e:  # libtorrent missing: the message says what to do
        dl = {"ok": False, "version": None, "error": str(e)}
    except Exception as e:  # the session failed to start
        dl = {"ok": False, "version": None, "error": f"{type(e).__name__}: {e}"}
    qb = dl if eng == "qbittorrent" else {"ok": False, "error": None, "version": None}
    lib = Path(db.setting("library_path"))
    info = storage.classify(lib)
    return {"done": bool(db.setting("setup_done")), "anilist": {"ok": bool(a["user"]), "user": a["user"],
            "client_id": a["client_id"], "authorize_url": anilist.authorize_url()},
            "downloads": {"engine": eng, **dl}, "qbit": qb, "library": {"path": str(lib), "writable": info["writable"], **info, "warnings": storage.warnings(info),
                        "needs_ack": info["kind"] == "cloud" and db.setting("library_ack") != str(lib)},
            "autostart": autostart.is_enabled(), "backlog": bool(db.setting("backlog"))}


@app.get("/api/setup/qbit")
def setup_qbit_report():
    r = qbit_setup.report()
    for i in r["installs"]:
        sec = qbit_setup.read_section(Path(i["config"]), "Preferences")
        i["webui_enabled"] = sec.get("WebUI\\Enabled", "false") == "true"
        i["webui_user"] = sec.get("WebUI\\Username") if "WebUI\\Password_PBKDF2" in sec else None
        i["webui_port"] = int(sec.get("WebUI\\Port", "8080") or 8080)
    return r


class AutoQbit(BaseModel):
    index: int = Field(ge=0, le=10)


@app.post("/api/setup/qbit/auto")
def setup_qbit_auto(body: AutoQbit):
    insts = qbit_setup.detect()
    if body.index >= len(insts):
        raise HTTPException(404, "qBittorrent installation not found")
    inst = insts[body.index]
    if qbit_setup.running():
        raise HTTPException(409, "qBittorrent is running. Quit it completely (also from the tray), then try again.")
    port = int(qbit_setup.read_section(Path(inst.config), "Preferences").get("WebUI\\Port", "8080") or 8080)
    user, pw = "anidash", secrets.token_urlsafe(24)
    port = qbit_setup.free_port(port)
    old_pw = vault.get("qbit_password")
    vault.set("qbit_password", pw)  # first: a login that can't be stored must not replace the one in qBittorrent
    try:
        res = qbit_setup.configure(inst, user, pw, port)
    except (OSError, RuntimeError) as e:
        if old_pw:
            vault.set("qbit_password", old_pw)
        raise HTTPException(500, f"Could not write {inst.config}: {e}")
    if db.setting("engine") != "qbittorrent":
        jobs.drop_downloads("the download engine changed")
        jobs.LIBRARY["cleaned"] = False
    db.set_settings({"qbit_url": res["url"], "qbit_username": user, "engine": "qbittorrent"})
    _forget_torrents()
    qbit.reset()
    started = qbit_setup.start(inst)
    version, err = None, None
    for _ in range(40 if started else 1):
        try:
            version = qbit.make(res["url"], user, pw).app.version.lstrip("v")
            break
        except Exception as e:  # still starting
            err = e
            time.sleep(0.5)
    db.event("info", f"qBittorrent Web UI configured ({inst.kind}){' · backup: ' + res['backup'] if res['backup'] else ''}")
    return {"started": started, "version": version, "backup": res["backup"], "url": res["url"],
            "error": None if version else (f"qBittorrent did not answer yet: {err}" if started else
                                           "Start qBittorrent yourself, then press Test.")}


class EngineIn(BaseModel):
    engine: str


@app.post("/api/setup/engine")
def setup_engine(body: EngineIn):
    if body.engine not in engine.ENGINES:
        raise HTTPException(422, "unknown engine")
    if body.engine != db.setting("engine"):
        jobs.drop_downloads("the download engine changed")
        jobs.LIBRARY["cleaned"] = False
    db.set_settings({"engine": body.engine})
    _forget_torrents()
    db.event("info", "Downloads: " + ("built-in engine" if body.engine == "builtin" else "your qBittorrent"))
    return engine.get().health()


@app.get("/api/engine/interfaces")
def engine_interfaces():
    try:
        return {"engine": db.setting("engine"), **engine.get().interfaces()}
    except Exception as e:
        raise HTTPException(502, str(e))


@app.post("/api/engine/interface")
def engine_interface(body: dict):
    value = str(body.get("value", ""))
    eng = engine.get()
    try:
        if value and value not in {i["value"] for i in eng.interfaces()["list"]}:
            raise HTTPException(422, "unknown interface")
        eng.bind_interface(value)
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(502, str(e))
    db.event("info", f"{'qBittorrent' if eng.name == 'qbittorrent' else 'Downloads'} bound to {value or 'any interface'}")
    return {"ok": True}


@app.post("/api/setup/finish")
def setup_finish():
    db.set_settings({"setup_done": True})
    db.event("info", "Setup finished")
    if vault.get("anilist_token"):
        jobs.MANUAL.add("sync_schedule")
        scheduler.run_now("sync_schedule")  # imports your AniList Watching list
    return {"ok": True}


# -- dashboard --------------------------------------------------------------
@app.get("/", response_class=HTMLResponse)
def index():
    html = (paths.WEB_DIR / "Dashboard.dc.html").read_text(encoding="utf-8")
    return html.replace("<head>", f'<head>\n<meta name="anidash-token" content="{TOKEN}">', 1)


@app.get("/Dashboard.dc.html", response_class=HTMLResponse)
def index_alias():
    return index()


if paths.WEB_DIR.exists():
    app.mount("/", StaticFiles(directory=paths.WEB_DIR), name="web")
