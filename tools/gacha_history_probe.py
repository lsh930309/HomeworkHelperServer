#!/usr/bin/env python3
"""기본은 가챠 백업 파일 진단, 선택 시 로컬 호스트에서 미리보기와 가져오기를 한다."""
from __future__ import annotations

import argparse
import getpass
import json
from pathlib import Path
import sys
import warnings

if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.api.runtime_config import resolve_local_api_base_url
from src.core.gacha_history import SRSProfileRequired, read_backup_file, read_history


class _ProbeParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        # argparse의 기본 오류에는 잘못 입력한 경로나 계정 정보가 포함될 수 있다.
        raise ValueError


def _post_history(path: str, payload: dict) -> dict:
    import requests

    with requests.Session() as session:
        session.trust_env = False
        response = session.post(
            resolve_local_api_base_url() + path, json=payload, timeout=30, allow_redirects=False,
        )
        if response.status_code != 200:
            raise ValueError
        result = response.json()
        if not isinstance(result, dict):
            raise ValueError
        return result


_REASONS = {
    "server_unconfirmed": "대상 서버를 확인한 뒤 --confirm-server를 지정하세요.",
    "missing_timezone": "시간대 근거가 부족합니다.",
    "missing_item": "품목 ID를 확인할 수 없습니다.",
    "incomplete_group": "일부만 있는 획득 묶음입니다.",
    "conflict": "같은 기록의 내용이 다릅니다.",
}


def _import_history(payload: dict, *, apply: bool) -> int:
    summary = _post_history("/api/gacha-history/preview", payload)
    if any(summary[k] != payload[k] for k in ("game", "server", "uid")):
        raise ValueError
    uid = payload["uid"]
    display = {k: summary[k] for k in ("game", "server", "start", "end", "total", "new", "duplicates", "held")}
    display["uid"] = "***" + (uid[-2:] if len(uid) > 4 else "")
    display["reasons"] = [_REASONS.get(reason, "판정 보류") for reason in summary["reasons"]]
    print(json.dumps(display, ensure_ascii=False), flush=True)
    if not apply:
        return 0
    if summary["held"] or summary["reasons"]:
        print("보류 사유를 확인하세요. 저장하지 않았습니다.", file=sys.stderr)
        return 2
    print("선택한 계정에 반영하려면 '가져오기'를 입력하세요.", file=sys.stderr)
    try:
        confirmed = input() == "가져오기"
    except (EOFError, KeyboardInterrupt):
        confirmed = False
    if not confirmed:
        print("가져오기를 취소했습니다.", file=sys.stderr)
        return 0
    result = _post_history("/api/gacha-history/import", {**payload, "expected": summary})
    print(json.dumps({"inserted": result["inserted"]}))
    return 0


def _read_uid() -> str:
    if not sys.stdin.isatty():
        return sys.stdin.readline().rstrip("\r\n")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass("UID > ")


def main(argv: list[str] | None = None) -> int:
    parser = _ProbeParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--game", choices=("wuwa", "zzz", "hsr"), required=True)
    parser.add_argument("--server", required=True)
    parser.add_argument("--file", type=Path, required=True)
    parser.add_argument("--srs-profile", help="Star Rail Station의 프로필 번호")
    parser.add_argument("--confirm-server", action="store_true", help="파일에 없는 서버를 직접 확인했을 때 지정")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--preview", action="store_true", help="호스트 DB와 비교만 하기")
    mode.add_argument("--apply", action="store_true", help="미리보기 후 확인한 기록 가져오기")
    args = None
    try:
        args = parser.parse_args(argv)
        if args.confirm_server and not (args.preview or args.apply):
            raise ValueError
        uid = _read_uid()
        data = read_backup_file(args.file, srs_profile=args.srs_profile, uid=uid)
        owner = {"game": args.game, "server": args.server, "uid": uid}
        if args.preview or args.apply:
            return _import_history({**owner, "data": data, "confirm_server": args.confirm_server}, apply=args.apply)
        history = read_history(data, **owner)
    except SRSProfileRequired as exc:
        print("--srs-profile 선택 가능 번호 " + ", ".join(exc.keys), file=sys.stderr)
        return 2
    except (OSError, ValueError, TypeError, KeyError, RecursionError, EOFError, getpass.GetPassWarning):
        message = "입력을 확인할 수 없습니다."
        if args and (args.preview or args.apply):
            message = "백업 형식과 대상 계정, 로컬 호스트 연결을 확인하고 다시 미리 보세요. 암호화된 백업은 지원하지 않습니다."
        print(message, file=sys.stderr)
        return 2

    records = history["records"]
    print(json.dumps({
        "source": "file",
        "automation": "unverified",
        "server_verified": history["server_verified"],
        "record_count": len(records),
        "missing_timezone": sum(row["offset_minutes"] is None for row in records),
        "missing_item_id": sum(row["item_id"] is None for row in records),
        "missing_banner_id": sum(row["banner_id"] is None for row in records),
        "missing_record_id": sum(row["record_id"] is None for row in records),
    }))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
