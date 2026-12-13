"""AniList GraphQL client.

Live limit is ~30 req/min plus a burst limiter; we stay at 25/min, 2 in flight.
429s may be Cloudflare HTML, so status is checked before parsing.
"""
import logging
import re
import threading
import time

import httpx

from . import __version__, db, vault

log = logging.getLogger("anidash.anilist")
URL = "https://graphql.anilist.co"
UA = f"anidash/{__version__} (+https://github.com/rafaefarrukh/anidash)"

# Public client registered for anidash (implicit grant, redirect https://anilist.co/api/v2/oauth/pin).
# Implicit grant needs no client secret, so shipping the ID is safe. Users can override it in Settings.
PUBLIC_CLIENT_ID = "55203"
PIN_REDIRECT = "https://anilist.co/api/v2/oauth/pin"


def client_id() -> str:
    return str(db.setting("anilist_client_id") or PUBLIC_CLIENT_ID or "")


def authorize_url(cid: str | None = None) -> str | None:
    cid = cid or client_id()
    return f"https://anilist.co/api/v2/oauth/authorize?client_id={cid}&response_type=token" if cid else None


class AuthError(Exception):
    pass


class AniListError(Exception):
    pass


class _Bucket:
    def __init__(self, per_min=25, burst=4):
        self.rate, self.cap, self.tokens = per_min / 60, burst, burst
        self.t = time.monotonic()
        self.lock = threading.Lock()

    def take(self):
        while True:
            with self.lock:
                now = time.monotonic()
                self.tokens = min(self.cap, self.tokens + (now - self.t) * self.rate)
                self.t = now
                if self.tokens >= 1:
                    self.tokens -= 1
                    return
                wait = (1 - self.tokens) / self.rate
            time.sleep(wait)


_bucket = _Bucket()
_sem = threading.BoundedSemaphore(2)
_locked_until = 0.0
_http = httpx.Client(timeout=20, headers={"User-Agent": UA, "Accept": "application/json"})


def gql(query: str, variables: dict | None = None, token: str | None = None, auth: bool = True, patient: bool = True) -> dict:
    """patient=False is for pages someone is waiting on: no minute-long backoff, the error comes back right away."""
    global _locked_until
    headers = {}
    if auth:
        token = token or vault.get("anilist_token")
        if not token:
            raise AuthError("AniList is not connected")
        headers["Authorization"] = f"Bearer {token}"
    for attempt in range(4):
        wait = _locked_until - time.time()
        if wait > 0:
            if not patient:
                raise AniListError(f"AniList rate limit: try again in {int(wait) + 1} s")
            time.sleep(wait)
        _bucket.take()
        with _sem:
            try:
                r = _http.post(URL, json={"query": query, "variables": variables or {}}, headers=headers)
            except httpx.HTTPError as e:
                if attempt == 3 or not patient:
                    raise AniListError(f"network error: {e}") from e
                time.sleep(5 * (attempt + 1))
                continue
        if r.status_code == 429:
            ra = r.headers.get("Retry-After", "")
            secs = int(ra) if ra.isdigit() else 65
            _locked_until = time.time() + secs
            log.warning("AniList 429, backing off %ss", secs)
            if not patient:
                raise AniListError(f"AniList rate limit: try again in {secs} s")
            continue
        if r.status_code >= 500:
            log.warning("AniList HTTP %s: %s", r.status_code, r.text[:300])
            if not patient and attempt:
                raise AniListError(f"AniList is having trouble (HTTP {r.status_code}); try again later")
            time.sleep(10 * (attempt + 1) if patient else 1)
            continue
        if "json" not in r.headers.get("content-type", ""):
            raise AniListError(f"HTTP {r.status_code} with non-JSON body (Cloudflare?)")
        body = r.json()
        errors = body.get("errors") or []
        if auth and r.status_code in (400, 401) and any(
                e.get("status") == 401 or "token" in (e.get("message") or "").lower() for e in errors):
            raise AuthError("AniList refused the token (expired?). Reconnect in Settings.")
        if errors:
            msg = "; ".join(e.get("message", "?") for e in errors)
            log.warning("AniList error (HTTP %s): %s", r.status_code, msg)
            raise AniListError(msg)
        return body["data"]
    raise AniListError("AniList rate limit, gave up after retries")


MEDIA = """id siteUrl episodes season seasonYear status
  title { english romaji native } description(asHtml: false) coverImage { large }
  nextAiringEpisode { episode airingAt }"""
MEDIA_AUTH = MEDIA + " mediaListEntry { status progress }"


def clean_desc(s: str | None) -> str:
    s = re.sub(r"<[^>]+>", "", s or "")
    return re.sub(r"\s+", " ", s).strip()


def viewer(token: str | None = None) -> dict:
    return gql("query { Viewer { id name mediaListOptions { scoreFormat } } }", token=token)["Viewer"]


def media(mid: int) -> dict:
    return gql(f"query($id:Int){{ Media(id:$id, type:ANIME){{ {MEDIA_AUTH} }} }}", {"id": mid})["Media"]


# Discover / My list: everything the row cards show
MEDIA_CARD = """id siteUrl title { english romaji native } synonyms format episodes status season seasonYear genres
  startDate { year month day } endDate { year month day } description(asHtml: false) coverImage { large }
  studios { edges { isMain node { name } } }"""
SORTS = {"popularity": "POPULARITY_DESC", "score": "SCORE_DESC", "newest": "START_DATE_DESC", "title": "TITLE_ROMAJI"}


def search(q: str = "", page: int = 1, format: str | None = None, status: str | None = None, season: str | None = None,
           year: int | None = None, genre: str | None = None, sort: str = "popularity") -> dict:
    """One page of AniList's anime search (no adult titles). Null filters are ignored by AniList.
    Uses the token when there is one, so cards can show your list status."""
    sorts = (["SEARCH_MATCH"] if q else []) + [SORTS.get(sort, "POPULARITY_DESC")]
    token = vault.get("anilist_token")
    d = gql(f"""query($q:String,$p:Int,$f:[MediaFormat],$st:MediaStatus,$s:MediaSeason,$y:Int,$g:[String],$sort:[MediaSort]){{
        Page(page:$p, perPage:20){{ pageInfo{{ hasNextPage }}
          media(search:$q, type:ANIME, isAdult:false, format_in:$f, status:$st, season:$s, seasonYear:$y, genre_in:$g, sort:$sort){{
            {MEDIA_CARD} {"mediaListEntry { status }" if token else ""} }} }} }}""",
            {"q": q or None, "p": page, "f": [format] if format else None, "st": status, "s": season, "y": year,
             "g": [genre] if genre else None, "sort": sorts}, auth=bool(token), patient=False)["Page"]
    return {"media": d["media"], "has_next": d["pageInfo"]["hasNextPage"]}


def full_list(user_id: int, patient: bool = False) -> list[dict]:
    """Every entry on the user's anime list, all statuses, in chunks of 500."""
    out, chunk = [], 1
    while chunk < 20:
        d = gql(f"""query($u:Int,$c:Int){{ MediaListCollection(userId:$u, type:ANIME, chunk:$c, perChunk:500){{ hasNextChunk
            lists{{ isCustomList entries{{ status score progress updatedAt startedAt{{ year month day }} completedAt{{ year month day }}
              media{{ {MEDIA_CARD} }} }} }} }} }}""", {"u": user_id, "c": chunk}, patient=patient)["MediaListCollection"]
        out += [e for lst in d["lists"] if not lst.get("isCustomList") for e in lst["entries"]]
        if not d["hasNextChunk"]:
            break
        chunk += 1
    return out


def genres() -> list[str]:
    return gql("query { GenreCollection }", auth=False, patient=False)["GenreCollection"]


def current_list(user_id: int) -> list[dict]:
    d = gql(f"""query($u:Int){{ MediaListCollection(userId:$u, type:ANIME, status:CURRENT){{
        lists{{ entries{{ progress media{{ {MEDIA} }} }} }} }} }}""", {"u": user_id})
    return [e for lst in d["MediaListCollection"]["lists"] for e in lst["entries"]]


def schedules(ids: list[int]) -> list[dict]:
    """All episodes (aired and upcoming) for up to 25 shows, batched."""
    out = []
    for i in range(0, len(ids), 10):
        chunk = ids[i:i + 10]
        d = gql("""query($ids:[Int]){ Page(perPage:10){ media(id_in:$ids, type:ANIME){
            id episodes status airingSchedule(perPage:25){ pageInfo{ hasNextPage } nodes{ episode airingAt } } } } }""",
                {"ids": chunk})
        for m in d["Page"]["media"]:
            nodes = m["airingSchedule"]["nodes"]
            page = 2
            while m["airingSchedule"]["pageInfo"]["hasNextPage"] and page < 6:
                more = gql("""query($id:Int,$p:Int){ Media(id:$id){ airingSchedule(page:$p, perPage:25){
                    pageInfo{ hasNextPage } nodes{ episode airingAt } } } }""", {"id": m["id"], "p": page})["Media"]
                m["airingSchedule"] = more["airingSchedule"]
                nodes += more["airingSchedule"]["nodes"]
                page += 1
            out.append({"id": m["id"], "episodes": m["episodes"], "status": m["status"], "nodes": nodes})
    return out


def save_entry(mid: int, status: str | None = None, progress: int | None = None, score: float | None = None) -> dict:
    vars_, decl, args = {"mediaId": mid}, ["$mediaId:Int"], ["mediaId:$mediaId"]
    for name, typ, val in (("status", "MediaListStatus", status), ("progress", "Int", progress), ("score", "Float", score)):
        if val is not None:
            vars_[name] = val
            decl.append(f"${name}:{typ}")
            args.append(f"{name}:${name}")
    q = f"mutation({','.join(decl)}){{ SaveMediaListEntry({','.join(args)}){{ id status progress }} }}"
    return gql(q, vars_)["SaveMediaListEntry"]


def push_progress(mid: int, number: int) -> int:
    d = gql("query($id:Int){ Media(id:$id){ mediaListEntry{ progress } } }", {"id": mid})["Media"]
    current = (d.get("mediaListEntry") or {}).get("progress") or 0
    target = max(current, number)
    if target != current:
        save_entry(mid, progress=target)
    return target
