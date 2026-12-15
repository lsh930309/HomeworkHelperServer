"""격리된 젠존제 대시보드에서 제출용 파일과 전체 복원 파일의 경계를 확인한다."""
import json

import pytest

from src.core import gacha_catalog_sources
from test_dashboard_gacha_history import DASHBOARD, dashboard
from test_gacha_history import rng_signal
from test_gacha_history_import import shifted_backups
from test_gacha_history_storage import PATH, client, records, save
from test_gacha_rngmoe import STAMP, backup, config, site_row, store, unexpected
from test_gacha_stardb import FIRST, SECOND, THIRD, OWNER, export, pull


@pytest.fixture
def selected(dashboard, monkeypatch):
    monkeypatch.setattr(gacha_catalog_sources, "rngmoe_config", unexpected)
    assert dashboard.post(PATH + "/target", json=OWNER).status_code == 200
    account, = dashboard.get(DASHBOARD).json()["accounts"]
    return dict(server=account["server"], uid_masked=account["uid_masked"], confirm_server=True)


def send(http, action, payload, status=200):
    response = http.post(PATH + "/zzz/" + action, json=payload)
    assert response.status_code == status
    assert "no-store" in response.headers["cache-control"]
    body = response.json()
    visible = {k: v for k, v in body.items() if k != "backup"}
    assert all(value not in str(visible) for value in (OWNER["uid"], FIRST, SECOND, THIRD, "다른프로필"))
    if status != 200 or action != "export":
        assert "backup" not in body
    return body


def test_dashboard_zzz_roundtrip(dashboard, selected, monkeypatch):
    data = export(site_row(FIRST, "2"), site_row(SECOND))
    payload = dict(selected, site="stardb", backup=json.dumps(data))
    assert send(dashboard, "preview", dict(payload, confirm_server=False))["reasons"] == ["server_unconfirmed"]
    preview = send(dashboard, "preview", payload)
    assert preview["new"] == 2 and records(dashboard, OWNER) == []
    assert send(dashboard, "import", dict(payload, expected=preview))["inserted"] == 2
    before = records(dashboard, OWNER)
    assert all(row["source"] == "stardb" for row in before)
    assert send(dashboard, "export", payload)["backup"] is None

    # 사이트에만 있는 한 건과 다른 프로필을 포함한 전체 백업에 호스트 기록을 추가한다.
    base = backup()
    store(base)["items"]["2001"] = [rng_signal(
        uid=THIRD, gachaType=2001, gacha=2101, id=1401, rarity=4, timestamp=STAMP * 1000 + 123, result=1,
    )]
    store(base)["gachaTypes"]["2001"] = {"id": 2001, "lastItemId": THIRD}
    calls = []

    def public():
        calls.append("일정")
        return config()

    monkeypatch.setattr(gacha_catalog_sources, "rngmoe_config", public)
    source = dict(selected, site="rngmoe", backup=json.dumps(base))
    restored = send(dashboard, "export", source)
    assert restored["summary"]["ready"] == 2 and restored["summary"]["renumbered"] == 1
    assert records(dashboard, OWNER) == before
    result = json.loads(restored["backup"])
    assert [row["uid"] for row in store(result)["items"]["2001"]] == [FIRST, THIRD]
    for key in ("items", "gachaTypes", "gachaBanners"):
        store(result)[key] = store(base)[key]
    assert result == base

    replay = dict(source, backup=restored["backup"])
    preview = send(dashboard, "preview", replay)
    assert (preview["duplicates"], preview["new"], preview["held"]) == (2, 1, 0)
    assert send(dashboard, "import", dict(replay, expected=preview))["inserted"] == 1
    assert send(dashboard, "preview", replay)["new"] == 0
    assert send(dashboard, "export", replay)["backup"] is None
    assert len(records(dashboard, OWNER)) == 3
    assert calls == ["일정"]


def test_stardb_rng_submission_has_only_ready_rows(dashboard, selected):
    save(dashboard, OWNER, export(pull(FIRST), pull(SECOND), pull(THIRD, gacha_type="7"), server=OWNER["server"]), 3)
    payload = dict(selected, site="stardb", backup=json.dumps(export(pull(FIRST))))
    held = send(dashboard, "export", dict(payload, confirm_server=False))
    assert held["summary"]["held"] == 3 and held["backup"] is None
    result = send(dashboard, "export", payload)
    assert result["summary"] == dict(total=3, matched=1, ready=1, held=1, reasons=["unknown_banner"])
    profile, = json.loads(result["backup"])["data"]["profiles"].values()
    assert profile["bindUid"] == int(OWNER["uid"])
    assert profile["stores"]["0"]["items"] == {"2001": [
        {"uid": SECOND, "id": 1401, "timestamp": 1780286400000},
    ]}
    for site in ("stardb", "rngmoe"):
        for action in ("preview", "export"):
            send(dashboard, action, dict(selected, site=site, backup=result["backup"]), 422)


def test_merge_keeps_original_time_and_rejects_stale_preview(dashboard, selected):
    rng, stardb = shifted_backups(OWNER)
    site = dict(selected, site="stardb", backup=json.dumps(stardb))
    full = dict(selected, site="rngmoe", backup=json.dumps(rng))
    stale = send(dashboard, "preview", full)
    send(dashboard, "import", dict(site, expected=send(dashboard, "preview", site)))
    before = records(dashboard, OWNER)
    send(dashboard, "import", dict(full, expected=stale), 409)
    assert records(dashboard, OWNER) == before
    checked = send(dashboard, "preview", full)
    assert (checked["time_shifted"], checked["duplicates"], checked["new"]) == (1, 2, 1)
    assert send(dashboard, "import", dict(full, expected=checked))["inserted"] == 1
    after = records(dashboard, OWNER)
    assert all(row in after for row in before)


def test_site_owner_and_format_are_not_interchangeable(dashboard, selected):
    foreign = backup()
    store(foreign)["region"] = "prod_gf_us"
    wrong_app = export(pull(FIRST))
    wrong_app["info"]["export_app"] = "HomeworkHelperServer"
    for site, data in (
        ("stardb", backup()), ("rngmoe", export()), ("other", export()), ("stardb", wrong_app),
        ("stardb", export(pull(FIRST), uid=987656789)), ("stardb", export(server="prod_gf_us")),
        ("rngmoe", foreign),
    ):
        for action in ("preview", "export"):
            send(dashboard, action, dict(selected, site=site, backup=json.dumps(data)), 422)
    assert not records(dashboard, OWNER)


def test_unavailable_schedule_never_returns_partial_backup(dashboard, selected, monkeypatch):
    save(dashboard, OWNER, export(site_row(FIRST), server=OWNER["server"]), 1)
    before = records(dashboard, OWNER)

    def offline():
        raise OSError(FIRST)

    monkeypatch.setattr(gacha_catalog_sources, "rngmoe_config", offline)
    send(dashboard, "export", dict(selected, site="rngmoe", backup=json.dumps(backup())), 502)
    assert records(dashboard, OWNER) == before
