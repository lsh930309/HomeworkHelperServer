"""명조 로컬 로그에서 현재 실행 뒤에 새로 기록된 글로벌 기록 링크만 꺼내는지 합성 파일로 확인한다."""

import os

import pytest

from src.core import wuwa_log
from src.core.wuwa_history import _PAGE


# conftest가 테스트마다 막기 전의 원래 읽기 함수다. tmp_path 파일만 읽는 검사에서 명시적으로 되돌린다.
READER = "_read_from"
ORIGINAL_READ = getattr(wuwa_log, READER)
Tail = wuwa_log.WuwaLogTail

LOG = ("Client", "Saved", "Logs", "Client.log")
WEBVIEW = ("Client", "Binaries", "Win64", "ThirdParty", "KrPcSdk_Global", "KRSDKRes",
           "KRSDKWebView", "debug.log")


def link(record):
    return (f"{_PAGE}svr_id=86d52186155b148b5c138ceb41be9650&player_id=001&lang=ko"
            f"&gacha_id=2&gacha_type=3&svr_area=global&record_id={record}&resources_id=1&platform=PC")


def line(record):
    return f"[2026.01.01-12.00.00:000][  0]LogTemp: Display: open url {link(record)}\n"


@pytest.fixture
def readable(monkeypatch):
    monkeypatch.setattr(wuwa_log, READER, ORIGINAL_READ)


# 복호표는 저장 바이트의 최하위 비트로 상수를 고르므로 자기역원이 아니다(평문의 홀짝이 뒤집힌다).
# 게임이 저장하는 형태는 복호표의 역표로 만든다.
OBFUSCATE = bytes(wuwa_log._PLAIN.index(plain) for plain in range(256))


def stored(path, text):
    """게임이 이 로그 파일에 저장하는 바이트. Client.log만 난독화되고 나머지는 평문이다."""
    data = text.encode("utf-8")
    return data.translate(OBFUSCATE) if path.name == "Client.log" else data


def make(path, text=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(stored(path, text))
    return path


def append(path, text):
    with path.open("ab") as handle:
        handle.write(stored(path, text))


def append_raw(path, data):
    with path.open("ab") as handle:
        handle.write(data)


def game(tmp_path, *files):
    root = tmp_path / "Wuthering Waves Game"
    exe = make(root / "Client" / "Binaries" / "Win64" / "Client-Win64-Shipping.exe")
    return root, exe, [make(root.joinpath(*parts)) for parts in files]


@pytest.mark.parametrize("start", ["exe", "folder", "launcher_exe"])
def test_log_files_are_found_from_the_registered_game_path(tmp_path, start):
    root, exe, logs = game(tmp_path, LOG, WEBVIEW)
    launcher = make(root / "Wuthering Waves.exe")
    path = {"exe": exe, "folder": root, "launcher_exe": launcher}[start]
    assert set(wuwa_log.find_log_files(path)) == set(logs)


def test_only_existing_log_files_are_returned(tmp_path):
    root, exe, logs = game(tmp_path, WEBVIEW)
    assert set(wuwa_log.find_log_files(exe)) == set(logs)
    (root.joinpath(*WEBVIEW)).unlink()
    assert tuple(wuwa_log.find_log_files(exe)) == ()


def test_search_stops_after_a_bounded_number_of_parents(tmp_path):
    make(tmp_path.joinpath(*LOG))
    deep = make(tmp_path.joinpath(*"abcdefgh", "Client-Win64-Shipping.exe"))
    assert tuple(wuwa_log.find_log_files(deep)) == ()
    assert tuple(wuwa_log.find_log_files(tmp_path.joinpath(*"abcdefgh", "missing", "game.exe"))) == ()


def test_reads_are_blocked_unless_a_test_opts_in(tmp_path):
    path = make(tmp_path / "Client.log")
    tail = Tail()
    try:
        tail.latest((path,), "run")
        append(path, line("NEW"))
        result = tail.latest((path,), "run")
    except AssertionError:
        return
    assert result is None


def test_first_observation_ignores_links_from_earlier_runs(tmp_path, readable):
    path = make(tmp_path / "Client.log", line("OLD"))
    tail = Tail()
    assert tail.latest((path,), "run") is None
    append(path, "unrelated\n" + line("NEW1") + "other\n" + line("NEW2"))
    assert tail.latest((path,), "run") == link("NEW2")


def test_incomplete_line_waits_for_the_next_poll(tmp_path, readable):
    path = make(tmp_path / "Client.log")
    tail = Tail()
    assert tail.latest((path,), "run") is None
    whole = line("PARTIAL")
    append(path, whole[:-30])
    assert tail.latest((path,), "run") is None
    append(path, whole[-30:])
    assert tail.latest((path,), "run") == link("PARTIAL")


def test_most_recently_modified_file_wins(tmp_path, readable):
    first = make(tmp_path / "Client.log")
    second = make(tmp_path / "debug.log")
    paths = (first, second)
    tail = Tail()
    assert tail.latest(paths, "run") is None
    append(first, line("FIRST"))
    append(second, line("SECOND"))
    os.utime(first, (2_000_000_000, 2_000_000_000))
    os.utime(second, (1_900_000_000, 1_900_000_000))
    assert tail.latest(paths, "run") == link("FIRST")

    other = Tail()
    assert other.latest(paths, "run") is None
    append(first, line("FIRST2"))
    append(second, line("SECOND2"))
    os.utime(first, (1_900_000_000, 1_900_000_000))
    os.utime(second, (2_000_000_000, 2_000_000_000))
    assert other.latest(paths, "run") == link("SECOND2")


def test_new_runtime_token_sets_a_new_baseline(tmp_path, readable):
    path = make(tmp_path / "Client.log")
    tail = Tail()
    assert tail.latest((path,), "first") is None
    append(path, line("FIRST_RUN"))
    assert tail.latest((path,), "first") == link("FIRST_RUN")
    append(path, line("BEFORE_SWITCH"))
    assert tail.latest((path,), "second") is None
    append(path, line("SECOND_RUN"))
    assert tail.latest((path,), "second") == link("SECOND_RUN")


def test_truncated_file_is_read_from_the_start(tmp_path, readable):
    path = make(tmp_path / "Client.log", "x" * 4096 + "\n")
    tail = Tail()
    assert tail.latest((path,), "run") is None
    path.write_bytes(stored(path, line("ROTATED")))
    assert tail.latest((path,), "run") == link("ROTATED")


@pytest.mark.parametrize("foreign", [
    "https://aki-gm-resources.aki-game.com/aki/gacha/index.html#/record?svr_id=1&player_id=001&record_id=CN",
    "https://ignored.invalid/aki/gacha/index.html#/record?record_id=OTHER",
])
def test_links_outside_the_global_record_page_are_ignored(tmp_path, readable, foreign):
    path = make(tmp_path / "Client.log")
    tail = Tail()
    assert tail.latest((path,), "run") is None
    append(path, f"open url {foreign}\n")
    assert tail.latest((path,), "run") is None


def test_read_failure_returns_none(tmp_path, monkeypatch, readable):
    path = make(tmp_path / "Client.log")
    tail = Tail()
    assert tail.latest((path,), "run") is None
    append(path, line("UNREADABLE"))

    def fail(*args, **kwargs):
        raise OSError("합성 읽기 실패")

    monkeypatch.setattr(wuwa_log, READER, fail)
    assert tail.latest((path,), "run") is None
    path.unlink()
    monkeypatch.setattr(wuwa_log, READER, ORIGINAL_READ)
    assert tail.latest((path,), "run") is None


def test_log_created_during_the_run_is_read_from_the_start(tmp_path, readable):
    old = make(tmp_path / "Client.log", line("OLD"))
    new = tmp_path / "debug.log"
    tail = Tail()
    # 첫 호출 때는 아직 없어서 탐색 결과에 들어 있지 않던 로그다.
    assert tail.latest((old,), "run") is None
    make(new, line("NEW_FILE"))
    assert tail.latest((old, new), "run") == link("NEW_FILE")


def test_file_unreadable_on_first_poll_starts_from_its_end_later(tmp_path, monkeypatch, readable):
    path = make(tmp_path / "Client.log", line("OLD"))

    def fail(*args, **kwargs):
        raise OSError("합성 읽기 실패")

    tail = Tail()
    monkeypatch.setattr(wuwa_log, READER, fail)
    assert tail.latest((path,), "run") is None
    monkeypatch.setattr(wuwa_log, READER, ORIGINAL_READ)
    assert tail.latest((path,), "run") is None
    append(path, line("AFTER"))
    assert tail.latest((path,), "run") == link("AFTER")


def test_obfuscation_table_matches_the_stored_newline():
    # 평문 줄바꿈 0x0A는 0xAF로 저장되므로 원시 바이트에서 줄 경계를 찾으면 안 된다.
    assert sorted(wuwa_log._PLAIN) == list(range(256))
    assert b"\n".translate(OBFUSCATE) == b"\xaf"
    assert b"\xaf".translate(wuwa_log._PLAIN) == b"\n"


def test_obfuscated_client_log_yields_new_link_after_the_baseline(tmp_path, readable):
    path = make(tmp_path / "Client.log", "\ufeffLog file open\n" + line("OLD"))
    assert b"\n" not in path.read_bytes() and _PAGE.encode() not in path.read_bytes()
    tail = Tail()
    assert tail.latest((path,), "run") is None
    append(path, line("NEW"))
    assert tail.latest((path,), "run") == link("NEW")


def test_obfuscated_line_waits_until_its_newline_is_stored(tmp_path, readable):
    path = make(tmp_path / "Client.log")
    tail = Tail()
    assert tail.latest((path,), "run") is None
    # "名"(E5 90 8D)의 E5는 0x0A로 저장된다. 저장 바이트의 0x0A를 줄 경계로 보지 않는다.
    whole = "名 " + line("PENDING")
    assert b"\n" in stored(path, whole[:-1])
    append(path, whole[:-1])
    assert tail.latest((path,), "run") is None
    append(path, whole[-1:])
    assert tail.latest((path,), "run") == link("PENDING")


def test_plain_webview_log_is_read_without_decoding(tmp_path, readable):
    path = make(tmp_path / "debug.log", line("OLD"))
    assert _PAGE.encode() in path.read_bytes()
    tail = Tail()
    assert tail.latest((path,), "run") is None
    append(path, line("WEBVIEW"))
    assert tail.latest((path,), "run") == link("WEBVIEW")


def test_plain_link_bytes_in_client_log_are_not_used(tmp_path, readable):
    # 게임은 Client.log를 항상 난독화해 저장하므로 평문 그대로 들어간 링크는 복호하면 깨진다.
    # 이런 바이트는 게임이 쓴 링크가 아니므로 조회하지 않는 것이 의도한 동작이다.
    path = make(tmp_path / "Client.log")
    tail = Tail()
    assert tail.latest((path,), "run") is None
    append_raw(path, line("RAW").encode("utf-8"))
    assert tail.latest((path,), "run") is None
