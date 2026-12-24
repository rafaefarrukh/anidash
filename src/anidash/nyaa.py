"""Nyaa RSS client. RSS only, no HTML scraping. Max 75 items, no paging, so queries stay narrow."""
import re
import threading
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass

import httpx

from . import __version__, db
from .parser import SEASON

NS = "{https://nyaa.si/xmlns/nyaa}"
_http = httpx.Client(timeout=20, headers={"User-Agent": f"anidash/{__version__}"}, follow_redirects=True)
_lock = threading.Lock()
_last = 0.0
_backoff_until = 0.0
UNITS = {"B": 1, "KIB": 1024, "MIB": 1024 ** 2, "GIB": 1024 ** 3, "TIB": 1024 ** 4,
         "KB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12}


class NyaaBusy(Exception):
    pass


@dataclass
class Item:
    title: str
    infohash: str
    seeders: int
    size: int
    trusted: bool


def parse_size(s: str) -> int:
    m = re.match(r"\s*([\d.]+)\s*([KMGT]?i?B)", s or "", re.I)
    return int(float(m.group(1)) * UNITS.get(m.group(2).upper(), 1)) if m else 0


def _ordinal(n: int) -> str:
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def queries(alias: str) -> list[str]:
    """The alias plus its other season spellings. AniList says "2nd Season", SubsPlease and ToonsHub name the
    same releases "S2", others "Season 2"; Nyaa matches words, so one spelling misses the rest."""
    alias = " ".join(re.sub(r"(?<!\S)-+(?=\w)", "", alias).split())  # "-Subtitle-": a leading hyphen excludes the word
    m = SEASON.match(alias)
    if not m:
        return [alias]
    base, n = m["base"], int(m["a"] or m["b"] or m["c"])
    out: dict[str, str] = {}  # Nyaa ignores punctuation and case: "Show: Season 3" = "show season 3"
    for q in (alias, f"{base} S{n}", f"{base} {_ordinal(n)} Season", f"{base} Season {n}"):
        out.setdefault(re.sub(r"\W+", " ", q).strip().lower(), q)
    return list(out.values())


def reset_backoff() -> None:
    """The address changed in Settings: try it now."""
    global _backoff_until
    _backoff_until = 0.0


def search(query: str) -> list[Item]:
    global _last, _backoff_until
    if time.time() < _backoff_until:
        raise NyaaBusy(f"backing off until {time.strftime('%H:%M', time.localtime(_backoff_until))}")
    with _lock:  # one request at a time, >= 2 s apart
        gap = 2 - (time.time() - _last)
        if gap > 0:
            time.sleep(gap)
        base = str(db.setting("nyaa_base")).rstrip("/")
        try:
            r = _http.get(f"{base}/", params={"page": "rss", "q": query, "c": "1_2", "f": "0"})
        except httpx.HTTPError as e:  # offline, DNS or ISP block: back off briefly instead of erroring every poll
            _backoff_until = time.time() + 5 * 60
            raise NyaaBusy(f"Nyaa unreachable ({type(e).__name__}); is it blocked on your network? Try a mirror in Settings") from e
        finally:
            _last = time.time()
    if r.status_code in (429, 403, 503):
        _backoff_until = time.time() + 15 * 60
        raise NyaaBusy(f"Nyaa HTTP {r.status_code} (blocked or rate-limited; VPN exit IP?)")
    try:  # any other error, or a web page where the feed should be (block page, login, broken mirror): every query would get it
        r.raise_for_status()
        root = ET.fromstring(r.content)
    except (httpx.HTTPStatusError, ET.ParseError) as e:
        _backoff_until = time.time() + 5 * 60
        what = f"HTTP {r.status_code}" if r.status_code != 200 else "a page that is not its RSS feed"
        raise NyaaBusy(f"Nyaa answered with {what}; if it stays that way, try a mirror in Settings") from e
    out = []
    for it in root.iter("item"):
        def g(tag, it=it):
            return (it.findtext(NS + tag) or "").strip()
        h = g("infoHash").lower()
        if not re.fullmatch(r"[0-9a-f]{40}", h):
            continue
        out.append(Item(title=(it.findtext("title") or "").strip(), infohash=h,
                        seeders=int(g("seeders")) if g("seeders").isdigit() else 0, size=parse_size(g("size")),
                        trusted=g("trusted").lower() == "yes"))
    return out
