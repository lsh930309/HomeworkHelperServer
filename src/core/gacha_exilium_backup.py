"""EXILIUM 설정에서 사용하는 전체 백업의 포장과 해제만 수행한다."""

import base64
import gzip
import json
import re
import time
import zlib

import requests

from src.core.gacha_exilium import exilium_owners
from src.core.gacha_history import MAX_BACKUP_BYTES, parse_backup_json


# https://exilium.xyz/_next/static/chunks/2790.ca4d1c65ae6893f5.js
# 설정 화면의 공개 decryptBackup, encryptBackup 참조. 배포 시 변경될 수 있다.
_SETTINGS = "https://exilium.xyz/settings"
_OPEN = "4028fcc7fd7d2eab2289b47a723dd4ee08fb9e1d23"
_SEAL = "40d2aff62b8e43e3518e705530e71654f63f1d1429"
_FRAME = re.compile(rb"([0-9a-f]+):(?:T([0-9a-fA-F]{1,8}),)?")


def _action_result(body: bytearray) -> str:
    # https://github.com/kiriya55/yoohee-tracker/blob/main/src/lib/exiliumDecrypt.ts
    # 긴 문자열은 10:T<16진수 바이트 수>,... 형태이며 바로 다음 프레임이 이어진다.
    # 짧은 문자열은 결과 행에 직접 들어간다. 다른 화면 데이터는 반환하지 않는다.
    pos = 0
    texts = {}
    result = None
    while pos < len(body):
        if body[pos] == 10:
            pos += 1
            continue
        frame = _FRAME.match(body, pos)
        if not frame:
            raise ValueError
        key, size = frame.groups()
        pos = frame.end()
        if size:
            end = pos + int(size, 16)
            if end > len(body) or key in texts:
                raise ValueError
            texts[key] = body[pos:end].decode("utf-8")
            pos = end
            continue
        end = body.find(b"\n", pos)
        if end < 0:
            end = len(body)
        if body[pos:pos + 1] in (b"E", b"T"):
            raise ValueError
        if key == b"1":
            if result is not None:
                raise ValueError
            result = json.loads(body[pos:end])
        pos = end + 1
    if not isinstance(result, str) or not result.strip():
        raise ValueError
    if result.startswith("$"):
        result = texts.get(result[1:].encode("ascii"), "")
        if not result.strip():
            raise ValueError
    return result


def _exchange(action: str, payload: bytes) -> str:
    headers = {
        "Accept": "text/x-component", "Content-Type": "text/plain;charset=UTF-8",
        "Accept-Encoding": "identity", "Next-Action": action,
        "Origin": "https://exilium.xyz", "Referer": _SETTINGS,
    }
    body = bytearray()
    with requests.Session() as session:
        session.trust_env = False
        with session.post(_SETTINGS, data=payload, headers=headers, allow_redirects=False,
                          timeout=(3, 12), stream=True) as response:
            mime = response.headers.get("Content-Type", "").partition(";")[0].strip().lower()
            if (response.status_code != 200 or mime != "text/x-component"
                    or response.headers.get("Content-Encoding", "identity").lower() != "identity"
                    or int(response.headers.get("Content-Length", "0")) > MAX_BACKUP_BYTES):
                raise ValueError
            for chunk in response.iter_content(64 * 1024):
                if len(body) + len(chunk) > MAX_BACKUP_BYTES:
                    raise ValueError
                body.extend(chunk)
    return _action_result(body)


def _unpack(result: str) -> str:
    packed = json.loads(result)
    if not isinstance(packed, str):
        raise ValueError
    stream = zlib.decompressobj(16 + zlib.MAX_WBITS)
    raw = stream.decompress(base64.b64decode(packed, validate=True), MAX_BACKUP_BYTES + 1)
    if len(raw) > MAX_BACKUP_BYTES or not stream.eof or stream.unused_data:
        raise ValueError
    text = raw.decode("utf-8")
    state = parse_backup_json(text).get("state")
    if not isinstance(state, dict) or not isinstance(state.get("profilesData"), dict):
        raise ValueError
    return text


def transfer_exilium_backup(text: str, *, seal: bool) -> str:
    """입력 오류와 사이트 응답 오류를 구분한다. 요청과 응답은 메모리에만 둔다."""
    raw = text.encode("utf-8")
    if len(raw) > MAX_BACKUP_BYTES:
        raise ValueError
    data = parse_backup_json(text)
    if seal:
        exilium_owners(data)
        # 설정 화면은 이미 저장된 gzip/base64 문자열을 JSON.stringify한 뒤 넘긴다.
        argument = json.dumps(base64.b64encode(gzip.compress(raw, mtime=0)).decode("ascii"))
    else:
        argument = data.get("data")
        if (data.keys() != {"version", "timestamp", "data"}
                or type(data["version"]) is not int or data["version"] != 2
                or type(data["timestamp"]) is not int or not 10**12 <= data["timestamp"] < 10**13
                or not isinstance(argument, str) or not argument.strip()):
            raise ValueError
    payload = json.dumps([argument], ensure_ascii=False).encode("utf-8")
    if len(payload) > MAX_BACKUP_BYTES:
        raise ValueError
    try:
        result = _exchange(_SEAL if seal else _OPEN, payload)
        if not seal:
            return _unpack(result)
        backup = json.dumps({"timestamp": time.time_ns() // 1_000_000, "version": 2, "data": result},
                            ensure_ascii=False, separators=(",", ":"))
        if len(backup.encode("utf-8")) > MAX_BACKUP_BYTES:
            raise ValueError
        return backup
    except (OSError, ValueError, RecursionError, OverflowError, zlib.error):
        raise LookupError from None
