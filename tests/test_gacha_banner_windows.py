"""공개 일정 판독과 대시보드의 획득별 대조를 격리된 자료로 확인한다."""

from copy import deepcopy
from datetime import datetime
from importlib import reload
import json

import pytest
import requests

from test_dashboard_gacha_history import DASHBOARD, dashboard
from test_gacha_catalog import catalog_dir, reply
from test_gacha_catalog_sync import session
from test_gacha_history_storage import WUWA, ZZZ, client, pulls, records, save, signals


TIMELINE = "https://raw.githubusercontent.com/Sanma5657/wuwa-wiki-public/main/events.json"
CHARACTERS = "https://guide-server.aki-game.net/role/avatar/list"
CALENDAR = "https://api.ennead.cc/mihoyo/zenless/calendar?lang=ko-kr"
START = int(datetime.fromisoformat("2026-12-03T02:00:00Z").timestamp())
END = int(datetime.fromisoformat("2026-12-21T03:59:59Z").timestamp())


def convene(round_id, item, *, pool=1, start="2026-12-03T10:00:00.000+08:00", end="2026-12-21T11:59:59.999+08:00"):
    # 등급은 이름이나 등장 순서와 무관하다. 아시아 열도 맨 앞에 두지 않는다.
    return {"id": round_id, "type": pool,
            "time": [["2026-12-03T10:00:00.000+01:00", "2026-12-21T11:59:59.999+01:00"], [start, end]],
            "drops": [{"id": n} for n in (1106, item, 1403, 1402)]}


@pytest.fixture
def public_pages(resource_test_isolation, monkeypatch):
    signal = dict(start_time=START, end_time=END)
    pages = {
        TIMELINE: {
            "servers": [{"id": 2, "label": "Europe", "utc": "+1"},
                        {"id": 1, "label": "CN/Asia/HMT/SEA", "utc": "+8"}],
            "list": [{"id": 1, "child": [convene(100093, 6102), convene(100094, 6101),
                                         convene(200093, 21010016, pool=2)]}],
        },
        CHARACTERS: {"code": 200, "data": [
            {"roleGbId": str(item), "star": rank}
            for rank, items in [(4, (1106, 1403, 1402)), (5, (6101, 6102))] for item in items
        ]},
        CALENDAR: {"banners": [
            dict(signal, banner_type="GACHA_TYPE_CHARACTER_UP",
                 agents=[{"id": 6101, "rarity": "S"}, {"id": 6102, "rarity": "A"}]),
            dict(signal, banner_type="GACHA_TYPE_WEAPON_UP",
                 w_engines=[{"id": 6103, "rarity": "S"}, {"id": 6104, "rarity": "S"}]),
        ]},
    }
    requested = []

    def get(session, url, **options):
        requested.append(url)
        assert not session.trust_env and not session.cookies and session.auth is None
        assert options["allow_redirects"] is False and options["stream"]
        assert not {"auth", "headers", "cookies", "params", "data", "json"}.intersection(options)
        return reply(json.dumps(pages[url]).encode())

    monkeypatch.setattr(requests.Session, "get", get)
    return pages, requested


def window(pool, *items):
    return dict(type=pool, start=START, end=END, items=list(items))


def test_only_public_top_ranks_and_game_ids_are_candidates(public_pages):
    from src.core.gacha_catalog_sources import fetch_banner_windows

    _, requested = public_pages
    assert fetch_banner_windows("gfl2") == fetch_banner_windows("hsr") == []
    assert not requested
    assert fetch_banner_windows("wuwa") == [window("1", "6102"), window("1", "6101")]
    assert fetch_banner_windows("zzz") == [window("2", "6101"), window("3", "6103", "6104")]
    assert sorted(requested) == sorted([TIMELINE, CHARACTERS, CALENDAR])


def test_ambiguous_or_incomplete_releases_are_rejected(public_pages):
    from src.core.gacha_catalog_sources import fetch_banner_windows

    pages, _ = public_pages
    pages[CHARACTERS]["data"].append({"roleGbId": "6102", "star": 4})
    with pytest.raises(ValueError):
        fetch_banner_windows("wuwa")
    pages[CALENDAR]["banners"][1]["end_time"] = START - 1
    with pytest.raises(ValueError):
        fetch_banner_windows("zzz")


@pytest.mark.parametrize("bad_drop", [
    {"id": 9999}, {"id": 1403}, {"id": 6101}, {"gid": 1106},
], ids=["missing-role", "duplicate-drop", "multiple-top", "no-drop-key"])
def test_invalid_wuwa_drop_rejects_the_schedule(public_pages, bad_drop):
    from src.core.gacha_catalog_sources import fetch_banner_windows

    pages, _ = public_pages
    pages[TIMELINE]["list"][0]["child"][0]["drops"][0] = bad_drop
    with pytest.raises(ValueError):
        fetch_banner_windows("wuwa")


@pytest.mark.parametrize("star", [4, 3, "5", None])
def test_missing_or_unreliable_top_rank_rejects_the_schedule(public_pages, star):
    from src.core.gacha_catalog_sources import fetch_banner_windows

    pages, _ = public_pages
    pages[CHARACTERS]["data"][-1]["star"] = star
    with pytest.raises(ValueError):
        fetch_banner_windows("wuwa")


@pytest.mark.parametrize("invalid_server", [{"label": "other"}, {"utc": "+1"}, {"id": 2}])
def test_wuwa_requires_the_identified_asian_server(public_pages, invalid_server):
    from src.core.gacha_catalog_sources import fetch_banner_windows

    pages, _ = public_pages
    pages[TIMELINE]["servers"][1].update(invalid_server)
    with pytest.raises(ValueError):
        fetch_banner_windows("wuwa")


def test_wuwa_rejects_duplicate_rounds(public_pages):
    from src.core.gacha_catalog_sources import fetch_banner_windows

    pages, _ = public_pages
    banners = pages[TIMELINE]["list"][0]["child"]
    banners[1]["id"] = banners[0]["id"]
    with pytest.raises(ValueError):
        fetch_banner_windows("wuwa")


def pull(**fields):
    return dict(dict(time="2026-12-07T00:00:01+09:00", banner_scheme="game", banner_type="1",
                     banner_id=None, item_id="6101", rank="5"), **fields)


def test_wuwa_38_only_six_ordinary_rounds_across_two_phases(public_pages):
    from src.core.gacha_catalog import attach_featured
    from src.core.gacha_catalog_sources import fetch_banner_windows

    pages, requested = public_pages
    first = [1512, 1412, 1411]
    second = [1610, 1110, 1108]
    choice = [1603, 1606, 1506, 1206]
    start = "2026-11-12T11:00:00.000+08:00"
    end = "2026-12-03T09:59:59.999+08:00"
    pages[TIMELINE]["list"][0]["child"] = [
        *(convene(i, item, start=start, end=end) for i, item in enumerate(first, 100090)),
        *(convene(i, item) for i, item in enumerate(second, 100093)),
        *(convene(i, item, start=start) for i, item in enumerate(choice, 1000961)),
    ]
    pages[CHARACTERS]["data"].extend({"roleGbId": str(item), "star": 5} for item in first + second + choice)
    schedule = fetch_banner_windows("wuwa")
    assert sorted(requested) == sorted([TIMELINE, CHARACTERS])
    assert schedule == [dict(window("1", str(i)), start=1794452400, end=START - 1) for i in first] + [
        window("1", str(i)) for i in second
    ]
    rows = [pull(time=end, item_id="1512"), pull(time=end, item_id="1610"),
            pull(time="2026-12-03T02:00:00Z", item_id="1512"), pull(time="2026-12-03T02:00:00Z", item_id="1610"),
            *(pull(item_id=str(item)) for item in choice)]
    accounts = [dict(game="wuwa", server=server, records=deepcopy(rows)) for server in ("asia", "sea", "hmt")]
    attach_featured(accounts, {"wuwa": schedule})
    for account in accounts:
        assert [r.get("featured") for r in account["records"]] == [True, None, None, True] + [None] * 4


def test_wuwa_exact_instants_and_account_isolation(public_pages):
    from src.core.gacha_catalog import attach_featured
    from src.core.gacha_catalog_sources import fetch_banner_windows

    rows = [
        pull(time="2026-12-03T11:00:00+09:00"), pull(time="2026-12-21T03:59:59Z"),
        pull(item_id="6102"), pull(time="2026-12-03T01:59:59Z"), pull(time="2026-12-21T04:00:00Z"),
        pull(time="2026-12-08T09:00:00"), pull(item_id="06101"), pull(item_id="6103"),
        pull(rank="4"), pull(banner_type="2"), pull(banner_type="10"), pull(banner_type="12"),
        pull(banner_type="90"), pull(banner_id="100045"),
    ]
    accounts = [dict(game="wuwa", server=server, records=deepcopy(rows)) for server in ("asia", "us")]
    original = deepcopy(accounts)
    schedules = {"wuwa": fetch_banner_windows("wuwa")}
    attach_featured(accounts, schedules)
    assert [r.pop("featured", None) for r in accounts[0]["records"]] == [True] * 3 + [None] * (len(rows) - 3)
    assert accounts == original


def test_zzz_real_and_backup_channels_share_only_unambiguous_interior(public_pages):
    from src.core.gacha_catalog import attach_featured
    from src.core.gacha_catalog_sources import fetch_banner_windows

    data = dict(rank="4", banner_type="2")
    agent = pull(**data)
    engine = dict(agent, banner_type="3", item_id="6104")
    records = [
        dict(agent, time="2026-12-03T15:00:00Z"), dict(agent, time="2026-12-20T14:59:59Z"),
        dict(agent, banner_scheme="rng.moe", banner_type="2001", banner_id="2001074"),
        dict(engine, banner_scheme="rng.moe", banner_type="3001", banner_id="3001074"), engine,
        dict(agent, time="2026-12-03T14:59:59Z"), dict(agent, time="2026-12-20T15:00:00Z"),
        dict(agent, item_id="6102"), dict(agent, item_id="6104"), dict(engine, item_id="6101"),
        dict(agent, banner_type="102"), dict(engine, banner_type="103"), dict(agent, rank="3"),
        dict(agent, banner_id="3001074"), dict(engine, banner_id="03001074"),
        dict(agent, banner_scheme="rng.moe", banner_type="12001"), dict(agent, banner_type="2001"),
    ]
    accounts = [dict(game="zzz", server=s, records=deepcopy(records)) for s in ("prod_gf_jp", "asia", "unknown")]
    schedules = {"zzz": fetch_banner_windows("zzz")}
    attach_featured(accounts, schedules)
    for account in accounts[:2]:
        assert [r.pop("featured", None) for r in account["records"]] == [True] * 5 + [None] * (len(records) - 5)
    assert all(account["records"] == records for account in accounts)


def test_overlapping_distinct_periods_do_not_identify_a_round():
    from src.core.gacha_catalog import attach_featured

    row = pull()
    current = window("1", "6101")
    accounts = [dict(game="wuwa", server="asia", records=[row])]
    attach_featured(accounts, {"wuwa": [current, dict(current, start=START - 3600)]})
    assert row.get("featured") is not True


@pytest.fixture
def saved(dashboard, catalog_dir):
    data = signals("10")
    data["list"][0].update(item_id="6101", rank_type="4", time="2026-12-07 11:00:00")
    save(dashboard, ZZZ, data, 1)
    return catalog_dir / "zzz" / "banners.json"


def sync(checked=None, stopped=lambda: False):
    from src.core.gacha_banner_history import sync_banner_history

    sync_banner_history(session, stopped, set() if checked is None else checked)


def projected(dashboard):
    response = dashboard.get(DASHBOARD)
    assert response.status_code == 200
    return response.json()["accounts"][0]["records"][0]


def test_wuwa_keeps_stored_history_across_source_switch_and_offline(dashboard, catalog_dir, public_pages, monkeypatch):
    data = pulls()
    data["pulls"] = [dict(data["pulls"][0], resourceId=6101, qualityLevel=5, group=1,
                          time="2026-12-07T11:00:00+08:00")]
    save(dashboard, WUWA, data, 1)
    raw = records(dashboard, WUWA)
    path = catalog_dir / "wuwa" / "banners.json"
    path.parent.mkdir(parents=True)
    previous = dict(window("1", "6103"), start=START - 200000, end=START - 1)
    prior = [previous, window("1", "6102")]
    path.write_text(json.dumps(prior), encoding="utf-8")
    pages, requested = public_pages
    sync()
    assert sorted(requested) == sorted([TIMELINE, CHARACTERS])
    assert json.loads(path.read_bytes()) == prior + [window("1", "6101")]
    written = path.stat().st_mtime_ns
    sync()
    banners = pages[TIMELINE]["list"][0]["child"]
    pages[CHARACTERS]["data"].append({"roleGbId": "6103", "star": 5})
    banners[0]["drops"][1]["id"] = 6103
    banners[1]["time"][1][0] = "2026-12-03T10:00:00.000+09:00"
    sync()
    monkeypatch.setattr(requests.Session, "get", lambda *a, **kw: reply(status=503))
    sync()
    assert path.stat().st_mtime_ns == written
    monkeypatch.setattr(requests.Session, "get", lambda *a, **kw: pytest.fail("재조회 중 외부 접속"))
    assert projected(dashboard)["featured"] is True
    assert records(dashboard, WUWA) == raw


def test_previous_round_survives_new_calendar_restart_and_offline(dashboard, saved, public_pages, monkeypatch):
    from src.core import gacha_banner_history

    pages, requested = public_pages
    raw = records(dashboard, ZZZ)
    before = projected(dashboard)
    assert "featured" not in before and not saved.parent.exists() and not requested
    checked = set()
    sync(checked)
    previous = [window("2", "6101"), window("3", "6103", "6104")]
    assert json.loads(saved.read_bytes()) == previous
    stamp = saved.stat().st_mtime_ns
    sync(checked)
    assert requested == [CALENDAR]
    sync()
    assert requested == [CALENDAR] * 2 and saved.stat().st_mtime_ns == stamp
    next_round = dict(window("2", "6101"), start=END + 1, end=END + 200000)
    pages[CALENDAR]["banners"] = [dict(pages[CALENDAR]["banners"][0],
                                        start_time=next_round["start"], end_time=next_round["end"])]
    sync()
    assert json.loads(saved.read_bytes()) == previous + [next_round]
    stamp = saved.stat().st_mtime_ns
    reload(gacha_banner_history)
    monkeypatch.setattr(requests.Session, "get", lambda *a, **kw: reply(status=302))
    sync()
    monkeypatch.setattr(requests.Session, "get", lambda *a, **kw: pytest.fail("조회 중 외부 접속"))
    assert projected(dashboard) == dict(before, featured=True)
    assert saved.stat().st_mtime_ns == stamp and records(dashboard, ZZZ) == raw
    assert list(saved.parent.iterdir()) == [saved]


@pytest.mark.parametrize("damaged", [b"[", json.dumps([dict(window("2", "6101"), uid="private")]).encode()])
def test_unknown_keys_and_broken_history_are_never_replaced(dashboard, saved, public_pages, damaged):
    saved.parent.mkdir(parents=True)
    saved.write_bytes(damaged)
    sync()
    assert "featured" not in projected(dashboard) and saved.read_bytes() == damaged


def test_malformed_new_batch_preserves_existing_rounds(dashboard, saved, public_pages):
    pages, _ = public_pages
    sync()
    original = saved.read_bytes()
    agent, engine = pages[CALENDAR]["banners"]
    agent["agents"][0]["id"] = 6600
    engine["w_engines"][0]["id"] = 10 ** 20
    sync()
    assert saved.read_bytes() == original and projected(dashboard)["featured"] is True


def test_old_duplicates_cannot_hide_a_new_channel(saved, public_pages):
    saved.parent.mkdir(parents=True)
    saved.write_text(json.dumps([window("2", "6101")] * 2), encoding="utf-8")
    sync()
    assert json.loads(saved.read_bytes()) == [window("2", "6101"), window("3", "6103", "6104")]


def test_game_removed_during_fetch_does_not_publish_late_result(dashboard, saved, monkeypatch):
    from src.core import gacha_catalog_sources
    from src.data import database, models

    def remove_game(game):
        with database.SessionLocal.begin() as db:
            db.query(models.GachaHistory).filter_by(game=game).delete()
        return [window("2", "6101")]

    monkeypatch.setattr(gacha_catalog_sources, "fetch_banner_windows", remove_game)
    sync()
    assert not saved.exists() and dashboard.get(DASHBOARD).json() == {"accounts": []}


def test_stop_and_single_provider_failure_do_not_block_other_games(dashboard, saved, public_pages, monkeypatch):
    from src.api import beholder_routes
    from src.core import gacha_catalog_sources

    data = pulls()
    data["pulls"] = [dict(data["pulls"][0], resourceId=6101, qualityLevel=5, group=1,
                          time="2026-12-07T11:00:00+08:00")]
    save(dashboard, WUWA, data, 1)
    _, requested = public_pages
    sync(stopped=lambda: bool(requested))
    assert requested and not saved.parent.parent.exists()
    fetch = gacha_catalog_sources.fetch_banner_windows

    def offline(game):
        assert beholder_routes.database_coordinator.snapshot().active_requests == 0
        if game == "zzz":
            raise requests.ConnectionError
        return fetch(game)

    monkeypatch.setattr(gacha_catalog_sources, "fetch_banner_windows", offline)
    sync()
    assert not saved.exists()
    accounts = dashboard.get(DASHBOARD).json()["accounts"]
    assert {a["game"]: a["records"][0].get("featured") for a in accounts} == {"wuwa": True, "zzz": None}
