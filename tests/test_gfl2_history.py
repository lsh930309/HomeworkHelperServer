"""소녀전선2 발주 기록 조회가 허용한 주소만 쓰고 전체 풀을 끝까지 읽거나 ValueError 하나로 끝나는지 확인한다."""

import json
import logging
from types import SimpleNamespace

import pytest
import requests

from src.core import gfl2_history


HOST = "gf2-gacha-record-kr.haoplay.com"
OTHER = "gf2-gacha-record-kr.sunborngame.com"
URL = f"https://{HOST}/list?game_channel_id=5&u=1"
TOKEN = "PRIVATE_GFL2_TOKEN"
ACTIVE = {"game": "gfl2", "uid": "1001", "server": "kr"}


@pytest.fixture(autouse=True)
def blocked_io(monkeypatch):
    """실제 네트워크 전송·대기를 테스트마다 막는다. 조회는 가짜 세션 post만 쓴다."""

    def blocked(*args, **kwargs):
        raise AssertionError("검사에서 실제 소녀전선2 네트워크 접근을 차단했습니다")

    monkeypatch.setattr(requests.sessions.Session, "request", blocked)
    monkeypatch.setattr(gfl2_history, "_INTERVAL", 0)


def auth(url=URL, token=TOKEN):
    return json.dumps({"url": url, "token": token})


def item(number, time=1_700_000_000):
    return {"item": number, "pool_id": 9, "time": time}


def ok(rows, next_cursor=""):
    return {"code": 0, "message": "OK", "data": {"list": rows, "next": next_cursor}}


class FakeResponse:
    def __init__(self, status_code, content):
        self.status_code = status_code
        self.content = content

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def iter_content(self, size):
        for start in range(0, len(self.content), size):
            yield self.content[start:start + size]


@pytest.fixture
def server(monkeypatch):
    """풀별 페이지 응답을 순서대로 돌려주고 받은 요청을 기록한다."""
    state = SimpleNamespace(pages={}, calls=[], status=200, raise_error=None, during=None, raw=None)

    def post(session, url, *, data, headers, timeout, allow_redirects, stream):
        assert session.trust_env is False and not allow_redirects and timeout and stream
        assert url == URL
        assert headers["Authorization"] == TOKEN
        assert headers["Content-Type"] == "application/x-www-form-urlencoded"
        assert headers["X-Unity-Version"] == "2019.4.40f1"
        state.calls.append(dict(data))
        if state.during:
            state.during(len(state.calls))
        if state.raise_error:
            raise state.raise_error
        pool = data["type_id"]
        index = sum(1 for call in state.calls if call["type_id"] == pool) - 1
        pages = state.pages.get(pool, [ok([])])
        body = pages[min(index, len(pages) - 1)]
        content = state.raw if state.raw is not None else json.dumps(body).encode()
        return FakeResponse(state.status, content)

    monkeypatch.setattr(requests.Session, "post", post)
    return state


def test_all_pools_and_pages_are_read_in_order(server):
    server.pages = {
        1: [ok([item(11), item(12)], "c1"), ok([item(13)], "c2"), ok([])],
        3: [ok([item(31, 1_700_000_001)])],
        10: [ok([item(101)])],
    }
    result = gfl2_history.read_gfl2_history(auth(), ACTIVE, lambda: True)
    assert server.calls == [
        {"type_id": 1}, {"next": "c1", "type_id": 1}, {"next": "c2", "type_id": 1},
        *({"type_id": pool} for pool in (2, 3, 4, 5, 6, 7, 9, 10)),
    ]
    assert result["uid"] == "1001" and result["server"] == "kr"
    pulls = result["pulls"]
    assert [(p["poolType"], p["itemId"], p["raw_order"]) for p in pulls] == [
        (1, "11", 0), (1, "12", 1), (1, "13", 2), (3, "31", 0), (10, "101", 0)]
    assert all(p["name"] is None and p["rarity"] is None and p["poolId"] == "9" for p in pulls)
    assert pulls[0]["time"] == "2023-11-14T22:13:20+00:00"
    assert pulls[3]["time"] == "2023-11-14T22:13:21+00:00"


@pytest.mark.parametrize("pool_id,expected", [
    (142001, "142001"), ("142001", "142001"), (0, None), ("0", None), ("", None), (None, None),
])
def test_round_id_is_passed_on_and_empty_values_become_none(server, pool_id, expected):
    from src.core.gacha_history import GFL2_PULL_FIELDS

    server.pages = {3: [ok([{**item(31), "pool_id": pool_id}])]}
    pull, = gfl2_history.read_gfl2_history(auth(), ACTIVE, lambda: True)["pulls"]
    assert pull.keys() == GFL2_PULL_FIELDS and pull["poolId"] == expected


@pytest.mark.parametrize("url", [
    f"https://{HOST}/list",
    f"https://{OTHER}/list?game_channel_id=5",
    f"https://{HOST.upper()}./list?a=1&b=2",
])
def test_allowed_url_keeps_query_unchanged(server, monkeypatch, url):
    seen = []
    original = requests.Session.post
    monkeypatch.setattr(requests.Session, "post", lambda session, target, **kw: (
        seen.append(target), original(session, URL, **kw))[1])
    gfl2_history.read_gfl2_history(auth(url), ACTIVE, lambda: True)
    assert set(seen) == {url}


@pytest.mark.parametrize("url", [
    f"http://{HOST}/list",
    f"https://{HOST}/list#x",
    f"https://{HOST}/list?x=1#x",
    f"https://{HOST}:443/list",
    f"https://{HOST}/other",
    f"https://{HOST}/list/",
    f"https://user@{HOST}/list",
    "https://gf2-gacha-record.sunborngame.com/list",
    "https://evil.example/list",
    f"https://{HOST}.evil.example/list",
    f"https://{HOST}../list",
])
def test_untrusted_url_is_rejected_before_any_request(server, url):
    with pytest.raises(ValueError):
        gfl2_history.read_gfl2_history(auth(url), ACTIVE, lambda: True)
    assert server.calls == []


@pytest.mark.parametrize("value", [
    "not json", json.dumps({"url": URL}), json.dumps({"url": URL, "token": ""}),
    json.dumps({"url": URL, "token": TOKEN, "extra": 1}), json.dumps([URL, TOKEN]),
])
def test_malformed_auth_is_rejected(server, value):
    with pytest.raises(ValueError):
        gfl2_history.read_gfl2_history(value, ACTIVE, lambda: True)
    assert server.calls == []


def test_other_game_is_rejected(server):
    with pytest.raises(ValueError):
        gfl2_history.read_gfl2_history(auth(), {**ACTIVE, "game": "wuwa"}, lambda: True)
    assert server.calls == []


def test_repeated_cursor_is_rejected(server):
    server.pages = {1: [ok([item(1)], "same"), ok([item(2)], "same")]}
    with pytest.raises(ValueError):
        gfl2_history.read_gfl2_history(auth(), ACTIVE, lambda: True)
    assert len(server.calls) == 2


def test_cursor_at_limit_is_accepted_and_body_over_limit_rejected(server):
    server.pages = {1: [ok([item(1)], "x" * 4096), ok([])]}
    gfl2_history.read_gfl2_history(auth(), ACTIVE, lambda: True)
    server.raw = b" " * (gfl2_history._MAX_BODY + 1)
    with pytest.raises(ValueError):
        gfl2_history.read_gfl2_history(auth(), ACTIVE, lambda: True)


def test_limits_follow_elmo_spec():
    assert gfl2_history._MAX_PAGES == 1000 and gfl2_history._MAX_BODY == 1024 * 1024
    assert gfl2_history._POOL_TYPES == (1, 2, 3, 4, 5, 6, 7, 9, 10)


def test_page_limit_is_enforced(server, monkeypatch):
    monkeypatch.setattr(gfl2_history, "_MAX_PAGES", 3)
    server.pages = {1: [ok([item(n)], f"c{n}") for n in range(10)]}
    with pytest.raises(ValueError):
        gfl2_history.read_gfl2_history(auth(), ACTIVE, lambda: True)
    assert len(server.calls) == 3


def test_stops_when_no_longer_current(server):
    server.pages = {1: [ok([item(1)], "c1"), ok([item(2)], "c2"), ok([])]}
    checks = iter([True, True, False])
    with pytest.raises(ValueError):
        gfl2_history.read_gfl2_history(auth(), ACTIVE, lambda: next(checks))
    assert len(server.calls) == 2


@pytest.mark.parametrize("body", [
    {"code": 1, "message": "fail", "data": {"list": [], "next": ""}},
    {"code": "0", "data": {"list": [], "next": ""}},
    {"retcode": 0, "data": {"list": [], "next": ""}},
    {"code": 0, "data": {"list": {}, "next": ""}},
    {"code": 0, "data": {"list": []}},
    ok([], "x" * 4097),
    [],
    ok(["not a dict"]),
    ok([{"item": 1, "pool_id": 1}]),
    ok([{"item": 1, "time": 1}]),
    ok([{**item(1), "item": None}]),
    ok([{**item(1), "pool_id": True}]),
    ok([{**item(1), "pool_id": 1.5}]),
    ok([{**item(1), "pool_id": [1]}]),
    ok([item(1, "2026-01-02 03:04:05")]),
    ok([item(1, 1_700_000_000_123_000_000)]),
    ok([item(1, 1.5)]),
    ok([item(1, True)]),
])
def test_malformed_response_is_rejected(server, body):
    server.pages = {1: [body]}
    with pytest.raises(ValueError):
        gfl2_history.read_gfl2_history(auth(), ACTIVE, lambda: True)


@pytest.mark.parametrize("error", [requests.Timeout(TOKEN), requests.ConnectionError(URL)])
def test_transport_errors_become_value_error(server, error):
    server.raise_error = error
    with pytest.raises(ValueError) as caught:
        gfl2_history.read_gfl2_history(auth(), ACTIVE, lambda: True)
    assert caught.value.__cause__ is None and caught.value.__suppress_context__


@pytest.mark.parametrize("status", [401, 403, 302, 500])
def test_http_error_status_is_rejected(server, status):
    server.status = status
    with pytest.raises(ValueError):
        gfl2_history.read_gfl2_history(auth(), ACTIVE, lambda: True)


def test_token_and_url_never_leak(server, caplog):
    caplog.set_level(logging.DEBUG)
    server.pages = {1: [ok([item(1)])]}
    result = gfl2_history.read_gfl2_history(auth(), ACTIVE, lambda: True)
    assert TOKEN not in json.dumps(result) and URL not in json.dumps(result)
    server.pages = {1: [{"code": 5, "message": TOKEN}]}
    with pytest.raises(ValueError) as caught:
        gfl2_history.read_gfl2_history(auth(), ACTIVE, lambda: True)
    for text in (caplog.text, str(caught.value), repr(caught.value)):
        assert TOKEN not in text and URL not in text
