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
    with database.gacha_engine.begin() as conn:
        conn.execute(text("""
            CREATE TRIGGER fail_import BEFORE INSERT ON gacha_history
            WHEN EXISTS (SELECT 1 FROM gacha_history)
            BEGIN SELECT RAISE(ABORT, 'synthetic'); END
        """))
    apply_preview(client, payload, body, 500)
    assert records(client, ZZZ) == []
    assert_existing_data()
    with database.gacha_engine.begin() as conn:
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


def shifted_backups(owner):
    """101은 StarDB가 UTC 8시간 뒤, 102는 같은 순간, 나머지는 한쪽에만 있다."""
    from test_gacha_stardb import export, pull

    rng = rng_backup(owner=int(owner["uid"]), region=owner["server"])
    rng["data"]["profiles"]["7"]["stores"]["8"]["items"] = {"2001": [
        rng_signal(uid=key, id=1401, rarity=4, gachaType=2001, timestamp=1700000000000)
        for key in ("101", "102", "103")
    ]}
    site = export(*[
        pull(key, item_id="1401", rank_type="4",
             time="2023-11-15 06:13:20" if key == "102" else "2023-11-15 14:13:20")
        for key in ("101", "102", "104")
    ], uid=int(owner["uid"]))
    return rng, site


@pytest.mark.parametrize("site_first", [False, True])
def test_stardb_shift_preserves_first_records_and_only_adds_missing(client, site_first):
    owner = {**ZZZ, "uid": "123"}
    rng, site = shifted_backups(owner)
    if site_first:
        site["info"].update(export_app="stardb", version="4.1")
    first, second = [
        {**owner, "data": data, "confirm_server": True}
        for data in ((site, rng) if site_first else (rng, site))
    ]
    initial = preview(client, first)
    assert initial["new"] == 3 and "time_shifted" not in initial
    apply_preview(client, first, initial)
    original = records(client, owner)
    body = preview(client, second)
    assert (body["new"], body["duplicates"], body["time_shifted"], body["held"]) == (1, 2, 1, 0)
    assert records(client, owner) == original
    apply_preview(client, second, body)
    merged = records(client, owner)
    assert sorted(row["record_id"] for row in merged) == ["101", "102", "103", "104"]
    assert all(row in merged for row in original)
    for row in merged:
        if "timestamp_ms" in row:
            assert "source" not in row and row["timestamp_ms"] == 1700000000000
        else:
            assert row["source"] == "stardb"
            assert row["time"] == next(r["time"] for r in site["nap"][0]["list"] if r["id"] == row["record_id"])
    for payload in (first, second):
        replay = preview(client, payload)
        assert replay["duplicates"] == 3 and replay["new"] == 0
        apply_preview(client, payload, replay)
    assert records(client, owner) == merged


@pytest.mark.parametrize("changes", [
    {"time": "2023-11-14 22:13:20"}, {"time": "2023-11-15 14:13:21"},
    {"gacha_type": "3"}, {"gacha_type": "999"}, {"item_id": "999"},
    {"rank_type": "3"}, {"rank_type": None}, {"count": "2"},
])
def test_stardb_shift_rejects_other_differences_atomically(client, changes):
    owner = {**ZZZ, "uid": "123"}
    rng, site = shifted_backups(owner)
    first = {**owner, "data": rng}
    apply_preview(client, first, preview(client, first))
    original = records(client, owner)
    site["nap"][0]["list"][0].update(changes)
    second = {**owner, "data": site, "confirm_server": True}
    body = preview(client, second)
    assert body["reasons"] == ["conflict"] and body["held"] == body["new"] == 1
    assert "time_shifted" not in body
    apply_preview(client, second, body, 409)
    assert records(client, owner) == original


@pytest.mark.parametrize("missing", ["info", "version", "lang", "count", "unique_uid"])
def test_unverified_uigf_never_acquires_stardb_source_from_its_rows(client, missing):
    owner = {**ZZZ, "uid": "123"}
    rng, site = shifted_backups(owner)
    profile, = site["nap"]
    if missing == "info":
        del site["info"]
    elif missing == "version":
        site["info"]["version"] = "v4.0"
    elif missing == "lang":
        del profile["lang"]
    elif missing == "count":
        del profile["list"][0]["count"]
    else:
        site["nap"].append(dict(profile, server="eu"))
    profile["list"][0]["source"] = "stardb"
    first = {**owner, "data": site, "confirm_server": True}
    apply_preview(client, first, preview(client, first))
    original = records(client, owner)
    assert len(original) == 3 and all("source" not in row for row in original)
    second = {**owner, "data": rng}
    body = preview(client, second)
    assert body["reasons"] == ["conflict"] and "time_shifted" not in body
    apply_preview(client, second, body, 409)
    assert records(client, owner) == original


@pytest.mark.parametrize("case", ["manual", "other_app", "duplicate_rank", "other_id_conflict"])
def test_stardb_shift_cannot_hide_conflicts_in_the_same_batch(client, case):
    owner = {**ZZZ, "uid": "123"}
    rng, site = shifted_backups(owner)
    rows = site["nap"][0]["list"]
    if case == "manual":
        rng["data"]["profiles"]["7"]["stores"]["8"]["items"]["2001"][0]["manual"] = True
    elif case == "other_app":
        site["info"]["export_app"] = "Other"
    elif case == "duplicate_rank":
        rows.append(dict(rows[0], rank_type="3"))
    else:
        rows[1]["item_id"] = "999"
    first = {**owner, "data": rng}
    apply_preview(client, first, preview(client, first))
    original = records(client, owner)
    payload = {**owner, "data": site, "confirm_server": True}
    body = preview(client, payload)
    assert body["reasons"] == ["conflict"] and body["new"] == 1
    assert body.get("time_shifted", 0) == (1 if case == "other_id_conflict" else 0)
    apply_preview(client, payload, body, 409)
    assert records(client, owner) == original


def test_stardb_shift_does_not_bypass_owner_or_preview_confirmation(client):
    owner = {**ZZZ, "uid": "123"}
    rng, site = shifted_backups(owner)
    first = {**owner, "data": rng}
    apply_preview(client, first, preview(client, first))
    original = records(client, owner)
    payload = {**owner, "data": site}
    assert preview(client, payload)["held"] == 3
    payload["confirm_server"] = True
    profile, = site["nap"]
    for profiles in ([profile, profile], [dict(profile, server="eu")], [dict(profile, uid=456)]):
        other = {**payload, "data": {**site, "nap": profiles}}
        assert client.post(PATH + "/preview", json=other).status_code == 422
    shifted = preview(client, payload)
    assert shifted["time_shifted"] == 1
    # 기간과 중복 건수는 그대로지만 시각 차이가 사라졌으므로 재확인이 필요하다.
    profile["list"][0]["time"] = profile["list"][1]["time"]
    assert preview(client, payload) == {k: v for k, v in shifted.items() if k != "time_shifted"}
    apply_preview(client, payload, shifted, 409)
    assert records(client, owner) == original


def test_direct_replay_of_imported_stardb_ignores_only_source(client):
    owner = {**ZZZ, "uid": "123"}
    _, site = shifted_backups(owner)
    profile, = site["nap"]
    profile["server"] = owner["server"]
    payload = {**owner, "data": site}
    apply_preview(client, payload, preview(client, payload))
    original = records(client, owner)
    assert all(row["source"] == "stardb" for row in original)
    replay = client.post(PATH, json=payload)
    assert replay.status_code == 200 and replay.json()["inserted"] == 0
    profile["list"][0]["time"] = "2023-11-15 06:13:20"
    assert client.post(PATH, json=payload).status_code == 409
    assert records(client, owner) == original


def test_stardb_submission_and_verification_still_require_the_exact_instant(client):
    from src.core.gacha_stardb import verify_stardb_export
    from test_gacha_stardb import export

    owner = {**ZZZ, "uid": "123"}
    rng, site = shifted_backups(owner)
    first = {**owner, "data": rng}
    apply_preview(client, first, preview(client, first))
    payload = {**owner, "confirm_server": True, "format": "rng"}
    path = PATH + "/stardb/export"
    frozen = client.post(path, json={**payload, "data": export(uid=123)}).json()["data"]
    # 101은 시각이 달라 보류하고, 102만 일치하며, 103만 제출할 수 있다.
    result = client.post(path, json={**payload, "data": site}).json()
    assert result["summary"] == dict(total=3, matched=1, held=1, ready=1, reasons=["conflict"])
    assert verify_stardb_export(owner, frozen, site, confirm_server=True) == dict(
        status="partial", confirmed=1, remaining=2)


def test_cli_discloses_shifted_subset_before_import(client, tmp_path, monkeypatch, capsys):
    from tools import gacha_history_probe as probe

    owner = {**ZZZ, "uid": "123"}
    rng, site = shifted_backups(owner)
    first = {**owner, "data": rng}
    apply_preview(client, first, preview(client, first))
    path = tmp_path / "synthetic.json"
    path.write_text(json.dumps(site), encoding="utf-8")
    monkeypatch.setattr(probe, "_post_history", lambda url, data: client.post(url, json=data).json())
    monkeypatch.setattr(sys, "stdin", io.StringIO("123\n가져오기\n"))
    assert probe.main(["--file", str(path), "--game", "zzz", "--server", "asia", "--apply", "--confirm-server"]) == 0
    out, err = capsys.readouterr()
    summary, result = map(json.loads, out.splitlines())
    assert summary["uid"] == "***" and summary["duplicates"] == 2 and summary["time_shifted"] == 1
    assert "8시간" in err and result["inserted"] == 1
    assert len(records(client, owner)) == 4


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
