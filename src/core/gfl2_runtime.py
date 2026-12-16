"""소녀전선2 발주 기록 자동 수집을 위한 캡처·프록시 수명주기와 저장 파이프라인용 reader를 잇는다.

호스트 GUI가 소유하는 단일 런타임이다.
- 게임이 실행 중이고 수집 동의가 있을 때만 `Gfl2Capture`(로컬 HTTPS 프록시)를 켜고 현재 사용자
  WinINet 시스템 프록시(`ProxySession`)를 그 포트로 돌린다. 게임 실행이 사라지면 되돌린다.
- `reader(active, current)`는 저장 파이프라인(`gacha_collection._collect_gfl2`)이 주입받는 콜러블이다.
  이번 게임 실행에서 새로 잡은 인증값이 있을 때만 `gfl2_history.read_gfl2_history`로 발주 기록을 읽어
  돌려주고, 같은 캡처를 두 번 저장하지 않도록 기준 seq를 올린다.

인증값·URL·토큰·경로는 로그·예외에 넣지 않는다. CA 신뢰 등록은 호스트 보안 설정 변경이므로 자동 경로에
넣지 않고 `ensure_trusted`/`install`/`uninstall`로만 수행한다(GUI 버튼 연결은 범위 밖, 호출 지점만 남긴다).
"""
from __future__ import annotations

from collections.abc import Callable
import logging
from pathlib import Path
import threading

from src.core import gfl2_cert, gfl2_winsys
from src.core.gfl2_capture import Gfl2Capture
from src.core.gfl2_history import RECORD_HOSTS, read_gfl2_history
from src.core.gfl2_winsys import ProxyBusyError, WinSysUnsupportedError
from src.utils.app_paths import get_app_data_dir


logger = logging.getLogger(__name__)


class Gfl2Runtime:
    """캡처 프록시 하나와 시스템 프록시 세션 하나를 소유하고 reader를 제공한다.

    수명주기(`sync`/`start`/`shutdown`)는 GUI 메인 스레드가, `reader`는 수집 작업 스레드가 호출한다.
    둘은 상태를 공유하지 않으므로 각자 별도 lock으로 보호한다.
    """

    def __init__(
        self,
        app_data_dir: str | Path | None = None,
        *,
        capture_factory: Callable[[Path], object] | None = None,
        backend_factory: Callable[[], object] | None = None,
        proxy_factory: Callable[[Path, object], object] | None = None,
        read_history: Callable[[str, dict, Callable[[], bool]], dict] | None = None,
    ) -> None:
        base = Path(app_data_dir) if app_data_dir is not None else Path(get_app_data_dir())
        gfl2_dir = base / "gfl2"
        self._ca_dir = gfl2_dir
        self._journal = gfl2_dir / "proxy-journal.json"
        self._read_history = read_history or read_gfl2_history
        capture_factory = capture_factory or (lambda ca_dir: Gfl2Capture(ca_dir))
        backend_factory = backend_factory or (lambda: gfl2_winsys.WindowsBackend())
        proxy_factory = proxy_factory or (
            lambda journal, backend: gfl2_winsys.ProxySession(journal, backend=backend))

        self._lifecycle_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._enabled = False
        # 이번 게임 실행에서 이미 소비했거나 이전 실행에서 남은 캡처 seq 기준점. 프록시를 켤 때 갱신한다.
        self._since = 0

        self._capture = capture_factory(self._ca_dir)
        try:
            self._backend = backend_factory()
            self._proxy = proxy_factory(self._journal, self._backend)
            self._supported = True
        except WinSysUnsupportedError:
            # 비 Windows에서는 시스템 프록시·인증서 저장소를 쓸 수 없어 자동 수집을 조용히 끈다.
            self._backend = None
            self._proxy = None
            self._supported = False
            logger.info("이 플랫폼에서는 소녀전선2 발주 기록 자동 수집을 사용할 수 없습니다.")

    # --- 수명주기 (GUI 메인 스레드) ------------------------------------------------

    def start(self) -> None:
        """앱 시작 시 이전 실행이 남긴 시스템 프록시 설정을 원래대로 되돌린다."""
        if not self._supported:
            return
        with self._lifecycle_lock:
            self._recover()

    def sync(self, *, running: bool) -> None:
        """게임 실행·수집 동의 상태에 맞춰 캡처 프록시를 한 번만 켜거나 끈다."""
        if not self._supported:
            return
        with self._lifecycle_lock:
            if running and not self._enabled:
                self._enable_locked()
            elif not running and self._enabled:
                self._disable_locked()

    def shutdown(self) -> None:
        """앱 종료 시 캡처를 끄고 시스템 프록시를 원래대로 되돌린다."""
        if not self._supported:
            return
        with self._lifecycle_lock:
            if self._enabled:
                self._disable_locked()
            self._recover()

    def _enable_locked(self) -> None:
        # 프록시를 켜기 전에 기존 캡처 seq를 기준점으로 잡는다. 아직 게임이 우리 프록시로 요청을 보낼 수
        # 없으므로, 이번 실행에서 새로 생기는 캡처(seq 더 큼)는 reader 첫 호출부터 빠짐없이 수집된다.
        peek = self._capture.latest(None)
        baseline = peek[0] if peek else 0
        try:
            port = self._capture.start()
        except Exception:
            logger.warning("소녀전선2 기록 캡처 프록시를 시작하지 못했습니다.")
            return
        try:
            self._proxy.enable(port)
        except ProxyBusyError:
            logger.warning("소녀전선2 기록 캡처: 다른 인스턴스가 시스템 프록시를 사용 중입니다.")
            self._safe_stop()
            return
        except Exception:
            logger.warning("소녀전선2 기록 캡처용 시스템 프록시 설정에 실패했습니다.")
            self._safe_stop()
            return
        with self._state_lock:
            self._since = baseline
        self._enabled = True
        logger.info("소녀전선2 발주 기록 자동 수집을 시작했습니다.")

    def _disable_locked(self) -> None:
        try:
            self._proxy.disable()
        except Exception:
            logger.warning("소녀전선2 기록 캡처용 시스템 프록시 복원에 실패했습니다.")
        self._safe_stop()
        self._enabled = False
        logger.info("소녀전선2 발주 기록 자동 수집을 중지했습니다.")

    def _recover(self) -> None:
        try:
            self._proxy.recover()
        except ProxyBusyError:
            logger.warning("소녀전선2 기록 캡처: 다른 인스턴스가 시스템 프록시를 사용 중입니다.")
        except Exception:
            logger.debug("소녀전선2 시스템 프록시 복원 중 예외", exc_info=True)

    def _safe_stop(self) -> None:
        try:
            self._capture.stop()
        except Exception:
            logger.debug("소녀전선2 기록 캡처 종료 중 예외", exc_info=True)

    # --- reader (수집 작업 스레드) --------------------------------------------------

    def reader(self, active: dict, current: Callable[[], bool]) -> dict | None:
        """이번 게임 실행에서 새로 잡은 인증값이 있을 때만 발주 기록을 읽어 돌려준다.

        기준 seq는 프록시를 켤 때(`_enable_locked`) 이전 실행의 캡처 위로 잡힌다. 그래서 과거 실행에서
        캡처한 인증값을 현재 실행에 사후 적용하지 않는다. 새 캡처가 없으면 None을 돌려 저장을 건너뛴다.
        """
        if not self._supported:
            return None
        with self._state_lock:
            since = self._since
        got = self._capture.latest(since)
        if got is None:
            return None
        seq, auth = got
        # read_gfl2_history는 전부 성공 또는 ValueError 하나로 끝낸다. 성공한 캡처만 기준 seq를 올려
        # 같은 인증값으로 다시 저장하지 않게 한다. 실패하면 기준을 두어 다음 주기에 다시 시도한다.
        data = self._read_history(auth, active, current)
        with self._state_lock:
            if seq > self._since:
                self._since = seq
        return data

    # --- CA 신뢰 (수동 전용, 자동 경로 아님) ----------------------------------------
    # GUI에서 사용자가 "자동 수집 켜기"를 누를 때 ensure_trusted()를 호출하도록 연결한다(범위 밖).

    def ensure_trusted(self) -> bool:
        """CA가 현재 사용자 Root 저장소에 신뢰 등록돼 있으면 True, 아니면 등록을 시도한다."""
        if not self._supported:
            return False
        der = self._ca_der()
        if gfl2_winsys.is_trusted(der, self._backend):
            return True
        return gfl2_winsys.install_ca(der, self._backend)

    def install(self) -> bool:
        if not self._supported:
            return False
        return gfl2_winsys.install_ca(self._ca_der(), self._backend)

    def uninstall(self) -> bool:
        if not self._supported:
            return False
        return gfl2_winsys.uninstall_ca(self._ca_der(), self._backend)

    def _ca_der(self) -> bytes:
        from cryptography import x509
        from cryptography.hazmat.primitives.serialization import Encoding

        pem = gfl2_cert.load_or_create_ca(self._ca_dir, RECORD_HOSTS).cert_pem()
        return x509.load_pem_x509_certificate(pem).public_bytes(Encoding.DER)
