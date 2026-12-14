"""명조가 이번 실행에서 로그에 새로 남긴 글로벌 기록 링크만 찾는다.

링크는 사용자가 게임 안에서 기록 화면을 열 때 로그에 기록된다. 실행 전부터 남아 있던
줄은 다른 실행의 링크일 수 있으므로 실행마다 파일 끝을 기준점으로 잡고 그 뒤만 읽는다.
게임은 `Client.log`를 바이트 단위로 난독화해 저장하므로 읽은 바이트를 메모리에서만 복호한다.
링크·경로·예외 내용은 로그에 남기지 않는다.
"""
from __future__ import annotations

import os
from pathlib import Path
import re

from src.core.wuwa_history import _PAGE


# 게임 루트 기준 상대 경로. 실행 파일 위치에서 위로 올라가며 루트를 찾는다.
_LOGS = (
    Path("Client/Saved/Logs/Client.log"),
    Path("Client/Binaries/Win64/ThirdParty/KrPcSdk_Global/KRSDKRes/KRSDKWebView/debug.log"),
)
_MAX_LEVELS = 5
# 게임이 난독화해 저장하는 로그의 파일 이름. 나머지 로그는 평문이다.
_OBFUSCATED = _LOGS[0].name
# 저장된 바이트의 최하위 비트에 따라 0xA5 또는 0xEF와 XOR하면 평문이 된다. 위치와 무관하고
# 길이를 바꾸지 않으므로 읽은 위치(원시 바이트 오프셋)는 복호 전후가 같다.
_PLAIN = bytes(b ^ (0xA5 if b & 1 else 0xEF) for b in range(256))
# read_wuwa_history가 받는 문자만 이어 붙여 줄 안의 다른 내용이 링크에 섞이지 않게 한다.
_LINK = re.compile(re.escape(_PAGE.encode("ascii")) + rb"[A-Za-z0-9._~=&-]*")


def find_log_files(game_path: str | None) -> tuple[Path, ...]:
    """등록 경로의 상위 디렉터리 중 로그가 있는 첫 게임 루트의 로그 파일을 돌려준다."""
    if not game_path:
        return ()
    directory = Path(game_path)
    if not directory.is_dir():
        directory = directory.parent
    for _ in range(_MAX_LEVELS):
        files = tuple(directory / log for log in _LOGS if (directory / log).is_file())
        if files:
            return files
        if directory.parent == directory:
            break
        directory = directory.parent
    return ()


def _read_from(path: Path, offset: int | None) -> tuple[int, float, bytes]:
    """로그 바이트를 읽는 유일한 통로다. (읽기 시작 위치, 수정 시각, 바이트)를 돌려준다.

    offset이 None이면 내용을 읽지 않고 파일 끝 위치만 돌려준다. 파일이 offset보다
    짧아졌으면(교체·잘림) 처음부터 읽는다.
    """
    with open(path, "rb") as file:
        status = os.fstat(file.fileno())
        if offset is None:
            return status.st_size, status.st_mtime, b""
        start = offset if status.st_size >= offset else 0
        file.seek(start)
        return start, status.st_mtime, file.read(status.st_size - start)


class WuwaLogTail:
    """한 게임 실행(runtime_token) 동안 각 로그 파일의 읽은 위치를 기억한다.

    동시에 한 작업만 호출한다는 전제로 사용한다(메인 창이 이전 작업 종료 전 재제출하지 않는다).
    """

    def __init__(self) -> None:
        self._runtime_token: str | None = None
        self._initial: frozenset[Path] = frozenset()
        self._offsets: dict[Path, int] = {}

    def latest(self, paths: tuple[Path, ...], runtime_token: str) -> str | None:
        """지난 호출 이후 새로 기록된 완성된 줄에서 가장 최근 링크를 돌려준다."""
        if runtime_token != self._runtime_token:
            self._runtime_token = runtime_token
            # 이 실행에서 처음 확인한 시점에 이미 있던 파일은 이전 실행의 내용을 담고 있을 수 있다.
            self._initial = frozenset(paths)
            self._offsets = {}
        found: list[tuple[float, str]] = []
        for path in paths:
            # 첫 확인 때 있던 파일은 끝을 기준점으로 잡고, 이번 실행 중 새로 생긴 파일은 처음부터 읽는다.
            baseline = path not in self._offsets and path in self._initial
            try:
                start, modified, data = _read_from(path, None if baseline else self._offsets.get(path, 0))
            except OSError:
                # 이 파일은 이번 회차에 읽지 않는다. 기준점도 그대로 둔다.
                continue
            if baseline:
                self._offsets[path] = start
                continue
            if path.name == _OBFUSCATED:
                data = data.translate(_PLAIN)
            end = data.rfind(b"\n") + 1
            self._offsets[path] = start + end
            links = _LINK.findall(data[:end])
            if links:
                found.append((modified, links[-1].decode("ascii")))
        if not found:
            return None
        return max(found, key=lambda item: item[0])[1]
