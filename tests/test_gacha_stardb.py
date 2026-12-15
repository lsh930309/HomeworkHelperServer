"""합성 StarDB 자료를 격리 DB와 대조한다. 외부 요청이나 실제 계정은 사용하지 않는다."""

import io
import json
import os
import sys
from contextlib import contextmanager
from copy import deepcopy
from types import SimpleNamespace

import pytest

from test_gacha_history import rng_signal
from test_gacha_history_storage import PATH, client, records, save, signals


pytestmark = pytest.mark.usefixtures("resource_test_isolation")
OWNER = dict(game="zzz", server="prod_gf_jp", uid="123456789")
PREVIEW = PATH + "/stardb/preview"
EXPORT = PATH + "/stardb/export"
FIRST, SECOND, THIRD = ("9007199254740992001", "9007199254740992002", "9007199254740992003")


def pull(key, **changes):
    return {"id": key, "item_id": "1401", "gacha_type": "2", "time": "2026-06-01 12:00:00",
            "count": "1", **changes}


def export(*rows, **profile):
    return {
        "info": {"version": "v4.1", "export_timestamp": 1800000000,
                 "export_app": "StarDB", "export_app_version": "1.0"},
        "nap": [{"uid": int(OWNER["uid"]), "timezone": 8, "lang": "ko-kr", "list": list(rows), **profile}],
    }


def history(client):
    return {**OWNER, "records": records(client, OWNER)}


def test_preview_is_local_and_only_reports_selected_account_totals(client):
    save(client, OWNER, export(pull(FIRST), pull(SECOND, time="2026-06-01 11:59:59"), server=OWNER["server"]), 2)
    other = {**OWNER, "uid": "222222222"}
    save(client, other, signals(THIRD, owner=other), 1)
    before = history(client)
    remote = export(pull(FIRST, time="2026-06-01 13:00:00"), timezone=9)
    remote["nap"].append(export(pull(SECOND), uid=int(other["uid"]))["nap"][0])
    remote["hkrpg"] = [{"uid": int(OWNER["uid"]), "list": [pull(SECOND)]}]
    response = client.post(PREVIEW, json={**OWNER, "data": remote, "confirm_server": True})
    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == dict(total=2, matched=1, ready=1, held=0, reasons=[])
    result = client.post(EXPORT, json={**OWNER, "data": remote, "confirm_server": True})
    assert result.status_code == 200 and result.headers["Cache-Control"] == "no-store"
    assert result.json()["summary"] == response.json()
    batch = result.json()["data"]
    assert set(batch) == {"info", "nap"}
    assert batch["info"]["version"] == "v4.1" and batch["info"]["export_app"] == "HomeworkHelperServer"
    assert int(batch["info"]["export_timestamp"]) > 0 and batch["info"]["export_app_version"]
    profile, = batch["nap"]
    assert str(profile["uid"]) == OWNER["uid"] and profile["timezone"] == 9
    row, = profile["list"]
    assert row["id"] == SECOND and row["time"] == "2026-06-01 12:59:59"
    assert row["item_type"] in ("Agents", "Character")
    assert FIRST not in result.text and other["uid"] not in result.text
    # 제출 파일을 사이트 백업으로 다시 사용하면 미반영 기록을 중복으로 오인하게 된다.
    assert client.post(EXPORT, json={**OWNER, "data": batch, "confirm_server": True}).status_code == 422
    assert history(client) == before


def test_server_confirmation_does_not_authorize_other_owners_or_uploads(client):
    save(client, OWNER, export(pull(FIRST), server=OWNER["server"]), 1)
    payload = {**OWNER, "data": export(pull(SECOND))}
    held = client.post(PREVIEW, json=payload).json()
    assert held == dict(total=1, matched=0, ready=0, held=1, reasons=["server_unconfirmed"])
    assert client.post(EXPORT, json=payload).json() == {"summary": held, "data": None}
    ambiguous = export(pull(FIRST))
    ambiguous["nap"] *= 2
    foreign = export(pull(SECOND))
    foreign["info"]["export_app"] = "OtherUIGF"
    unidentified = export(pull(SECOND))
    del unidentified["info"]["export_app"]
    for changes in (
        {"game": "hsr"}, {"game": "wuwa"}, {"uid": "222222222"}, {"data": ambiguous},
        {"data": foreign}, {"data": unidentified},
        {"data": export(pull(FIRST), server="prod_gf_us")}, {"data": {"nap": []}},
        {"confirm_server": "false"}, {"site": "elsewhere"}, {"public": True}, {"force": True},
        {"format": "zzz"}, {"format": None}, {"format": ["rng"]}, {"format": True},
        {"format": "rng", "uid": "222222222"}, {"format": "rng", "data": foreign},
        {"format": "rng", "data": export(pull(SECOND), server="prod_gf_us")},
    ):
        for url in (PREVIEW, EXPORT):
            result = client.post(url, json={**payload, "confirm_server": True, **changes})
            assert result.status_code == 422 and result.headers["Cache-Control"] == "no-store"
            assert not any(value in result.text for value in (OWNER["uid"], FIRST, SECOND))
    assert [r["record_id"] for r in records(client, OWNER)] == [FIRST]


def test_unrepresentable_rows_do_not_get_defaults(client):
    from src.core.gacha_stardb import prepare_stardb

    save(client, OWNER, export(pull(SECOND), server=OWNER["server"]), 1)
    complete = history(client)
    remote = export(pull(THIRD, time="2026-06-02 12:00:00"))
    for changes, reason in (
        ({"count": "0"}, "invalid_count"), ({"count": "2"}, "invalid_count"),
        ({"offset_minutes": None}, "missing_timezone"),
        ({"record_id": str(2**63)}, "invalid_id"), ({"item_id": str(2**31)}, "invalid_id"),
        ({"item_id": "1999"}, "unknown_item"), ({"rank": "2"}, "unknown_item"),
        ({"banner_type": "7"}, "unknown_banner"),
        ({"banner_type": "5"}, "unknown_item"), ({"item_id": "54001"}, "unknown_item"),
        ({"manual": True}, "manual"), ({"banner_type": "9999"}, "unknown_banner"),
        ({"time": "2026-06-01 12:00:00.123"}, "precision_loss"),
    ):
        local = deepcopy(complete)
        local["records"][0].update(changes)
        summary, candidates = prepare_stardb(local, remote, confirm_server=True)
        assert summary["total"] == summary["held"] == 1
        assert reason in summary["reasons"] and candidates is None
    assert history(client) == complete


def test_already_synced_live_and_rng_pulls_do_not_need_export_defaults(client):
    from src.core.gacha_stardb import prepare_stardb

    save(client, OWNER, signals(FIRST, owner=OWNER), 1)
    rows = [pull(FIRST, item_id="007", time="2026-01-01 12:00:00")]
    items = {}
    channels = ((1001, 1), (2001, 2), (3001, 3), (5001, 5), (12001, 102), (13001, 103))
    for key, (rng, game) in enumerate(channels, 1):
        items[str(rng)] = [rng_signal(uid=str(key), gachaType=rng, timestamp=1700000000000)]
        # rng.moe의 gacha와 UIGF의 gacha_id는 서로 다른 번호 체계다.
        rows.append(pull(str(key), item_id="1420", gacha_type=str(game),
                         gacha_id="307", time="2023-11-15 06:13:20"))
    site = {"region": OWNER["server"], "items": items}
    profile = {"bindUid": int(OWNER["uid"]), "stores": {"8": site}}
    save(client, OWNER, {"game": "zzz", "version": 1, "data": {"profiles": {"7": profile}}}, 6)
    local = history(client)
    assert all(not row.get("lang") and row["count"] is None for row in local["records"])
    summary, batch = prepare_stardb(local, export(*rows), confirm_server=True)
    assert summary == dict(total=7, matched=7, ready=0, held=0, reasons=[])
    assert batch is None
    rows[2]["gacha_type"] = "3"
    changed, batch = prepare_stardb(local, export(*rows), confirm_server=True)
    assert changed == dict(total=7, matched=6, ready=0, held=1, reasons=["conflict"])
    assert batch is None and history(client) == local


def test_old_channel_codes_share_cutoff_and_match_reopened_zzz_profiles(client):
    from src.core.gacha_stardb import verify_stardb_export

    standard = pull(FIRST, gacha_type="2")
    agent = pull(SECOND, gacha_type="12001")
    engine = pull(THIRD, gacha_type="103", item_id="14140")
    save(client, OWNER, export(standard, agent, engine, server=OWNER["server"]), 3)
    site = export(pull("4", gacha_type="2001"), pull("5", gacha_type="12001", time="2026-06-02 12:00:00"))
    result = client.post(EXPORT, json={**OWNER, "data": site, "confirm_server": True}).json()
    assert result["summary"] == dict(total=3, matched=0, ready=2, held=1, reasons=["not_older"])
    assert [(r["id"], r["gacha_type"]) for r in result["data"]["nap"][0]["list"]] == [
        (SECOND, "102"), (THIRD, "103")]
    after = export(agent, dict(engine, gacha_type="13001"))
    assert verify_stardb_export(OWNER, result["data"], after, confirm_server=True) == dict(
        status="confirmed", confirmed=2, remaining=0)


@pytest.mark.parametrize("changes", [
    {"item_id": "1420"}, {"time": "2026-06-01 12:00:01"}, {"gacha_type": "3"}, {"gacha_id": "305"},
    {"rank_type": "3"},
])
def test_same_record_id_with_other_content_is_a_conflict(client, changes):
    from src.core.gacha_stardb import prepare_stardb

    save(client, OWNER, export(pull(FIRST, gacha_id="307", rank_type="4"), server=OWNER["server"]), 1)
    summary, candidates = prepare_stardb(history(client), export(pull(FIRST, **changes)), confirm_server=True)
    assert summary == dict(total=1, matched=0, ready=0, held=1, reasons=["conflict"])
    assert candidates is None


def test_export_live_and_rng_pulls_omit_absent_metadata_and_foreign_banner_id(client):
    live = signals(FIRST, owner=OWNER)
    live["list"][0].update(item_id="1401", rank_type="4", name="원본 언어 미상")
    save(client, OWNER, live, 1)
    items = {"3001": [rng_signal(uid=SECOND, id=14140, gachaType=3001, rarity=4, timestamp=1700000000000)]}
    site = {"region": OWNER["server"], "items": items}
    profile = {"bindUid": int(OWNER["uid"]), "stores": {"8": site}}
    save(client, OWNER, {"game": "zzz", "version": 1, "data": {"profiles": {"7": profile}}}, 1)
    before = history(client)
    result = client.post(EXPORT, json={**OWNER, "data": export(), "confirm_server": True}).json()
    assert result["summary"] == dict(total=2, matched=0, ready=2, held=0, reasons=[])
    profile, = result["data"]["nap"]
    weapon, agent = profile["list"]
    assert (weapon["id"], weapon["item_type"], weapon["item_id"], weapon["gacha_type"]) == (
        SECOND, "W-Engines", "14140", "3")
    assert weapon["time"] == "2023-11-15 06:13:20" and "gacha_id" not in weapon
    assert agent["id"] == FIRST and agent["item_type"] in ("Agents", "Character")
    assert all("count" not in row and "name" not in row for row in profile["list"])
    assert history(client) == before


def test_candidates_stop_strictly_before_each_pool_first_time_and_keep_past_pulls(client):
    from src.core.gacha_stardb import prepare_stardb

    oldest = pull(THIRD, time="2026-06-01 10:00:00", name="앨리스")
    past = pull(FIRST, time="2026-06-01 11:59:59")
    same = pull("4")
    newer = pull("5", time="2026-06-01 12:00:01")
    bangboo = pull("6", gacha_type="5", item_id="54001", time="2026-06-02 12:00:00")
    engine = pull("7", gacha_type="1", item_id="14140")
    save(client, OWNER, export(newer, same, past, pull(SECOND), oldest, bangboo, engine, server=OWNER["server"]), 7)
    before = history(client)
    # 최신순으로 받은 배너 2의 최초 시각을 기준으로 한다. 다른 UID는 기준에 영향을 주지 않는다.
    remote = export(pull("8", time="2026-06-02 12:00:00"), pull(SECOND))
    remote["nap"].append(export(pull(FIRST, time="2025-01-01 00:00:00"), uid=222222222)["nap"][0])
    summary, candidates = prepare_stardb(before, remote, confirm_server=True)
    assert summary == dict(total=7, matched=1, ready=4, held=2, reasons=["not_older"])
    assert set(candidates) == {"nap"}
    profile, = candidates["nap"]
    assert profile["uid"] == int(OWNER["uid"])
    assert profile["lang"] == "ko-kr" and profile["timezone"] == 8
    assert [row["id"] for row in profile["list"]] == [THIRD, FIRST, "7", "6"]
    assert [row["item_type"] for row in profile["list"][2:]] == ["W-Engines", "Bangboo"]
    assert all(row["count"] == "1" for row in profile["list"])
    replay, batch = prepare_stardb(before, export(pull(SECOND), oldest, past, bangboo, engine), confirm_server=True)
    assert replay == dict(total=7, matched=5, ready=0, held=2, reasons=["not_older"])
    assert batch is None
    assert history(client) == before


def test_local_catalog_supports_new_items_but_conflicting_evidence_holds_them(client, monkeypatch):
    from src.core import gacha_stardb

    # 내장 이름이 없다고 숫자 길이로 품목 종류를 판단할 수 없다.
    save(client, OWNER, export(pull(FIRST, item_id="9999", rank_type="4"), server=OWNER["server"]), 1)
    payload = {**OWNER, "data": export(), "confirm_server": True}
    assert client.post(EXPORT, json=payload).json()["data"] is None

    def cached(game, item_id):
        assert (game, item_id) == ("zzz", "9999")
        return dict(kind="weapon", rank="4", name="새 엔진", hero=False)

    monkeypatch.setattr(gacha_stardb, "read_catalog_item", cached)
    batch = client.post(EXPORT, json=payload).json()["data"]
    assert batch["nap"][0]["list"][0]["item_type"] == "W-Engines"
    # StarDB의 RNG 입력은 12000 미만의 ID를 모두 에이전트로 처리한다.
    rng = client.post(EXPORT, json={**payload, "format": "rng"}).json()
    assert rng["data"] is None and rng["summary"]["reasons"] == ["unknown_item"]
    payload["data"] = export(pull(SECOND, gacha_type="1", item_id="9999", item_type="Agents"))
    result = client.post(EXPORT, json=payload).json()
    assert result["data"] is None and "unknown_item" in result["summary"]["reasons"]


def test_replay_requires_independent_account_and_record_evidence(client):
    from src.core.gacha_stardb import assess_stardb_result

    first = pull(FIRST, time="2026-06-02 12:00:00")
    save(client, OWNER, export(first, pull(SECOND), pull(THIRD), server=OWNER["server"]), 3)
    before = history(client)
    remote = export(first)

    def assess(status, body=None, after=None):
        return assess_stardb_result(before, remote, status, body, after=after, confirm_server=True)

    for status, outcome in ((400, "rejected"), (403, "forbidden"), (None, "unverified")):
        result = assess(status)
        assert result["status"] == outcome and result["confirmed"] == 0
    empty = dict(imported=0, unchanged=0, skipped_uids=0, skipped_records=0)
    response = dict(hsr=empty, gi=empty, zzz=dict(empty, imported=2))
    # 200 응답이나 예상 건수만으로 반영됐다고 단정하지 않는다.
    assert assess(200, response)["status"] == "unverified"
    complete = export(first, pull(SECOND), pull(THIRD))
    wrong_owner = export(first, pull(SECOND), pull(THIRD), uid=222222222)
    assert assess(200, response, wrong_owner)["status"] == "unverified"
    assert assess(None, after=complete)["status"] == "confirmed"
    assert assess(200, response, complete)["confirmed"] == 2

    partial = export(first, pull(SECOND), pull(THIRD, item_id="1420"))
    for counts in (dict(empty, imported=1, skipped_records=1), dict(empty, unchanged=2),
                   dict(empty, skipped_uids=1, skipped_records=2)):
        result = assess(200, dict(response, zzz=counts), partial)
        assert result["counts"] == counts
        assert (result["status"], result["confirmed"], result["remaining"]) == ("partial", 1, 1)
    for invalid in ({"zzz": empty}, dict(response, zzz=dict(empty, imported=True)),
                    dict(response, zzz=dict(empty, skipped_records=-1))):
        assert assess(200, invalid)["counts"] is None
    assert history(client) == before


def test_cli_previews_only_local_counts_and_hides_private_fields(client, tmp_path, monkeypatch, capsys):
    from tools import gacha_history_probe as probe

    save(client, OWNER, signals(FIRST, owner=OWNER), 1)
    path = tmp_path / "private-example.json"
    path.write_text(json.dumps(export(pull(SECOND, name="private-item"))), encoding="utf-8")
    calls = []

    def post(url, payload):
        calls.append((url, payload.get("format")))
        return client.post(url, json=payload).json()

    monkeypatch.setattr(probe, "_post_history", post)
    monkeypatch.setattr(sys, "stdin", io.StringIO(OWNER["uid"] + "\n"))
    args = ["--game", "zzz", "--server", OWNER["server"], "--file", str(path),
            "--stardb-preview", "--confirm-server"]
    assert probe.main(args) == 0
    out, err = capsys.readouterr()
    assert not any(value in out + err for value in (OWNER["uid"], str(path), FIRST, SECOND, "private-item"))
    assert json.loads(out)["held"] == 1 and "공개" in err and "전송하지" in err
    for extra in ("--apply", "--enable-auto", "--preview", "--live"):
        assert probe.main(args + [extra]) == 2
    monkeypatch.setattr(sys, "stdin", io.StringIO(OWNER["uid"] + "\n"))
    assert probe.main(args + ["--stardb-format", "rng"]) == 0
    out, err = capsys.readouterr()
    assert "복원" in err and not any(value in out + err for value in (OWNER["uid"], str(path), FIRST, SECOND))
    assert probe.main(["--game", "zzz", "--stardb-format", "rng", "--enable-auto"]) == 2
    assert probe.main(args + ["--stardb-before", str(path)]) == 2
    assert calls == [(PREVIEW, None), (PREVIEW, "rng")]

    def offline(*args):
        raise OSError(f"{OWNER['uid']} {path}")

    monkeypatch.setattr(probe, "_post_history", offline)
    monkeypatch.setattr(sys, "stdin", io.StringIO(OWNER["uid"] + "\n"))
    assert probe.main(args) == 2
    out, err = capsys.readouterr()
    assert not out and err and OWNER["uid"] not in err and str(path) not in err


@pytest.fixture
def exchange_cli(client, tmp_path, monkeypatch, capsys):
    from tools import gacha_history_probe as probe

    source = tmp_path / "site-private.json"
    baseline = tmp_path / "before-private.json"
    target = tmp_path / "submission-private.json"
    calls = []

    def post(url, payload):
        assert url == EXPORT
        calls.append(url)
        response = client.post(url, json=payload)
        response.raise_for_status()
        return response.json()

    def run(backup, *, verify=False, before=None, confirm=True, answer="내보내기", code=0, fmt=None):
        source.write_text(json.dumps(backup), encoding="utf-8")
        monkeypatch.setattr(sys, "stdin", io.StringIO(OWNER["uid"] + "\n" + answer + "\n"))
        args = ["--game", "zzz", "--server", OWNER["server"], "--file", str(source),
                "--stardb-verify" if verify else "--stardb-export", str(target)]
        if confirm:
            args.append("--confirm-server")
        if fmt:
            args.extend(["--stardb-format", fmt])
        if before is not None:
            baseline.write_text(json.dumps(before), encoding="utf-8")
            args.extend(["--stardb-before", str(baseline)])
        calls.clear()
        assert probe.main(args) == code
        out, err = capsys.readouterr()
        assert calls == ([] if verify else [EXPORT])
        assert not any(value in out + err for value in (
            OWNER["uid"], FIRST, SECOND, THIRD, source.name, target.name, baseline.name, "private-item", str(tmp_path),
        ))
        assert source.read_text(encoding="utf-8") == json.dumps(backup)
        if before is not None:
            assert baseline.read_text(encoding="utf-8") == json.dumps(before)
        if not verify and out:
            assert "공개" in err and "전송하지" in err
            if fmt == "rng":
                assert "rng.moe" in err and "복원" in err
        return json.loads(out) if out else None

    monkeypatch.setattr(probe, "_post_history", post)
    return target, run


def test_cli_rng_checks_first_addition_then_remaining_without_changing_earlier_rows(client, exchange_cli):
    target, run = exchange_cli
    first, second, third = pull(FIRST), pull(SECOND), pull(THIRD)
    before = export(first)
    before["nap"].append(export(pull(SECOND), uid=222222222)["nap"][0])
    save(client, OWNER, export(first, second, server=OWNER["server"]), 2)
    assert run(before, fmt="rng")["ready"] == 1
    initial = target.read_bytes()
    after = export(second, first)
    expected = dict(status="confirmed", confirmed=1, remaining=0, newly_confirmed=1,
                    changed=0, lost=0, unexpected=0, profile_unchanged=True)
    assert run(after, verify=True, before=before) == expected
    assert target.read_bytes() == initial

    # 검증한 파일을 보존하고 다음 제출 때는 직전 사후 백업을 기준으로 삼는다.
    target.rename(target.with_name("first.json"))
    save(client, OWNER, export(third, server=OWNER["server"]), 1)
    assert run(after, fmt="rng") == dict(total=3, matched=2, ready=1, held=0, reasons=[])
    assert run(export(first, third, second), verify=True, before=after) == expected


def test_cli_matching_submission_does_not_prove_new_insertion_or_site_preservation(client, exchange_cli):
    _, run = exchange_cli
    old, new = pull(FIRST), pull(SECOND)
    save(client, OWNER, export(new, server=OWNER["server"]), 1)
    assert run(export(old), fmt="rng")["ready"] == 1
    # 새 행은 일치해도 원본의 부가 필드 하나만 바뀌면 보존을 보장할 수 없다.
    for before, after, key, expected in (
        (export(old, new), export(old, new), "newly_confirmed", 0),
        (export(old), export(new), "lost", 1),
        (export(old), export(new, dict(old, name="private-item")), "changed", 1),
        (export(old), export(new, old, pull(THIRD)), "unexpected", 1),
        (export(old), export(new, old, lang="en-us"), "profile_unchanged", False),
    ):
        result = run(after, verify=True, before=before, code=2)
        assert result["status"] != "confirmed" and result["confirmed"] == 1
        assert result[key] == expected


def test_cli_before_validates_owner_and_counts_only_new_matching_records(client, exchange_cli):
    target, run = exchange_cli
    old = pull(FIRST, time="2026-06-02 12:00:00")
    save(client, OWNER, export(pull(SECOND), pull(THIRD), server=OWNER["server"]), 2)
    assert run(export(old))["ready"] == 2
    after = export(old, pull(SECOND), pull(THIRD, time="2026-06-01 20:00:00"), server=OWNER["server"])
    result = run(after, verify=True, before=export(old, server=OWNER["server"]), confirm=False, code=2)
    assert result["status"] != "confirmed"
    assert (result["confirmed"], result["newly_confirmed"], result["remaining"]) == (1, 1, 1)
    assert run(after, verify=True, before=export(old), confirm=False, code=2) is None
    for invalid in (
        export(old, uid=222222222), export(old, server="prod_gf_us"), export(old, old),
        json.loads(target.read_bytes()),
    ):
        assert run(after, verify=True, before=invalid, code=2) is None


def test_cli_exports_and_verifies_only_the_submitted_batch(client, exchange_cli):
    target, run = exchange_cli
    data = signals(FIRST, SECOND, owner=OWNER)
    for row in data["list"]:
        row.update(item_id="1401", name="private-item", rank_type="4")
    save(client, OWNER, data, 2)
    first = pull(FIRST, time="2026-01-01 12:00:00", item_type="Agents")
    second = dict(first, id=SECOND)
    site = export(pull(THIRD), lang="en-us")
    site["info"]["export_app"] = "stardb"
    assert run(site) == dict(total=2, matched=0, ready=2, held=0, reasons=[])
    original = target.read_bytes()
    if os.name != "nt":
        assert target.stat().st_mode & 0o077 == 0
    submitted = json.loads(original)
    rows = submitted["nap"][0]["list"]
    assert [row["id"] for row in rows] == [FIRST, SECOND]
    assert all("count" not in row and "name" not in row for row in rows)
    # 내보낸 뒤 추가된 과거 기록은 제출된 적이 없으므로 검증 대상이 아니다.
    save(client, OWNER, export(pull("4", time="2025-01-01 12:00:00"), server=OWNER["server"]), 1)
    before = history(client)
    assert run(site, verify=True, code=2) == dict(status="unverified", confirmed=0, remaining=2)
    site["nap"][0]["list"] += [first, dict(second, item_type="W-Engines")]
    assert run(site, verify=True, code=2) == dict(status="partial", confirmed=1, remaining=1)
    site["nap"][0]["list"][-1] = dict(second, rank_type="3")
    assert run(site, verify=True, code=2) == dict(status="partial", confirmed=1, remaining=1)
    site["nap"][0]["list"][-1] = dict(second, rank_type="4")
    assert run(site, verify=True) == dict(status="confirmed", confirmed=2, remaining=0)
    assert target.read_bytes() == original and history(client) == before


def test_verify_requires_real_site_export_with_same_owner_and_zone(client, exchange_cli):
    target, run = exchange_cli
    save(client, OWNER, export(pull(FIRST), server=OWNER["server"]), 1)
    assert run(export())["ready"] == 1
    submitted = json.loads(target.read_bytes())
    foreign = export(pull(FIRST))
    foreign["info"]["export_app"] = "unrelated"
    for invalid in (
        submitted, foreign, export(pull(FIRST), timezone=9),
        export(pull(FIRST), uid=222222222), export(pull(FIRST), server="prod_gf_us"),
    ):
        assert run(invalid, verify=True, code=2) is None
    assert run(export(pull(FIRST)), verify=True, confirm=False, code=2) is None
    submitted["nap"].append(export(pull(SECOND), uid=222222222)["nap"][0])
    target.write_text(json.dumps(submitted), encoding="utf-8")
    assert run(export(pull(FIRST)), verify=True, code=2) is None


def test_cli_never_writes_without_candidates_confirmation_and_a_new_path(client, exchange_cli):
    target, run = exchange_cli
    save(client, OWNER, export(pull(FIRST), server=OWNER["server"]), 1)
    assert run(export(pull(FIRST)))["matched"] == 1
    assert run(export(pull(SECOND)), code=2)["held"] == 1
    assert run(export(), confirm=False, code=2)["held"] == 1
    assert run(export(), answer="취소")["ready"] == 1
    assert not target.exists()
    target.write_bytes(b"previous backup")
    run(export(), code=2)
    assert target.read_bytes() == b"previous backup"


def test_cli_write_failure_never_leaves_a_partial_submission(client, exchange_cli, monkeypatch):
    from tools import gacha_history_probe as probe

    target, run = exchange_cli
    save(client, OWNER, export(pull(FIRST), server=OWNER["server"]), 1)

    @contextmanager
    def broken_open(path, *args, **kwargs):
        assert path == target
        with open(path, *args, **kwargs) as stream:
            def write(data):
                stream.write(data[:5])
                raise OSError(f"{target} {OWNER['uid']}")

            yield SimpleNamespace(fileno=stream.fileno, write=write)

    monkeypatch.setattr(probe, "open", broken_open, raising=False)
    run(export(), code=2)
    assert not target.exists()


def test_cli_rng_exports_recent_and_simultaneous_missing_only_and_verifies_frozen_file(client, exchange_cli):
    target, run = exchange_cli
    same = pull(SECOND, name="private-item")
    recent = pull(THIRD, time="2026-06-01 12:00:01")
    save(client, OWNER, export(recent, pull(FIRST), same, server=OWNER["server"]), 3)
    site = export(pull(FIRST, gacha_type="2001"))
    for fmt in (None, "uigf"):
        assert run(site, fmt=fmt, code=2)["held"] == 2
    assert run(site, fmt="rng", confirm=False, code=2)["held"] == 3
    assert run(site, fmt="rng", answer="취소")["ready"] == 2
    assert not target.exists()
    expected = dict(total=3, matched=1, ready=2, held=0, reasons=[])
    assert run(site, fmt="rng") == expected
    original = target.read_bytes()
    if os.name != "nt":
        assert target.stat().st_mode & 0o077 == 0
    assert run(site, fmt="rng", code=2) == expected
    assert json.loads(original) == {
        "game": "zzz", "info": {"export_app": "HomeworkHelperServer"},
        "data": {"profiles": {"1": {
            "id": 1, "name": "HomeworkHelperServer", "bindUid": int(OWNER["uid"]),
            "stores": {"0": {"items": {"2001": [
                {"uid": SECOND, "id": 1401, "timestamp": 1780286400000},
                {"uid": THIRD, "id": 1401, "timestamp": 1780286401000},
            ]}}},
        }}},
    }
    save(client, OWNER, export(pull("4"), server=OWNER["server"]), 1)
    before = history(client)
    assert run(site, verify=True, code=2) == dict(status="unverified", confirmed=0, remaining=2)
    assert run(export(same, dict(recent, item_id="1420")), verify=True, code=2) == dict(
        status="partial", confirmed=1, remaining=1)
    after = export(same, dict(recent, gacha_type="2001"))
    assert run(after, verify=True) == dict(status="confirmed", confirmed=2, remaining=0)
    for invalid in (json.loads(original), export(same, recent, uid=222222222),
                    export(same, recent, server="prod_gf_us")):
        assert run(invalid, verify=True, code=2) is None
    assert run(after, verify=True, confirm=False, code=2) is None
    assert run(after, verify=True, fmt="rng", code=2) is None
    assert target.read_bytes() == original and history(client) == before


def test_rng_all_six_stardb_pools_use_integer_items_and_utc_with_no_foreign_data(client):
    from src.core.gacha_stardb import verify_stardb_export

    # StarDB의 RNG 읽기 경로는 구형 키를 순회한다. 알 수 없는 키를 쓰면 그 기록이 사라진다.
    channels = (("1", "1001", 1401), ("2001", "2001", 1401), ("3", "3001", 14140),
                ("5", "5001", 54001), ("102", "12001", 1401), ("13001", "13001", 14140))
    rows = [pull(str(i), gacha_type=channel, item_id=str(item), time="2023-11-15 07:13:20")
            for i, (channel, _, item) in enumerate(channels, 1)]
    save(client, OWNER, export(*rows, timezone=9, server=OWNER["server"]), 6)
    before = history(client)
    site = export()
    site["nap"].append(export(pull(FIRST, name="private-item"), uid=222222222)["nap"][0])
    site["hkrpg"] = [{"uid": int(OWNER["uid"]), "list": [pull(THIRD)]}]
    body = {**OWNER, "data": site, "confirm_server": True, "format": "rng"}
    summary = client.post(PREVIEW, json=body)
    assert summary.json() == dict(total=6, matched=0, ready=6, held=0, reasons=[])
    result = client.post(EXPORT, json=body)
    assert result.headers["Cache-Control"] == summary.headers["Cache-Control"] == "no-store"
    assert result.json()["summary"] == summary.json()
    batch = result.json()["data"]
    items = batch["data"]["profiles"]["1"]["stores"]["0"]["items"]
    assert items == {pool: [{"uid": str(i), "id": item, "timestamp": 1700000000000}]
                     for i, (_, pool, item) in enumerate(channels, 1)}
    assert all(type(row[key]) is int for group in items.values() for row in group for key in ("id", "timestamp"))
    assert not any(value in result.text for value in (FIRST, THIRD, "222222222", "private-item", "hkrpg"))
    after = export(*(dict(row, time="2023-11-15 06:13:20") for row in rows))
    assert verify_stardb_export(OWNER, batch, after, confirm_server=True) == dict(
        status="confirmed", confirmed=6, remaining=0)
    assert client.post(EXPORT, json={**body, "data": after}).json()["data"] is None
    assert history(client) == before


def test_rng_holds_fractional_and_ambiguous_seconds_and_same_id_conflicts(client):
    # StarDB는 10^12 이하를 초로 해석하고 그보다 크면 밀리초를 1,000으로 나눈 몫을 쓴다.
    boundary = pull(FIRST, time="2001-09-09 09:46:40")
    fraction = pull(SECOND, time="2026-06-01 12:00:00.123")
    save(client, OWNER, export(boundary, fraction, pull(THIRD), server=OWNER["server"]), 3)
    before = history(client)
    remote = export(pull(THIRD, gacha_type="1"))
    payload = {**OWNER, "data": remote, "confirm_server": True, "format": "rng"}
    assert client.post(EXPORT, json=payload).json() == {
        "summary": dict(total=3, matched=0, ready=0, held=3, reasons=["conflict", "precision_loss"]),
        "data": None,
    }
    assert history(client) == before


def test_rng_rejects_damaged_or_ambiguous_submissions(client):
    from src.core.gacha_stardb import verify_stardb_export

    row = pull(FIRST)
    save(client, OWNER, export(row, server=OWNER["server"]), 1)
    payload = {**OWNER, "data": export(), "confirm_server": True, "format": "rng"}
    batch = client.post(EXPORT, json=payload).json()["data"]
    assert client.post(EXPORT, json={**payload, "data": batch}).status_code == 422
    for changes in ({"id": True}, {"bindUid": 222222222}, {"bindUid": OWNER["uid"]}, {"stores": {}}):
        invalid = deepcopy(batch)
        invalid["data"]["profiles"]["1"].update(changes)
        with pytest.raises(ValueError):
            verify_stardb_export(OWNER, invalid, export(row), confirm_server=True)
    extra = deepcopy(batch)
    extra["data"]["profiles"]["2"] = extra["data"]["profiles"]["1"]
    with pytest.raises(ValueError):
        verify_stardb_export(OWNER, extra, export(row), confirm_server=True)
    signal, = batch["data"]["profiles"]["1"]["stores"]["0"]["items"]["2001"]
    for items in (
        {}, {"2001": []}, {"2": [signal]}, {"1001": [signal], "2001": [signal]},
        {"2001": [dict(signal, uid=int(FIRST))]}, {"2001": [dict(signal, uid=str(2**63))]},
        {"2001": [dict(signal, id=True)]}, {"2001": [dict(signal, id=2**31)]},
        {"2001": [dict(signal, id=54001)]}, {"2001": [dict(signal, timestamp=1780286400)]},
        {"2001": [dict(signal, timestamp=1780286400001)]}, {"2001": [dict(signal, token="private-item")]},
    ):
        invalid = deepcopy(batch)
        invalid["data"]["profiles"]["1"]["stores"]["0"]["items"] = items
        with pytest.raises(ValueError):
            verify_stardb_export(OWNER, invalid, export(row), confirm_server=True)
