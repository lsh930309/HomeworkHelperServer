#!/usr/bin/env python3
"""가챠 백업을 진단하거나 로컬 호스트에서 이력 가져오기, StarDB 대조, 자동 수집 설정, 도감 등록을 한다."""
from __future__ import annotations

import argparse
import getpass
import json
from pathlib import Path
import re
import sys
import warnings

if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.core.gacha_collection import request_history as _post_history
from src.core.gacha_history import SRSProfileRequired, read_backup_file, read_history


class _ProbeParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        # argparse의 기본 오류에는 잘못 입력한 경로나 계정 정보가 포함될 수 있다.
        raise ValueError


_REASONS = {
    "server_unconfirmed": "대상 서버를 확인한 뒤 --confirm-server를 지정하세요.",
    "missing_timezone": "시간대 근거가 부족합니다.",
    "missing_item": "품목 ID를 확인할 수 없습니다.",
    "incomplete_group": "일부만 있는 획득 묶음입니다.",
    "conflict": "같은 기록의 내용이 다릅니다.",
    "missing_lang": "저장 기록에 언어 정보가 없습니다.",
    "missing_count": "저장 기록에서 획득 수량을 확인할 수 없습니다.",
    "manual": "수동 입력한 기록입니다.",
    "unknown_banner": "배너 유형을 확인할 수 없습니다.",
    "precision_loss": "획득 시각을 초 단위로 정확히 표현할 수 없습니다.",
    "language_mismatch": "기록의 언어가 일치하지 않습니다.",
}


def _confirmed(action: str) -> bool:
    print(f"확인하려면 '{action}'를 입력하세요.", file=sys.stderr)
    try:
        return input() == action
    except (EOFError, KeyboardInterrupt):
        return False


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
    if not _confirmed("가져오기"):
        print("가져오기를 취소했습니다.", file=sys.stderr)
        return 0
    result = _post_history("/api/gacha-history/import", {**payload, "expected": summary})
    print(json.dumps({"inserted": result["inserted"]}))
    return 0


def _stardb_preview(payload: dict) -> int:
    summary = _post_history("/api/gacha-history/stardb/preview", payload)
    display = {key: summary[key] for key in ("total", "matched", "ready", "held")}
    if any(type(n) is not int or n < 0 for n in display.values()):
        raise ValueError
    display["reasons"] = [_REASONS.get(reason, "판정 보류") for reason in summary["reasons"]]
    print(json.dumps(display, ensure_ascii=False))
    print("로컬 대조만 완료했습니다. 외부로 전송하지 않았습니다. StarDB에 올린 기록은 공개될 수 있습니다.", file=sys.stderr)
    return 0


def _read_private(prompt: str = "UID > ") -> str:
    if not sys.stdin.isatty():
        return sys.stdin.readline().rstrip("\r\n")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass(prompt)


def _live_wuwa() -> int:
    from src.core.wuwa_history import _same_process, read_wuwa_history

    path = "/api/gacha-history/active/wuwa"
    active = _post_history(path)
    if not active or not _same_process(active["runtime_token"]):
        raise ValueError

    def current():
        return active == _post_history(path) and _same_process(active["runtime_token"])

    link = _read_private("현재 실행에서 직접 연 명조 기록 링크 > ")
    data = read_wuwa_history(link, active, current)
    if not current():
        raise ValueError
    result = _post_history("/api/gacha-history/collect", {**active, "data": data})
    print(json.dumps({"inserted": result["inserted"]}))
    return 0


def _configure_auto(args: argparse.Namespace) -> int:
    if args.game not in ("zzz", "wuwa") or args.file is not None or args.srs_profile is not None:
        raise ValueError
    payload = {"game": args.game}
    if args.enable_auto:
        if not args.server:
            raise ValueError
        uid = _read_private()
        if not uid.isascii() or not uid.isdecimal() or not uid.strip("0"):
            raise ValueError
        payload.update(server=args.server, uid=uid)
        print("이 게임의 자동 수집 대상을 입력한 계정으로 설정합니다.", file=sys.stderr)
    else:
        if args.server is not None:
            raise ValueError
        print("기존 이력을 보존하고 이 게임의 자동 수집을 해제합니다.", file=sys.stderr)
    if not _confirmed("활성화" if args.enable_auto else "해제"):
        print("설정 변경을 취소했습니다.", file=sys.stderr)
        return 0
    result = _post_history("/api/gacha-history/target", payload)
    if result.get("enabled") is not args.enable_auto:
        raise ValueError
    print(json.dumps({"enabled": args.enable_auto}))
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = _ProbeParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--game", choices=("wuwa", "zzz", "hsr", "gfl2"), required=True)
    parser.add_argument("--server", help="파일 진단·가져오기 또는 자동 수집에 사용할 서버")
    parser.add_argument("--file", type=Path, help="진단 또는 가져오기 대상 파일")
    parser.add_argument("--srs-profile", help="Star Rail Station의 프로필 번호")
    parser.add_argument("--confirm-server", action="store_true", help="파일에 없는 서버를 직접 확인했을 때 지정")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--preview", action="store_true", help="호스트 DB와 비교만 하기")
    mode.add_argument("--stardb-preview", action="store_true", help="젠존제 호스트 기록과 StarDB 내보내기 파일 대조")
    mode.add_argument("--apply", action="store_true", help="미리보기 후 확인한 기록 가져오기")
    mode.add_argument("--enable-auto", action="store_true", help="게임별 자동 수집 계정 지정 또는 변경")
    mode.add_argument("--disable-auto", action="store_true", help="게임별 자동 수집 해제")
    mode.add_argument("--live", action="store_true", help="명조 실행 중 직접 전달한 기록 링크를 한 번 조회")
    mode.add_argument("--catalog-item", metavar="ID", help="명조·젠존제·소녀전선2 공개 도감 품목 하나 등록")
    args = None
    try:
        args = parser.parse_args(argv)
        if args.confirm_server and not (args.preview or args.apply or args.stardb_preview):
            raise ValueError
        if args.stardb_preview and (args.game != "zzz" or args.srs_profile is not None):
            raise ValueError
        if args.catalog_item is not None:
            if (args.game not in ("wuwa", "zzz", "gfl2") or args.server is not None
                    or args.file is not None or args.srs_profile is not None
                    or not re.fullmatch(r"[1-9][0-9]{0,19}", args.catalog_item)):
                raise ValueError
            try:
                item = _post_history("/api/gacha-history/catalog", {"game": args.game, "item_id": args.catalog_item})
                print(json.dumps({key: item[key] for key in ("name", "kind", "rank", "hero")}, ensure_ascii=False))
                return 0
            except (Exception, KeyboardInterrupt):
                print("도감 등록을 확인하지 못했습니다. 품목 ID와 호스트 연결을 확인하세요.", file=sys.stderr)
                return 2
        if args.game == "gfl2":
            raise ValueError
        if args.enable_auto or args.disable_auto:
            return _configure_auto(args)
        if args.live:
            if (args.game != "wuwa" or args.server is not None
                    or args.file is not None or args.srs_profile is not None):
                raise ValueError
            try:
                return _live_wuwa()
            except (Exception, KeyboardInterrupt):
                # 네트워크·입력 예외에는 민감한 조회 자료가 포함될 수 있다.
                print("명조 실행과 수집 대상, 현재 기록 링크를 확인하세요.", file=sys.stderr)
                return 2
        if not args.server or args.file is None:
            raise ValueError
        uid = _read_private()
        data = read_backup_file(args.file, srs_profile=args.srs_profile, uid=uid)
        owner = {"game": args.game, "server": args.server, "uid": uid}
        if args.stardb_preview:
            try:
                return _stardb_preview({**owner, "data": data, "confirm_server": args.confirm_server})
            except (Exception, KeyboardInterrupt):
                print("StarDB 내보내기 파일과 계정, 로컬 호스트 연결을 확인하세요.", file=sys.stderr)
                return 2
        if args.preview or args.apply:
            return _import_history({**owner, "data": data, "confirm_server": args.confirm_server}, apply=args.apply)
        history = read_history(data, **owner)
    except SRSProfileRequired as exc:
        if args and args.stardb_preview:
            print("StarDB의 젠존제 내보내기 파일을 지정하세요.", file=sys.stderr)
            return 2
        print("--srs-profile 선택 가능 번호 " + ", ".join(exc.keys), file=sys.stderr)
        return 2
    except (OSError, ValueError, TypeError, KeyError, RecursionError, EOFError, getpass.GetPassWarning):
        message = "입력을 확인할 수 없습니다."
        if args and (args.preview or args.apply):
            message = "백업 형식과 대상 계정, 로컬 호스트 연결을 확인하고 다시 미리 보세요. 암호화된 백업은 지원하지 않습니다."
        if args and (args.enable_auto or args.disable_auto):
            message = "게임과 서버, 계정, 로컬 호스트의 자동 수집 설정을 확인하세요."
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
