"""gfl2_winsys: 가짜 백엔드로 인증서 등록·해제와 시스템 프록시 저널 복원을 검증한다.

실제 레지스트리·인증서 저장소·WinINet은 호출하지 않는다.
"""
from __future__ import annotations

import hashlib
import json
import sys

import pytest

from src.core import gfl2_winsys as ws
from src.core.gfl2_winsys import (
    INTERNET_OPTION_REFRESH,
    INTERNET_OPTION_SETTINGS_CHANGED,
    PROXY_ENABLE,
    PROXY_SERVER,
    REG_DWORD,
    REG_SZ,
    ProxyBusyError,
    ProxySession,
    RecoverResult,
)


class FakeBackend:
    def __init__(self, registry=None, certs=None, decline=False):
        self.registry: dict = dict(registry or {})
        self.certs: dict[bytes, bytes] = dict(certs or {})
        self.notifications: list[int] = []
        self.decline = decline
        self.fail_on_set: str | None = None

    def reg_get(self, name):
        return self.registry.get(name)

    def reg_set(self, name, value, kind):
        if name == self.fail_on_set:
            raise OSError("가짜 쓰기 실패")
        self.registry[name] = (value, kind)

    def reg_delete(self, name):
        self.registry.pop(name, None)

    def internet_notify(self, option):
        self.notifications.append(option)

    def cert_add(self, cert_der):
        if self.decline:
            return False
        self.certs[hashlib.sha1(cert_der).digest()] = cert_der
        return True

    def cert_contains(self, sha1):
        return sha1 in self.certs

    def cert_delete(self, sha1):
        if self.decline:
            return False
        self.certs.pop(sha1, None)
        return True


OURS = {PROXY_SERVER: ("127.0.0.1:8899", REG_SZ), PROXY_ENABLE: (1, REG_DWORD)}


@pytest.fixture
def journal(tmp_path):
    return tmp_path / "gfl2-proxy.json"


def test_no_original_values_are_deleted_on_recover(journal):
    be = FakeBackend()
    s = ProxySession(journal, be)
    s.enable(8899)
    assert be.registry == OURS
    assert json.loads(journal.read_text())["transition"] is False
    report = s.recover()
    assert report.result is RecoverResult.RESTORED
    assert be.registry == {}
    assert not journal.exists()


def test_original_proxy_is_restored(journal):
    original = {PROXY_SERVER: ("corp:3128", REG_SZ), PROXY_ENABLE: (0, REG_DWORD), "AutoConfigURL": ("http://pac", REG_SZ)}
    be = FakeBackend(original)
    s = ProxySession(journal, be)
    s.enable(8899)
    assert be.registry["AutoConfigURL"] == ("http://pac", REG_SZ)
    assert s.disable().result is RecoverResult.RESTORED
    assert be.registry == original


def test_foreign_change_is_kept_and_journal_removed(journal):
    be = FakeBackend()
    s = ProxySession(journal, be)
    s.enable(8899)
    be.registry[PROXY_SERVER] = ("other:9000", REG_SZ)
    be.notifications.clear()
    report = s.recover()
    assert report.result is RecoverResult.KEPT_FOREIGN
    assert be.registry == {PROXY_SERVER: ("other:9000", REG_SZ), PROXY_ENABLE: (1, REG_DWORD)}
    assert be.notifications == []
    assert not journal.exists()


def test_crash_leaves_journal_and_new_instance_restores(journal):
    original = {PROXY_SERVER: ("corp:3128", REG_SZ), PROXY_ENABLE: (1, REG_DWORD)}
    be = FakeBackend(original)
    crashed = ProxySession(journal, be)
    crashed.enable(8899)
    crashed._release()  # 프로세스 종료로 lock이 풀린 상태를 흉내 낸다.
    assert journal.exists()
    report = ProxySession(journal, be).recover()
    assert report.result is RecoverResult.RESTORED
    assert be.registry == original


def test_interrupted_transition_restores_partial_write(journal):
    be = FakeBackend({PROXY_ENABLE: (0, REG_DWORD)})
    # enable이 저널(transition=True)과 ProxyServer만 쓰고 끊긴 상태.
    journal.write_text(json.dumps({
        "port": 8899, "transition": True,
        "original": {PROXY_ENABLE: [0, REG_DWORD], PROXY_SERVER: None},
    }))
    be.registry[PROXY_SERVER] = ("127.0.0.1:8899", REG_SZ)
    report = ProxySession(journal, be).recover()
    assert report.result is RecoverResult.RESTORED
    assert report.interrupted is True
    assert be.registry == {PROXY_ENABLE: (0, REG_DWORD)}
    assert not journal.exists()


def _legacy_journal(journal, port=8899):
    # 이전 버전은 ProxyServer를 프로토콜별 형식(`https=127.0.0.1:<port>`)으로 썼다.
    journal.write_text(json.dumps({
        "port": port, "transition": False,
        "original": {PROXY_SERVER: ["corp:3128", REG_SZ], PROXY_ENABLE: [0, REG_DWORD]},
    }))


def test_legacy_protocol_specific_value_is_restored(journal):
    be = FakeBackend({PROXY_SERVER: ("https=127.0.0.1:8899", REG_SZ), PROXY_ENABLE: (1, REG_DWORD)})
    _legacy_journal(journal)
    report = ProxySession(journal, be).recover()
    assert report.result is RecoverResult.RESTORED
    assert be.registry == {PROXY_SERVER: ("corp:3128", REG_SZ), PROXY_ENABLE: (0, REG_DWORD)}
    assert not journal.exists()


def test_legacy_value_for_another_port_is_foreign(journal):
    be = FakeBackend({PROXY_SERVER: ("https=127.0.0.1:9000", REG_SZ), PROXY_ENABLE: (1, REG_DWORD)})
    _legacy_journal(journal)
    report = ProxySession(journal, be).recover()
    assert report.result is RecoverResult.KEPT_FOREIGN
    assert be.registry[PROXY_SERVER] == ("https=127.0.0.1:9000", REG_SZ)


def test_interrupted_before_any_write_is_harmless(journal):
    original = {PROXY_SERVER: ("corp:3128", REG_SZ)}
    be = FakeBackend(original)
    journal.write_text(json.dumps({
        "port": 8899, "transition": True,
        "original": {PROXY_ENABLE: None, PROXY_SERVER: ["corp:3128", REG_SZ]},
    }))
    report = ProxySession(journal, be).recover()
    assert report.result is RecoverResult.RESTORED
    assert be.registry == original


def test_notifications_are_39_then_37(journal):
    be = FakeBackend()
    s = ProxySession(journal, be)
    s.enable(8899)
    assert be.notifications == [INTERNET_OPTION_SETTINGS_CHANGED, INTERNET_OPTION_REFRESH]
    assert be.notifications == [39, 37]
    be.notifications.clear()
    s.recover()
    assert be.notifications == [39, 37]


def test_enable_refused_while_another_instance_holds_lock(journal):
    be = FakeBackend()
    first = ProxySession(journal, be)
    first.enable(8899)
    second = ProxySession(journal, be)
    with pytest.raises(ProxyBusyError):
        second.enable(9000)
    with pytest.raises(ProxyBusyError):
        second.recover()
    assert be.registry == OURS
    first.disable()
    second.enable(9000)
    assert be.registry[PROXY_SERVER] == ("127.0.0.1:9000", REG_SZ)
    second.disable()


def test_enable_with_leftover_journal_keeps_true_original(journal):
    original = {PROXY_SERVER: ("corp:3128", REG_SZ), PROXY_ENABLE: (1, REG_DWORD)}
    be = FakeBackend(original)
    crashed = ProxySession(journal, be)
    crashed.enable(8899)
    crashed._release()
    fresh = ProxySession(journal, be)
    fresh.enable(8899)
    fresh.disable()
    assert be.registry == original


def test_failed_write_rolls_back_and_releases_lock(journal):
    be = FakeBackend()
    be.fail_on_set = PROXY_ENABLE
    s = ProxySession(journal, be)
    with pytest.raises(OSError):
        s.enable(8899)
    assert be.registry == {}
    assert not journal.exists()
    be.fail_on_set = None
    ProxySession(journal, be).enable(8899)


def test_recover_without_journal_does_nothing(journal):
    be = FakeBackend({PROXY_ENABLE: (1, REG_DWORD)})
    assert ProxySession(journal, be).recover().result is RecoverResult.NOTHING
    assert be.notifications == []
    assert be.registry == {PROXY_ENABLE: (1, REG_DWORD)}


def test_journal_and_errors_do_not_leak_path(journal, caplog):
    be = FakeBackend()
    s = ProxySession(journal, be)
    s.enable(8899)
    with pytest.raises(ProxyBusyError) as exc:
        ProxySession(journal, be).enable(1)
    assert str(journal.parent) not in str(exc.value)
    s.disable()


# ---------------------------------------------------------------- 인증서

OUR_CA = b"our-ca-der"
OTHER_CA = b"other-ca-der"


def test_install_and_uninstall_touch_only_our_cert():
    be = FakeBackend(certs={hashlib.sha1(OTHER_CA).digest(): OTHER_CA})
    assert ws.install_ca(OUR_CA, be) is True
    assert ws.is_trusted(OUR_CA, be)
    assert ws.uninstall_ca(OUR_CA, be) is True
    assert not ws.is_trusted(OUR_CA, be)
    assert ws.is_trusted(OTHER_CA, be)
    # 이미 없는 경우에도 다른 인증서를 지우지 않는다.
    assert ws.uninstall_ca(OUR_CA, be) is True
    assert ws.is_trusted(OTHER_CA, be)


def test_user_declining_install_is_failure(caplog):
    be = FakeBackend(decline=True)
    with caplog.at_level("WARNING", logger=ws.__name__):
        assert ws.install_ca(OUR_CA, be) is False
    assert not ws.is_trusted(OUR_CA, be)
    fp = hashlib.sha1(OUR_CA).hexdigest()
    assert fp[:8] in caplog.text
    assert fp not in caplog.text


@pytest.mark.skipif(sys.platform == "win32", reason="비 Windows 동작")
def test_real_backend_refuses_non_windows(journal):
    with pytest.raises(ws.WinSysUnsupportedError):
        ws.WindowsBackend()
    with pytest.raises(ws.WinSysUnsupportedError):
        ProxySession(journal)
    with pytest.raises(ws.WinSysUnsupportedError):
        ws.is_trusted(OUR_CA)
