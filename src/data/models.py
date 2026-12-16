# models.py

from sqlalchemy import Column, Integer, String, Boolean, Float, JSON, Index
from src.data.data_models import DEFAULT_MEDIA_AUTO_BGM
from src.data.database import Base, GachaBase


class GachaHistory(GachaBase):
    """계정별 획득 한 건. 등록 게임의 경로 변경·삭제와 수명을 분리한다."""

    __tablename__ = "gacha_history"
    __table_args__ = (
        Index("ix_gacha_history_pull", "game", "server", "uid", "source_key", "position", unique=True),
    )

    id = Column(Integer, primary_key=True)
    game = Column(String, nullable=False)
    server = Column(String, nullable=False)
    uid = Column(String, nullable=False)
    # 젠존제 기록 ID 또는 명조의 배너·UTC 시각과 묶음 내 순서
    source_key = Column(String, nullable=False)
    position = Column(Integer, nullable=False)
    record = Column(JSON, nullable=False)


class Process(Base):
    __tablename__ = "managed_processes"

    # 각 컬럼(표의 열)을 정의합니다.
    # 기존 ManagedProcess 클래스의 속성들을 DB 테이블의 컬럼으로 만듭니다.
    
    id = Column(String, primary_key=True, index=True) # 고유 ID, 기본 키로 설정
    name = Column(String, index=True)
    monitoring_path = Column(String)
    launch_path = Column(String)
    
    server_reset_time_str = Column(String, nullable=True) # 값이 없어도 됨 (NULL 허용)
    user_cycle_hours = Column(Integer, default=24)
    
    # 리스트(List)는 기본 데이터 타입이 아니므로, JSON 형태로 저장합니다.
    mandatory_times_str = Column(JSON, default=[]) 
    
    is_mandatory_time_enabled = Column(Boolean, default=False)
    last_played_timestamp = Column(Float, nullable=True)
    original_launch_path = Column(String, nullable=True)
    preferred_launch_type = Column(String, default="shortcut")  # 실행 방식 선호도
    launch_args_enabled = Column(Boolean, nullable=False, default=False)  # 직접 실행 인자 사용 여부
    launch_args = Column(String, nullable=False, default="")  # 직접 실행 시 전달할 추가 인자
    user_preset_id = Column(String, nullable=True)  # 사용자 설정 프리셋 ID

    # HoYoLab 스태미나 연동 필드
    stamina_tracking_enabled = Column(Boolean, default=False)  # 스태미나 자동 추적 활성화
    hoyolab_game_id = Column(String, nullable=True)      # 추적할 호요버스 게임 ID
    stamina_current = Column(Integer, nullable=True)      # 현재 스태미나
    stamina_max = Column(Integer, nullable=True)          # 최대 스태미나 (API에서 가져옴)
    stamina_updated_at = Column(Float, nullable=True)     # 자연 회복 계산의 기준 시각 (timestamp)

    # 범용 외부 리소스 연동 필드 (예: NIKKE ShiftyPad 전초기지 방어 보상)
    resource_tracking_enabled = Column(Boolean, default=False)
    resource_provider = Column(String, nullable=True)
    resource_key = Column(String, nullable=True)
    resource_label = Column(String, nullable=True)
    resource_percent = Column(Float, nullable=True)
    resource_updated_at = Column(Float, nullable=True)
    resource_status = Column(String, nullable=True)
    resource_current = Column(Integer, nullable=True)
    resource_max = Column(Integer, nullable=True)
    resource_reserve_current = Column(Integer, nullable=True)
    resource_reserve_max = Column(Integer, nullable=True)

    # 앱 볼륨 제어
    default_volume = Column(Integer, nullable=True)   # 0~100, None이면 미설정
    default_muted = Column(Boolean, nullable=False, default=False)


class WebShortcut(Base):
    __tablename__ = "web_shortcuts"

    id = Column(String, primary_key=True, index=True)
    name = Column(String, index=True)
    url = Column(String)
    refresh_time_str = Column(String, nullable=True)
    last_reset_timestamp = Column(Float, nullable=True)


class GlobalSettings(Base):
    __tablename__ = "global_settings"

    # 이 테이블은 항상 id=1인 행 하나만 가질 것입니다.
    id = Column(Integer, primary_key=True, default=1)

    sleep_start_time_str = Column(String, default="00:00")
    sleep_end_time_str = Column(String, default="08:00")
    sleep_correction_advance_notify_hours = Column(Float, default=1.0)
    cycle_deadline_advance_notify_hours = Column(Float, default=2.0)
    run_on_startup = Column(Boolean, default=False)
    always_on_top = Column(Boolean, default=False)
    run_as_admin = Column(Boolean, default=False)
    notify_on_mandatory_time = Column(Boolean, default=True)
    notify_on_cycle_deadline = Column(Boolean, default=True)
    notify_on_sleep_correction = Column(Boolean, default=True)
    notify_on_daily_reset = Column(Boolean, default=True)
    
    # 스태미나 알림 설정 (호요버스 게임)
    stamina_notify_enabled = Column(Boolean, default=True)
    stamina_notify_threshold = Column(Integer, default=20)  # 최대 - N 이상일 때 알림
    # 테마 / 게임 모드
    theme = Column(String, default="system")  # "system" | "light" | "dark"
    hide_on_game = Column(Boolean, default=True)

    # 사이드바
    sidebar_enabled = Column(Boolean, default=True)
    sidebar_mode = Column(String, default="game")  # "always" | "game" | "disabled"
    sidebar_trigger_y_start = Column(Float, default=0.1)
    sidebar_trigger_y_end = Column(Float, default=0.9)
    sidebar_handle_auto_hide = Column(Boolean, default=True)
    sidebar_auto_hide_ms = Column(Integer, default=3000)
    sidebar_edge_width_px = Column(Integer, default=2)
    sidebar_height_ratio = Column(Float, default=1.0)
    sidebar_opacity = Column(Float, default=0.85)
    sidebar_clock_enabled = Column(Boolean, default=True)
    sidebar_clock_format = Column(String, default="%H:%M:%S")
    sidebar_playtime_enabled = Column(Boolean, default=True)
    sidebar_playtime_prefix = Column(String, default="오늘 플레이 시간")
    sidebar_volume_section_enabled = Column(Boolean, default=True)
    # 스크린샷 설정
    screenshot_enabled = Column(Boolean, default=True)
    screenshot_save_dir = Column(String, default="")
    screenshot_gamepad_trigger = Column(Boolean, default=True)
    screenshot_disable_gamebar = Column(Boolean, default=False)
    screenshot_capture_mode = Column(String, default="fullscreen")
    screenshot_gamepad_button_index = Column(Integer, default=-1)
    screenshot_trigger_vk = Column(Integer, default=0xB2)
    # Recording (OBS)
    recording_enabled = Column(Boolean, default=False)
    obs_launch_hidden = Column(Boolean, default=True)
    obs_watch_output_dir = Column(Boolean, default=True)
    recording_hold_threshold_ms = Column(Integer, default=800)
    # Remote server mode
    remote_server_mode_enabled = Column(Boolean, default=False)
    media_auto_bgm = Column(Boolean, nullable=False, default=DEFAULT_MEDIA_AUTO_BGM)
    gacha_history_targets = Column(JSON, nullable=False, default=dict, server_default="{}")


class ProcessSession(Base):
    """게임/프로세스 실행 세션 타임스탬프 기록"""
    __tablename__ = "process_sessions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    process_id = Column(String, index=True)  # Process 테이블의 id 참조
    process_name = Column(String, index=True)  # 프로세스 이름 (중복 저장, 조회 성능 향상)
    start_timestamp = Column(Float, nullable=False, index=True)  # 실행 시작 시간
    end_timestamp = Column(Float, nullable=True)  # 종료 시간 (실행 중이면 NULL)
    session_duration = Column(Float, nullable=True)  # 세션 길이 (초 단위, 종료 시 계산)
    user_preset_id = Column(String, nullable=True)  # 사용자 설정 프리셋 ID
    stamina_at_end = Column(Integer, nullable=True)  # 종료 시점 스태미나
    resource_percent_at_end = Column(Float, nullable=True)  # 종료 시점 외부 리소스 백분율

    # Beholder metadata (nullable for legacy DB compatibility)
    session_status = Column(String, nullable=True)
    session_owner = Column(String, nullable=True)
    heartbeat_timestamp = Column(Float, nullable=True)
    lease_token = Column(String, nullable=True)
    close_reason = Column(String, nullable=True)
    guard_flags = Column(JSON, nullable=True)


class BeholderIncident(Base):
    """A blocked or user-actionable Beholder data safety incident."""
    __tablename__ = "beholder_incidents"
    __table_args__ = (
        Index("ix_beholder_incidents_status_created_at", "status", "created_at"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    severity = Column(String, nullable=False, default="warning")
    status = Column(String, nullable=False, default="pending")
    operation_kind = Column(String, nullable=False)
    actor = Column(String, nullable=False)
    target_summary = Column(String, nullable=True)
    suspected_cause = Column(String, nullable=True)
    current_state_summary = Column(String, nullable=True)
    proposed_change_summary = Column(String, nullable=True)
    risk_score = Column(Integer, nullable=False, default=0)
    risk_factors = Column(JSON, nullable=True)
    safe_recommendation = Column(String, nullable=True)
    user_title = Column(String, nullable=True)
    user_summary = Column(String, nullable=True)
    user_impact = Column(String, nullable=True)
    recommended_action = Column(String, nullable=True)
    available_actions = Column(JSON, nullable=True)
    resolution_metadata = Column(JSON, nullable=True)
    created_at = Column(Float, nullable=False)
    resolved_at = Column(Float, nullable=True)
    override_token = Column(String, nullable=True, index=True)
    override_used_at = Column(Float, nullable=True)


class GamePlatformLink(Base):
    """Mapping between a HomeworkHelper PC process and an Android launch target."""
    __tablename__ = "game_platform_links"
    __table_args__ = (
        Index("ix_game_platform_links_pc_process_id", "pc_process_id"),
        Index("ix_game_platform_links_android_package_name", "android_package_name"),
    )

    id = Column(String, primary_key=True, index=True)
    pc_process_id = Column(String, nullable=False)
    pc_display_name = Column(String, nullable=True)
    android_package_name = Column(String, nullable=False)
    android_launch_intent_uri = Column(String, nullable=True)
    android_store_url = Column(String, nullable=True)
    platform_account_hint = Column(String, nullable=True)
    hoyolab_game_id = Column(String, nullable=True)
    sync_strategy = Column(String, nullable=False, default="manual")
    created_at = Column(Float, nullable=False)
    updated_at = Column(Float, nullable=False)


class MobileGameSession(Base):
    """Android/mobile play session linked back to a HomeworkHelper PC process."""
    __tablename__ = "mobile_game_sessions"
    __table_args__ = (
        Index("ix_mobile_game_sessions_status_started_at", "status", "started_at"),
        Index("ix_mobile_game_sessions_game_link_id", "game_link_id"),
    )

    id = Column(String, primary_key=True, index=True)
    game_link_id = Column(String, nullable=False)
    pc_process_id = Column(String, nullable=False)
    pc_display_name = Column(String, nullable=True)
    android_package_name = Column(String, nullable=False)
    source = Column(String, nullable=False, default="manual")
    status = Column(String, nullable=False, default="active")
    started_at = Column(Float, nullable=False)
    ended_at = Column(Float, nullable=True)
    duration_seconds = Column(Float, nullable=True)
    created_at = Column(Float, nullable=False)
    updated_at = Column(Float, nullable=False)


class AppRuntimeHeartbeat(Base):
    """Last known application/runtime heartbeat used for Beholder recovery decisions."""
    __tablename__ = "app_runtime_heartbeats"

    id = Column(Integer, primary_key=True, default=1)
    app_instance_id = Column(String, nullable=True)
    runtime_kind = Column(String, nullable=True)
    boot_id = Column(String, nullable=True)
    started_at = Column(Float, nullable=True)
    last_heartbeat_at = Column(Float, nullable=True)
    last_shutdown_at = Column(Float, nullable=True)


class DailyCheckInSetting(Base):
    """Per registered game opt-in state for API-first daily check-in."""
    __tablename__ = "daily_checkin_settings"
    __table_args__ = (
        Index("ix_daily_checkin_settings_enabled", "enabled"),
        Index("ix_daily_checkin_settings_provider_game", "provider", "game_id"),
    )

    process_id = Column(String, primary_key=True, index=True)
    process_name = Column(String, nullable=True)
    user_preset_id = Column(String, nullable=True)
    provider = Column(String, nullable=False)
    game_id = Column(String, nullable=False)
    game_name = Column(String, nullable=True)
    enabled = Column(Boolean, nullable=False, default=False)
    last_attempt_at = Column(Float, nullable=True)
    last_result = Column(String, nullable=True)
    last_message = Column(String, nullable=True)
    last_period_start = Column(Float, nullable=True)
    last_success_at = Column(Float, nullable=True)
    next_run_at = Column(Float, nullable=True)
    created_at = Column(Float, nullable=False)
    updated_at = Column(Float, nullable=False)


class DailyCheckInLog(Base):
    """Append-only daily check-in attempt log for future dashboard use."""
    __tablename__ = "daily_checkin_logs"
    __table_args__ = (
        Index("ix_daily_checkin_logs_process_game_period", "process_id", "game_id", "period_start"),
        Index("ix_daily_checkin_logs_attempted_at", "attempted_at"),
        Index("ix_daily_checkin_logs_provider_game", "provider", "game_id"),
    )

    id = Column(Integer, primary_key=True, autoincrement=True)
    process_id = Column(String, nullable=False, index=True)
    process_name = Column(String, nullable=True)
    user_preset_id = Column(String, nullable=True)
    provider = Column(String, nullable=False)
    game_id = Column(String, nullable=False)
    game_name = Column(String, nullable=True)
    period_start = Column(Float, nullable=False)
    period_end = Column(Float, nullable=False)
    attempted_at = Column(Float, nullable=False)
    trigger = Column(String, nullable=False)
    status = Column(String, nullable=False)
    message = Column(String, nullable=True)
    post_called = Column(Boolean, nullable=False, default=False)
    raw_debug_json = Column(String, nullable=True)
    created_at = Column(Float, nullable=False)


class ProviderCredentialHealth(Base):
    """Last observed cookie/token validity by external provider."""
    __tablename__ = "provider_credential_health"
    __table_args__ = (
        Index("ix_provider_credential_health_status", "status"),
        Index("ix_provider_credential_health_detected_at", "detected_at"),
    )

    provider = Column(String, primary_key=True, index=True)
    status = Column(String, nullable=False, default="unknown")
    reason = Column(String, nullable=True)
    message = Column(String, nullable=True)
    source = Column(String, nullable=True)
    process_id = Column(String, nullable=True)
    game_id = Column(String, nullable=True)
    detected_at = Column(Float, nullable=False)
    created_at = Column(Float, nullable=False)
    updated_at = Column(Float, nullable=False)
