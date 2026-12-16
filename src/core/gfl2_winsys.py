"""소녀전선2 기록 요청 가로채기에 필요한 Windows 현재 사용자 설정을 바꾸고 되돌린다.

두 가지만 다룬다.
- 현재 사용자 Root 인증서 저장소에 우리 CA를 등록·해제한다(crypt32).
- 현재 사용자 WinINet 시스템 프록시의 ProxyEnable·ProxyServer 두 값을 우리 프록시로 바꾸고 원래 값으로 되돌린다.

모든 OS 호출은 `WinSysBackend` 하나를 거친다. 실제 구현 `WindowsBackend`는 Windows에서만 만들 수 있고,
테스트는 가짜 백엔드를 주입한다. 로그·예외에는 인증서 지문 앞 8자만 넣고 경로·레지스트리 키는 넣지 않는다.
"""
from __future__ import annotations

from dataclasses import dataclass
import enum
import hashlib
import json
import logging
import os
from pathlib import Path
import sys
from typing import Any, Protocol


logger = logging.getLogger(__name__)

# winreg 값 형식. winreg는 Windows에만 있으므로 같은 숫자를 여기 둔다.
REG_SZ = 1
REG_DWORD = 4

PROXY_ENABLE = "ProxyEnable"
PROXY_SERVER = "ProxyServer"
_PROXY_NAMES = (PROXY_ENABLE, PROXY_SERVER)

INTERNET_OPTION_REFRESH = 37
INTERNET_OPTION_SETTINGS_CHANGED = 39

# 레지스트리 값 하나: (값, 형식). 값이 없으면 None.
RegValue = tuple[Any, int] | None


class WinSysUnsupportedError(RuntimeError):
    """Windows가 아닌 환경에서 실제 백엔드를 만들려고 할 때."""


class ProxyBusyError(RuntimeError):
    """다른 인스턴스가 시스템 프록시를 쓰고 있을 때."""


class WinSysBackend(Protocol):
    """이 모듈이 쓰는 OS 호출 전부. 레지스트리 이름은 Internet Settings 키 아래 값 이름이다."""

    def reg_get(self, name: str) -> RegValue: ...
    def reg_set(self, name: str, value: Any, kind: int) -> None: ...
    def reg_delete(self, name: str) -> None: ...
    def internet_notify(self, option: int) -> None: ...
    # 인증서 저장소. 반환 False는 사용자가 Windows 확인 대화상자에서 거절했음을 뜻한다.
    def cert_add(self, cert_der: bytes) -> bool: ...
    def cert_contains(self, sha1: bytes) -> bool: ...
    def cert_delete(self, sha1: bytes) -> bool: ...


def fingerprint(cert_der: bytes) -> str:
    """로그용 SHA-1 지문 앞 8자."""
    return hashlib.sha1(cert_der).hexdigest()[:8]


def _default_backend(backend: WinSysBackend | None) -> WinSysBackend:
    return backend if backend is not None else WindowsBackend()


# ---------------------------------------------------------------- 인증서

def install_ca(cert_der: bytes, backend: WinSysBackend | None = None) -> bool:
    """CA를 현재 사용자 Root 저장소에 등록한다. 사용자가 거절하면 False."""
    ok = _default_backend(backend).cert_add(cert_der)
    if ok:
        logger.info("GFL2 CA 등록 완료(%s)", fingerprint(cert_der))
    else:
        logger.warning("GFL2 CA 등록을 사용자가 거절함(%s)", fingerprint(cert_der))
    return ok


def uninstall_ca(cert_der: bytes, backend: WinSysBackend | None = None) -> bool:
    """SHA-1 지문이 같은 우리 인증서만 지운다. 없었거나 지웠으면 True, 사용자가 거절하면 False."""
    store = _default_backend(backend)
    sha1 = hashlib.sha1(cert_der).digest()
    if not store.cert_contains(sha1):
        return True
    ok = store.cert_delete(sha1)
    if ok:
        logger.info("GFL2 CA 해제 완료(%s)", fingerprint(cert_der))
    else:
        logger.warning("GFL2 CA 해제를 사용자가 거절함(%s)", fingerprint(cert_der))
    return ok


def is_trusted(cert_der: bytes, backend: WinSysBackend | None = None) -> bool:
    return _default_backend(backend).cert_contains(hashlib.sha1(cert_der).digest())


# ---------------------------------------------------------------- 시스템 프록시

class RecoverResult(enum.Enum):
    NOTHING = "nothing"        # 저널이 없어 할 일이 없었다.
    RESTORED = "restored"      # 원래 값으로 되돌렸다.
    KEPT_FOREIGN = "kept_foreign"  # 다른 프로그램이 값을 바꿔 두어 손대지 않고 저널만 지웠다.


@dataclass(frozen=True)
class RecoverReport:
    result: RecoverResult
    # 저널이 enable 도중 중단된 상태였는지.
    interrupted: bool = False


def _ours(port: int) -> dict[str, RegValue]:
    # 모든 프로토콜에 같은 프록시를 쓰는 전체 형식이다(Elmo와 같다). 실호스트 실증에서 게임(Unity)은
    # `https=` 같은 프로토콜별 형식을 무시하고 직접 연결했다. 평문 HTTP는 프록시가 그대로 중계한다.
    return {
        PROXY_SERVER: (f"127.0.0.1:{port}", REG_SZ),
        PROXY_ENABLE: (1, REG_DWORD),
    }


def _is_ours(name: str, value: RegValue, port: int) -> bool:
    """value가 저널의 port로 우리가 쓴 값인지. 이전 버전이 쓴 프로토콜별 형식(`https=`)도 우리 값이다."""
    if value == _ours(port)[name]:
        return True
    return name == PROXY_SERVER and value == (f"https=127.0.0.1:{port}", REG_SZ)


def _encode(value: RegValue) -> list[Any] | None:
    return None if value is None else [value[0], value[1]]


def _decode(raw: Any) -> RegValue:
    return None if raw is None else (raw[0], int(raw[1]))


class ProxySession:
    """현재 사용자 WinINet 시스템 프록시를 우리 포트로 바꾸고 되돌린다.

    복구 저널(JSON)이 원래 값의 유일한 기록이다. enable은 레지스트리를 바꾸기 전에 저널을
    `transition=True`로 먼저 쓰고, 쓰기와 알림을 마친 뒤 `transition=False`로 바꾼다.
    recover는 앱 시작·정상 종료 때 모두 호출된다는 전제로, 저널이 있을 때만 동작한다.
    저널 옆 lock 파일로 한 번에 한 인스턴스만 프록시를 쓴다. enable부터 recover까지 lock을 쥔다.
    """

    def __init__(self, journal_path: Path, backend: WinSysBackend | None = None) -> None:
        self._journal = Path(journal_path)
        self._lock_path = self._journal.with_name(self._journal.name + ".lock")
        self._backend = _default_backend(backend)
        self._lock_fd: int | None = None

    # ---- 공개 동작

    def enable(self, port: int) -> None:
        if not 0 < port < 65536:
            raise ValueError("port 범위 밖")
        self._acquire()
        # 이전 실행이 남긴 저널이 있으면 먼저 되돌려 원래 값 기록을 덮어쓰지 않는다.
        self._recover_locked()
        original = {name: self._backend.reg_get(name) for name in _PROXY_NAMES}
        self._write_journal(port, original, transition=True)
        try:
            for name, (value, kind) in _ours(port).items():
                self._backend.reg_set(name, value, kind)
            self._notify()
        except BaseException:
            try:
                self._recover_locked()
            finally:
                self._release()
            raise
        self._write_journal(port, original, transition=False)
        logger.info("GFL2 시스템 프록시 설정 완료")

    def recover(self) -> RecoverReport:
        """저널이 있으면 원래 프록시 값으로 되돌리고 저널을 지운다. 다른 인스턴스가 쓰는 중이면 ProxyBusyError."""
        held = self._lock_fd is not None
        if not held:
            self._acquire()
        try:
            return self._recover_locked()
        finally:
            self._release()

    def disable(self) -> RecoverReport:
        return self.recover()

    # ---- 내부

    def _recover_locked(self) -> RecoverReport:
        try:
            data = json.loads(self._journal.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return RecoverReport(RecoverResult.NOTHING)
        port = int(data["port"])
        original = {name: _decode(data["original"].get(name)) for name in _PROXY_NAMES}
        interrupted = bool(data.get("transition"))
        current = {name: self._backend.reg_get(name) for name in _PROXY_NAMES}
        # 각 값이 우리가 쓴 값이거나 아직 원래 값이면 우리 변경만 남아 있다. enable이 중간에
        # 끊긴 경우(일부만 쓰임)도 이 조건으로 함께 처리한다. 그 밖의 값이 하나라도 있으면
        # 다른 프로그램이 바꾼 것이므로 아무것도 되돌리지 않는다.
        foreign = any(not _is_ours(n, current[n], port) and current[n] != original[n] for n in _PROXY_NAMES)
        if foreign:
            self._journal.unlink()
            logger.warning("GFL2 시스템 프록시가 다른 프로그램에 의해 바뀌어 복원하지 않음")
            return RecoverReport(RecoverResult.KEPT_FOREIGN, interrupted)
        for name in _PROXY_NAMES:
            if current[name] == original[name]:
                continue
            if original[name] is None:
                self._backend.reg_delete(name)
            else:
                value, kind = original[name]
                self._backend.reg_set(name, value, kind)
        self._notify()
        self._journal.unlink()
        logger.info("GFL2 시스템 프록시 복원 완료")
        return RecoverReport(RecoverResult.RESTORED, interrupted)

    def _notify(self) -> None:
        self._backend.internet_notify(INTERNET_OPTION_SETTINGS_CHANGED)
        self._backend.internet_notify(INTERNET_OPTION_REFRESH)

    def _write_journal(self, port: int, original: dict[str, RegValue], *, transition: bool) -> None:
        payload = {
            "port": port,
            "transition": transition,
            "original": {name: _encode(value) for name, value in original.items()},
        }
        tmp = self._journal.with_name(self._journal.name + ".tmp")
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self._journal)

    def _acquire(self) -> None:
        if self._lock_fd is not None:
            return
        self._lock_path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self._lock_path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            _lock_nonblocking(fd)
        except OSError:
            os.close(fd)
            raise ProxyBusyError("다른 인스턴스가 시스템 프록시를 사용 중이다") from None
        self._lock_fd = fd

    def _release(self) -> None:
        fd, self._lock_fd = self._lock_fd, None
        if fd is None:
            return
        try:
            _unlock(fd)
        finally:
            os.close(fd)


if sys.platform == "win32":
    import msvcrt

    def _lock_nonblocking(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)

    def _unlock(fd: int) -> None:
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
else:
    import fcntl

    def _lock_nonblocking(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(fd: int) -> None:
        fcntl.flock(fd, fcntl.LOCK_UN)


# ---------------------------------------------------------------- 실제 Windows 백엔드

_INTERNET_SETTINGS = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"

_X509_ASN_ENCODING = 0x00000001
_PKCS_7_ASN_ENCODING = 0x00010000
_CERT_STORE_PROV_SYSTEM_W = 10
_CERT_SYSTEM_STORE_CURRENT_USER = 0x00010000
_CERT_STORE_ADD_USE_EXISTING = 2
_CERT_FIND_SHA1_HASH = 0x00010000
# 사용자가 Root 저장소 변경 확인 대화상자에서 "아니요"를 누를 때 GetLastError 값.
_ERROR_CANCELLED = 1223
_HRESULT_ERROR_CANCELLED = 0x800704C7


class WindowsBackend:
    """현재 사용자 Root 저장소, Internet Settings 레지스트리, WinINet 알림을 호출한다."""

    def __init__(self) -> None:
        if sys.platform != "win32":
            raise WinSysUnsupportedError("GFL2 인증서·시스템 프록시 설정은 Windows에서만 지원한다")
        import ctypes
        from ctypes import wintypes
        import winreg

        self._ctypes = ctypes
        self._winreg = winreg

        crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
        wininet = ctypes.WinDLL("wininet", use_last_error=True)

        class CryptHashBlob(ctypes.Structure):
            _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]

        self._blob_type = CryptHashBlob

        crypt32.CertOpenStore.restype = wintypes.HANDLE
        crypt32.CertOpenStore.argtypes = [
            ctypes.c_void_p, wintypes.DWORD, wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p,
        ]
        crypt32.CertCloseStore.restype = wintypes.BOOL
        crypt32.CertCloseStore.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        crypt32.CertAddEncodedCertificateToStore.restype = wintypes.BOOL
        crypt32.CertAddEncodedCertificateToStore.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, ctypes.c_char_p, wintypes.DWORD, wintypes.DWORD,
            ctypes.c_void_p,
        ]
        crypt32.CertFindCertificateInStore.restype = ctypes.c_void_p
        crypt32.CertFindCertificateInStore.argtypes = [
            wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
            ctypes.c_void_p,
        ]
        crypt32.CertDeleteCertificateFromStore.restype = wintypes.BOOL
        crypt32.CertDeleteCertificateFromStore.argtypes = [ctypes.c_void_p]
        crypt32.CertFreeCertificateContext.restype = wintypes.BOOL
        crypt32.CertFreeCertificateContext.argtypes = [ctypes.c_void_p]
        wininet.InternetSetOptionW.restype = wintypes.BOOL
        wininet.InternetSetOptionW.argtypes = [
            ctypes.c_void_p, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
        ]
        self._crypt32 = crypt32
        self._wininet = wininet

    # ---- 레지스트리

    def _key(self, access: int):
        return self._winreg.CreateKeyEx(self._winreg.HKEY_CURRENT_USER, _INTERNET_SETTINGS, 0, access)

    def reg_get(self, name: str) -> RegValue:
        with self._key(self._winreg.KEY_READ) as key:
            try:
                value, kind = self._winreg.QueryValueEx(key, name)
            except FileNotFoundError:
                return None
        return (value, kind)

    def reg_set(self, name: str, value: Any, kind: int) -> None:
        with self._key(self._winreg.KEY_SET_VALUE) as key:
            self._winreg.SetValueEx(key, name, 0, kind, value)

    def reg_delete(self, name: str) -> None:
        with self._key(self._winreg.KEY_SET_VALUE) as key:
            try:
                self._winreg.DeleteValue(key, name)
            except FileNotFoundError:
                pass

    def internet_notify(self, option: int) -> None:
        if not self._wininet.InternetSetOptionW(None, option, None, 0):
            raise OSError(self._ctypes.get_last_error(), "InternetSetOptionW 실패")

    # ---- 인증서 저장소

    def _open_root(self):
        store = self._crypt32.CertOpenStore(
            _CERT_STORE_PROV_SYSTEM_W, 0, None, _CERT_SYSTEM_STORE_CURRENT_USER,
            self._ctypes.c_wchar_p("Root"),
        )
        if not store:
            raise OSError(self._ctypes.get_last_error(), "CertOpenStore 실패")
        return store

    def _find(self, store, sha1: bytes):
        buf = (self._ctypes.c_ubyte * len(sha1)).from_buffer_copy(sha1)
        blob = self._blob_type(len(sha1), buf)
        return self._crypt32.CertFindCertificateInStore(
            store, _X509_ASN_ENCODING | _PKCS_7_ASN_ENCODING, 0, _CERT_FIND_SHA1_HASH,
            self._ctypes.byref(blob), None,
        )

    @staticmethod
    def _cancelled(err: int) -> bool:
        return err in (_ERROR_CANCELLED, _HRESULT_ERROR_CANCELLED) or (err & 0xFFFFFFFF) == _HRESULT_ERROR_CANCELLED

    def cert_add(self, cert_der: bytes) -> bool:
        store = self._open_root()
        try:
            ok = self._crypt32.CertAddEncodedCertificateToStore(
                store, _X509_ASN_ENCODING, cert_der, len(cert_der), _CERT_STORE_ADD_USE_EXISTING, None,
            )
            if ok:
                return True
            err = self._ctypes.get_last_error()
            if self._cancelled(err):
                return False
            raise OSError(err, f"CA 등록 실패({fingerprint(cert_der)})")
        finally:
            self._crypt32.CertCloseStore(store, 0)

    def cert_contains(self, sha1: bytes) -> bool:
        store = self._open_root()
        try:
            ctx = self._find(store, sha1)
            if not ctx:
                return False
            self._crypt32.CertFreeCertificateContext(ctx)
            return True
        finally:
            self._crypt32.CertCloseStore(store, 0)

    def cert_delete(self, sha1: bytes) -> bool:
        store = self._open_root()
        try:
            ctx = self._find(store, sha1)
            if not ctx:
                return True
            # CertDeleteCertificateFromStore는 성공·실패와 관계없이 ctx를 해제한다.
            if self._crypt32.CertDeleteCertificateFromStore(ctx):
                return True
            err = self._ctypes.get_last_error()
            if self._cancelled(err):
                return False
            raise OSError(err, f"CA 해제 실패({sha1.hex()[:8]})")
        finally:
            self._crypt32.CertCloseStore(store, 0)
