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


TIMELINE = "https://wuwatracker.com/timeline"
CHARACTERS = "https://wuwatracker.com/characters"
CALENDAR = "https://api.ennead.cc/mihoyo/zenless/calendar?lang=ko-kr"
START = int(datetime.fromisoformat("2026-12-03T02:00:00Z").timestamp())
END = int(datetime.fromisoformat("2026-12-21T03:59:59Z").timestamp())


def page(data):
    # 문서 번호, 스트리밍 청크, 관계없는 다른 항목이 달라져도 같은 일정으로 읽는다.
    value = '2e:{"other":[]}\naf:' + json.dumps(data) + '\n'
    chunks = [[0], [1, value[:33]], [1, value[33:]]]
    return "".join(f"<script>self.__next_f.push({json.dumps(c)})</script>" for c in chunks).encode()


@pytest.fixture
def public_pages(monkeypatch):
    banner = dict(startDate="2026-12-03 10:00", endDate="2026-12-21 11:59:59", isCstStart=False)
    signal = dict(start_time=START, end_time=END)
    pages = {
        TIMELINE: {"banners": [
            dict(banner, name="First - Y Banner", banner={"isBannerEvent": True, "group": 1}),
            dict(banner, name="Second - X Banner", banner={"isBannerEvent": True, "group": 5}),
            dict(banner, name="Second - X Weapon Banner", banner={"isBannerEvent": True, "group": 6}),
        ]},
        CHARACTERS: [
            {"id": 19, "gid": 6101, "rarity": 5, "name": "X"},
            {"id": 22, "gid": 6102, "rarity": 5, "name": "Y"},
        ],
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
        return reply(json.dumps(pages[url]).encode() if url == CALENDAR else page(pages[url]))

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
    pages[CHARACTERS].append({"name": "X", "gid": 9999, "rarity": 5})
    with pytest.raises(ValueError):
        fetch_banner_windows("wuwa")
    pages[CALENDAR]["banners"][1]["end_time"] = START - 1
    with pytest.raises(ValueError):
        fetch_banner_windows("zzz")


def pull(**fields):
    return dict(dict(time="2026-12-07T00:00:01+09:00", banner_scheme="game", banner_type="1",
                     banner_id=None, item_id="6101", rank="5"), **fields)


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
