"""합성 명조 백업을 격리된 호스트에서 가져오고, 별도 파일로 보완한다."""
from copy import deepcopy
import io
import json
import os
import sys

import pytest

from src.core.gacha_history import read_history
from src.core.gacha_wuwatracker import prepare_wuwatracker
from test_gacha_history_import import apply_preview, preview
from test_gacha_history_storage import ITEMS, PATH, client, records, save
from tools import gacha_history_probe as probe


pytestmark = pytest.mark.usefixtures("resource_test_isolation")
OWNER = {"game": "wuwa", "server": "asia", "uid": "790123456"}
ENDPOINT = PATH + "/records"


def batch(hour=4, *, pool=1, items=ITEMS, zone="Z"):
    return [
        dict(cardPoolType=pool, resourceId=item, name=f"합성품목{item}", qualityLevel=3,
             time=f"2026-01-01T{hour:02}:00:00{zone}", group=len(items) - i, isSorted=True)
        for i, item in enumerate(items)
    ]


def single(hour=4, *, pool=1, zone="Z"):
    return batch(hour, pool=pool, items=(901,), zone=zone)


def backup(*batches):
    return {
        "playerId": OWNER["uid"], "siteVersion": "1.0.0", "version": "1.0", "date": "2026-01-01",
        "pulls": [row for rows in batches for row in rows],
    }


def history(*batches):
    return read_history(backup(*batches), **OWNER)


@pytest.fixture
def exchange(client, tmp_path, monkeypatch, capsys):
    source = tmp_path / "개인내역.json"
    target = tmp_path / "보완사본.json"
    calls = []

    def post(url, body):
        assert (url, body) == (ENDPOINT, OWNER)
        calls.append(url)
        response = client.post(url, json=body)
        assert response.status_code == 200 and response.headers["Cache-Control"] == "no-store"
        return response.json()

    monkeypatch.setattr(probe, "_post_history", post)

    def run(data, *, preview_only=False, confirm=True, answer="저장", extra=(), code=0):
        calls.clear()
        raw = json.dumps(data, ensure_ascii=False).encode()
        source.write_bytes(raw)
        args = ["--game", "wuwa", "--server", OWNER["server"], "--file", str(source)]
        args.extend(["--wuwatracker-preview"] if preview_only else ["--wuwatracker-export", str(target)])
        if confirm:
            args.append("--confirm-server")
        monkeypatch.setattr(sys, "stdin", io.StringIO(f"{OWNER['uid']}\n{answer}\n"))
        assert probe.main([*args, *extra]) == code
        out, err = capsys.readouterr()
        assert source.read_bytes() == raw
        assert not any(s in out + err for s in (
            OWNER["uid"], source.name, target.name, str(tmp_path), "합성품목", "2026-01-01",
        ))
        return json.loads(out) if out else None, err

    return run, target, calls


def test_restore_ten_keeps_every_position_and_replays_without_writes(client, exchange):
    run, target, calls = exchange
    old, missing = single(2), batch()
    full = backup(missing, old)
    payload = {**OWNER, "data": full, "confirm_server": True}
    apply_preview(client, payload, preview(client, payload))
    before = records(client, OWNER)
    result, err = run(backup(old))
    assert calls == [ENDPOINT]
    assert result == dict(total=11, matched=1, ready=10, held=0, reasons=[])
    assert "WuWa Tracker" in err and "로컬" in err and "업로드" in err
    if os.name != "nt":
        assert target.stat().st_mode & 0o777 == 0o600
    restored = json.loads(target.read_bytes())
    assert restored == full
    assert [r["resourceId"] for r in restored["pulls"][:10]].count(104) == 3
    target.unlink()
    assert run(restored)[0] == dict(total=11, matched=11, ready=0, held=0, reasons=[])
    assert not target.exists()
    payload["data"] = restored
    replay = preview(client, payload)
    assert replay["new"] == 0 and replay["duplicates"] == 11
    apply_preview(client, payload, replay)
    assert records(client, OWNER) == before


def test_backfill_across_times_and_channels_preserves_metadata_and_other_rows():
    later, earlier = single(8), single(3, zone="+00:00")
    other = single(8, pool=10)
    site = backup(later, earlier, other)
    site["options"] = {"language": "ko", "enabled": False}
    latest, middle, oldest = single(10, zone="+00:00"), batch(5), single(1)
    # 호스트에 있는 다른 배너의 08시 단건은 기존 두 배너의 08시와 별개다.
    weapon = single(8, pool=2)
    source = history(other, middle, weapon, oldest, earlier, latest)
    before = deepcopy((site, source))
    summary, merged = prepare_wuwatracker(source, site, confirm_server=True)
    assert summary == dict(total=15, matched=2, ready=13, held=0, reasons=[])
    expected = backup(latest, later, middle, earlier, oldest, weapon, other)
    assert merged == {**site, "pulls": expected["pulls"]}
    assert before == (site, source)
    summary, replay = prepare_wuwatracker(source, merged, confirm_server=True)
    assert replay is None and summary["matched"] == 15 and summary["ready"] == 0


def test_collected_fields_convert_to_utc_without_leaking_count_or_server(client, exchange):
    run, target, _ = exchange
    ten, one = batch(12, zone="+08:00"), single(11, zone="+08:00")
    for row in ten + one:
        row.update(count=1)
    save(client, OWNER, dict(playerId=OWNER["uid"], server=OWNER["server"], pulls=ten + one), 11)
    unchanged = single(2, zone="+00:00")
    summary, _ = run(backup(unchanged))
    assert summary["ready"] == 11
    output = json.loads(target.read_bytes())
    assert output == backup(batch(4), single(3), unchanged)
    assert [r["group"] for r in output["pulls"]] == [10, 9, 8, 7, 6, 5, 4, 3, 2, 1, 1, 1]


def test_same_instant_and_translated_names_do_not_replace_existing_site_fields():
    site = backup(batch(4, zone="+00:00"))
    collected = batch(12, zone="+08:00")
    for row in collected:
        row["name"] = "번역명"
    summary, result = prepare_wuwatracker(history(collected, single(1)), site, confirm_server=True)
    assert summary == dict(total=11, matched=10, ready=1, held=0, reasons=[])
    assert result == backup(site["pulls"], single(1))


def test_existing_unconfirmed_order_is_preserved_but_never_supplies_missing_ten():
    unverified = batch()
    for row in unverified:
        row.update(group=None, isSorted=False)
    site = backup(batch())
    source = history(unverified, single(2))
    summary, result = prepare_wuwatracker(source, site, confirm_server=True)
    assert summary["matched"] == 10 and summary["ready"] == 1
    assert result == backup(batch(), single(2))
    summary, result = prepare_wuwatracker(source, backup(single(2)), confirm_server=True)
    assert summary == dict(total=11, matched=1, ready=0, held=10, reasons=["wuwa_order"])
    assert result is None
    # 이미 파일 안에 있는 묶음은 순번을 새로 부여하지 않는다.
    unverified[0]["note"] = "원본 메타"
    summary, result = prepare_wuwatracker(history(batch(), single(2)), backup(unverified), confirm_server=True)
    assert summary["matched"] == 10 and result == backup(unverified, single(2))


@pytest.mark.parametrize("position", [None, 0, 1])
def test_single_pull_becomes_one_without_inventing_a_ten(position):
    source = history(single(4))
    source["records"][0].update(group=position, is_sorted=False, time="2026-01-01 04:00:00+00:00")
    summary, result = prepare_wuwatracker(source, backup(), confirm_server=True)
    assert summary["ready"] == 1 and result == backup(single(4))


@pytest.mark.parametrize("change", [
    {"group": None}, {"group": 9}, {"is_sorted": False}, {"is_sorted": None},
    {"offset_minutes": None}, {"item_id": None}, {"count": "2"}, {"rank": None},
    {"time": "2026-01-01T04:00:00.001Z"},
])
def test_any_unrepresentable_position_holds_the_entire_export(change):
    source = history(batch(), single(1))
    source["records"][0].update(change)
    summary, result = prepare_wuwatracker(source, backup(single(2)), confirm_server=True)
    assert result is None and summary["ready"] == 0 and summary["held"] == 11
    assert summary["reasons"]


@pytest.mark.parametrize("where", ["host", "site"])
def test_incomplete_ten_never_joins_partial_batches(where):
    ten = batch()
    source = history(ten[:5] if where == "host" else ten, single(2))
    site = backup(ten[5:] if where == "site" else ten)
    summary, result = prepare_wuwatracker(source, site, confirm_server=True)
    assert result is None and summary["ready"] == 0 and summary["reasons"]


@pytest.mark.parametrize("change", [{"resourceId": 999}, {"qualityLevel": 5}, {"group": 2}])
def test_same_instant_different_item_rank_or_position_is_not_a_duplicate(change):
    data = backup(batch())
    data["pulls"][0].update(change)
    summary, result = prepare_wuwatracker(history(batch(), single(1)), data, confirm_server=True)
    assert result is None and summary["ready"] == 0 and summary["reasons"]
    assert (summary["matched"], summary["held"]) == (0, 11)


def test_cannot_reorder_existing_groups_to_hide_a_conflict():
    out_of_order = backup(single(1), single(2))
    before = deepcopy(out_of_order)
    summary, result = prepare_wuwatracker(history(single(3)), out_of_order, confirm_server=True)
    assert result is None and summary["reasons"] == ["wuwa_order"] and out_of_order == before


def test_wrong_profiles_formats_and_non_boolean_confirmation_are_not_accepted():
    source = history(single())
    for changes in ({"server": "eu"}, {"playerId": "790123455"}, {"game": "zzz"},
                    {"profiles": {}}, {"date": ""}):
        with pytest.raises(ValueError):
            prepare_wuwatracker(source, {**backup(single(1)), **changes}, confirm_server=True)
    with pytest.raises(ValueError):
        prepare_wuwatracker(source, backup(single(1)), confirm_server=1)
    with pytest.raises(ValueError):
        prepare_wuwatracker({**source, "game": "zzz"}, backup(single(1)), confirm_server=True)


def test_cli_server_confirmation_preview_cancel_and_existing_file_protection(client, exchange):
    run, target, calls = exchange
    save(client, OWNER, dict(backup(single()), server=OWNER["server"]), 1)
    data = backup(single(2))
    assert run(data, confirm=False, code=2)[0]["held"] == 1
    assert run(dict(data, server="asia"), preview_only=True, confirm=False)[0]["ready"] == 1
    assert run(data, preview_only=True)[0]["ready"] == 1 and calls == [ENDPOINT]
    assert run(data, answer="취소")[0]["ready"] == 1
    assert not target.exists()
    target.write_bytes(b"existing")
    run(data, code=2)
    assert target.read_bytes() == b"existing"


def test_cli_rejects_conflicts_wrong_owner_other_modes_and_nonlocal_fields(client, exchange, monkeypatch):
    run, target, calls = exchange
    save(client, OWNER, dict(backup(single()), server=OWNER["server"]), 1)
    data = backup(single())
    data["pulls"][0]["resourceId"] = 902
    assert run(data, code=2)[0]["held"] == 1
    run(dict(data, playerId="123"), code=2)
    for extra in (["--apply"], ["--rngmoe-preview"], ["--stardb-format", "rng"]):
        run(data, extra=extra, code=2)
        assert calls == []
    other = {**OWNER, "uid": "123"}
    assert client.post(ENDPOINT, json=other).json() == {**other, "records": []}
    response = client.post(ENDPOINT, json={**OWNER, "data": data})
    assert response.status_code == 422 and response.headers["Cache-Control"] == "no-store"
    assert OWNER["uid"] not in response.text
    monkeypatch.setattr(probe, "_post_history", lambda *args: {**other, "records": []})
    run(data, code=2)

    def offline(*args):
        raise OSError(f"{OWNER['uid']} {target}")

    monkeypatch.setattr(probe, "_post_history", offline)
    run(data, code=2)
    assert not target.exists()
