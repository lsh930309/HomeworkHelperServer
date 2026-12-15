"""합성 StarDB 자료를 격리 DB와 대조한다. 외부 요청이나 실제 계정은 사용하지 않는다."""

import io
import json
import sys
from copy import deepcopy

import pytest

from test_gacha_history import rng_signal
from test_gacha_history_storage import PATH, client, records, save, signals


pytestmark = pytest.mark.usefixtures("resource_test_isolation")
OWNER = dict(game="zzz", server="prod_gf_jp", uid="123456789")
PREVIEW = PATH + "/stardb/preview"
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
    save(client, OWNER, export(pull(FIRST), pull(SECOND), server=OWNER["server"]), 2)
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
    assert history(client) == before


def test_server_confirmation_does_not_authorize_other_owners_or_uploads(client):
    save(client, OWNER, export(pull(FIRST), server=OWNER["server"]), 1)
    payload = {**OWNER, "data": export(pull(SECOND))}
    held = client.post(PREVIEW, json=payload).json()
    assert held == dict(total=1, matched=0, ready=0, held=1, reasons=["server_unconfirmed"])
    ambiguous = export(pull(FIRST))
    ambiguous["nap"] *= 2
    for changes in (
        {"game": "hsr"}, {"game": "wuwa"}, {"uid": "222222222"}, {"data": ambiguous},
        {"data": export(pull(FIRST), server="prod_gf_us")}, {"data": {"nap": []}},
        {"confirm_server": "false"}, {"site": "elsewhere"}, {"public": True}, {"force": True},
    ):
        result = client.post(PREVIEW, json={**payload, "confirm_server": True, **changes})
        assert result.status_code == 422
        assert not any(value in result.text for value in (OWNER["uid"], FIRST, SECOND))
    assert [r["record_id"] for r in records(client, OWNER)] == [FIRST]


def test_missing_fields_and_unrepresentable_rows_do_not_get_defaults(client):
    from src.core.gacha_stardb import prepare_stardb

    # 실제 자동 수집 경로처럼 언어와 수량이 없는 합성 행을 저장한다.
    save(client, OWNER, signals(FIRST, owner=OWNER), 1)
    save(client, OWNER, export(pull(SECOND), server=OWNER["server"]), 1)
    complete = history(client)
    remote = export(pull(THIRD))
    for changes, reason in (
        ({"lang": None}, "missing_lang"), ({"count": None}, "missing_count"),
        ({"manual": True}, "manual"), ({"banner_type": "9999"}, "unknown_banner"),
        ({"time": "2026-06-01 12:00:00.123"}, "precision_loss"),
    ):
        local = deepcopy(complete)
        local["records"][1].update(changes)
        summary, candidates = prepare_stardb(local, remote, confirm_server=True)
        assert summary["total"] == summary["held"] == 2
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


@pytest.mark.parametrize("changes", [
    {"item_id": "1420"}, {"time": "2026-06-01 12:00:01"}, {"gacha_type": "3"}, {"gacha_id": "305"},
])
def test_same_record_id_with_other_content_is_a_conflict(client, changes):
    from src.core.gacha_stardb import prepare_stardb

    save(client, OWNER, export(pull(FIRST, gacha_id="307"), server=OWNER["server"]), 1)
    summary, candidates = prepare_stardb(history(client), export(pull(FIRST, **changes)), confirm_server=True)
    assert summary == dict(total=1, matched=0, ready=0, held=1, reasons=["conflict"])
    assert candidates is None


def test_candidates_skip_mid_batch_duplicates_and_keep_past_pulls(client):
    from src.core.gacha_stardb import prepare_stardb

    save(client, OWNER, export(pull(THIRD), pull(SECOND), pull(FIRST), server=OWNER["server"]), 3)
    before = history(client)
    remote = export(pull(SECOND))
    remote["nap"].append(export(pull(FIRST), uid=222222222)["nap"][0])
    summary, candidates = prepare_stardb(before, remote, confirm_server=True)
    assert summary == dict(total=3, matched=1, ready=2, held=0, reasons=[])
    assert set(candidates) == {"nap"}
    profile, = candidates["nap"]
    assert profile["uid"] == int(OWNER["uid"])
    assert profile["lang"] == "ko-kr" and profile["timezone"] == 8
    assert [row["id"] for row in profile["list"]] == [THIRD, FIRST]
    assert all(row["count"] == "1" and row["time"] == "2026-06-01 12:00:00" for row in profile["list"])
    # 모의 수신처는 같은 배너에서 이미 본 ID를 만나면 이후 항목을 처리하지 않는다.
    applied = [pull(SECOND)]
    for row in profile["list"]:
        if row["id"] == SECOND:
            break
        applied.append(row)
    replay, batch = prepare_stardb(before, export(*applied), confirm_server=True)
    assert replay == dict(total=3, matched=3, ready=0, held=0, reasons=[])
    assert batch is None
    assert history(client) == before


def test_replay_requires_independent_account_and_record_evidence(client):
    from src.core.gacha_stardb import assess_stardb_result

    save(client, OWNER, export(pull(FIRST), pull(SECOND), pull(THIRD), server=OWNER["server"]), 3)
    before = history(client)
    remote = export(pull(FIRST))

    def assess(status, body=None, after=None):
        return assess_stardb_result(before, remote, status, body, after=after, confirm_server=True)

    for status, outcome in ((400, "rejected"), (403, "forbidden"), (None, "unverified")):
        result = assess(status)
        assert result["status"] == outcome and result["confirmed"] == 0
    empty = dict(imported=0, unchanged=0, skipped_uids=0, skipped_records=0)
    response = dict(hsr=empty, gi=empty, zzz=dict(empty, imported=2))
    # 200 응답이나 예상 건수만으로 반영됐다고 단정하지 않는다.
    assert assess(200, response)["status"] == "unverified"
    complete = export(pull(FIRST), pull(SECOND), pull(THIRD))
    wrong_owner = export(pull(FIRST), pull(SECOND), pull(THIRD), uid=222222222)
    assert assess(200, response, wrong_owner)["status"] == "unverified"
    assert assess(None, after=complete)["status"] == "confirmed"
    assert assess(200, response, complete)["confirmed"] == 2

    partial = export(pull(FIRST), pull(SECOND), pull(THIRD, item_id="1420"))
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
        calls.append(url)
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
    assert calls == [PREVIEW]

    def offline(*args):
        raise OSError(f"{OWNER['uid']} {path}")

    monkeypatch.setattr(probe, "_post_history", offline)
    monkeypatch.setattr(sys, "stdin", io.StringIO(OWNER["uid"] + "\n"))
    assert probe.main(args) == 2
    out, err = capsys.readouterr()
    assert not out and err and OWNER["uid"] not in err and str(path) not in err
