"""선택 계정의 호스트 기록으로 로컬 전체 백업만 보완한다."""
from copy import deepcopy
import io
import json
import os
import sys

import pytest

from src.core import gacha_catalog_sources
from src.core.gacha_history import read_history
from src.core.gacha_rngmoe import prepare_rngmoe
from test_gacha_history import rng_backup, rng_signal
from test_gacha_history_storage import PATH, client, records, save
from test_gacha_stardb import OWNER, FIRST, SECOND, THIRD, export, pull
from tools import gacha_history_probe as probe


pytestmark = pytest.mark.usefixtures("resource_test_isolation")
POST = PATH + "/records"
STAMP = 1_700_000_000
TIME = "2023-11-15 06:13:20"  # STAMP에 해당하는 UTC+8 시각


def store(data):
    return data["data"]["profiles"]["7"]["stores"]["8"]


def backup():
    data = rng_backup(owner=int(OWNER["uid"]), region=OWNER["server"])
    data["data"].update(actionIdx=17, curProfileId=4)
    data["data"]["profiles"]["4"] = dict(id=4, bindUid=123, name="다른프로필", stores={})
    store(data).update(
        items={}, gachaTypes={}, gachaBanners={}, flags={"full": True}, scheduleFingerprint="지문",
        share={"config": "기존설정"},
    )
    return data


def config():
    banners = {}
    for pool, featured in ((1001, []), (2001, [1401]), (3001, [14140]), (5001, []),
                           (12001, [1401]), (13001, [14140])):
        banners[str(pool + 100)] = {
            "gacha_type": pool, "start": STAMP - 100000, "end": STAMP + 100000,
            "assign_from": STAMP - 100000, "rateupS": featured, "rateupA": [1011] if pool == 2001 else [],
        }
    return {"config": {"banners": banners}}


def site_row(key, channel="102", item="1401", grade="4", **changes):
    return pull(key, time=TIME, item_id=item, rank_type=grade, gacha_type=channel, gacha_id="333", **changes)


def history(*rows):
    return read_history(export(*rows), **OWNER)


def unexpected(*args):
    pytest.fail("신규분이 확정되기 전에는 공개 설정을 조회하지 않는다")


@pytest.fixture
def exchange(client, tmp_path, monkeypatch, capsys):
    source, target = tmp_path / "원본.json", tmp_path / "복원사본.json"
    calls = []

    def post(url, body):
        assert (url, body) == (POST, OWNER)
        calls.append("호스트")
        result = client.post(url, json=body)
        assert result.status_code == 200 and result.headers["Cache-Control"] == "no-store"
        return result.json()

    def public():
        calls.append("공개 일정")
        return config()

    monkeypatch.setattr(probe, "_post_history", post)
    monkeypatch.setattr(gacha_catalog_sources, "rngmoe_config", public)

    def run(data, *, preview=False, answer="저장", code=0, extra=()):
        source.write_bytes(json.dumps(data).encode())
        raw = source.read_bytes()
        calls.clear()
        monkeypatch.setattr(sys, "stdin", io.StringIO(f"{OWNER['uid']}\n{answer}\n"))
        args = ["--game", "zzz", "--server", OWNER["server"], "--file", str(source)]
        args.extend(["--rngmoe-preview"] if preview else ["--rngmoe-export", str(target)])
        assert probe.main([*args, *extra]) == code
        out, err = capsys.readouterr()
        assert source.read_bytes() == raw
        assert not any(secret in out + err for secret in (
            OWNER["uid"], FIRST, SECOND, THIRD, source.name, target.name, str(tmp_path), "다른프로필", "기존설정",
        ))
        return json.loads(out) if out else None, err

    return run, target, calls


def test_restore_export_smoke(client, exchange):
    run, target, calls = exchange
    data = backup()
    rows = [site_row(SECOND, "103", "14140"), site_row(FIRST)]
    payload = {**OWNER, "data": export(*rows), "confirm_server": True}
    expected = client.post(PATH + "/preview", json=payload).json()
    assert client.post(PATH + "/import", json={**payload, "expected": expected}).json()["inserted"] == 2
    before = records(client, OWNER)
    result, err = run(data)
    assert result == dict(total=2, matched=0, ready=2, held=0, reasons=[])
    assert calls == ["호스트", "공개 일정"]
    assert "프로필" in err and "교체" in err
    if os.name != "nt":
        assert target.stat().st_mode & 0o777 == 0o600
    restored = json.loads(target.read_bytes())
    parsed = read_history(restored, **OWNER)
    assert {r["record_id"]: r["banner_type"] for r in parsed["records"]} == {FIRST: "12001", SECOND: "13001"}
    assert all(r["timestamp_ms"] == STAMP * 1000 for r in parsed["records"])
    for pool in ("12001", "13001"):
        (row,) = store(restored)["items"][pool]
        assert (row["gacha"], row["result"], row["pity"], row["no"]) == (int(pool) + 100, 3, 1, 1)
    assert records(client, OWNER) == before


@pytest.mark.parametrize("legacy", [False, True])
def test_all_six_types_only_touch_selected_store_and_replay_is_empty(legacy):
    data = backup()
    cases = [("1", 1001, "1021", 0), ("2", 2001, "1401", 1), ("3", 3001, "14140", 1),
             ("5", 5001, "54001", 0), ("102", 12001, "1401", 3), ("103", 13001, "14140", 3)]
    local = history(*(site_row(str(i), str(pool) if legacy else code, item)
                      for i, (code, pool, item, _) in enumerate(cases, 1)))
    for row in local["records"]:
        row["source"] = "stardb"
    before = deepcopy((local, data))
    summary, result = prepare_rngmoe(local, data, load_config=config)
    assert summary == dict(total=6, matched=0, held=0, ready=6, reasons=[])
    assert before == (local, data)
    for _, pool, item, outcome in cases:
        (row,) = store(result)["items"][str(pool)]
        assert (row["gachaType"], row["id"], row["result"]) == (pool, int(item), outcome)
    summary, replay = prepare_rngmoe(local, result, load_config=unexpected)
    assert summary == dict(total=6, matched=6, ready=0, held=0, reasons=[]) and replay is None
    for key in ("items", "gachaTypes", "gachaBanners"):
        store(result)[key] = {}
    assert result == data


def test_simultaneous_signals_use_integer_ids_and_recompute_guarantee_and_stacks():
    data = backup()
    dst = store(data)
    dst["items"]["2001"] = [rng_signal(uid=THIRD, gachaType=2001, gacha=2101, id=1401, rarity=4,
                                       timestamp=STAMP * 1000 + 123, result=1)]
    dst["gachaTypes"]["2001"] = dict(id=2001, lastItemId="kept")
    dst["gachaTypes"]["5001"] = dict(id=5001, lastItemId="untouched")
    rows = [site_row("8", "2", "12001", "2"), site_row("9", "2", "1031", "3"),
            site_row("10", "2", "1011", "3"), site_row("11", "2", "1401"),
            site_row(FIRST, "2", "1401"), site_row(SECOND, "2", "1021")]
    mixed = history(*reversed(rows))
    mixed["records"][0].update(source="stardb", time="2023-11-15 14:13:20")
    summary, merged = prepare_rngmoe(mixed, data, load_config=config)
    assert summary["ready"] == 6 and summary["renumbered"] == 1
    out = store(merged)
    signals = out["items"]["2001"]
    assert [r["uid"] for r in signals] == ["8", "9", "10", "11", FIRST, SECOND, THIRD]
    assert [r["no"] for r in signals] == list(range(1, 8))
    assert [r["pity"] for r in signals] == [0, 2, 1, 4, 1, 1, 1]
    assert [r["result"] for r in signals] == [0, 2, 3, 1, 1, 2, 3]
    assert signals[-1] == {**dst["items"]["2001"][0], "no": 7, "result": 3}
    assert out["gachaTypes"]["5001"] == dst["gachaTypes"]["5001"]
    channel = out["gachaTypes"]["2001"]
    assert channel["lastItemId"] == "kept" and channel["pity"] == {"pityS": 0, "pityA": 0}
    for stats in (channel, out["gachaBanners"]["2101"]):
        assert (stats["count4"], stats["count3"], stats["count2"]) == (4, 2, 1)
        assert (stats["avgPityS"], stats["avgPityA"]) == (1.75, 1.5)
        assert (stats["sWinCount"], stats["sChallengeCount"], stats["winRate"]) == (2, 3, 2/3)
        assert (stats["s_challenge_win_streak"], stats["s_challenge_lose_streak"]) == (2, 1)


def test_reopened_first_guarantee_does_not_spend_previous_guarantee():
    cfg = config()
    banners = cfg["config"]["banners"]
    banners["12102"] = dict(banners["12101"], start=STAMP, assign_from_local=TIME)
    banners["12101"]["end"] = STAMP - 1
    rows = [site_row(str(i), item="1021" if i == 2 else "1401") for i in range(1, 6)]
    for row in rows[:2]:
        row["time"] = "2023-11-15 06:13:19"
    _, merged = prepare_rngmoe(history(*rows), backup(), load_config=lambda: cfg)
    out = store(merged)
    assert [(x["gacha"], x["result"]) for x in out["items"]["12001"]] == [
        (12101, 3), (12101, 2), (12102, 3), (12102, 3), (12102, 1),
    ]
    assert out["gachaTypes"]["12001"]["winRate"] == 0.5
    assert out["gachaBanners"]["12102"]["sChallengeCount"] == 1


def test_only_verified_stardb_shift_preserves_backup_time():
    data = backup()
    store(data)["items"]["12001"] = [
        rng_signal(uid=FIRST, gachaType=12001, gacha=12101, id=1401, rarity=4, timestamp=STAMP * 1000),
    ]
    local = history(site_row(FIRST), site_row(SECOND, "103", "14140"))
    common = local["records"][0]
    common.update(source="stardb", time="2023-11-15 14:13:20")
    summary, merged = prepare_rngmoe(local, data, load_config=config)
    assert summary["time_shifted"] == summary["matched"] == summary["ready"] == 1
    assert store(merged)["items"]["12001"] == store(data)["items"]["12001"]
    for change in ({"source": None}, {"time": "2023-11-14 22:13:20"}, {"item_id": "1402"},
                   {"rank": "3"}, {"banner_type": "2"}):
        changed = deepcopy(local)
        changed["records"][0].update(change)
        summary, merged = prepare_rngmoe(changed, data, load_config=unexpected)
        assert merged is None and summary["held"] == 2 and summary["reasons"] == ["conflict"]


@pytest.mark.parametrize("changes,reason", [
    ({"manual": True}, "manual"), ({"offset_minutes": None}, "missing_timezone"),
    ({"time": TIME + ".000001"}, "rng_precision_loss"), ({"count": "2"}, "invalid_count"),
    ({"item_id": "9007199254740992"}, "invalid_id"), ({"banner_type": "7"}, "unknown_banner"),
    ({"rank": None}, "unknown_item"),
])
def test_one_invalid_row_prevents_entire_file(changes, reason):
    local = history(site_row(FIRST), site_row(SECOND))
    local["records"][1].update(changes)
    summary, merged = prepare_rngmoe(local, backup(), load_config=unexpected)
    assert summary == dict(total=2, matched=0, held=2, ready=0, reasons=[reason])
    assert merged is None


def test_unavailable_or_ambiguous_schedule_and_unknown_store_hold_all_rows():
    local = history(site_row(FIRST))
    local["records"][0]["source"] = "stardb"
    for changes in ({"assign_from": STAMP - 1}, {"start": STAMP - 1}, {"end": STAMP - 1}, {"rateupS": None}):
        cfg = config()
        cfg["config"]["banners"]["12101"].update(changes)
        summary, merged = prepare_rngmoe(local, backup(), load_config=lambda: cfg)
        assert summary["reasons"] == ["rng_schedule"] and merged is None
    data = backup()
    del store(data)["gachaTypes"]
    summary, merged = prepare_rngmoe(local, data, load_config=unexpected)
    assert summary["reasons"] == ["rng_store"] and merged is None


def test_reverse_ordered_existing_items_are_never_silently_resorted():
    data = backup()
    store(data)["items"]["12001"] = [
        rng_signal(uid=uid, gachaType=12001, gacha=12101, timestamp=STAMP * 1000, no=no)
        for no, uid in enumerate((SECOND, FIRST), 1)
    ]
    store(data)["gachaTypes"]["12001"] = dict(id=12001, lastItemId="0")
    before = deepcopy(data)
    summary, merged = prepare_rngmoe(history(site_row(THIRD)), data, load_config=unexpected)
    assert summary["reasons"] == ["conflict"] and merged is None and data == before


def test_wrong_identity_duplicate_or_stardb_submission_is_not_a_restore_base():
    from src.core.gacha_stardb import prepare_stardb, stardb_submission

    local = history(site_row(FIRST))
    for change in ({"server": "prod_gf_us"}, {"uid": "456"}, {"game": "hsr"},
                   {"records": local["records"] * 2}):
        with pytest.raises(ValueError):
            prepare_rngmoe({**local, **change}, backup(), load_config=unexpected)
    _, batch = prepare_stardb(local, export(), format="rng", confirm_server=True)
    with pytest.raises(ValueError):
        prepare_rngmoe(local, stardb_submission(batch), load_config=unexpected)


def test_records_endpoint_restricts_owner_body_and_hides_errors(client):
    save(client, OWNER, export(site_row(FIRST), server=OWNER["server"]), 1)
    other = {**OWNER, "uid": "234567890"}
    assert client.post(POST, json=other).json() == {**other, "records": []}
    for body in ({**OWNER, "data": {}}, {**OWNER, "game": "wuwa"}, {"uid": OWNER["uid"]}):
        result = client.post(POST, json=body)
        assert result.status_code == 422 and result.headers["Cache-Control"] == "no-store"
        assert OWNER["uid"] not in result.text and FIRST not in result.text


def test_preview_cancel_hold_noop_and_existing_path_never_replace_data(client, exchange):
    run, target, calls = exchange
    save(client, OWNER, export(site_row(FIRST), server=OWNER["server"]), 1)
    assert run(backup(), preview=True)[0]["ready"] == 1
    assert run(backup(), answer="취소")[0]["ready"] == 1
    no_new = backup()
    store(no_new)["items"]["12001"] = [
        rng_signal(uid=FIRST, id=1401, gachaType=12001, gacha=12101, rarity=4, timestamp=STAMP * 1000),
    ]
    assert run(no_new)[0]["matched"] == 1 and calls == ["호스트"]
    store(no_new)["items"]["12001"][0]["manual"] = True
    assert run(no_new, code=2)[0]["held"] == 1 and calls == ["호스트"]
    run(backup(), code=2, extra=["--apply"])
    assert not target.exists() and not calls
    target.write_bytes(b"original")
    run(backup(), code=2)
    assert target.read_bytes() == b"original"


def test_cli_rejects_wrong_profile_and_service_errors_without_disclosure(client, exchange, monkeypatch):
    run, target, calls = exchange
    foreign = backup()
    store(foreign)["region"] = "prod_gf_us"
    run(foreign, code=2)
    assert not calls and not target.exists()

    def fail():
        raise OSError(f"{FIRST} {OWNER['uid']} {target}")

    save(client, OWNER, export(site_row(FIRST), server=OWNER["server"]), 1)
    monkeypatch.setattr(gacha_catalog_sources, "rngmoe_config", fail)
    run(backup(), code=2)
    assert calls == ["호스트"] and not target.exists()
    monkeypatch.setattr(probe, "_post_history", lambda *args: {**OWNER, "uid": "456", "records": []})
    run(backup(), code=2)
    assert not target.exists()


def test_only_public_settings_url_can_be_fetched(monkeypatch):
    import requests
    from test_gacha_catalog import check_public_request, reply

    url = "https://zzz.rng.moe/api/v1/gacha/config?game=zzz"

    def get(session, address, **options):
        assert address == url
        check_public_request(session, address, options)
        return reply(json.dumps(config()).encode())

    monkeypatch.setattr(requests.Session, "get", get)
    assert gacha_catalog_sources.rngmoe_config() == config()
    with pytest.raises(ValueError):
        gacha_catalog_sources._get(url + "&uid=1")
