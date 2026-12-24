"""How the AniList and Nyaa clients handle odd answers. HTTP is faked."""
import re

import httpx
import pytest

from anidash import anilist, nyaa


@pytest.fixture()
def nyaa_says(monkeypatch):
    calls = []

    def set_answer(code, body):
        def get(url, **kw):
            calls.append(url)
            return httpx.Response(code, content=body, request=httpx.Request("GET", "https://nyaa.si"))
        for target in (httpx, getattr(nyaa, "_http", None)):
            if target is not None:
                monkeypatch.setattr(target, "get", get)
        return calls
    monkeypatch.setattr(nyaa.time, "sleep", lambda s: None)
    monkeypatch.setattr(nyaa, "_backoff_until", 0.0)
    monkeypatch.setattr(nyaa.db, "setting", lambda k: "https://nyaa.si")
    return set_answer


@pytest.mark.parametrize("code, body", [(200, b"<!DOCTYPE html><html><p>blocked by your provider</html>"), (404, b"no"), (521, b"")])
def test_not_a_feed_backs_off_instead_of_failing_every_query(nyaa_says, code, body):
    calls = nyaa_says(code, body)
    for _ in range(3):
        with pytest.raises(nyaa.NyaaBusy):
            nyaa.search("x")
    assert len(calls) == 1
    nyaa.reset_backoff()  # another address in Settings
    nyaa_says(200, b"<rss><channel></channel></rss>")
    assert nyaa.search("x") == []


def test_a_leading_hyphen_does_not_exclude_a_word():
    assert nyaa.queries("Fate/strange Fake -Whispers of Dawn-") == ["Fate/strange Fake Whispers of Dawn-"]
    assert nyaa.queries("Kaguya-sama") == ["Kaguya-sama"]


def test_schedule_of_a_long_running_show_starts_after_what_was_watched(monkeypatch):
    asked = []

    def gql(q, v=None, **kw):
        if "Media(" not in q and "airingSchedules" in q:
            asked.append(v)
            first = v["n"] + 1 + (v["p"] - 1) * 50
            eps = [n for n in range(first, first + 50) if n <= 1160]
            return {"Page": {"pageInfo": {"hasNextPage": eps[-1] < 1160}, "airingSchedules": [{"episode": n, "airingAt": n} for n in eps]}}
        return {"Page": {"media": [{"id": 21, "episodes": None, "status": "RELEASING", "airingSchedule": {
            "pageInfo": {"hasNextPage": True}, "nodes": [{"episode": n, "airingAt": n} for n in range(1, 26)]}}]}}
    monkeypatch.setattr(anilist, "gql", gql)
    nodes = anilist.schedules([21], {21: 1090})[0]["nodes"]
    assert max(n["episode"] for n in nodes) == 1160 and len(asked) == 2
    assert len({n["episode"] for n in nodes}) == len(nodes)


def test_expired_login_still_searches(monkeypatch):
    def gql(q, v=None, token=None, auth=True, patient=True):
        if auth:
            raise anilist.AuthError("expired")
        assert "mediaListEntry" not in q
        return {"Page": {"pageInfo": {"hasNextPage": False}, "media": []}}
    monkeypatch.setattr(anilist, "gql", gql)
    monkeypatch.setattr(anilist.vault, "get", lambda k: "old")
    assert anilist.search(q="x") is not None


def test_search_sends_only_the_filters_in_use(monkeypatch):
    """AniList answers HTTP 500 to `format_in: null`, which every search without a format used to send."""
    sent = []

    def gql(q, v=None, **kw):
        sent.append((q, v))
        return {"Page": {"pageInfo": {"hasNextPage": False}, "media": []}}
    monkeypatch.setattr(anilist, "gql", gql)
    monkeypatch.setattr(anilist.vault, "get", lambda k: None)
    anilist.search()
    anilist.search(q="x", genre="Drama")
    anilist.search("x", 2, "TV", "FINISHED", "FALL", 2020, "Drama", "score")
    for q, v in sent:
        head, body = q.split("{", 1)
        declared = set(re.findall(r"\$(\w+):", head))
        assert declared == set(re.findall(r"\$(\w+)", body)) == set(v) and None not in v.values()
    assert set(sent[0][1]) == {"p", "sort"} and set(sent[1][1]) == {"p", "sort", "q", "g"}
    assert sent[2][1] == {"p": 2, "sort": ["SEARCH_MATCH", "SCORE_DESC"], "q": "x", "f": ["TV"], "st": "FINISHED", "s": "FALL",
                          "y": 2020, "g": ["Drama"]}


def test_an_entry_only_in_a_custom_list_counts_once(monkeypatch):
    e, hidden = {"media": {"id": 1}}, {"media": {"id": 2}}
    monkeypatch.setattr(anilist, "gql", lambda *a, **k: {"MediaListCollection": {"hasNextChunk": False, "lists": [
        {"isCustomList": False, "entries": [e]}, {"isCustomList": True, "entries": [e, hidden]}]}})
    assert [x["media"]["id"] for x in anilist.full_list(1)] == [1, 2] == [x["media"]["id"] for x in anilist.current_list(1)]
