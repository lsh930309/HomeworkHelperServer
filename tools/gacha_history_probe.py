#!/usr/bin/env python3
"""명조·젠존제 기록 JSON을 한 번 읽고 계정 정보가 없는 집계만 출력한다."""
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

from src.core.gacha_history import read_history


class _ProbeParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        # argparse의 기본 오류에는 잘못 입력한 경로나 계정 정보가 포함될 수 있다.
        raise ValueError


def _unique_fields(pairs: list[tuple[str, object]]) -> dict:
    # 중복 UID 등에서 마지막 값으로 소유자가 바뀌지 않게 한다.
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError
    return fields


def _read_uid() -> str:
    if not sys.stdin.isatty():
        return sys.stdin.readline().rstrip("\r\n")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass("UID > ")


def main(argv: list[str] | None = None) -> int:
    parser = _ProbeParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--game", choices=("wuwa", "zzz"), required=True)
    parser.add_argument("--server", required=True)
    parser.add_argument("--file", type=Path, required=True)
    try:
        args = parser.parse_args(argv)
        if not args.file.is_file():
            raise ValueError
        with args.file.open(encoding="utf-8-sig") as stream:
            data = json.load(stream, object_pairs_hook=_unique_fields)
        history = read_history(data, game=args.game, server=args.server, uid=_read_uid())
    except (OSError, ValueError, RecursionError, EOFError, getpass.GetPassWarning):
        print("입력을 확인할 수 없습니다.", file=sys.stderr)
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
