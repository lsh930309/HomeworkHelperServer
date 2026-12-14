"""M1의 합성 입력만 사용한다. 실행 중인 게임이나 사용자의 설정은 필요 없다."""

import json
import subprocess
import sys
from collections import Counter
from copy import deepcopy
from pathlib import Path

import pytest

from src.core.gacha_history import read_history


def pull(**changes):
    return dict({
        "cardPoolType": 1, "qualityLevel": 3, "resourceId": 101,
        "name": "합성품목", "time": "2026-01-01T00:00:00Z",
    }, **changes)


def signal(**changes):
    return dict({
        "id": "1000000000000000001", "gacha_type": "2", "gacha_id": "005",
        "item_id": "007", "rank_type": "3", "name": "합성품목",
        "time": "2026-12-01 12:30:00",
    }, **changes)


def test_smoke_wuwa():
    data = {"playerId": "001", "server": "asia", "pulls": [pull()]}
    result = read_history(data, game="wuwa", server="asia", uid="001")
    assert (result["game"], result["server"], result["uid"]) == ("wuwa", "asia", "001")
    assert result["server_verified"] is True
    row, = result["records"]
    assert (row["item_id"], row["name"], row["rank"]) == ("101", "합성품목", "3")
    assert row["record_id"] is None and row["banner_id"] is None


def test_smoke_zzz():
    data = {"nap": [{"uid": "001", "timezone": 8, "list": [signal()]}]}
    result = read_history(data, game="zzz", server="asia", uid="001")
    assert (result["game"], result["server"], result["uid"]) == ("zzz", "asia", "001")
    assert result["server_verified"] is False
    row, = result["records"]
    assert (row["banner_type"], row["banner_id"], row["item_id"]) == ("2", "005", "007")
    assert (row["time"], row["offset_minutes"]) == ("2026-12-01 12:30:00", 480)


def test_select_zzz_profile_by_exact_uid():
    data = {"nap": [
        {"uid": "1", "list": [signal(id="2")]},
        {"uid": "001", "list": [signal(id="0001")]},
    ]}
    for uid, expected in [("001", "0001"), ("1", "2")]:
        result = read_history(data, game="zzz", server="asia", uid=uid)
        row, = result["records"]
        assert row["record_id"] == expected
        assert row["offset_minutes"] is None


def test_zzz_same_uid_different_servers_or_ambiguous_profiles():
    profiles = [
        {"uid": "001", "server": "eu", "list": [signal(id="2")]},
        {"uid": "001", "server": "asia", "list": [signal(id="00000000000000000001")]},
    ]
    data = {"nap": profiles}
    result = read_history(data, game="zzz", server="asia", uid="001")
    assert result["server_verified"] is True
    row, = result["records"]
    assert row["record_id"] == "00000000000000000001"
    del profiles[0]["server"]
    with pytest.raises(ValueError):
        read_history(data, game="zzz", server="asia", uid="001")


def test_partial_server_evidence_does_not_verify_entire_input():
    data = {"playerId": "001", "pulls": [pull(server="asia"), pull()]}
    result = read_history(data, game="wuwa", server="asia", uid="001")
    assert result["server_verified"] is False


@pytest.mark.parametrize("rows, zone", [
    ([signal(id=1000000000000000001)], 8),
    ([signal(item_id=None)], 8),
    ([signal(gacha_type=None)], 8),
    ([signal(time="2026-12-01T12:30:00+09:00")], 8),
    ([], 99),
])
def test_zzz_reject_conflicting_or_missing_fields(rows, zone):
    data = {"nap": [{"uid": "001", "list": rows, "timezone": zone}]}
    with pytest.raises(ValueError):
        read_history(data, game="zzz", server="asia", uid="001")


@pytest.mark.parametrize("game, data", [
    ("wuwa", {"playerId": "1", "pulls": [pull()]}),
    ("wuwa", {"playerId": "001", "server": "eu", "pulls": [pull()]}),
    ("wuwa", {"pulls": [pull()]}),
    ("wuwa", {"playerId": "001", "pulls": [pull(), {"name": "합성품목"}]}),
    ("wuwa", {"playerId": "001", "pulls": [pull(time="합성품목")]}),
    ("zzz", {"nap": [{"list": [signal()]}]}),
    ("zzz", {"nap": [{"uid": "1", "list": [signal()]}]}),
    ("zzz", {"nap": [{"uid": "001", "server": "eu", "list": [signal()]}]}),
    ("zzz", {"nap": [{"uid": "001", "list": [signal(uid="1")]}]}),
    ("zzz", {"list": [signal(uid="001"), signal(uid="1")], "region_time_zone": 0}),
    ("zzz", {"list": [signal(uid="001", server="eu")], "region_time_zone": 0}),
    ("zzz", {"list": [signal()], "region_time_zone": 0}),
    ("zzz", {"list": [], "region_time_zone": 0}),
    ("zzz", {"list": [signal(uid="001", id="합성품목")]}),
    ("zzz", {"playerId": "001", "pulls": [pull()]}),
    ("wuwa", {}),
])
def test_reject_unverified_owner_or_incomplete_input(game, data):
    with pytest.raises(ValueError) as exc:
        read_history(data, game=game, server="asia", uid="001")
    assert "합성품목" not in str(exc.value)
    assert "001" not in str(exc.value)


@pytest.mark.parametrize("game, data", [
    ("wuwa", {"playerId": "001", "pulls": []}),
    ("zzz", {"nap": [{"uid": "001", "list": []}]}),
])
def test_empty_history_requires_owner(game, data):
    assert read_history(data, game=game, server="asia", uid="001")["records"] == []
    with pytest.raises(ValueError):
        read_history(data, game=game, server="asia", uid="")


def test_wuwa_repeats_keep_original_times_and_unknowns():
    rows = [pull(), pull(time="2026-01-01T00:00:00+00:00"), pull(),
            pull(cardPoolType=2), pull(time="2026-01-01T00:00:00"), pull()]
    del rows[-1]["resourceId"]
    counts = Counter()
    for uid, pulls in [("001", rows), ("1", [pull()])]:
        data = {"playerId": uid, "pulls": pulls}
        result = read_history(data, game="wuwa", server="asia", uid=uid)
        counts.update((result["uid"], r["banner_type"]) for r in result["records"])
        if uid == "001":
            records = result["records"]
            assert [r["time"] for r in records] == [p["time"] for p in rows]
            assert [r["offset_minutes"] for r in records] == [0, 0, 0, 0, None, 0]
            assert [r["item_id"] for r in records] == ["101"] * 5 + [None]
    assert counts == {("001", "1"): 5, ("001", "2"): 1, ("1", "1"): 1}


def test_wuwa_unknown_item_markers_retain_each_pull():
    pulls = [pull(resourceId=value) for value in (0, -1, "0", "000", "00101")]
    result = read_history({"playerId": "001", "pulls": pulls}, game="wuwa", server="asia", uid="001")
    assert [r["item_id"] for r in result["records"]] == [None, None, None, None, "00101"]


def test_zzz_zero_zone_is_relative_on_raw_page_and_absolute_in_uigf():
    page = {"list": [signal(uid="001")], "region_time_zone": 0}
    profile = {"uid": "001", "timezone": 0, "list": [signal()]}
    raw = read_history(page, game="zzz", server="asia", uid="001")
    uigf = read_history({"nap": [profile]}, game="zzz", server="asia", uid="001")
    assert raw["records"][0]["offset_minutes"] == 480
    assert uigf["records"][0]["offset_minutes"] == 0


def test_zzz_uigf_preserves_selected_profile_language_and_text_ids():
    data = {"nap": [
        {"uid": "1", "lang": "en-us", "list": [signal()]},
        {"uid": "001", "lang": "ko-kr", "list": [signal(item_id="A07", gacha_id="B05")]},
    ]}
    result = read_history(data, game="zzz", server="asia", uid="001")
    row, = result["records"]
    assert result["lang"] == "ko-kr"
    assert (row["item_id"], row["banner_id"]) == ("A07", "B05")


@pytest.mark.parametrize("sizes", [(20, 1), (4, 6)])
def test_zzz_page_boundaries_preserve_input_order(sizes):
    ids = [str(10**18 + i) for i in reversed(range(sum(sizes)))]
    ids[1] = "0000000000000000001"
    rows = [signal(uid="001", id=record_id) for record_id in ids]
    del rows[-1]["gacha_id"]
    records = []
    for page in (rows[:sizes[0]], rows[sizes[0]:]):
        data = {"list": page, "region_time_zone": -13}
        original = deepcopy(data)
        result = read_history(data, game="zzz", server="america", uid="001")
        assert result == read_history(data, game="zzz", server="america", uid="001")
        assert data == original
        records.extend(result["records"])
    assert [r["record_id"] for r in records] == ids
    assert all(r["offset_minutes"] == -300 and r["banner_type"] == "2" for r in records)
    assert records[-1]["banner_id"] is None


@pytest.mark.parametrize("game, data, uid, status", [
    ("wuwa", {"playerId": "001", "pulls": [pull(), pull(resourceId=0), pull(resourceId=-1)]}, "001", 0),
    ("zzz", {"nap": [{"uid": "001", "list": [signal(item_id="A07", gacha_id="B05")]}]}, "001", 0),
    ("wuwa", {"playerId": "001", "pulls": [pull()]}, "002", 2),
    ("zzz", '{"private-example":', "001", 2),
    ("wuwa", '{"playerId":"002","playerId":"001","pulls":[]}', "001", 2),
])
def test_file_probe_never_claims_automation_or_prints_private_data(tmp_path, game, data, uid, status):
    script = Path(__file__).resolve().parents[1] / "tools" / "gacha_history_probe.py"
    path = tmp_path / "private-example.json"
    content = data if isinstance(data, str) else json.dumps(data, ensure_ascii=False)
    path.write_text(content, encoding="utf-8")
    result = subprocess.run(
        [sys.executable, "-X", "utf8", str(script), "--game", game, "--server", "asia", "--file", str(path)],
        input=uid + "\n", capture_output=True, encoding="utf-8", cwd=tmp_path, timeout=5,
    )
    for value in ("private-example", "합성품목", "001", uid, "asia", "A07", "B05", str(tmp_path)):
        assert value not in result.stdout + result.stderr
    assert result.returncode == status
    if status == 2:
        assert not result.stdout
        assert result.stderr.strip() == "입력을 확인할 수 없습니다."
    else:
        assert not result.stderr
        summary = json.loads(result.stdout)
        assert (summary["source"], summary["automation"]) == ("file", "unverified")
        assert summary["server_verified"] is False
        assert (
            summary["record_count"], summary["missing_timezone"], summary["missing_record_id"],
            summary["missing_banner_id"], summary["missing_item_id"],
        ) == ((3, 0, 3, 3, 2) if game == "wuwa" else (1, 1, 0, 0, 0))
