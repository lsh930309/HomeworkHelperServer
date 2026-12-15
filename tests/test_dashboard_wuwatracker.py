"""명조 대시보드에서 선택한 계정의 튜닝 기록만 합치고 복원한다."""
import json
from threading import Event

import pytest

from test_dashboard_gacha_history import DASHBOARD, dashboard
from test_gacha_history_storage import PATH, client, records, save
from test_gacha_wuwatracker import OWNER, backup, batch, single


@pytest.fixture
def selected(dashboard):
    assert dashboard.post(PATH + "/target", json=OWNER).status_code == 200
    account, = dashboard.get(DASHBOARD).json()["accounts"]
    dashboard.app.state.gacha_catalog_wakeup = Event()
    return {"server": account["server"], "uid_masked": account["uid_masked"], "confirm_server": True}


def send(http, action, payload, *, status=200):
    response = http.post(PATH + "/wuwatracker/" + action, json=payload)
    assert response.status_code == status
    assert "no-store" in response.headers["cache-control"]
    result = response.json()
    # 복원 파일 자체만 원본 식별자와 뽑기 정보를 포함할 수 있다.
    visible = result["summary"] if action == "export" and status == 200 else result
    assert "uid" not in visible
    assert all(token not in str(visible) for token in (OWNER["uid"], "합성품목", "playerId"))
    return result


def test_dashboard_wuwa_roundtrip(dashboard, selected):
    wake = dashboard.app.state.gacha_catalog_wakeup
    older = single(2, zone="+00:00")
    full = backup(batch(), older)
    payload = dict(selected, backup=json.dumps(full))
    preview = send(dashboard, "preview", payload)
    assert (preview["new"], preview["duplicates"], preview["held"]) == (11, 0, 0)
    assert not wake.is_set() and not records(dashboard, OWNER)
    assert send(dashboard, "import", dict(payload, expected=preview))["inserted"] == 11
    assert wake.is_set()
    wake.clear()
    before = records(dashboard, OWNER)
    assert len(before) == 11
    account, = dashboard.get(DASHBOARD).json()["accounts"]
    assert account["uid_masked"] == selected["uid_masked"] and len(account["records"]) == 11

    # 10연 같은 품목과 JS 정수 범위를 넘는 메타데이터도 복원 파일에 그대로 남는다.
    base = dict(backup(older), marker=2**53 + 1)
    restored = send(dashboard, "export", dict(selected, backup=json.dumps(base)))
    assert restored["summary"] == dict(total=11, matched=1, ready=10, held=0, reasons=[])
    assert json.loads(restored["backup"]) == dict(full, marker=base["marker"])
    replay = dict(selected, backup=restored["backup"])
    again = send(dashboard, "preview", replay)
    assert again["duplicates"] == 11 and again["new"] == 0
    assert send(dashboard, "import", dict(replay, expected=again))["inserted"] == 0
    assert send(dashboard, "export", replay)["backup"] is None
    assert not wake.is_set() and records(dashboard, OWNER) == before


def test_server_confirmation_and_incomplete_groups(dashboard, selected):
    save(dashboard, OWNER, dict(backup(single(1)), server="asia"), 1)
    before = records(dashboard, OWNER)
    for data, confirm, reason in [
        (backup(single()), False, "server_unconfirmed"),
        (backup(single(), batch(2)[:5]), True, "incomplete_group"),
    ]:
        payload = dict(selected, backup=json.dumps(data), confirm_server=confirm)
        blocked = send(dashboard, "preview", payload)
        assert reason in blocked["reasons"] and blocked["held"]
        send(dashboard, "import", dict(payload, expected=blocked), status=409)
        exported = send(dashboard, "export", payload)
        assert reason in exported["summary"]["reasons"] and exported["backup"] is None
    assert records(dashboard, OWNER) == before


def test_matching_suffix_is_not_an_account(dashboard, selected):
    payload = dict(selected, backup=json.dumps(backup(single())))
    preview = send(dashboard, "preview", payload)
    other = dict(OWNER, uid="890123456")
    assert dashboard.post(PATH + "/target", json=other).status_code == 200
    send(dashboard, "import", dict(payload, expected=preview), status=422)
    assert not records(dashboard, OWNER) and not records(dashboard, other)
    save(dashboard, OWNER, dict(backup(single(1)), server="asia"), 1)
    old, active = dashboard.get(DASHBOARD).json()["accounts"]
    assert old["uid_masked"] == selected["uid_masked"] != active["uid_masked"]
    assert send(dashboard, "preview", payload)["new"] == 1
    wrong = dict(payload, uid_masked=active["uid_masked"])
    for action in ("preview", "export"):
        send(dashboard, action, wrong, status=422)
    correct = dict(wrong, backup=json.dumps(dict(backup(single()), playerId=other["uid"])))
    other_preview = send(dashboard, "preview", correct)
    assert send(dashboard, "import", dict(correct, expected=other_preview))["inserted"] == 1
    assert len(records(dashboard, OWNER)) == len(records(dashboard, other)) == 1


def test_obsolete_or_missing_preview_never_saves_partial_changes(dashboard, selected):
    payload = dict(selected, backup=json.dumps(backup(single(3), single(1))))
    send(dashboard, "import", payload, status=422)
    preview = send(dashboard, "preview", payload)
    save(dashboard, OWNER, dict(backup(single(1)), server="asia"), 1)
    dashboard.app.state.gacha_catalog_wakeup.clear()
    send(dashboard, "import", dict(payload, expected=preview), status=409)
    assert len(records(dashboard, OWNER)) == 1
    assert not dashboard.app.state.gacha_catalog_wakeup.is_set()


def test_backup_text_rejects_ambiguous_profiles_and_duplicate_keys(dashboard, selected):
    data = backup(single())
    for source in (
        json.dumps(dict(data, server="eu")),
        json.dumps(dict(data, profiles=[])),
        json.dumps(data).replace('"pulls":', '"pulls": [], "pulls":'),
        json.dumps(data).replace('"resourceId":', '"resourceId": 902, "resourceId":'),
    ):
        for action in ("preview", "export"):
            send(dashboard, action, dict(selected, backup=source), status=422)
    assert not records(dashboard, OWNER)
