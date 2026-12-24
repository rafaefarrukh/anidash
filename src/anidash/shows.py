"""Tracked-show operations shared by the API and the jobs."""
import json
import time

from . import anilist, db, files


def title_taken(display: str, mid: int) -> str | None:
    """The other tracked show that already uses this folder name (two shows in one folder would overwrite each
    other's episodes). Case doesn't count: it doesn't on Windows."""
    for r in db.q("SELECT title_en, title_romaji, display_title FROM anime WHERE anilist_id != ?", mid):
        if files.sanitize(r["display_title"]).casefold() == files.sanitize(display).casefold():
            return r["title_en"] or r["title_romaji"] or r["display_title"]
    return None


def upsert_media(m: dict, active: bool = True, progress: int = 0) -> None:
    t = m.get("title") or {}
    display = files.sanitize(t.get("english") or t.get("romaji") or str(m["id"]))
    for extra in (m.get("seasonYear"), m["id"]):
        if title_taken(display, m["id"]) and extra:
            display = f"{files.sanitize(t.get('english') or t.get('romaji') or '', room=12)} ({extra})"
    with db.tx() as c:
        c.execute("""INSERT INTO anime(anilist_id, title_en, title_romaji, title_native, description, cover_url, site_url,
                       total_episodes, season, season_year, airing_status, display_title, search_alias, active, added_at,
                       skip_through)
                     VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                     ON CONFLICT(anilist_id) DO UPDATE SET title_en=excluded.title_en, title_romaji=excluded.title_romaji,
                       title_native=excluded.title_native, description=excluded.description, cover_url=excluded.cover_url,
                       site_url=excluded.site_url, total_episodes=excluded.total_episodes, season=excluded.season,
                       season_year=excluded.season_year, airing_status=excluded.airing_status""",
                  (m["id"], t.get("english"), t.get("romaji"), t.get("native"), anilist.clean_desc(m.get("description")),
                   (m.get("coverImage") or {}).get("large"), m.get("siteUrl"), m.get("episodes"), m.get("season"),
                   m.get("seasonYear"), m.get("status"), display, t.get("romaji") or display, int(active), time.time(),
                   int(progress or 0)))
        # no default release groups: nothing downloads until you probe and pick one


def track(mid: int) -> None:
    """Someone is waiting on this (a button): no minutes of retries, a failure comes back at once."""
    m = anilist.media(mid, patient=False)
    entry = m.get("mediaListEntry") or {}
    progress = entry.get("progress") or 0
    if entry.get("status") != "REPEATING":  # a rewatch stays a rewatch
        anilist.save_entry(mid, status="CURRENT", patient=False)  # Track = Watching, immediately
    upsert_media(m, progress=progress)  # episodes up to your AniList progress are never fetched
    title = (m["title"] or {}).get("english") or m["title"]["romaji"]
    db.event("info", f"Tracking {title} · AniList status → Watching", mid)


def save_probe(mid: int, found: dict) -> None:
    db.x("UPDATE anime SET probe_json=? WHERE anilist_id=?", json.dumps(found), mid)
