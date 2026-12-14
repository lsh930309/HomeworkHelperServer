"""HoYoLab API 연동 서비스

호요버스 게임의 스태미나(개척력/배터리)와 젠레스 존 제로 신호 검색 이력을 조회합니다.
genshin.py 라이브러리를 사용하여 HoYoLab API와 통신합니다.
"""
import asyncio
import logging
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Callable, Optional

try:
    import genshin
    GENSHIN_AVAILABLE = True
except ImportError:
    GENSHIN_AVAILABLE = False
    genshin = None

from src.utils.hoyolab_config import HoYoLabConfig

logger = logging.getLogger(__name__)


@dataclass
class StaminaInfo:
    """스태미나 정보 데이터 클래스"""
    game_id: str           # "honkai_starrail" 또는 "zenless_zone_zero"
    game_name: str         # "붕괴: 스타레일" 또는 "젠레스 존 제로"
    current: int           # 현재 스태미나
    max: int               # 최대 스태미나
    recover_time: int      # 완전 회복까지 남은 시간(초)
    full_time: Optional[datetime]  # 스태미나 완전 회복 예상 시각
    updated_at: datetime   # 데이터 조회 시각
    reserve_current: Optional[int] = None
    reserve_max: Optional[int] = None


@dataclass
class HoYoLabDailyCheckInResult:
    """HoYoLAB 일일 출석 실행 결과."""

    game_id: str
    game_name: str
    status: str
    updated_at: datetime
    reward_name: str = ""
    reward_amount: Optional[int] = None
    message: str = ""


class HoYoLabService:
    """HoYoLab API 서비스 클래스
    
    호요버스 게임(스타레일, ZZZ)의 스태미나 정보를 조회합니다.
    비동기 API 호출을 동기 방식으로 래핑하여 GUI 스레드에서 안전하게 사용할 수 있습니다.
    """
    
    GAME_TYPES = {
        "honkai_starrail": {
            "name": "붕괴: 스타레일",
            "stamina_name": "개척력",
        },
        "zenless_zone_zero": {
            "name": "젠레스 존 제로",
            "stamina_name": "배터리",
        },
    }
    DAILY_CHECKIN_GAME_ORDER = ("honkai_starrail", "zenless_zone_zero")
    
    MAX_ASYNC_TIMEOUT_SECONDS = 30.0
    CLOSE_TIMEOUT_SECONDS = 2.0

    def __init__(
        self,
        config: Optional[HoYoLabConfig] = None,
        *,
        async_timeout: float = MAX_ASYNC_TIMEOUT_SECONDS,
    ):
        """HoYoLabService 초기화
        
        Args:
            config: HoYoLab 인증 정보 설정. None이면 자동으로 로드.
        """
        self._config = config or HoYoLabConfig()
        self._client: Optional["genshin.Client"] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._client_lock = threading.RLock()
        self._request_lock = threading.Lock()
        self._closed = False
        self._async_timeout = min(
            max(float(async_timeout), 0.001),
            self.MAX_ASYNC_TIMEOUT_SECONDS,
        )
    
    def is_available(self) -> bool:
        """genshin.py 라이브러리가 사용 가능한지 확인"""
        return GENSHIN_AVAILABLE
    
    def is_configured(self) -> bool:
        """HoYoLab 인증 정보가 설정되어 있는지 확인"""
        return self._config.is_configured()
    
    def _get_client_unlocked(self) -> Optional["genshin.Client"]:
        """락을 보유한 상태에서 genshin.py 클라이언트를 준비합니다."""
        if self._closed:
            logger.debug("닫힌 HoYoLab 서비스에서 클라이언트 생성을 건너뜁니다.")
            return None

        if not GENSHIN_AVAILABLE:
            logger.warning("genshin.py 라이브러리가 설치되지 않았습니다.")
            return None

        if self._client is None:
            credentials = self._config.load_credentials()
            if not credentials:
                logger.warning("HoYoLab 인증 정보가 없습니다.")
                return None

            cookies = {
                "ltuid_v2": str(credentials.get("ltuid", "")),
                "ltoken_v2": credentials.get("ltoken_v2", ""),
            }
            if credentials.get("ltmid_v2"):
                cookies["ltmid_v2"] = credentials.get("ltmid_v2", "")

            self._client = genshin.Client(cookies=cookies)
            logger.info("HoYoLab 클라이언트 초기화 완료")

        return self._client

    def _get_client(self) -> Optional["genshin.Client"]:
        """genshin.py 클라이언트 인스턴스 반환 (lazy initialization)"""
        deadline = self._operation_deadline()
        with self._lock_until(self._client_lock, deadline, "client"):
            return self._get_client_unlocked()

    def _operation_deadline(self, timeout_seconds: float | None = None) -> float:
        timeout = self._async_timeout
        if timeout_seconds is not None:
            timeout = min(timeout, max(float(timeout_seconds), 0.0))
        return time.monotonic() + timeout

    @staticmethod
    def _remaining_seconds(deadline: float) -> float:
        return max(float(deadline) - time.monotonic(), 0.0)

    @contextmanager
    def _lock_until(self, lock, deadline: float, label: str):
        remaining = self._remaining_seconds(deadline)
        if remaining <= 0.0 or not lock.acquire(timeout=remaining):
            raise TimeoutError(f"HoYoLab {label} lock deadline이 만료되었습니다.")
        try:
            yield
        finally:
            lock.release()
    
    def _run_async(
        self,
        coro,
        *,
        timeout_seconds: float | None = None,
        deadline: float | None = None,
    ):
        """비동기 코루틴을 동기적으로 실행

        호출 스레드에 실행 중인 이벤트 루프가 없어야 합니다. 실행 중인 루프를
        우회하려고 임시 스레드를 만들면 timeout 뒤에도 provider 호출이 살아남을
        수 있으므로, async 호출자는 provider의 비동기 API를 직접 사용해야 합니다.
        """
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            closer = getattr(coro, "close", None)
            if callable(closer):
                closer()
            raise RuntimeError(
                "실행 중인 이벤트 루프에서는 HoYoLab 동기 API를 호출할 수 없습니다. "
                "비동기 provider API를 직접 await 하세요."
            )

        timeout = self._async_timeout
        if timeout_seconds is not None:
            timeout = min(timeout, max(float(timeout_seconds), 0.0))
        if deadline is not None:
            timeout = min(timeout, self._remaining_seconds(deadline))
        if timeout <= 0.0:
            closer = getattr(coro, "close", None)
            if callable(closer):
                closer()
            raise TimeoutError("HoYoLab 요청 deadline이 만료되었습니다.")
        try:
            return asyncio.run(
                asyncio.wait_for(coro, timeout=timeout)
            )
        except asyncio.TimeoutError as exc:
            display_timeout = round(timeout, 3)
            raise TimeoutError(
                f"HoYoLab 요청이 {display_timeout:g}초 안에 완료되지 않았습니다."
            ) from exc
        except Exception as e:
            logger.error(f"비동기 실행 오류: {e}")
            raise
    
    def get_stamina(self, hoyolab_game_id: str, *, before_fetch=None) -> Optional[StaminaInfo]:
        """게임 타입에 따른 스태미나 조회

        Args:
            hoyolab_game_id: HoYoLab 게임 식별자 ("honkai_starrail" 또는 "zenless_zone_zero")

        Returns:
            StaminaInfo 또는 None (조회 실패 시)
        """
        if hoyolab_game_id == "honkai_starrail":
            return self.get_starrail_stamina() if before_fetch is None else self.get_starrail_stamina(before_fetch=before_fetch)
        elif hoyolab_game_id == "zenless_zone_zero":
            return self.get_zzz_stamina() if before_fetch is None else self.get_zzz_stamina(before_fetch=before_fetch)
        else:
            logger.warning(f"지원하지 않는 게임 타입: {hoyolab_game_id}")
            return None

    def claim_daily_rewards(
        self,
        game_ids: Optional[list[str]] = None,
        *,
        timeout_seconds: float | None = None,
    ) -> list[HoYoLabDailyCheckInResult]:
        """HoYoLAB 일일 출석 체크를 순차 실행합니다.

        임시 검증 버튼에서 사용하는 실제 POST 경로입니다. 기본 순서는 현재
        호스트에서 추적 중인 HoYoLAB 게임인 붕괴: 스타레일 → 젠레스 존 제로입니다.
        """
        targets = list(game_ids or self.DAILY_CHECKIN_GAME_ORDER)
        deadline = self._operation_deadline(timeout_seconds)
        if not GENSHIN_AVAILABLE:
            return [self._daily_checkin_result(game_id, "unavailable", "genshin.py 라이브러리를 사용할 수 없습니다.") for game_id in targets]
        if not self.is_configured():
            return [self._daily_checkin_result(game_id, "auth_required", "HoYoLab 인증 정보가 없습니다.") for game_id in targets]

        try:
            with self._lock_until(self._client_lock, deadline, "client"):
                client = self._get_client_unlocked()
                if not client:
                    return [self._daily_checkin_result(game_id, "auth_required", "HoYoLab 클라이언트를 초기화하지 못했습니다.") for game_id in targets]
            with self._lock_until(self._request_lock, deadline, "request"):
                if self._closed:
                    return [self._daily_checkin_result(game_id, "unavailable", "HoYoLab 서비스가 종료되었습니다.") for game_id in targets]
                return self._run_async(
                    self._async_claim_daily_rewards(client, targets),
                    deadline=deadline,
                )
        except Exception as exc:
            logger.error("HoYoLab 일일 출석 순차 실행 실패: %s", exc)
            return [self._daily_checkin_result(game_id, "network_error", str(exc)) for game_id in targets]

    def get_daily_reward_status(
        self,
        game_ids: Optional[list[str]] = None,
        *,
        timeout_seconds: float | None = None,
    ) -> list[HoYoLabDailyCheckInResult]:
        """HoYoLAB 일일 출석 상태를 POST 없이 조회합니다."""
        targets = list(game_ids or self.DAILY_CHECKIN_GAME_ORDER)
        deadline = self._operation_deadline(timeout_seconds)
        if not GENSHIN_AVAILABLE:
            return [self._daily_checkin_result(game_id, "unavailable", "genshin.py 라이브러리를 사용할 수 없습니다.") for game_id in targets]
        if not self.is_configured():
            return [self._daily_checkin_result(game_id, "auth_required", "HoYoLab 인증 정보가 없습니다.") for game_id in targets]

        try:
            with self._lock_until(self._client_lock, deadline, "client"):
                client = self._get_client_unlocked()
                if not client:
                    return [self._daily_checkin_result(game_id, "auth_required", "HoYoLab 클라이언트를 초기화하지 못했습니다.") for game_id in targets]
            with self._lock_until(self._request_lock, deadline, "request"):
                if self._closed:
                    return [self._daily_checkin_result(game_id, "unavailable", "HoYoLab 서비스가 종료되었습니다.") for game_id in targets]
                return self._run_async(
                    self._async_get_daily_reward_statuses(client, targets),
                    deadline=deadline,
                )
        except Exception as exc:
            logger.error("HoYoLab 일일 출석 상태 조회 실패: %s", exc)
            return [self._daily_checkin_result(game_id, "network_error", str(exc)) for game_id in targets]

    async def _async_claim_daily_rewards(
        self, client: "genshin.Client", game_ids: list[str]
    ) -> list[HoYoLabDailyCheckInResult]:
        results: list[HoYoLabDailyCheckInResult] = []
        for game_id in game_ids:
            results.append(await self._async_claim_daily_reward(client, game_id))
        return results

    async def _async_get_daily_reward_statuses(
        self, client: "genshin.Client", game_ids: list[str]
    ) -> list[HoYoLabDailyCheckInResult]:
        results: list[HoYoLabDailyCheckInResult] = []
        for game_id in game_ids:
            results.append(await self._async_get_daily_reward_status(client, game_id))
        return results

    async def _async_claim_daily_reward(self, client: "genshin.Client", game_id: str) -> HoYoLabDailyCheckInResult:
        game = self._daily_reward_game(game_id)
        if game is None:
            return self._daily_checkin_result(game_id, "unsupported", "지원하지 않는 HoYoLAB 출석 대상입니다.")

        try:
            reward = await client.claim_daily_reward(game=game, lang="ko-kr")
            reward_name = str(getattr(reward, "name", "") or "")
            reward_amount = self._to_int(getattr(reward, "amount", None))
            if reward_name and reward_amount is not None:
                message = f"{reward_name} x{reward_amount}"
            else:
                message = "출석 체크가 완료되었습니다."
            return self._daily_checkin_result(
                game_id,
                "success",
                message,
                reward_name=reward_name,
                reward_amount=reward_amount,
            )
        except Exception as exc:
            return self._daily_checkin_result(game_id, *self._normalise_daily_checkin_exception(exc))

    async def _async_get_daily_reward_status(self, client: "genshin.Client", game_id: str) -> HoYoLabDailyCheckInResult:
        game = self._daily_reward_game(game_id)
        if game is None:
            return self._daily_checkin_result(game_id, "unsupported", "지원하지 않는 HoYoLAB 출석 대상입니다.")

        try:
            info = await client.get_reward_info(game=game, lang="ko-kr")
            signed_in = bool(getattr(info, "signed_in", False))
            status = "already_done" if signed_in else "ready"
            message = "오늘 이미 출석 체크가 완료되었습니다." if signed_in else "오늘 출석 체크가 가능합니다."
            return self._daily_checkin_result(game_id, status, message)
        except Exception as exc:
            return self._daily_checkin_result(game_id, *self._normalise_daily_checkin_exception(exc))

    @classmethod
    def _daily_reward_game(cls, game_id: str) -> Any | None:
        if not GENSHIN_AVAILABLE:
            return None
        if game_id == "honkai_starrail":
            return genshin.Game.STARRAIL
        if game_id == "zenless_zone_zero":
            return genshin.Game.ZZZ
        return None

    @classmethod
    def _daily_checkin_result(
        cls,
        game_id: str,
        status: str,
        message: str = "",
        *,
        reward_name: str = "",
        reward_amount: Optional[int] = None,
    ) -> HoYoLabDailyCheckInResult:
        return HoYoLabDailyCheckInResult(
            game_id=game_id,
            game_name=cls.GAME_TYPES.get(game_id, {}).get("name", game_id),
            status=status,
            updated_at=datetime.now(),
            reward_name=reward_name,
            reward_amount=reward_amount,
            message=message,
        )

    @staticmethod
    def _normalise_daily_checkin_exception(exc: Exception) -> tuple[str, str]:
        if GENSHIN_AVAILABLE:
            if isinstance(exc, genshin.errors.AlreadyClaimed):
                return "already_done", str(exc) or "오늘 이미 출석 체크가 완료되었습니다."
            if isinstance(exc, genshin.errors.DailyGeetestTriggered | genshin.errors.GeetestError | genshin.errors.GeetestFailed):
                return "challenge_required", str(exc) or "HoYoLAB 보안 인증이 필요합니다."
            if isinstance(exc, genshin.errors.InvalidCookies | genshin.errors.CookieException):
                return "auth_required", str(exc) or "HoYoLab 인증 정보가 없거나 만료되었습니다."
            if isinstance(exc, genshin.errors.TooManyRequests | genshin.errors.VisitsTooFrequently):
                return "network_error", str(exc) or "HoYoLAB 요청 제한에 걸렸습니다."
        return "network_error", str(exc) or type(exc).__name__

    @staticmethod
    def _to_int(value: Any) -> int | None:
        if value is None or isinstance(value, bool):
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            return None
    
    def get_starrail_stamina(self, *, before_fetch=None) -> Optional[StaminaInfo]:
        """붕괴: 스타레일 개척력 정보 조회"""
        deadline = self._operation_deadline()
        try:
            with self._lock_until(self._client_lock, deadline, "client"):
                client = self._get_client_unlocked()
                if not client:
                    return None
            with self._lock_until(self._request_lock, deadline, "request"):
                if self._closed:
                    logger.debug("닫힌 HoYoLab 서비스에서 스타레일 요청을 건너뜁니다.")
                    return None
                return self._run_async(self._async_get_starrail_stamina(client, before_fetch=before_fetch), deadline=deadline)
        except Exception as e:
            logger.error(f"스타레일 스태미나 조회 실패: {e}")
            return None
    
    async def _async_get_starrail_stamina(self, client: "genshin.Client", *, before_fetch=None) -> Optional[StaminaInfo]:
        """스타레일 스태미나 비동기 조회"""
        try:
            client.game = genshin.Game.STARRAIL
            
            # 설정된 UID가 있으면 사용
            credentials = self._config.load_credentials()
            if credentials and credentials.get("starrail_uid"):
                client.uid = credentials["starrail_uid"]
            
            if before_fetch is not None:
                # UID 탐색의 네트워크 대기가 종료 추적 권한을 앞당기지 않게 한다.
                if not client.uid:
                    accounts = [account for account in await client.get_game_accounts() if account.game == genshin.Game.STARRAIL]
                    client.uid = max(accounts, key=lambda account: account.level).uid
                before_fetch()
                notes = await client.get_starrail_notes(uid=client.uid)
            else:
                notes = await client.get_starrail_notes()
            
            now = datetime.now()
            full_time = None
            if notes.stamina_recover_time.total_seconds() > 0:
                full_time = now + notes.stamina_recover_time
            # HoYoLAB의 실제 필드와 공식 예비 개척력 상한만 사용한다.
            reserve_current = getattr(notes, "current_reserve_stamina", None)
            if type(reserve_current) is not int or not 0 <= reserve_current <= 2400:
                reserve_current = None
            
            return StaminaInfo(
                game_id="honkai_starrail",
                game_name="붕괴: 스타레일",
                current=notes.current_stamina,
                max=notes.max_stamina,
                recover_time=int(notes.stamina_recover_time.total_seconds()),
                full_time=full_time,
                updated_at=now,
                reserve_current=reserve_current,
                reserve_max=2400 if reserve_current is not None else None,
            )
        except Exception as e:
            logger.error(f"스타레일 API 호출 실패: {e}")
            return None
    
    def get_zzz_gacha_history(
        self, *, server: str, uid: str, is_current: Callable[[], bool],
    ) -> dict | None:
        """기존 연동의 지정 계정에서 모든 채널을 읽는다. 중단·실패 시 일부만 반환하지 않는다."""
        try:
            if self._closed or not is_current() or not GENSHIN_AVAILABLE:
                return None
            account_id = int(uid)
            if account_id <= 0 or str(account_id) != uid or genshin.utility.recognize_zzz_server(account_id) != server:
                return None
            deadline = self._operation_deadline()
            with self._lock_until(self._client_lock, deadline, "client"):
                if not is_current():
                    return None
                client = self._get_client_unlocked()
                if client is None:
                    return None

            async def fetch(banner, cursor):
                try:
                    if banner is None:
                        return await client.get_game_accounts()
                    history = client.chronicle_signal_history(
                        banner_type=banner, uid=account_id, lang="ko-kr", end_id=cursor,
                    )
                    return await history.next_page()
                except Exception:
                    # SDK 예외의 계정·요청 정보가 공용 비동기 실행 로그에 전달되지 않게 한다.
                    return None

            def request(deadline, banner=None, cursor=0):
                with self._lock_until(self._request_lock, deadline, "request"):
                    if self._closed or not is_current():
                        return None
                    return self._run_async(fetch(banner, cursor), deadline=deadline)

            # 신호 행의 uid는 SDK가 요청에서 복사하므로 별도 계정 목록의 서버까지 대조한다.
            accounts = request(deadline)
            if accounts is None or sum(
                a.game == genshin.Game.ZZZ and a.uid == account_id and a.server == server
                for a in accounts
            ) != 1:
                return None

            # 페이지마다 요청 잠금을 돌려주고 다른 자원 조회·종료가 계속 진행되게 한다.
            rows = []
            seen = set()
            finish_by = time.monotonic() + 300
            for banner in genshin.models.ZZZBannerType:
                cursor = 0
                while True:
                    page = request(min(finish_by, self._operation_deadline()), banner, cursor)
                    if page is None:
                        return None
                    if not page:
                        break
                    for signal in page:
                        if (signal.uid != account_id or signal.banner_type != banner
                                or signal.id <= 0 or signal.id in seen or signal.time.utcoffset() is None):
                            return None
                        seen.add(signal.id)
                        rows.append({
                            "uid": uid, "id": str(signal.id), "gacha_type": int(banner),
                            "item_id": signal.item_id, "name": signal.name,
                            "rank_type": signal.rarity, "time": signal.time.isoformat(),
                        })
                        cursor = signal.id
            if self._closed or not is_current():
                return None
            return {"game": "zzz", "server": server, "uid": uid, "list": rows}
        except Exception:
            logger.warning("젠레스 존 제로 신호 검색 이력을 가져오지 못했습니다.")
            return None

    def get_zzz_stamina(self, *, before_fetch=None) -> Optional[StaminaInfo]:
        """젠레스 존 제로 배터리 정보 조회"""
        deadline = self._operation_deadline()
        try:
            with self._lock_until(self._client_lock, deadline, "client"):
                client = self._get_client_unlocked()
                if not client:
                    return None
            with self._lock_until(self._request_lock, deadline, "request"):
                if self._closed:
                    logger.debug("닫힌 HoYoLab 서비스에서 ZZZ 요청을 건너뜁니다.")
                    return None
                return self._run_async(self._async_get_zzz_stamina(client, before_fetch=before_fetch), deadline=deadline)
        except Exception as e:
            logger.error(f"ZZZ 배터리 조회 실패: {e}")
            return None
    
    async def _async_get_zzz_stamina(self, client: "genshin.Client", *, before_fetch=None) -> Optional[StaminaInfo]:
        """ZZZ 배터리 비동기 조회"""
        try:
            client.game = genshin.Game.ZZZ
            
            # 설정된 UID가 있으면 사용
            credentials = self._config.load_credentials()
            if credentials and credentials.get("zzz_uid"):
                client.uid = credentials["zzz_uid"]
            
            if before_fetch is not None:
                if not client.uid:
                    accounts = [account for account in await client.get_game_accounts() if account.game == genshin.Game.ZZZ]
                    client.uid = max(accounts, key=lambda account: account.level).uid
                before_fetch()
                notes = await client.get_zzz_notes(uid=client.uid)
            else:
                notes = await client.get_zzz_notes()
            
            now = datetime.now()
            full_time = None
            recover_seconds = getattr(notes.battery_charge, "seconds_till_full", 0)
            if recover_seconds > 0:
                full_time = now + timedelta(seconds=recover_seconds)
            
            return StaminaInfo(
                game_id="zenless_zone_zero",
                game_name="젠레스 존 제로",
                current=notes.battery_charge.current,
                max=notes.battery_charge.max,
                recover_time=recover_seconds,
                full_time=full_time,
                updated_at=now,
            )
        except Exception as e:
            logger.error(f"ZZZ API 호출 실패: {e}")
            return None
    
    def close(self) -> bool:
        """클라이언트 연결 종료"""
        deadline = self._operation_deadline(min(self._async_timeout, self.CLOSE_TIMEOUT_SECONDS))
        try:
            with self._lock_until(self._client_lock, deadline, "client"):
                self._closed = True
                client = self._client
        except Exception as exc:
            logger.warning("HoYoLab 클라이언트 종료 진입 실패: %s", exc, exc_info=True)
            return False

        if not client:
            return True

        try:
            with self._lock_until(self._request_lock, deadline, "request"):
                with self._lock_until(self._client_lock, deadline, "client"):
                    if self._client is client:
                        self._client = None
                try:
                    self._run_async(client.close(), deadline=deadline)
                except Exception:
                    with self._client_lock:
                        if self._client is None:
                            self._client = client
                        self._closed = False
                    raise
        except Exception as exc:
            with self._client_lock:
                self._closed = False
            logger.warning(
                "HoYoLab 클라이언트 종료 실패로 기존 인스턴스를 유지합니다: %s",
                exc,
                exc_info=True,
            )
            return False

        logger.info("HoYoLab 클라이언트 연결 종료")
        return True


# 전역 서비스 인스턴스 (싱글톤)
_service_instance: Optional[HoYoLabService] = None
_service_lock = threading.Lock()


def get_hoyolab_service() -> HoYoLabService:
    """HoYoLabService 싱글톤 인스턴스 반환"""
    global _service_instance
    with _service_lock:
        if _service_instance is None or getattr(_service_instance, "_closed", False):
            _service_instance = HoYoLabService()
    return _service_instance


def reset_hoyolab_service() -> None:
    """HoYoLabService 인스턴스 리셋 (설정 변경 시 호출)"""
    global _service_instance
    with _service_lock:
        if _service_instance is None or _service_instance.close():
            _service_instance = None
