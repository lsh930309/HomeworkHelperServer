"""합성 백업을 격리 API로 미리 보고 사용자 확인 뒤에만 저장한다."""

import io
import json
import sys
from datetime import datetime, timezone

import pytest

from test_gacha_history import rng_backup, rng_signal
from test_gacha_history_storage import ITEMS, PATH, WUWA, ZZZ, client, pulls, records, signals


def preview(client, payload):
    response = client.post(PATH + "/preview", json=payload)
    assert response.status_code == 200, response.text
    body = response.json()
    assert {k: body[k] for k in WUWA} == {k: payload[k] for k in WUWA}
    assert body["total"] == body["new"] + body["duplicates"] + body["held"]
    return body


def apply_preview(client, payload, body, status=200):
    response = client.post(PATH + "/import", json={**payload, "expected": body})
    assert response.status_code == status, response.text
    if status == 200:
        assert response.json()["inserted"] == body["new"]


def test_preview_confirm_and_read(client):
    data = pulls()
    del data["server"]
    payload = {**WUWA, "data": data, "confirm_server": True}
    body = preview(client, payload)
    assert body["new"] == body["total"] == 10
    instant = datetime(2026, 1, 1, 4, tzinfo=timezone.utc)
    assert datetime.fromisoformat(body["start"]) == datetime.fromisoformat(body["end"]) == instant
    assert records(client, WUWA) == []
    apply_preview(client, payload, body)
    assert [row["item_id"] for row in records(client, WUWA)] == list(map(str, ITEMS))
    replay = preview(client, payload)
    assert replay["duplicates"] == 10 and replay["new"] == 0
    apply_preview(client, payload, replay)
    assert len(records(client, WUWA)) == 10


def test_missing_server_and_partial_pages_need_resolution(client):
    data = pulls()
    del data["server"]
    payload = {**WUWA, "data": data}
    assert client.post(PATH, json={**payload, "confirm_server": True}).status_code == 422
    assert client.post(PATH + "/preview", json={**payload, "confirm_server": "yes"}).status_code == 422
    held = preview(client, payload)
    assert held["held"] == 10 and held["reasons"]
    apply_preview(client, payload, held, 409)
    payload["confirm_server"] = True
    data["pulls"] = data["pulls"][:5]
    partial = preview(client, payload)
    assert partial["held"] == 5 and partial["reasons"]
    apply_preview(client, payload, partial, 409)
    assert records(client, WUWA) == []


@pytest.mark.parametrize("changes", [{"uid": "1"}, {"server": "eu"}, {"data": {"encrypted": True}}])
def test_explicit_confirmation_cannot_override_wrong_owner_or_bad_file(client, changes):
    payload = {**WUWA, "data": pulls(), "confirm_server": True, **changes}
    assert client.post(PATH + "/preview", json=payload).status_code == 422
    assert records(client, WUWA) == []


def test_missing_or_stale_preview_cannot_apply(client):
    payload = {**ZZZ, "data": signals("1", "2")}
    body = preview(client, payload)
    assert client.post(PATH + "/import", json=payload).status_code == 422
    assert records(client, ZZZ) == []
    other = {**ZZZ, "data": signals("1")}
    apply_preview(client, other, preview(client, other))
    apply_preview(client, payload, body, 409)
    assert [row["record_id"] for row in records(client, ZZZ)] == ["1"]


def test_existing_id_conflict_blocks_other_additions(client):
    original = {**ZZZ, "data": signals("11")}
    apply_preview(client, original, preview(client, original))
    incoming = {**ZZZ, "data": signals("12", "11")}
    incoming["data"]["list"][1]["item_id"] = "999"
    body = preview(client, incoming)
    assert body["held"] == 1 and body["reasons"]
    apply_preview(client, incoming, body, 409)
    assert [row["record_id"] for row in records(client, ZZZ)] == ["11"]


def test_failed_import_rolls_back_and_can_retry(client):
    from sqlalchemy import text
    from src.data import database
    from test_gacha_history_storage import assert_existing_data, seed_existing_data

    seed_existing_data()
    payload = {**ZZZ, "data": signals("31", "32")}
    body = preview(client, payload)
    with database.engine.begin() as conn:
        conn.execute(text("""
            CREATE TRIGGER fail_import BEFORE INSERT ON gacha_history
            WHEN EXISTS (SELECT 1 FROM gacha_history)
            BEGIN SELECT RAISE(ABORT, 'synthetic'); END
        """))
    apply_preview(client, payload, body, 500)
    assert records(client, ZZZ) == []
    assert_existing_data()
    with database.engine.begin() as conn:
        conn.execute(text("DROP TRIGGER fail_import"))
    apply_preview(client, payload, body)
    assert [r["record_id"] for r in records(client, ZZZ)] == ["31", "32"]


@pytest.mark.parametrize("reverse", [False, True])
def test_rng_and_uigf_merged_in_either_order(client, reverse):
    owner = {**ZZZ, "uid": "123"}
    rng = rng_backup(rng_signal(uid="101", timestamp=1700000000000), rng_signal(uid="102"))
    nap = {"uid": 123, "timezone": 8, "lang": "ko-kr", "list": [
        {"id": key, "item_id": "1420", "gacha_type": "1", "gacha_id": "1234567",
         "time": "2023-11-15 06:13:20", "name": "합성", "rank_type": "3"}
        for key in ("101", "103")
    ]}
    uigf = {"nap": [{"uid": 999, "timezone": 8, "list": []}, nap], "hkrpg": []}
    for index, data in enumerate((uigf, rng) if reverse else (rng, uigf)):
        payload = {**owner, "data": data, "confirm_server": True}
        body = preview(client, payload)
        assert (body["new"], body["duplicates"], body["held"]) == (2 - index, index, 0)
        apply_preview(client, payload, body)
    assert sorted(row["record_id"] for row in records(client, owner)) == ["101", "102", "103"]
    assert records(client, {**owner, "uid": "999"}) == []


# 합성 프로필 1, 2의 items_11에 각각 기록 91, 92를 한 건씩 넣어
# LZString compressToUTF16으로 인코딩한 고정 입력이다. 실제 사용자 백업은 쓰지 않는다.
SRS = "srs" + bytes.fromhex(
    "1be1082340bc0f8033245826607301bc20371424309401f804500b844330520a207f00541022"
    "330210b26422703d65282b89002940bb0146148c50425152602f5100212c004d003b51c60858"
    "36684470658167600dca0035673f4ca0272e1d4d1d2112b76823182018fd31f00750102c3020"
    "58311c51743e2f301b3c04ac2c6600e26023585c29c90f5a04224b600a014021317001947d14"
    "392532ba49be6bcf545118a34dbc2076465b36b104556e3378120695435c74711901115c3d29"
    "16b518ea65d273f005e55e4a10200020"
).decode("utf-16-be")


@pytest.mark.parametrize("reverse", [False, True])
def test_srs_profile_and_stardb_hsr_share_only_selected_record(client, tmp_path, reverse):
    from src.core.gacha_history import SRSProfileRequired, read_backup_file

    path = tmp_path / "synthetic.dat"
    path.write_text(SRS, encoding="utf-8")
    owner = {**ZZZ, "game": "hsr"}
    with pytest.raises(SRSProfileRequired) as exc:
        read_backup_file(path, uid=owner["uid"])
    assert set(exc.value.keys) == {"1", "2"}
    with pytest.raises(ValueError):
        read_backup_file(path, uid=owner["uid"], srs_profile="3")
    srs = read_backup_file(path, uid=owner["uid"], srs_profile="1")
    assert preview(client, {**owner, "data": srs})["held"] == 1
    uigf = {
        "nap": [{"uid": owner["uid"], "list": []}],
        "hkrpg": [{"uid": owner["uid"], "timezone": 8, "list": [
            {"id": "91", "item_id": "3001", "gacha_id": "2001", "gacha_type": "11",
             "time": "2023-11-15 06:13:20"}
        ]}],
    }
    for index, data in enumerate((uigf, srs) if reverse else (srs, uigf)):
        payload = {**owner, "data": data, "confirm_server": True}
        body = preview(client, payload)
        assert (body["new"], body["duplicates"], body["held"]) == (1 - index, index, 0)
        apply_preview(client, payload, body)
    assert [row["record_id"] for row in records(client, owner)] == ["91"]
    assert records(client, ZZZ) == []


@pytest.mark.parametrize("raw", [SRS[:-6], '{"encrypted":"unreadable"}',
                                  '{"playerId":"1","playerId":"2","pulls":[]}'])
def test_unreadable_backup_does_not_become_empty_history(tmp_path, raw):
    from src.core.gacha_history import read_backup_file

    path = tmp_path / "synthetic.backup"
    path.write_text(raw, encoding="utf-8")
    with pytest.raises(ValueError) as exc:
        read_backup_file(path)
    assert str(path) not in str(exc.value)
    assert path.read_text(encoding="utf-8") == raw


@pytest.mark.parametrize("mode,answer,inserted", [
    ("--preview", "가져오기", 0), ("--apply", "취소", 0), ("--apply", "가져오기", 10),
])
def test_cli_only_applies_the_shown_input(client, tmp_path, monkeypatch, capsys, mode, answer, inserted):
    from tools import gacha_history_probe as probe

    path = tmp_path / "synthetic.json"
    path.write_text(json.dumps(pulls()), encoding="utf-8")
    calls = []

    def post(url, payload):
        calls.append(url)
        response = client.post(url, json=payload)
        assert response.status_code == 200
        if url.endswith("/preview"):
            # 사용자가 확인하는 사이 원본 경로의 파일이 바뀌어도 처음 본 자료만 반영한다.
            path.write_text("{}", encoding="utf-8")
        return response.json()

    monkeypatch.setattr(probe, "_post_history", post)
    monkeypatch.setattr(sys, "stdin", io.StringIO(WUWA["uid"] + "\n" + answer + "\n"))
    assert probe.main(["--file", str(path), "--game", "wuwa", "--server", "asia", mode]) == 0
    out, err = capsys.readouterr()
    summary = json.loads(out.splitlines()[0])
    assert summary["new"] == 10 and summary["uid"] == "***"
    assert str(path) not in out + err and "품목101" not in out + err
    assert calls == [PATH + "/preview"] + ([PATH + "/import"] if inserted else [])
    assert len(records(client, WUWA)) == inserted
