#!/usr/bin/env python3
"""가챠 백업 진단·가져오기, WuWa Tracker·rng.moe 복원 파일 생성, StarDB 대조·제출 파일 생성·반영 확인, 자동 수집 설정과 도감 등록을 한다."""
from __future__ import annotations

import argparse
import getpass
import json
import os
from pathlib import Path
import re
import sys
import warnings

if __name__ == "__main__":
    sys.dont_write_bytecode = True
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.core.gacha_collection import request_history as _post_history
from src.core.gacha_history import SRSProfileRequired, read_backup_file, read_history, rng_store
from src.data.data_models import GACHA_HISTORY_PRESETS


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
    "manual": "수동 입력한 기록입니다.",
    "unknown_banner": "배너 유형을 확인할 수 없습니다.",
    "not_older": "해당 배너의 StarDB 첫 기록과 같거나 이후의 시각입니다.",
    "invalid_count": "획득 수량이 올바르지 않습니다.",
    "invalid_id": "기록 또는 품목 번호가 올바르지 않습니다.",
    "unknown_item": "품목의 종류나 등급을 확인할 수 없습니다.",
    "precision_loss": "획득 시각을 초 단위로 정확히 표현할 수 없습니다.",
    "rng_precision_loss": "획득 시각을 밀리초 단위로 정확히 표현할 수 없습니다.",
    "rng_schedule": "공개 배너 설정에서 해당 회차를 확인할 수 없습니다.",
    "rng_store": "전체 백업에 필요한 가챠 저장소 정보가 없습니다.",
    "rng_region": "지원하지 않는 서버 시간대입니다.",
    "wuwa_order": "뽑기 순번이나 원본 기록의 배열 순서를 확인할 수 없습니다.",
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
    if summary.get("time_shifted"):
        display["time_shifted"] = summary["time_shifted"]
    display["uid"] = "***" + (uid[-2:] if len(uid) > 4 else "")
    display["reasons"] = [_REASONS.get(reason, "판정 보류") for reason in summary["reasons"]]
    print(json.dumps(display, ensure_ascii=False), flush=True)
    if "time_shifted" in display:
        print(f"중복 중 {display['time_shifted']}건은 두 백업의 시각이 8시간 달라 기존 기록을 유지합니다.", file=sys.stderr)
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


def _write_backup_file(path: Path, data: dict) -> bool:
    encoded = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    # 기존 파일은 열지 않는다. 쓰기·닫기 실패 시 이번에 생성한 파일만 회수한다.
    created = None
    try:
        with open(path, "xb", opener=lambda name, flags: os.open(name, flags, 0o600)) as stream:
            created = os.fstat(stream.fileno())
            stream.write(encoded)
    except (OSError, KeyboardInterrupt) as exc:
        if created is not None and os.path.samestat(created, path.lstat()):
            path.unlink()
        if isinstance(exc, FileExistsError) and created is None:
            print("기존 파일은 덮어쓰지 않습니다. 새 파일명을 지정하세요.", file=sys.stderr)
        else:
            print("파일을 저장하지 못했습니다. 저장 위치와 권한을 확인하세요.", file=sys.stderr)
        return False
    return True


def _print_summary(summary: dict) -> None:
    display = {key: summary[key] for key in ("total", "matched", "ready", "held")}
    for key in ("time_shifted", "renumbered"):
        if key in summary:
            display[key] = summary[key]
    if any(type(n) is not int or n < 0 for n in display.values()):
        raise ValueError
    display["reasons"] = [_REASONS.get(reason, "판정 보류") for reason in summary["reasons"]]
    print(json.dumps(display, ensure_ascii=False), flush=True)


def _restore_backup(args: argparse.Namespace, owner: dict) -> int:
    data = read_backup_file(args.file, uid=owner["uid"])
    # 백업 형식과 계정을 확인한 후에만 조회한다. 개별 기록은 대조 단계에서 한 번 판독한다.
    if args.game == "wuwa":
        from src.core.gacha_wuwatracker import check_wuwatracker, prepare_wuwatracker

        check_wuwatracker(data, **owner)
        target = args.wuwatracker_export
    else:
        from src.core import gacha_catalog_sources
        from src.core.gacha_rngmoe import prepare_rngmoe

        rng_store(data, owner["server"], owner["uid"])
        target = args.rngmoe_export
    history = _post_history("/api/gacha-history/records", owner)
    if any(history[key] != value for key, value in owner.items()):
        raise ValueError
    if args.game == "wuwa":
        summary, merged = prepare_wuwatracker(history, data, confirm_server=args.confirm_server)
    else:
        summary, merged = prepare_rngmoe(history, data, load_config=gacha_catalog_sources.rngmoe_config)
    _print_summary(summary)
    if summary["held"] or summary["reasons"]:
        print("보류된 기록이 있어 복원 파일을 만들지 않았습니다.", file=sys.stderr)
        return 2
    if not summary["ready"]:
        print("추가할 기록이 없어 복원 파일을 만들지 않았습니다.", file=sys.stderr)
        return 0
    if target is None:
        return 0
    if merged is None:
        raise ValueError
    if args.game == "wuwa":
        print("WuWa Tracker 로컬 복원용 뽑기 파일에는 계정 UID와 기록이 들어갑니다. "
              "사이트에 업로드하지 않습니다.", file=sys.stderr)
    else:
        print("복원 파일에는 모든 프로필의 계정 정보와 기록이 들어갑니다. rng.moe에서 복원하면 모든 프로필이 "
              "교체됩니다. 백업 후 바뀐 기록과 설정은 사라질 수 있습니다.", file=sys.stderr)
    if not _confirmed("저장"):
        print("저장을 취소했습니다.", file=sys.stderr)
        return 0
    if not _write_backup_file(target, merged):
        return 2
    print("복원 파일을 저장했습니다. 사이트에 기록을 보내지 않았습니다.", file=sys.stderr)
    return 0


def _stardb(args: argparse.Namespace, owner: dict) -> int:
    data = read_backup_file(args.file, uid=owner["uid"])
    if args.stardb_verify is not None:
        from src.core.gacha_stardb import verify_stardb_export

        submitted = read_backup_file(args.stardb_verify, uid=owner["uid"])
        before = read_backup_file(args.stardb_before, uid=owner["uid"]) if args.stardb_before else None
        result = verify_stardb_export(owner, submitted, data, confirm_server=args.confirm_server, before=before)
        print(json.dumps(result))
        if before is not None:
            if result["status"] == "confirmed":
                print("제출한 기록만 새로 추가됐고 기존 기록과 프로필은 그대로입니다.", file=sys.stderr)
                return 0
            print("신규 반영과 기존 기록 보존을 모두 확인하지 못했습니다. 재전송하지 말고 전후 백업을 확인하세요.",
                  file=sys.stderr)
            return 2
        if result["status"] == "confirmed":
            print("제출한 기록이 모두 StarDB 백업과 일치합니다.", file=sys.stderr)
            return 0
        print("반영이 확인되지 않은 기록이 있습니다. 다시 제출하기 전에 새 백업으로 대조하세요.", file=sys.stderr)
        return 2

    target = args.stardb_export
    action = "preview" if target is None else "export"
    payload = {**owner, "data": data, "confirm_server": args.confirm_server}
    if args.stardb_format is not None:
        payload["format"] = args.stardb_format
    response = _post_history(f"/api/gacha-history/stardb/{action}", payload)
    summary = response if target is None else response["summary"]
    _print_summary(summary)
    print("외부로 전송하지 않았습니다. StarDB에 올린 기록은 공개될 수 있습니다.", file=sys.stderr)
    if args.stardb_format == "rng":
        print("호스트에서 만드는 StarDB RNG 제출 파일은 rng.moe 백업 복원에 사용할 수 없습니다.", file=sys.stderr)
    if target is None:
        return 0
    if not summary["ready"]:
        print("내보낼 기록이 없어 파일을 만들지 않았습니다.", file=sys.stderr)
        return 2 if summary["held"] or summary["reasons"] else 0
    from src.core.gacha_stardb import read_stardb_submission

    batch = response["data"]
    _, rows = read_stardb_submission(owner, batch, format=args.stardb_format or "uigf")
    if len(rows) != summary["ready"]:
        raise ValueError
    print("제출용 파일에는 계정 UID와 개별 뽑기 기록이 포함됩니다. 보류된 기록은 제외합니다.", file=sys.stderr)
    if not _confirmed("내보내기"):
        print("내보내기를 취소했습니다.", file=sys.stderr)
        return 0
    if not _write_backup_file(target, batch):
        return 2
    importer = "rng.moe" if args.stardb_format == "rng" else "UIGF"
    print(f"파일을 저장했습니다. 계정 연결을 확인한 뒤 StarDB의 {importer} 가져오기 화면에서 직접 제출하세요.",
          file=sys.stderr)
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
    if args.game not in GACHA_HISTORY_PRESETS or args.file is not None or args.srs_profile is not None:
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
    parser.add_argument("--file", type=Path, help="진단·가져오기 대상 파일 또는 WuWa Tracker·StarDB·rng.moe 백업")
    parser.add_argument("--srs-profile", help="Star Rail Station의 프로필 번호")
    parser.add_argument("--confirm-server", action="store_true", help="파일에 없는 서버를 직접 확인했을 때 지정")
    parser.add_argument("--stardb-format", choices=("uigf", "rng"),
                        help="StarDB 대조·제출 형식. 과거 보완은 uigf(기본), 최근 기록도 포함하려면 rng")
    parser.add_argument("--stardb-before", type=Path, metavar="JSON",
                        help="--stardb-verify와 함께 신규 반영과 기존 이력 보존을 확인할 제출 전 StarDB 백업")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--preview", action="store_true", help="호스트 DB와 비교만 하기")
    mode.add_argument("--wuwatracker-preview", action="store_true", help="명조 호스트 기록과 WuWa Tracker 뽑기 백업 대조")
    mode.add_argument("--wuwatracker-export", type=Path, metavar="JSON", help="빠진 묶음을 더해 새 WuWa Tracker 뽑기 파일 생성")
    mode.add_argument("--rngmoe-preview", action="store_true", help="젠존제 호스트 기록과 rng.moe 전체 백업 대조")
    mode.add_argument("--rngmoe-export", type=Path, metavar="JSON", help="누락된 기록을 더해 새 rng.moe 전체 복원 파일 생성")
    mode.add_argument("--stardb-preview", action="store_true", help="젠존제 호스트 기록과 StarDB 내보내기 파일 대조")
    mode.add_argument("--stardb-export", type=Path, metavar="JSON", help="StarDB 기록 보완용 새 제출 파일 생성")
    mode.add_argument("--stardb-verify", type=Path, metavar="JSON", help="제출 파일과 --file의 StarDB 재다운로드 백업 대조")
    mode.add_argument("--apply", action="store_true", help="미리보기 후 확인한 기록 가져오기")
    mode.add_argument("--enable-auto", action="store_true", help="게임별 자동 수집 계정 지정 또는 변경")
    mode.add_argument("--disable-auto", action="store_true", help="게임별 자동 수집 해제")
    mode.add_argument("--live", action="store_true", help="명조 실행 중 직접 전달한 기록 링크를 한 번 조회")
    mode.add_argument("--catalog-item", metavar="ID", help="명조·젠존제·소녀전선2 공개 도감 품목 하나 등록")
    args = None
    try:
        args = parser.parse_args(argv)
        stardb_prepare = args.stardb_preview or args.stardb_export is not None
        if args.stardb_format is not None and not stardb_prepare:
            raise ValueError
        if args.stardb_before is not None and args.stardb_verify is None:
            raise ValueError
        stardb = stardb_prepare or args.stardb_verify is not None
        rngmoe = args.rngmoe_preview or args.rngmoe_export is not None
        wuwatracker = args.wuwatracker_preview or args.wuwatracker_export is not None
        if args.confirm_server and not (args.preview or args.apply or stardb or wuwatracker):
            raise ValueError
        if wuwatracker and (args.game != "wuwa" or args.srs_profile is not None):
            raise ValueError
        if (stardb or rngmoe) and (args.game != "zzz" or args.srs_profile is not None):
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
        if args.enable_auto or args.disable_auto:
            return _configure_auto(args)
        if args.game == "gfl2":
            raise ValueError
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
        owner = {"game": args.game, "server": args.server, "uid": uid}
        if rngmoe or wuwatracker:
            try:
                return _restore_backup(args, owner)
            except (Exception, KeyboardInterrupt):
                if wuwatracker:
                    print("WuWa Tracker 뽑기 백업과 서버, 계정, 로컬 호스트 연결을 확인하세요.", file=sys.stderr)
                else:
                    print("rng.moe 전체 백업과 계정, 로컬 호스트 연결 및 공개 배너 설정 조회를 확인하세요.", file=sys.stderr)
                return 2
        if stardb:
            try:
                return _stardb(args, owner)
            except (Exception, KeyboardInterrupt):
                if args.stardb_before is not None:
                    print("재전송하지 말고 제출 파일, StarDB 전후 백업, 계정과 서버를 확인하세요.", file=sys.stderr)
                elif args.stardb_verify is not None:
                    print("제출 파일과 StarDB에서 다시 받은 백업, 계정과 서버를 확인하세요.", file=sys.stderr)
                else:
                    print("StarDB 내보내기 파일과 계정, 로컬 호스트 연결을 확인하세요.", file=sys.stderr)
                return 2
        data = read_backup_file(args.file, srs_profile=args.srs_profile, uid=uid)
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
