# main_window.py
"""메인 윈도우 및 아이콘 다운로더 클래스"""

import os
import sys
import time
import datetime
import functools
import logging
import threading
from collections.abc import Mapping
from dataclasses import dataclass, replace
from typing import Any, Literal, Optional, TYPE_CHECKING

if TYPE_CHECKING:
    from src.core.gfl2_runtime import Gfl2Runtime

logger = logging.getLogger(__name__)

# PySide6 임포트
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QTableWidget, QTableWidgetItem, QVBoxLayout, QHBoxLayout, QWidget,
    QHeaderView, QPushButton, QSizePolicy, QFileIconProvider, QAbstractItemView,
    QMessageBox, QMenu, QStyle, QMenuBar, QCheckBox,
    QLabel, QSlider, QToolButton, QDialog, QLineEdit,
)
from PySide6.QtCore import (
    Qt, QTimer, Signal, Slot, QUrl, QEvent, QThread, QSettings, QPoint, QSize,
)
from PySide6.QtGui import QAction, QIcon, QColor, QDesktopServices, QFontDatabase, QFont, QPixmap, QPalette, QCursor

# --- 로컬 모듈 임포트 ---
from src.gui.dialogs import ProcessDialog, GlobalSettingsDialog, WebShortcutDialog, HoYoLabSettingsDialog, RemoteSettingsDialog
from src.gui.beholder_dialog import BeholderBackupRestoreDialog, BeholderIncidentDialog
from src.gui.tray_manager import TrayManager
from src.gui.gui_notification_handler import GuiNotificationHandler
from src.core.instance_manager import run_with_single_instance_check, SingleInstanceApplication
from src.utils.common import get_bundle_resource_path
from src.api.runtime_config import dashboard_url, local_api_request, resolve_local_api_base_url
import requests

# --- 기타 로컬 유틸리티/데이터 모듈 임포트 ---
from src.api.client import (
    ApiClient,
    BackgroundApiTransport,
    BeholderIncidentRequired,
    DatabaseFaultedResponse,
)
from src.data.data_models import GACHA_HISTORY_PRESETS, gacha_history_preset, ManagedProcess, GlobalSettings, WebShortcut
from src.utils.process import get_qicon_for_file
from src.utils.windows import (
    apply_windows_title_bar_color,
    is_windows,
    place_window_rect_in_work_area,
    position_windows_window_in_work_area,
    set_windows_taskbar_visible,
)
from src.core.launcher import Launcher
from src.core.game_audio import GameAudioTarget
from src.core.media_center import MediaCenterRuntime, MediaCenterSnapshot, MediaOptions
from src.core.launch_target import (
    launcher_candidates, preset_launcher_patterns, resolve_launch_mode,
    resolve_launch_target, resolve_launch_args,
)
from src.core.tailscale import tailscale_status
from src.core.notifier import Notifier
from src.core.credential_health import PROVIDER_HOYOLAB, PROVIDER_NIKKE_BLABLALINK, PROVIDER_WUWA
from src.core.hoyolab_reconcile import HoYoStaminaReconcileCoordinator
from src.core.process_progress import calculate_process_progress
from src.core.resource_observation import resource_target
from src.core.resource_reconcile import ResourceReconcileCoordinator
from src.core.daily_checkin_coordinator import DailyCheckInCoordinator
from src.core.gacha_collection import Gfl2HistoryReader, collect_gacha_history, request_history
from src.core.wuwa_log import WuwaLogTail
from src.core.process_monitor import (
    ProcessLifecycleEvent,
    ProcessScanSnapshot,
    detect_running_process_ids,
    scan_running_processes,
)
from src.core.scheduler import Scheduler, PROC_STATE_INCOMPLETE, PROC_STATE_COMPLETED, PROC_STATE_RUNNING
from src.utils.admin import privilege_service_status
from src.utils.game_preset_manager import GamePresetManager
from src.utils import audio_control
from src.gui.volume_panel import VolumePopoverPanel
from src.gui.sidebar.sidebar_controller import SidebarController
from src.gui.power_events import DesiredTimerRegistry, PowerResumeEvent, WindowsPowerEventFilter
from src.gui.work_coordinator import GuiWorkCoordinator, WorkError, WorkResult
from src.gui.widgets_style import (
    GameIconLabel,
    CapsuleProgressBar,
    apply_modern_widgets_style,
    apply_widgets_palette,
    resource_gauge_description,
    tint_icon,
    widgets_theme_tokens,
)


@dataclass(frozen=True, slots=True)
class _LifecycleCommand:
    kind: str
    event: ProcessLifecycleEvent
    pid: int
    process_create_time: float
    runtime_token: str


@dataclass(frozen=True, slots=True)
class _LifecyclePersistenceResult:
    command: _LifecycleCommand
    session_id: int | None
    succeeded: bool
    attempts: int
    error: str | None = None
    blocked: bool = False
    beholder_incident: Mapping[str, Any] | None = None
    last_played_saved: bool = True


_GUI_CLEANUP_DEADLINE_SECONDS = 2.0
_RESOURCE_MONITORING_TIMEZONE = datetime.timezone(datetime.timedelta(hours=9), "KST")


def _gfl2_capture_wanted(manager: ApiClient, active: Mapping[str, Any]) -> bool:
    """수집 동의가 있고 등록된 소전2 프로세스가 실제로 실행 중일 때만 캡처 프록시를 켜 둔다."""
    target = manager.global_settings.gacha_history_targets.get("gfl2") or {}
    return bool(target.get("server")) and bool(target.get("uid")) and any(
        process.id in active and gacha_history_preset(process) == GACHA_HISTORY_PRESETS["gfl2"]
        for process in manager.managed_processes
    )


class IconDownloader(QThread):
    """
    별도 스레드에서 URL로부터 아이콘을 다운로드하는 클래스.
    다운로드가 완료되면 icon_ready 시그널을 통해 QIcon 객체를 전달합니다.
    """
    icon_ready = Signal(QIcon)

    def __init__(self, url, parent=None):
        super().__init__(parent)
        self.url = url

    def run(self):
        try:
            # 5초 타임아웃으로 이미지 데이터 요청
            response = requests.get(self.url, timeout=5)
            response.raise_for_status()  # HTTP 오류 발생 시 예외 발생

            pixmap = QPixmap()
            # 받아온 바이트(byte) 데이터로부터 이미지 로드
            pixmap.loadFromData(response.content)

            if not pixmap.isNull():
                # 성공적으로 로드되면 QIcon 객체를 시그널로 전달
                self.icon_ready.emit(QIcon(pixmap))
        except Exception as e:
            # 오류 발생 시 로그 출력 (시그널은 발생하지 않음)
            logger.error(f"아이콘 다운로드 실패 ({self.url}): {e}")

class MainWindow(QMainWindow):
    INSTANCE = None # 다른 모듈에서 메인 윈도우 인스턴스에 접근하기 위함
    request_table_refresh_signal = Signal() # 기존 백그라운드 호출부가 사용하는 목록 새로고침 시그널
    _recording_info_sig = Signal()
    _recording_state_sig = Signal(str)        # OBS 상태 변경 (백그라운드→메인 스레드 릴레이)
    _gamepad_countdown_sig = Signal()         # 게임패드 롱프레스 → 메인 스레드 릴레이
    _media_center_sig = Signal(object)

    _UI_REFRESH_INTERVAL_MS = 1000
    _WEB_BUTTON_REFRESH_INTERVAL_TICKS = 60
    _MIN_WINDOW_WIDTH = 320
    _MIN_WINDOW_HEIGHT = 120
    COL_ICON = 0
    COL_NAME = 1
    COL_LAST_PLAYED = 2
    COL_LAUNCH_BTN = 3
    COL_STATUS = 4
    TOTAL_COLUMNS = 5
    _TABLE_ROW_HEIGHT = 40
    _TABLE_ICON_LOGICAL_SIZE = 32
    _TABLE_ICON_COLUMN_PADDING = 6
    _TABLE_LAUNCH_BUTTON_HEIGHT = 32
    _QWIDGETSIZE_MAX = 16_777_215

    def __init__(self, data_manager: ApiClient, instance_manager: Optional[SingleInstanceApplication] = None,
                 *, read_gfl2_history: Gfl2HistoryReader | None = None, gfl2_runtime: "Gfl2Runtime | None" = None):
        super().__init__()
        MainWindow.INSTANCE = self
        self._pending_bottom_right_placement = False
        self.data_manager = data_manager
        self._instance_manager = instance_manager # 종료 시 정리를 위해 인스턴스 매니저 참조 저장
        self.launcher = Launcher(run_as_admin=self.data_manager.global_settings.run_as_admin)

        # Launcher 콜백 설정: 게임 런처 재시작 확인
        self.launcher.launcher_restart_callback = self._on_launcher_restart_request

        # 기존 readiness 데이터는 하단의 세 가지 간결한 상태 표시에만 사용합니다.
        self._remote_readiness_states: dict[str, tuple[str, str]] = {}
        initial_api_error = getattr(self.data_manager, "last_connection_error", None)
        if initial_api_error:
            self._remote_readiness_states["beholder"] = (
                "red",
                f"API 초기 연결 실패: {initial_api_error}",
            )
        self.setMenuBar(QMenuBar(self))

        from src.core.process_monitor import ProcessMonitor # 순환 참조 방지를 위한 동적 임포트
        self.process_monitor = ProcessMonitor(self.data_manager)
        self._shutting_down = False
        self._app_instance_id = str(self.data_manager.app_instance_id)
        self._background_transport = BackgroundApiTransport(self._api_base_url())
        self._work_coordinator = GuiWorkCoordinator(self, max_threads=4)
        self._work_coordinator.result_ready.connect(self._on_background_work_result)
        self._work_coordinator.error_ready.connect(self._on_background_work_error)
        self._lifecycle_shutdown_event = threading.Event()
        # 게임별 수집 일정. 한 게임의 일정 교체가 다른 게임의 진행 중 작업을 폐기하지 않게 나눈다.
        self._gacha_schedules: dict[str, tuple] = {}
        # 소녀전선2 캡처·시스템 프록시 수명주기를 소유한 런타임. 주입되면 그 reader를 저장 파이프라인에 공급한다.
        # 이전 실행이 남긴 시스템 프록시는 진입점이 로컬 API를 부르기 전에 이미 되돌렸다.
        # 테스트는 주입하지 않으므로 None을 유지한다.
        self._gfl2_runtime = gfl2_runtime
        if gfl2_runtime is not None and read_gfl2_history is None:
            read_gfl2_history = gfl2_runtime.reader
        self._read_gfl2_history = read_gfl2_history
        # 명조 로그의 실행별 읽은 위치. 메인 창이 하나만 소유한다.
        self._wuwa_log_tail = WuwaLogTail()
        self._lifecycle_session_lock = threading.Lock()
        self._lifecycle_session_ids: dict[str, int] = {}
        self._beholder_dialog_active = False
        self._api_backoff_failures: dict[str, int] = {}
        self._api_backoff_until: dict[str, float] = {}
        self._timer_registry = DesiredTimerRegistry()
        self._power_event_filter = WindowsPowerEventFilter(self._on_native_resume)
        app_instance = QApplication.instance()
        if app_instance is not None and sys.platform == "win32":
            app_instance.installNativeEventFilter(self._power_event_filter)
        self.gui_notification_handler = GuiNotificationHandler(self) # GUI 알림 처리기 생성
        self.system_notifier = Notifier( # 시스템 알림 객체 생성 (콜백을 생성자에 전달하여 시그널 연결 보장)
            QApplication.applicationName(),
            main_window_activated_callback=self.gui_notification_handler.process_system_notification_activation,
        )
        from src.services.nikke import get_nikke_service
        from src.services.wuwa import get_wuwa_service
        coordinator_args = self.data_manager, self.process_monitor, self.system_notifier, self
        self._resource_reconcilers = {
            PROVIDER_HOYOLAB: HoYoStaminaReconcileCoordinator(*coordinator_args),
        }
        for provider, get_service, default_game_id in (
            (PROVIDER_NIKKE_BLABLALINK, get_nikke_service, "nikke"),
            (PROVIDER_WUWA, get_wuwa_service, "wuthering_waves"),
        ):
            self._resource_reconcilers[provider] = ResourceReconcileCoordinator(
                *coordinator_args, provider=provider, get_service=get_service,
                default_game_id=default_game_id,
            )
        for coordinator in self._resource_reconcilers.values():
            coordinator.resource_updated.connect(self.populate_process_list_slot)
        # 기동한 회차는 기존 startup 조회가 소유한다. 첫 정기 조회는 다음 00/30분이다.
        self._last_resource_monitoring_slot = self._resource_monitoring_slot(
            datetime.datetime.now(_RESOURCE_MONITORING_TIMEZONE)
        )

        self._daily_checkin = DailyCheckInCoordinator(
            self.data_manager,
            self.system_notifier,
            self,
        )

        self.scheduler = Scheduler(self.data_manager, self.system_notifier, self.process_monitor) # 스케줄러 객체 생성

        # 메인 GUI는 별도 heartbeat에서 표시 갱신을 처리합니다.
        self.scheduler.status_change_callback = None

        # 게임 프리셋 매니저 초기화
        self.preset_manager = GamePresetManager()

        self.setWindowTitle(QApplication.applicationName() or "숙제 관리자") # 창 제목 설정
        self.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, True)
        self._ensure_background_survival_mode()

        # QSettings 초기화 (Game Bar 복원 등 런타임 설정용)
        self._settings = QSettings(QSettings.Format.IniFormat, QSettings.Scope.UserScope,
                                    "HomeworkHelper", "display_settings")
        self._wake_recovery_in_progress = False
        self._mute_retry_tokens: dict[str, int] = {}
        self._volume_retry_tokens: dict[str, int] = {}
        # 정상 초기화 뒤 첫 감시 결과가 준비되면 한 번만 미디어 기능을 시작한다.
        self._media_startup_pending = True
        self._media_center = None
        self._media_center_snapshot = None
        self._media_center_sig.connect(self._on_media_center_snapshot)
        self._beholder_seen_incidents: set[int] = set()
        self._beholder_restore_runtime_suspended = False

        self._recover_gamebar_setting_if_needed()

        self._set_window_icon() # 창 아이콘 설정
        self.tray_manager = TrayManager(self) # 트레이 아이콘 관리자 생성
        self._create_menu_bar() # 메뉴 바 생성
        # 테마 복원 시 사용할 원본 스타일명 저장 (setStyle("") 은 복원 보장 불가)
        _app = QApplication.instance()
        self._original_style_name = _app.style().objectName() if _app else ""
        # 저장된 테마 적용
        self._apply_theme(getattr(self.data_manager.global_settings, 'theme', 'system'))
        # 항상 위 설정 초기 적용 (앱 재시작 후에도 유지)
        self._load_always_on_top_setting()

        self._is_game_mode_active = False # 게임 모드 활성화 여부 추적

        # 볼륨 패널 상태
        self._volume_applied_pids: dict[str, int] = {}  # process_id -> 적용 완료 PID (PID 변경 재실행 감지)
        self._volume_panel: VolumePopoverPanel = VolumePopoverPanel(
            self.data_manager, on_hide=self._on_volume_panel_hidden,
            on_audio_change=self._on_game_audio_preferences_changed,
            audio_state=self._media_game_audio_state,
        )

        # 사이드바 컨트롤러 초기화
        self._sidebar_controller = SidebarController(self.data_manager, self)

        # 스크린샷 매니저
        from src.screenshot import ScreenshotManager
        gs = getattr(self.data_manager, 'global_settings', None)
        self._screenshot_manager = ScreenshotManager(
            get_target_hwnd=self._get_screenshot_target_hwnd,
            long_press_threshold_ms=getattr(gs, 'recording_hold_threshold_ms', 800),
            trigger_vk=getattr(gs, 'screenshot_trigger_vk', 0xB2),
        )
        self._screenshot_manager.set_on_captured(self._on_screenshot_captured)
        self._screenshot_manager.set_game_name_provider(self._get_screenshot_game_name)
        self._apply_screenshot_settings(sync_runtime=False)

        # 녹화 매니저
        from src.recording import RecordingManager
        self._recording_manager = RecordingManager()
        self._recording_manager.set_on_state_changed(self._on_recording_state_changed)
        self._recording_manager.set_on_info_changed(self._recording_info_sig.emit)
        self._recording_info_sig.connect(self._refresh_recording_info)
        self._screenshot_manager.set_on_long_press(self._on_gamepad_long_press)
        self._recording_state_sig.connect(self._dispatch_recording_state_to_sidebar)
        self._gamepad_countdown_sig.connect(self._show_countdown_then_record)
        self._sidebar_controller.set_recording_callbacks(
            on_stop=self._recording_manager.stop_recording,
            on_reconnect=self._recording_manager.reconnect,
            on_start=self._show_countdown_then_record,
            get_elapsed_sec=self._recording_manager.get_elapsed_sec,
            get_output_dir=self._get_recording_output_dir,
        )
        self._recording_manager.prepare_for_startup(gs)

        # 앱 시작 즉시 게임패드 훅 활성화 (게임 실행 전에도 전역 동작)
        self._start_screenshot_manager()

        # --- UI 구성 ---
        central_widget = QWidget(self) # 중앙 위젯 생성
        self.setCentralWidget(central_widget) # 중앙 위젯 설정
        main_layout = QVBoxLayout(central_widget) # 메인 수직 레이아웃 생성

        # 상단 버튼 영역 레이아웃 (게임 추가 버튼 + 동적 웹 버튼들 + 웹 바로가기 추가 버튼)
        self.top_button_area = QWidget(central_widget)
        self.top_button_area.setObjectName("topButtonArea")
        self.top_button_area_layout = QHBoxLayout(self.top_button_area) # 수평 레이아웃
        self.top_button_area_layout.setContentsMargins(0, 0, 0, 0)
        self.top_button_area_layout.setSpacing(4)
        self.add_game_button = QPushButton("새 게임 추가") # '새 게임 추가' 버튼 생성
        self.add_game_button.clicked.connect(self.open_add_process_dialog) # 버튼 클릭 시그널 연결
        self.top_button_area_layout.addWidget(self.add_game_button) # 레이아웃에 버튼 추가

        self.top_button_area_layout.addStretch(1) # 버튼들 사이의 공간 확장

        self.dynamic_web_buttons_layout = QHBoxLayout() # 동적 웹 버튼들을 위한 수평 레이아웃
        self.dynamic_web_buttons_layout.setSpacing(3) # 버튼 간격을 더 작게 설정
        self.top_button_area_layout.addLayout(self.dynamic_web_buttons_layout) # 상단 버튼 영역에 동적 웹 버튼 레이아웃 추가

        self.add_web_shortcut_button = QPushButton("+") # 웹 바로가기 추가 버튼 생성
        self.add_web_shortcut_button.setToolTip("새로운 웹 바로 가기 버튼을 추가합니다.") # 툴팁 설정

        self.add_web_shortcut_button.clicked.connect(self._open_add_web_shortcut_dialog) # 버튼 클릭 시그널 연결
        self.top_button_area_layout.addWidget(self.add_web_shortcut_button) # 상단 버튼 영역에 웹 바로가기 추가 버튼 추가

        # 대시보드 버튼 추가
        self.dashboard_button = QPushButton("📊")
        self.dashboard_button.setToolTip("통계 대시보드 열기")
        self.dashboard_button.clicked.connect(self._open_dashboard)
        self.top_button_area_layout.addWidget(self.dashboard_button)

        # GitHub 바로가기 버튼 추가
        self.github_button = QPushButton()
        self.github_button.setToolTip("GitHub 저장소 방문")
        self.github_button.setText("GH") # 아이콘 로딩 전 기본 텍스트
        # 크기를 다른 아이콘 버튼과 맞춤
        self.github_button.clicked.connect(lambda: self.open_webpage("https://github.com/lsh930309/HomeworkHelperServer"))
        self.top_button_area_layout.addWidget(self.github_button)

        # 시스템 테마에 따라 적절한 GitHub 아이콘 URL 선택
        palette = self.palette()
        # 창 배경색과 텍스트 색상의 밝기를 비교하여 다크 모드 여부 판단
        # 다크 모드에서는 보통 텍스트가 배경보다 밝습니다.
        is_dark_theme = palette.color(QPalette.ColorRole.WindowText).lightness() > palette.color(QPalette.ColorRole.Window).lightness()

        if is_dark_theme:
            favicon_url = "https://github.githubassets.com/favicons/favicon-dark.svg" # 다크 모드용 아이콘
        else:
            favicon_url = "https://github.githubassets.com/favicons/favicon.svg" # 라이트 모드용 아이콘

        self.icon_downloader = IconDownloader(favicon_url)
        self.icon_downloader.icon_ready.connect(self.set_github_button_icon) # 아이콘 다운로더에 연결
        self.icon_downloader.start()

        main_layout.addWidget(self.top_button_area, 0, Qt.AlignmentFlag.AlignHCenter)

        self.process_table = QTableWidget(self)
        self.process_table.setObjectName("processTable")
        self.process_table.setColumnCount(self.TOTAL_COLUMNS)
        self.process_table.setHorizontalHeaderLabels(["", "이름", "진행률", "실행", "상태"])
        self._configure_table_header()
        self.process_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.process_table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.process_table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.process_table.setShowGrid(False)
        self.process_table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.process_table.customContextMenuRequested.connect(self.show_table_context_menu)
        self.process_table.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.process_table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.process_table.verticalHeader().setDefaultSectionSize(self._TABLE_ROW_HEIGHT)
        self.process_table.verticalHeader().setMinimumSectionSize(self._TABLE_ROW_HEIGHT)
        self.process_table.setIconSize(QSize(self._TABLE_ICON_LOGICAL_SIZE, self._TABLE_ICON_LOGICAL_SIZE))
        main_layout.addWidget(self.process_table, 0, Qt.AlignmentFlag.AlignHCenter)

        self.readiness_strip = QWidget(central_widget)
        self.readiness_strip.setObjectName("readinessStrip")
        readiness_layout = QHBoxLayout(self.readiness_strip)
        readiness_layout.setContentsMargins(6, 6, 6, 3)
        readiness_layout.setSpacing(8)
        self._readiness_status_widgets: dict[str, tuple[QLabel, QLabel]] = {}
        for key in ("beholder", "remote", "admin"):
            item = QWidget(self.readiness_strip)
            item.setProperty("hhRole", "readinessItem")
            item_layout = QHBoxLayout(item)
            item_layout.setContentsMargins(0, 0, 0, 0)
            item_layout.setSpacing(4)
            dot = QLabel("●", item)
            dot.setProperty("hhRole", "readinessDot")
            text = QLabel(item)
            text.setProperty("hhRole", "readinessText")
            item_layout.addWidget(dot)
            item_layout.addWidget(text)
            item_layout.addStretch(1)
            readiness_layout.addWidget(item, 1)
            self._readiness_status_widgets[key] = (dot, text)
        main_layout.addWidget(self.readiness_strip, 0, Qt.AlignmentFlag.AlignHCenter)
        self._setup_remote_readiness_indicators()

        # 초기 데이터 로드 및 UI 업데이트
        self.populate_process_list() # 프로세스 목록 채우기
        self._load_and_display_web_buttons() # 웹 바로가기 버튼 로드 및 표시
        self._adjust_window_size_to_content()

        # 시그널 및 타이머 설정
        self.request_table_refresh_signal.connect(self.populate_process_list_slot)
        self._last_timer_tick = time.time()  # 절전 복귀 감지용 마지막 타이머 틱 시간
        self._ui_refresh_tick_count = 0
        self.monitor_timer = QTimer(self)
        self.monitor_timer.timeout.connect(self._on_monitor_timer_tick)
        self.startup_reconcile_timer = QTimer(self)
        self.startup_reconcile_timer.timeout.connect(self._reconcile_open_sessions_after_startup)
        self.startup_reconcile_timer.start(1000)
        self.scheduler_timer = QTimer(self)
        self.scheduler_timer.timeout.connect(self.run_scheduler_check)
        self.scheduler_timer.start(1000) # 스케줄러 타이머 (1초)

        # 메인 GUI 표시 갱신 타이머
        self.ui_refresh_timer = QTimer(self)
        self.ui_refresh_timer.timeout.connect(self._on_ui_refresh_tick)
        self.ui_refresh_timer.start(self._UI_REFRESH_INTERVAL_MS)

        self.beholder_timer = QTimer(self)
        self.beholder_timer.timeout.connect(self._poll_beholder_incidents)
        self.beholder_timer.start(1500)
        self.runtime_heartbeat_timer = QTimer(self)
        self.runtime_heartbeat_timer.timeout.connect(self._send_runtime_heartbeat)
        self.remote_readiness_timer = QTimer(self)
        self.remote_readiness_timer.timeout.connect(self._refresh_remote_readiness_indicators)
        self.remote_readiness_timer.start(5000)
        for timer_name, timer, interval in (
            ("startup_reconcile", self.startup_reconcile_timer, 1000),
            ("monitor", self.monitor_timer, 1000),
            ("scheduler", self.scheduler_timer, 1000),
            ("ui_refresh", self.ui_refresh_timer, self._UI_REFRESH_INTERVAL_MS),
            ("beholder", self.beholder_timer, 1500),
            ("heartbeat", self.runtime_heartbeat_timer, 30000),
            ("readiness", self.remote_readiness_timer, 5000),
        ):
            self._timer_registry.register(timer_name, timer, interval_ms=interval,
                                          enabled=timer_name not in {"monitor", "heartbeat"})
        # Reconcile stale open sessions before the first fresh heartbeat so
        # crash-recovery decisions can use the pre-crash heartbeat.
        QTimer.singleShot(300, self._reconcile_open_sessions_after_startup)
        QTimer.singleShot(500, self._poll_beholder_incidents)
        QTimer.singleShot(0, self._apply_sidebar_startup_mode)
        QTimer.singleShot(1500, self._resource_reconcilers[PROVIDER_HOYOLAB].schedule_startup_refreshes)
        QTimer.singleShot(1800, self._resource_reconcilers[PROVIDER_NIKKE_BLABLALINK].schedule_startup_refreshes)
        QTimer.singleShot(2000, self._prepare_wuwa_tracking)
        QTimer.singleShot(2200, self._daily_checkin.schedule_startup_check)
        QTimer.singleShot(800, self._refresh_remote_readiness_indicators)

        # Qt6 자동 High DPI 스케일링에 의존 (커스텀 DPI 핸들러 제거됨)

        self._record_status_event("준비 완료.")

        app_instance = QApplication.instance()
        if app_instance is not None:
            app_instance.primaryScreenChanged.connect(self._position_window_in_work_area)
        self._apply_widgets_presentation()

        self.apply_startup_setting() # 시작 프로그램 설정 적용



    def _ensure_background_survival_mode(self):
        """게임 감지/닫기 버튼으로 창만 숨겨도 Qt 앱 프로세스가 종료되지 않게 고정합니다."""
        app_instance = QApplication.instance()
        if app_instance:
            app_instance.setQuitOnLastWindowClosed(False)
        self.setAttribute(Qt.WidgetAttribute.WA_QuitOnClose, False)

    def _hide_main_window_to_tray(self, reason: str):
        """게임 모드 등에서 종료 절차를 타지 않고 메인 창만 안전하게 숨깁니다."""
        self._ensure_background_survival_mode()
        tray_manager = getattr(self, "tray_manager", None)
        hide_to_tray = getattr(tray_manager, "hide_window_to_tray", None)
        if callable(hide_to_tray):
            hide_to_tray(reason)
            return
        self.hide()


    def _record_status_event(self, message: str, *_args: object) -> None:
        """Record transient UI events without creating a persistent status bar."""
        logger.info("UI status event: %s", message)

    def _setup_remote_readiness_indicators(self) -> None:
        """기존 readiness 상태를 하단의 세 가지 읽기 전용 표시에 연결합니다."""
        for key in ("beholder", "remote", "admin"):
            self._remote_readiness_states.setdefault(key, ("gray", "상태를 확인 중입니다."))
        self._refresh_readiness_strip()

    def _submit_telemetry(self, key: str, function, *args, **kwargs) -> int | None:
        """실패한 endpoint의 짧은 backoff를 지키며 최신 작업만 접수합니다."""
        if self._shutting_down or self._beholder_restore_runtime_suspended:
            return None
        if time.monotonic() < self._api_backoff_until.get(key, 0.0):
            return None
        return self._work_coordinator.submit_telemetry(key, function, *args, **kwargs)

    @Slot(object)
    def _on_background_work_result(self, result: WorkResult) -> None:
        self._api_backoff_failures.pop(result.key, None)
        self._api_backoff_until.pop(result.key, None)
        if result.lane == "lifecycle":
            self._apply_lifecycle_persistence_result(result.value)
            return
        value = result.value
        if result.key == "process_scan" and isinstance(value, ProcessScanSnapshot):
            self._apply_process_scan_snapshot(value)
        elif result.key == "gacha_targets" and isinstance(value, Mapping):
            if self._shutting_down or self._beholder_restore_runtime_suspended:
                return
            self.data_manager.global_settings.gacha_history_targets = {
                game: dict(owner) for game, owner in value.items()
                if game in GACHA_HISTORY_PRESETS and isinstance(owner, Mapping)
            }
            self._maybe_collect_gacha_history()
        elif result.key == "remote_readiness" and isinstance(value, Mapping):
            for key, state in value.items():
                if isinstance(state, tuple) and len(state) == 2:
                    self._set_remote_readiness_indicator(str(key), str(state[0]), str(state[1]))
        elif result.key in {"beholder_incidents", "startup_reconcile"}:
            if result.key == "startup_reconcile":
                self._timer_registry.set_enabled("startup_reconcile", False)
                self._timer_registry.set_enabled("monitor", True)
                self._timer_registry.set_enabled("heartbeat", True)
                logger.info("Startup process reconciliation completed; monitoring and heartbeat enabled")
                self._send_runtime_heartbeat()
                self.run_process_monitor_check()
            incidents = tuple(item for item in value if isinstance(item, Mapping)) if isinstance(value, tuple) else ()
            if incidents:
                self._apply_beholder_incidents(incidents)

    @Slot(object)
    def _on_background_work_error(self, error: WorkError) -> None:
        failures = self._api_backoff_failures.get(error.key, 0) + 1
        self._api_backoff_failures[error.key] = failures
        delay = (1.0, 2.0, 5.0, 10.0, 30.0)[min(failures - 1, 4)]
        self._api_backoff_until[error.key] = time.monotonic() + delay
        logger.warning(
            "GUI background work failed: lane=%s key=%s error=%s: %s retry_after=%.1fs",
            error.lane,
            error.key,
            error.exception_type,
            error.message,
            delay,
        )
        # A dependency failure is not evidence of database corruption.

    def _persist_lifecycle_command(self, command: _LifecycleCommand) -> _LifecyclePersistenceResult:
        retry_delays = (1.0, 2.0, 5.0, 10.0, 30.0)
        last_error: str | None = None
        session_id = command.event.session_id
        session_saved = False
        if not str(command.event.process_id or "").strip() or not str(command.runtime_token or "").strip():
            logger.error(
                "불완전한 lifecycle 명령 거부: kind=%s process_id=%r runtime_token=%r",
                command.kind,
                command.event.process_id,
                command.runtime_token,
            )
            return _LifecyclePersistenceResult(command, session_id, False, 0, "invalid lifecycle identity")
        for attempt in range(1, len(retry_delays) + 2):
            if self._lifecycle_shutdown_event.is_set():
                return _LifecyclePersistenceResult(command, session_id, session_saved, attempt - 1, "shutdown", last_played_saved=False)
            try:
                if command.kind == "start":
                    payload = self._background_transport.start_session(
                        app_instance_id=self._app_instance_id,
                        process_id=command.event.process_id,
                        process_name=command.event.process_name,
                        pid=command.pid,
                        process_create_time=command.process_create_time,
                        timeout=10.0,
                    )
                    session_id = int(payload["id"])
                    with self._lifecycle_session_lock:
                        self._lifecycle_session_ids[command.runtime_token] = session_id
                    return _LifecyclePersistenceResult(command, session_id, True, attempt)

                if session_id is None:
                    with self._lifecycle_session_lock:
                        session_id = self._lifecycle_session_ids.get(command.runtime_token)
                if session_id is None:
                    active = self._background_transport.get_json(
                        f"/sessions/process/{command.event.process_id}/active", timeout=10.0
                    )
                    if isinstance(active.payload, Mapping) and active.payload.get("id") is not None:
                        session_id = int(active.payload["id"])
                if session_id is None:
                    raise RuntimeError("active lifecycle session not found")
                if not session_saved:
                    self._background_transport.end_session(
                        session_id=session_id,
                        end_timestamp=command.event.timestamp,
                        stamina_at_end=command.event.stamina_at_end,
                        resource_percent_at_end=command.event.resource_percent_at_end,
                        timeout=10.0,
                    )
                    session_saved = True
                    with self._lifecycle_session_lock:
                        self._lifecycle_session_ids.pop(command.runtime_token, None)
                self._background_transport.patch_json(
                    f"/processes/{command.event.process_id}/runtime-state",
                    {"last_played_timestamp": command.event.timestamp},
                    timeout=10.0,
                    headers={
                        "X-HH-Beholder-Actor": "process_monitor",
                        "X-HH-Beholder-Operation": "process_runtime_state_update",
                    },
                )
                with self._lifecycle_session_lock:
                    self._lifecycle_session_ids.pop(command.runtime_token, None)
                return _LifecyclePersistenceResult(command, session_id, True, attempt)
            except BeholderIncidentRequired as exc:
                return _LifecyclePersistenceResult(
                    command,
                    session_id,
                    session_saved,
                    attempt,
                    "beholder_blocked",
                    True,
                    exc.incident,
                    not session_saved,
                )
            except DatabaseFaultedResponse as exc:
                last_error = str(exc)
                break
            except Exception as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                if attempt > len(retry_delays):
                    break
                if self._lifecycle_shutdown_event.wait(retry_delays[attempt - 1]):
                    return _LifecyclePersistenceResult(command, session_id, session_saved, attempt, "shutdown", last_played_saved=False)

        try:
            self._background_transport.post_json(
                "/api/beholder/runtime/lifecycle-failure",
                {
                    "kind": command.kind,
                    "process_id": command.event.process_id,
                    "process_name": command.event.process_name,
                    "runtime_token": command.runtime_token,
                    "attempts": attempt,
                    "error_type": last_error or "unknown",
                },
                timeout=5.0,
            )
        except Exception:
            logger.warning("lifecycle failure incident 기록 실패", exc_info=True)
        return _LifecyclePersistenceResult(command, session_id, session_saved, attempt, last_error, last_played_saved=False)

    @Slot(object)
    def _apply_lifecycle_persistence_result(self, value: object) -> None:
        if not isinstance(value, _LifecyclePersistenceResult):
            return
        command = value.command
        active = self.process_monitor.active_monitored_processes
        if value.blocked:
            logger.info(
                "Beholder가 lifecycle 저장을 차단함: kind=%s process_id=%s incident_id=%s",
                command.kind,
                command.event.process_id,
                (value.beholder_incident or {}).get("id"),
            )
            if value.beholder_incident:
                self._apply_beholder_incidents((dict(value.beholder_incident),))
            if not value.succeeded:
                return
        if not value.succeeded:
            logger.warning(
                "lifecycle persistence exhausted: kind=%s process_id=%s attempts=%s error=%s",
                command.kind,
                command.event.process_id,
                value.attempts,
                value.error,
            )
            self._poll_beholder_incidents()
            return
        if value.error and value.succeeded:
            logger.warning("종료 기록은 저장됐으나 부가 저장 실패: %s", value.error)
            self._record_status_event("종료 기록은 저장됐으나 최근 이용 시각 갱신에 실패했습니다.", 5000)
        event = replace(command.event, session_id=value.session_id)
        if command.kind == "start":
            entry = active.get(event.process_id)
            if entry is not None and entry.get("runtime_token") == command.runtime_token:
                entry["session_id"] = value.session_id
            for coordinator in self._resource_reconcilers.values():
                coordinator.handle_process_started(event)
        else:
            process = next((item for item in self.data_manager.managed_processes if item.id == event.process_id), None)
            if process is not None and value.last_played_saved:
                process.last_played_timestamp = event.timestamp
            for coordinator in self._resource_reconcilers.values():
                coordinator.handle_process_stopped(event)
        self.update_process_statuses_only()

    def _set_remote_readiness_indicator(self, key: str, color: str, message: str) -> None:
        if key not in self._remote_readiness_states:
            return
        self._remote_readiness_states[key] = (color, message)
        self._refresh_readiness_strip()

    def _refresh_readiness_strip(self) -> None:
        widgets = getattr(self, "_readiness_status_widgets", None)
        if not widgets:
            return
        labels = {
            "beholder": {
                "green": "데이터 정상", "yellow": "데이터 확인", "red": "데이터 오류", "gray": "데이터 확인 중",
            },
            "remote": {
                "green": "원격 연결", "yellow": "원격 준비 중", "red": "원격 오류", "gray": "원격 미설정",
            },
            "admin": {
                "green": "관리자 기능 준비", "yellow": "권한 서비스 확인", "red": "권한 서비스 오류", "gray": "관리자 기능 대기",
            },
        }
        layout_changed = False
        for key in ("beholder", "remote", "admin"):
            color, message = self._remote_readiness_states[key]
            state = color if color in {"green", "yellow", "red"} else "gray"
            dot, text = widgets[key]
            dot.setProperty("hhState", state)
            new_text = labels[key][state]
            if text.text() != new_text:
                text.setText(new_text)
                layout_changed = True
            text.setToolTip(message)
            dot.setToolTip(message)
            for control in (dot, text):
                control.style().unpolish(control)
                control.style().polish(control)
        if layout_changed and hasattr(self, "process_table"):
            QTimer.singleShot(0, self._adjust_window_size_to_content)

    def _refresh_remote_readiness_indicators(self) -> None:
        """Readiness I/O를 하나의 coalesced worker에서 조회합니다."""
        api_host = os.environ.get("HH_API_HOST", "127.0.0.1")
        externally_bound = api_host not in {"127.0.0.1", "localhost", "::1"}
        has_token = bool(os.environ.get("HH_REMOTE_TOKEN"))
        remote_server_mode_enabled = bool(getattr(self.data_manager.global_settings, "remote_server_mode_enabled", False))
        self._submit_telemetry(
            "remote_readiness",
            self._collect_remote_readiness,
            externally_bound or remote_server_mode_enabled or has_token,
        )

    def _collect_remote_readiness(self, remote_exposed: bool) -> dict[str, tuple[str, str]]:
        incidents_result = self._background_transport.get_json(
            "/api/beholder/incidents/active", timeout=5.0
        )
        payload = incidents_result.payload if isinstance(incidents_result.payload, Mapping) else {}
        incidents = payload.get("incidents") or []
        beholder = (
            ("yellow", f"Beholder incident {len(incidents)}건 확인 필요")
            if incidents
            else ("green", "Beholder 대기 중인 incident 없음")
        )
        try:
            snapshot = tailscale_status(timeout_seconds=0.8, cache_ttl_seconds=30.0)
            tailscale_ready = snapshot.ready
            tailscale_installed = snapshot.installed
            tailscale_message = f"Tailscale IP: {', '.join(snapshot.self_ips)}" if snapshot.ready else snapshot.message
        except Exception as exc:
            tailscale_ready = False
            tailscale_installed = False
            tailscale_message = f"Tailscale 상태 확인 실패: {exc}"
        remote_ready = remote_exposed and tailscale_ready
        if remote_ready:
            remote = ("green", f"Remote ready · {tailscale_message}")
        elif remote_exposed or tailscale_installed:
            remote = ("yellow", f"Remote 준비 중 · exposed={remote_exposed} · tailscale={tailscale_message}")
        else:
            remote = ("gray", "Remote 설정 전입니다. 설정 > 원격 설정에서 최초 페어링을 진행하세요.")
        admin_ready, admin_message = privilege_service_status()
        return {
            "beholder": beholder,
            "remote": remote,
            "admin": (
                "green" if admin_ready else "gray",
                admin_message,
            ),
        }

    def _api_base_url(self) -> str:
        return resolve_local_api_base_url(getattr(self.data_manager, "base_url", None))

    def _dashboard_url(self) -> str:
        return dashboard_url(self._api_base_url())

    def _open_dashboard(self) -> None:
        # 대시보드 자체가 API 오류와 재시도를 표시한다. 버튼 callback에서
        # 별도 health 요청을 기다리지 않아 브라우저 열기를 즉시 처리한다.
        self.open_webpage(self._dashboard_url())

    def _poll_beholder_incidents(self):
        """로컬 pending 사건을 우선 소비하고 원격 조회는 worker에 맡깁니다."""
        if self._beholder_dialog_active:
            return
        incident = self.data_manager.pop_latest_beholder_incident()
        if incident:
            self._apply_beholder_incidents((incident,))
            return
        self._submit_telemetry("beholder_incidents", self._collect_beholder_incidents)

    def _collect_beholder_incidents(self) -> tuple[dict[str, Any], ...]:
        result = self._background_transport.get_json("/api/beholder/incidents/active", timeout=5.0)
        payload = result.payload if isinstance(result.payload, Mapping) else {}
        return tuple(item for item in payload.get("incidents", ()) if isinstance(item, dict))

    def _apply_beholder_incidents(self, incidents: tuple[dict[str, Any], ...]) -> None:
        if self._beholder_dialog_active:
            return
        for item in incidents:
            if not item or item.get("status") != "pending":
                continue
            incident_id = item.get("id")
            if incident_id in self._beholder_seen_incidents:
                continue
            # 모달의 중첩 이벤트 루프에서도 polling timer가 실행될 수 있으므로
            # 창을 열기 전에 표시 완료와 active 상태를 먼저 확정합니다. 닫기/X는
            # DB 결정을 남기지 않지만 이번 앱 실행에서는 다시 표시하지 않습니다.
            if incident_id is not None:
                self._beholder_seen_incidents.add(incident_id)
            self._beholder_dialog_active = True
            self.activate_and_show()
            dialog = BeholderIncidentDialog(item, self)
            try:
                accepted = bool(dialog.exec())
            finally:
                self._beholder_dialog_active = False
            if not accepted or not dialog.action:
                break
            if dialog.action == "restore_backup":
                self._handle_beholder_restore_request()
            elif incident_id is not None:
                result = self.data_manager.resolve_beholder_incident(incident_id, dialog.action)
                if result and hasattr(self, "process_monitor"):
                    self.process_monitor.apply_beholder_resolution(result)
                if dialog.action == "allow_once" and result and result.get("override_token"):
                    QMessageBox.information(
                        self,
                        "Beholder 허용 토큰 발급",
                        "이번 요청을 1회 허용하는 토큰을 발급했습니다. 동일 작업을 다시 시도하면 한 번만 허용됩니다.",
                    )
            break

    def _apply_sidebar_startup_mode(self) -> None:
        """앱 시작 시 always/game/disabled 사이드바 사용 모드를 반영합니다."""
        controller = getattr(self, '_sidebar_controller', None)
        if controller is not None and hasattr(controller, 'apply_settings'):
            controller.apply_settings(self.data_manager.global_settings)

    def _send_runtime_heartbeat(self):
        if self._timer_registry.is_enabled("heartbeat"):
            self._submit_telemetry("runtime_heartbeat", self._collect_runtime_heartbeat, False)
            if any(gacha_history_preset(p) in GACHA_HISTORY_PRESETS.values()
                   for p in self.data_manager.managed_processes):
                self._submit_telemetry("gacha_targets", request_history, "/api/gacha-history/targets")
            else:
                self._gacha_schedules.clear()

    def _maybe_collect_gacha_history(self) -> None:
        """호스트가 수집 허용을 다시 확인한 heartbeat마다 게임별 일정을 따로 판단한다.

        젠존제는 기동·대상 변경 직후와 30분마다, 실행 기반 게임은 이전 작업이 끝났을 때만 확인한다.
        """
        if self._shutting_down or self._beholder_restore_runtime_suspended:
            return
        manager = self.data_manager
        schedules = self._gacha_schedules

        def registered_paths(preset: str) -> dict:
            return {p.id: (p.monitoring_path, p.launch_path)
                    for p in manager.managed_processes if gacha_history_preset(p) == preset}

        reader = getattr(self, "_read_gfl2_history", None)
        for game, preset in GACHA_HISTORY_PRESETS.items():
            target = manager.global_settings.gacha_history_targets.get(game) or {}
            registered = registered_paths(preset)
            server, uid = target.get("server"), target.get("uid")
            if game == "gfl2":
                runtime = getattr(self, "_gfl2_runtime", None)
                if runtime is not None:
                    # 켜는 것은 호스트가 수집 허용을 다시 확인한 이 경로에서만 한다.
                    runtime.sync(running=_gfl2_capture_wanted(
                        manager, self.process_monitor.active_monitored_processes))
            if not registered or not server or not uid or (game == "gfl2" and reader is None):
                schedules.pop(game, None)
                continue
            # 젠존제는 실행 없이 첫 등록 프로세스로 조회한다. 나머지는 등록 전체(ID·경로)를 일정에 묶고
            # 그중 실제로 실행 중인 프로세스를 수집 작업이 고른다.
            identity = next(iter(registered)) if game == "zzz" else registered
            owner = (identity, server, uid)
            previous = schedules.get(game)
            now = time.monotonic()
            if game == "zzz":
                if previous and previous[:3] == owner and now - previous[3] < 1800:
                    continue
            elif "gacha_" + game in (
                (work := self._work_coordinator.snapshot()).running_telemetry + work.pending_telemetry
            ):
                # 진행 중 작업이 있으면 새로 제출하지 않는다. 대상이 바뀌었으면 일정만 교체해 폐기한다.
                if previous and previous[:3] != owner:
                    schedules[game] = (*owner, now)
                continue

            schedule = (*owner, now)
            schedules[game] = schedule

            def is_current(game=game, preset=preset, schedule=schedule) -> bool:
                identity, server, uid, _ = schedule
                registered = registered_paths(preset)
                return (
                    not self._lifecycle_shutdown_event.is_set()
                    and not self._shutting_down and not self._beholder_restore_runtime_suspended
                    and self._gacha_schedules.get(game) is schedule
                    and (game != "gfl2" or self._read_gfl2_history is reader)
                    and manager.global_settings.gacha_history_targets.get(game) == {"server": server, "uid": uid}
                    and (identity in registered if game == "zzz" else registered == identity)
                )

            if game == "zzz":
                extra = {"process_id": identity}
            elif game == "gfl2":
                extra = {"read_gfl2_history": reader, "game_paths": identity}
            else:
                extra = {"log_tail": self._wuwa_log_tail, "game_paths": identity}
            if self._submit_telemetry(
                "gacha_" + game, collect_gacha_history,
                game=game, server=server, uid=uid, is_current=is_current, **extra,
            ) is None:
                schedules.pop(game, None)

    def _collect_runtime_heartbeat(self, shutdown: bool) -> object:
        return self._background_transport.post_json(
            "/api/beholder/runtime/heartbeat",
            {
                "app_instance_id": self._app_instance_id,
                "runtime_kind": "pyside6",
                "shutdown": bool(shutdown),
            },
            timeout=5.0,
        ).payload

    def _reconcile_open_sessions_after_startup(self):
        if not self._timer_registry.is_enabled("startup_reconcile"):
            return
        targets = self.process_monitor.process_scan_targets()
        self._submit_telemetry("startup_reconcile", self._collect_startup_reconcile, targets,
                               run_as_admin=bool(self.data_manager.global_settings.run_as_admin))

    def _collect_startup_reconcile(self, targets: tuple[object, ...], *, run_as_admin: bool = False) -> tuple[dict[str, Any], ...]:
        running_ids = sorted(detect_running_process_ids(targets, run_as_admin=run_as_admin))
        result = self._background_transport.post_json(
            "/api/beholder/open-sessions/reconcile",
            {"running_process_ids": running_ids},
            timeout=10.0,
        )
        payload = result.payload if isinstance(result.payload, Mapping) else {}
        return tuple(item for item in payload.get("incidents", ()) if isinstance(item, dict))

    def _handle_beholder_restore_request(self) -> bool:
        dialog = BeholderBackupRestoreDialog(
            self._api_base_url(), self,
        )
        if dialog.exec() and dialog.restored:
            QMessageBox.information(self, "Beholder 백업 복구", "복구가 완료되었습니다. 앱을 재시작해 주세요.")
            return True
        if dialog.restart_required or self._beholder_restore_runtime_suspended:
            QMessageBox.information(
                self, "Beholder 백업 복구",
                "복구 시도로 일반 작업과 자원 조회를 중지했습니다. 계속 사용하려면 앱을 재시작해 주세요.",
            )
        return False

    def prepare_database_restore(self) -> bool:
        """복구 POST 전에 writer를 중지·배수하고 실패 뒤에도 재시작까지 중지한다."""
        if not self._beholder_restore_runtime_suspended:
            self._beholder_restore_runtime_suspended = True
            self.process_monitor.active_monitored_processes.clear()
            # 감시를 멈추는 동안에는 캡처 프록시를 켜 두지 않는다. 다시 켜는 것은 heartbeat 응답 경로뿐이다.
            if self._gfl2_runtime is not None:
                self._gfl2_runtime.sync(running=False)
            self._timer_registry.suspend("database_restore", ("startup_reconcile", "monitor", "scheduler", "heartbeat"))
            self._work_coordinator.invalidate_telemetry()
        self._lifecycle_shutdown_event.set()
        deadline = time.monotonic() + _GUI_CLEANUP_DEADLINE_SECONDS

        def remaining_ms():
            return max(0, int((deadline - time.monotonic()) * 1000))

        media = self._stop_media_center(remaining_ms())
        # 아직 외부 응답을 기다리는 writer가 있으면 복구 POST를 허용하지 않는다.
        resource_results = [
            coordinator.shutdown(remaining_ms()) for coordinator in self._resource_reconcilers.values()
        ]
        checkin = self._daily_checkin.shutdown(remaining_ms())
        work = self._work_coordinator.shutdown(deadline_seconds=remaining_ms() / 1000.0)
        return media and all(resource_results) and checkin and work

    def set_github_button_icon(self, icon: QIcon):
        """IconDownloader로부터 받은 아이콘을 GitHub 버튼에 설정합니다."""
        if not icon.isNull():
            self.github_button.setIcon(icon)
            self.github_button.setText("") # 아이콘이 설정되면 텍스트는 지웁니다.

    def changeEvent(self, event: QEvent):
        """창 상태 변경 이벤트를 처리합니다 (최소화 시 트레이로 보내기 + 절전 복귀 대응)."""
        if event.type() == QEvent.Type.WindowStateChange:
            if self.windowState() & Qt.WindowState.WindowMinimized: # 창이 최소화 상태로 변경될 때
                if hasattr(self, 'tray_manager') and self.tray_manager.is_tray_icon_visible(): # 트레이 아이콘이 보이는 경우
                    self._hide_main_window_to_tray("window_minimized")

        # 창 활성화 시 geometry 복원 및 타이머 재시작 (절전 복귀 대응)
        elif event.type() == QEvent.Type.ActivationChange:
            if self.isActiveWindow():
                # 타이머 상태 확인 및 재시작 (절전 복귀 대응)
                self._ensure_timers_running()

        super().changeEvent(event)

    def showEvent(self, event):
        """창이 표시될 때 호출됩니다."""
        super().showEvent(event)
        # 최종 콘텐츠 피팅이 끝난 뒤 네이티브 외곽 프레임을 우하단에 맞춥니다.
        self._pending_bottom_right_placement = True
        QTimer.singleShot(0, self._apply_widgets_presentation)
        # 트레이/복원/플랫폼별 native show 타이밍 이후에도 사이드바 모드를
        # 한 번 더 반영해, always 모드 손잡이가 시작 시점 경합으로 누락되는
        # 경로를 줄입니다.
        QTimer.singleShot(0, self._apply_sidebar_startup_mode)

    def moveEvent(self, event):
        """사용자 이동을 유지하며 가까운 작업 영역 경계에만 붙입니다."""
        super().moveEvent(event)
        self._position_window_in_work_area(placement="snap")

    def _on_monitor_timer_tick(self):
        """타이머 지연을 기록하고 다음 process snapshot을 요청합니다."""
        start_time = time.time()
        current_time = time.time()
        elapsed = current_time - self._last_timer_tick

        if elapsed > 10:
            logger.warning("monitor timer gap: %.1fs (resume으로 간주하지 않음)", elapsed)

        self._last_timer_tick = current_time
        self.run_process_monitor_check()

        # 타이머 실행 시간 로깅 (100ms 이상 걸리면 경고)
        execution_time = (time.time() - start_time) * 1000
        if execution_time > 100:
            logger.warning(f"monitor_timer 실행 시간 초과: {execution_time:.1f}ms")

    def _on_native_resume(self, _event: PowerResumeEvent) -> None:
        """Windows native 복귀 신호 한 건을 가벼운 비동기 복구로 변환합니다."""
        if self._wake_recovery_in_progress:
            return
        self._wake_recovery_in_progress = True
        logger.info("Windows native resume 감지")
        self._gacha_schedules.clear()
        self._work_coordinator.invalidate_telemetry()
        self._timer_registry.restart_desired()
        QTimer.singleShot(2000, lambda: self._submit_telemetry(
            "resume_ping", self._background_transport.get_json, "/api/gui/ping", timeout=2.0
        ))
        QTimer.singleShot(3000, self.run_process_monitor_check)
        QTimer.singleShot(6000, self._refresh_remote_readiness_indicators)
        QTimer.singleShot(15000, self._run_wake_provider_followups)
        QTimer.singleShot(16000, self._finish_native_resume)

    def _run_wake_provider_followups(self) -> None:
        if hasattr(self, "_daily_checkin"):
            self._daily_checkin.handle_wake_recovery()

    def _finish_native_resume(self) -> None:
        self._wake_recovery_in_progress = False

    def _on_ui_refresh_tick(self) -> None:
        """메인 GUI의 동적 표시를 주기적으로 갱신합니다."""
        start_time = time.time()
        self._ui_refresh_tick_count += 1

        self._refresh_status_columns()
        self._refresh_progress_bars()
        self._position_window_in_work_area()

        if self._ui_refresh_tick_count % self._WEB_BUTTON_REFRESH_INTERVAL_TICKS == 0:
            self._refresh_web_button_states()

        execution_time = (time.time() - start_time) * 1000
        if execution_time > 100:
            logger.warning(f"ui_refresh_timer 실행 시간 초과: {execution_time:.1f}ms")

    def _ensure_timers_running(self):
        """등록된 정상 실행 의도만 복원합니다. 돌고 있는 타이머의 남은 시간은 건드리지 않습니다."""
        self._timer_registry.restart_desired(rearm_running=False)

    def _restore_window_state(self):
        """절전 복귀 후 레이아웃과 고정 피팅 크기를 다시 적용합니다."""
        central_widget = self.centralWidget()
        if central_widget and central_widget.layout():
            central_widget.layout().invalidate()
            central_widget.layout().activate()
        self._adjust_window_size_to_content()
        self.update()

    def activate_and_show(self):
        """IPC 등을 통해 외부에서 창을 활성화하고 표시하도록 요청받았을 때 호출됩니다."""
        if is_windows() and self.isMinimized():
            set_windows_taskbar_visible(int(self.winId()), True)
        self.showNormal() # 창을 보통 크기로 표시 (최소화/숨김 상태에서 복원)
        self.activateWindow() # 창 활성화 (포커스 가져오기)
        self.raise_() # 창을 최상단으로 올림

    def open_webpage(self, url: str):
        """주어진 URL을 기본 웹 브라우저에서 엽니다."""
        if not QDesktopServices.openUrl(QUrl(url)):
            QMessageBox.warning(self, "URL 열기 실패", f"다음 URL을 여는 데 실패했습니다:\n{url}")

    def _set_window_icon(self):
        """창 아이콘을 설정합니다."""
        # .ico 파일 먼저 확인
        icon_path_ico = get_bundle_resource_path(r"assets\icons\app\app_icon.ico")
        icon = QIcon(icon_path_ico)
        if os.path.exists(icon_path_ico) and not icon.isNull():
            self.setWindowIcon(icon)
        else:
            style = QApplication.style()
            self.setWindowIcon(style.standardIcon(QStyle.StandardPixmap.SP_ComputerIcon))

    def _configure_table_header(self) -> None:
        """헤더 장식 없이 열 정렬만 유지하는 압축형 게임 표를 구성합니다."""
        horizontal = self.process_table.horizontalHeader()
        horizontal.hide()
        horizontal.setSectionsClickable(False)
        horizontal.setHighlightSections(False)
        for column in range(self.TOTAL_COLUMNS):
            horizontal.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)

        vertical = self.process_table.verticalHeader()
        vertical.hide()
        vertical.setMinimumWidth(0)
        vertical.setMaximumWidth(0)
        vertical.setSectionsClickable(False)
        vertical.setHighlightSections(False)
        self.process_table.setCornerButtonEnabled(False)

    def _table_default_colors(self) -> tuple[QColor, QColor]:
        tokens = widgets_theme_tokens(self._is_effective_dark_theme())
        return QColor(tokens["surface_raised"]), QColor(tokens["text"])

    def _apply_table_status(self, item: QTableWidgetItem, status: str) -> None:
        """현재 공통 테마의 semantic 색상을 상태 셀 하나에 적용합니다."""
        tokens = widgets_theme_tokens(self._is_effective_dark_theme())
        background = tokens["surface_raised"]
        foreground = tokens["muted"]
        if status == PROC_STATE_RUNNING:
            background, foreground = tokens["warning_soft"], tokens["warning"]
        elif status == PROC_STATE_INCOMPLETE:
            background, foreground = tokens["danger_soft"], tokens["danger"]
        elif status == PROC_STATE_COMPLETED:
            background, foreground = tokens["success_soft"], tokens["success"]
        item.setBackground(QColor(background))
        item.setForeground(QColor(foreground))

    def _refresh_table_theme_colors(self) -> None:
        """테마 전환 시 기존 표 항목도 현재 토큰으로 즉시 다시 칠합니다."""
        background, foreground = self._table_default_colors()
        for row in range(self.process_table.rowCount()):
            for column in (self.COL_ICON, self.COL_NAME):
                item = self.process_table.item(row, column)
                if item is not None:
                    item.setBackground(background)
                    item.setForeground(foreground)
            status_item = self.process_table.item(row, self.COL_STATUS)
            if status_item is not None:
                self._apply_table_status(status_item, status_item.text())

    def _remote_pairing_endpoint(self) -> str:
        return f"{self._api_base_url()}/remote/pair/start"

    def _request_remote_pairing_code(self) -> dict:
        response = local_api_request("POST", self._remote_pairing_endpoint(), timeout=5)
        response.raise_for_status()
        return response.json()

    def _open_remote_pairing_code_dialog(self):
        try:
            pairing = self._request_remote_pairing_code()
        except requests.RequestException as exc:
            QMessageBox.warning(
                self,
                "리모트 페어링 코드 발급 실패",
                "로컬 서버에서 페어링 코드를 발급하지 못했습니다.\n\n"
                f"요청 주소: {self._remote_pairing_endpoint()}\n"
                f"오류: {exc}",
            )
            return

        self._show_remote_pairing_code_dialog(pairing)

    def _show_remote_pairing_code_dialog(self, pairing: dict):
        dialog = QDialog(self)
        dialog.setWindowTitle("리모트 페어링 코드")
        dialog.setModal(True)

        layout = QVBoxLayout(dialog)
        layout.setSpacing(10)
        layout.addWidget(QLabel("macOS 리모트 클라이언트에서 아래 6자리 코드를 입력하세요."))

        code_edit = QLineEdit(str(pairing.get("code") or ""))
        code_edit.setReadOnly(True)
        code_edit.setAlignment(Qt.AlignmentFlag.AlignCenter)
        code_font = code_edit.font()
        code_font.setPointSize(max(code_font.pointSize() + 8, 18))
        code_font.setBold(True)
        code_edit.setFont(code_font)
        code_edit.selectAll()
        layout.addWidget(code_edit)

        info_label = QLabel()
        info_label.setWordWrap(True)
        layout.addWidget(info_label)

        buttons = QHBoxLayout()
        copy_button = QPushButton("복사")
        renew_button = QPushButton("다시 발급")
        close_button = QPushButton("닫기")
        buttons.addStretch(1)
        buttons.addWidget(copy_button)
        buttons.addWidget(renew_button)
        buttons.addWidget(close_button)
        layout.addLayout(buttons)

        def update_info(current: dict):
            ttl = current.get("ttl_seconds") or 300
            expires_at = current.get("expires_at") or ""
            message = current.get("message") or "페어링 코드는 제한 시간 동안만 유효합니다."
            info_label.setText(f"{message}\n유효 시간: 약 {int(ttl) // 60}분 / 만료: {expires_at}")

        def copy_code():
            clipboard = QApplication.clipboard()
            if clipboard:
                clipboard.setText(code_edit.text())
            copy_button.setText("복사됨")
            QTimer.singleShot(1200, lambda: copy_button.setText("복사"))

        def renew_code():
            try:
                new_pairing = self._request_remote_pairing_code()
            except requests.RequestException as exc:
                QMessageBox.warning(dialog, "리모트 페어링 코드 재발급 실패", f"오류: {exc}")
                return
            code_edit.setText(str(new_pairing.get("code") or ""))
            code_edit.selectAll()
            update_info(new_pairing)

        update_info(pairing)
        copy_button.clicked.connect(copy_code)
        renew_button.clicked.connect(renew_code)
        close_button.clicked.connect(dialog.accept)
        dialog.exec()

    def _text_menu_action(self, text: str, triggered, *, shortcut: Optional[str] = None) -> QAction:
        """Create a text-only menu action so dark themes do not expose invisible icons."""
        action = QAction(text, self)
        action.setIconVisibleInMenu(False)
        if shortcut:
            action.setShortcut(shortcut)
        action.triggered.connect(triggered)
        return action

    def _create_menu_bar(self):
        mb = self.menuBar()
        if not mb:
            return
        fm = mb.addMenu("파일(&F)") # 파일 메뉴
        ea = self._text_menu_action("종료(&X)", self.initiate_quit_sequence, shortcut="Ctrl+Q")
        restart_action = self._text_menu_action("재시작(&R)", self._restart_app, shortcut="Ctrl+R")
        if fm:
            fm.addAction(restart_action)
            fm.addSeparator()
            fm.addAction(ea) # 종료 액션

        sm = mb.addMenu("설정(&S)") # 설정 메뉴
        gsa = self._text_menu_action("앱 설정...", self.open_global_settings_dialog)
        remote_settings_action = self._text_menu_action("원격 설정...", self.open_remote_settings_dialog)
        hoyolab_action = self._text_menu_action("자원/출석 관리...", self.open_hoyolab_settings_dialog)
        sidebar_settings_action = self._text_menu_action("사이드바 설정...", self.open_sidebar_settings_dialog)
        if sm:
            sm.addAction(gsa) # 앱 설정 액션
            sm.addAction(remote_settings_action)
            sm.addAction(sidebar_settings_action)
            sm.addSeparator()
            sm.addAction(hoyolab_action)  # 자원 추적 설정 액션

        # 메뉴바 오른쪽 끝: [항상 위] 체크박스 + 볼륨 토글 버튼
        self._volume_btn = QToolButton()
        self._volume_btn.setIcon(self.style().standardIcon(QStyle.StandardPixmap.SP_MediaVolume))
        self._volume_btn.setToolTip("볼륨 조절 패널 열기/닫기")
        self._volume_btn.setCheckable(True)
        self._volume_btn.setProperty("hhRole", "menuCornerAction")
        self._volume_btn.setIconSize(QSize(16, 16))
        self._volume_btn.clicked.connect(self._toggle_volume_panel)

        self._always_on_top_cb = QCheckBox("항상 위")
        self._always_on_top_cb.setProperty("hhRole", "menuCornerToggle")
        self._always_on_top_cb.setToolTip("창을 항상 위에 표시")
        self._always_on_top_cb.setChecked(self.data_manager.global_settings.always_on_top)
        self._always_on_top_cb.toggled.connect(self._on_always_on_top_toggled)

        # PySide6에서는 setCornerWidget()에 넘긴 지역 wrapper가 사라지면
        # 자식 위젯 wrapper도 무효화될 수 있으므로 명시적으로 보유합니다.
        self._menu_corner_container = QWidget()
        self._menu_corner_layout = QHBoxLayout(self._menu_corner_container)
        corner_container = self._menu_corner_container
        corner_layout = self._menu_corner_layout
        corner_layout.setContentsMargins(0, 0, 0, 0)
        corner_layout.setSpacing(6)
        corner_layout.addWidget(
            self._always_on_top_cb,
            0,
            Qt.AlignmentFlag.AlignVCenter,
        )
        corner_layout.addWidget(self._volume_btn, 0, Qt.AlignmentFlag.AlignVCenter)
        mb.setCornerWidget(corner_container, Qt.Corner.TopRightCorner)

    def _sync_menu_corner_metrics(self) -> None:
        """플랫폼별 메뉴 액션 높이에 코너 컨트롤의 실제 중심선을 맞춥니다."""
        if not hasattr(self, "_menu_corner_layout"):
            return
        actions = self.menuBar().actions()
        if not actions:
            return
        action_height = self.menuBar().actionGeometry(actions[0]).height()
        if action_height <= 0:
            return
        self._always_on_top_cb.setFixedHeight(action_height)
        self._volume_btn.setFixedSize(action_height, action_height)
        self._menu_corner_layout.invalidate()
        self._menu_corner_layout.activate()
        self._menu_corner_container.adjustSize()
        self._menu_corner_container.updateGeometry()
        self.menuBar().updateGeometry()

    def _restart_app(self) -> None:
        """앱을 재시작합니다."""
        import sys, os
        QApplication.quit()
        os.execv(sys.executable, [sys.executable] + sys.argv)

    def open_sidebar_settings_dialog(self) -> None:
        from src.gui.sidebar_settings_dialog import SidebarSettingsDialog
        self._recording_manager.refresh_info()
        dlg = SidebarSettingsDialog(self.data_manager.global_settings, self,
                                    obs_info_provider=self._recording_manager.get_obs_info,
                                    obs_reconnect=self._recording_manager.reconnect)
        self._recording_info_sig.connect(dlg.refresh_obs_info)
        self._recording_state_sig.connect(dlg.refresh_obs_info)
        try:
            if dlg.exec():
                updated = dlg.get_updated_settings()
                if not self.data_manager.save_global_settings(updated, actor="sidebar_settings_dialog"):
                    QMessageBox.warning(self, "사이드바 설정", "설정을 저장하지 못해 실행 중 설정도 변경하지 않았습니다.")
                    self._poll_beholder_incidents()
                    return
                if hasattr(self, '_sidebar_controller'):
                    self._sidebar_controller.apply_settings(updated)
                self._apply_screenshot_settings()
                self._apply_recording_settings()
        finally:
            self._recording_info_sig.disconnect(dlg.refresh_obs_info)
            self._recording_state_sig.disconnect(dlg.refresh_obs_info)
            dlg.deleteLater()

    def _load_always_on_top_setting(self):
        """전역 설정에서 항상 위 설정을 로드합니다."""
        always_on_top = self.data_manager.global_settings.always_on_top
        if always_on_top:
            self.setWindowFlags(self.windowFlags() | Qt.WindowType.WindowStaysOnTopHint)
        else:
            self.setWindowFlags(self.windowFlags() & ~Qt.WindowType.WindowStaysOnTopHint)
        # 메뉴바 체크박스 상태 동기화 (시그널 루프 방지)
        if hasattr(self, '_always_on_top_cb'):
            self._always_on_top_cb.blockSignals(True)
            self._always_on_top_cb.setChecked(always_on_top)
            self._always_on_top_cb.blockSignals(False)

    def _on_always_on_top_toggled(self, checked: bool):
        """메뉴바 [항상 위] 체크박스 토글 시 즉시 적용 및 설정 저장."""
        gs = self.data_manager.global_settings
        previous = gs.always_on_top
        gs.always_on_top = checked
        if not self.data_manager.save_global_settings(gs, actor="global_settings_dialog"):
            gs.always_on_top = previous
            self.data_manager.global_settings.always_on_top = previous
            QMessageBox.warning(self, "저장 실패", "항상 위 설정 저장이 차단되었거나 실패해 변경을 적용하지 않았습니다.")
            self._poll_beholder_incidents()
            self._load_always_on_top_setting()
            self.activate_and_show()
            return
        self._load_always_on_top_setting()
        self.activate_and_show()

    def _apply_theme(self, theme: str = "system"):
        """테마를 적용합니다. theme: 'system' | 'light' | 'dark'"""
        self._current_theme = theme
        app = QApplication.instance()
        if app is None:
            return
        # setStyle() 호출 시 앱 폰트가 스타일 기본값으로 초기화되는 문제 방지
        saved_font = app.font()
        if theme in ("dark", "light"):
            app.setStyle("Fusion")
        else:  # system
            app.setStyle(self._original_style_name or "")
            app.setPalette(QPalette())
        # 스타일 변경 후 폰트 복원
        app.setFont(saved_font)
        self._apply_widgets_presentation()

    def _apply_widgets_presentation(self) -> None:
        """팔레트, QSS, DWM 제목 표시줄을 같은 색상 원천으로 동기화합니다."""
        dark = self._is_effective_dark_theme()
        apply_widgets_palette(dark=dark)
        if self.centralWidget() is not None:
            apply_modern_widgets_style(self, dark=dark)
        if hasattr(self, "process_table"):
            self._refresh_table_theme_colors()
        if hasattr(self, "_volume_btn"):
            self._sync_menu_corner_metrics()
            tokens = widgets_theme_tokens(dark)
            volume_icon = self.style().standardIcon(QStyle.StandardPixmap.SP_MediaVolume)
            self._volume_btn.setIcon(tint_icon(volume_icon, QColor(tokens["text"])))
        self._sync_windows_title_bar_color()
        if hasattr(self, "process_table"):
            QTimer.singleShot(0, self._adjust_window_size_to_content)

    def _is_effective_dark_theme(self) -> bool:
        """현재 팔레트가 실질적으로 다크 테마인지 반환합니다."""
        current_theme = getattr(self, "_current_theme", "system")
        if current_theme == "dark":
            return True
        if current_theme == "light":
            return False
        palette = self.palette()
        return palette.color(QPalette.ColorRole.WindowText).lightness() > palette.color(QPalette.ColorRole.Window).lightness()

    def _sync_windows_title_bar_color(self) -> bool:
        """가능한 Windows 환경에서 표준 제목 표시줄 색상을 앱 GUI 팔레트와 맞춥니다."""
        tokens = widgets_theme_tokens(self._is_effective_dark_theme())
        window = QColor(tokens["surface"])
        text = QColor(tokens["text"])
        return apply_windows_title_bar_color(
            int(self.winId()),
            caption_color=(window.red(), window.green(), window.blue()),
            text_color=(text.red(), text.green(), text.blue()),
            dark_mode=self._is_effective_dark_theme(),
        )

    def open_global_settings_dialog(self):
        """전역 설정 대화 상자를 엽니다."""
        # 중요: 대화상자를 열 때마다 data_manager로부터 최신 설정 객체를 가져와야 합니다.
        # ApiClient는 설정을 저장할 때마다 내부의 global_settings 객체를 새로 교체하기 때문입니다.
        latest_settings = self.data_manager.global_settings

        dlg = GlobalSettingsDialog(latest_settings, self) # 최신 설정으로 대화 상자 생성
        if dlg.exec(): # 대화 상자 실행 및 'OK' 클릭 시
            upd_gs = dlg.get_updated_settings() # 업데이트된 설정 가져오기
            # self.data_manager.global_settings = upd_gs # 전역 설정 업데이트
            if not self.data_manager.save_global_settings(upd_gs, actor="global_settings_dialog"):
                QMessageBox.warning(self, "저장 실패", "전역 설정 저장이 차단되었거나 실패했습니다. 변경 사항은 적용하지 않습니다.")
                return

            # Launcher 인스턴스의 관리자 권한 설정 업데이트
            self.launcher.run_as_admin = upd_gs.run_as_admin

            # '항상 위' 설정이 변경되었을 수 있으므로 즉시 적용
            self._load_always_on_top_setting()
            # 테마 설정 즉시 적용
            self._apply_theme(getattr(upd_gs, 'theme', 'system'))
            self.activate_and_show() # 창 플래그 적용과 공통 복원 경계를 함께 사용

            self._record_status_event("전역 설정 저장됨.", 3000)
            self.apply_startup_setting() # 시작 프로그램 설정 적용
            self.populate_process_list() # 전역 설정 변경을 카드 목록에 반영
            self._refresh_web_button_states() # 웹 버튼 상태 새로고침 (전역 설정 변경이 웹 버튼에 영향을 줄 수 있는 경우)
            self._adjust_window_size_to_content()

    def open_remote_settings_dialog(self):
        """원격 설정 대화 상자를 엽니다."""
        dlg = RemoteSettingsDialog(self.data_manager, self)
        dlg.exec()
        self._refresh_remote_readiness_indicators()

    def open_hoyolab_settings_dialog(self):
        """자원 추적/자동 출석 관리 다이얼로그를 엽니다."""
        dlg = HoYoLabSettingsDialog(self)
        dlg.exec()
        for coordinator in self._resource_reconcilers.values():
            coordinator.cancel_changed_targets()

    def _prepare_wuwa_tracking(self):
        """이전 게임별 계정 선택을 제공자 설정으로 옮긴 뒤 기동 조회한다."""
        if self._shutting_down or getattr(self, "_beholder_restore_runtime_suspended", False):
            return
        if not self.data_manager.migrate_wuwa_link():
            logger.warning("명조 연결 설정을 이전하지 못했습니다. 기존 데이터는 유지됩니다.")
            self._record_status_event("명조 연결 설정을 복구하지 못했습니다. 자원/출석 관리에서 확인하세요.", 5000)
            return
        from src.services.wuwa import reset_wuwa_service
        reset_wuwa_service()
        coordinator = self._resource_reconcilers[PROVIDER_WUWA]
        coordinator.cancel_changed_targets()
        self.populate_process_list()
        coordinator.schedule_startup_refreshes()

    def apply_wuwa_account_selection(self, selected_resource_key):
        """관리창의 계정 확정·해제를 저장하고 기존 현재 자원 조회로 연결한다."""
        if self._shutting_down or getattr(self, "_beholder_restore_runtime_suspended", False):
            return False
        if not self.data_manager.update_wuwa_link(selected_resource_key):
            return False
        from src.services.wuwa import reset_wuwa_service
        reset_wuwa_service()
        coordinator = self._resource_reconcilers[PROVIDER_WUWA]
        coordinator.cancel_changed_targets()
        self.populate_process_list()
        if selected_resource_key:
            for process in self.data_manager.managed_processes:
                coordinator.request_refresh(process.id)
        return True

    def apply_startup_setting(self):
        """DB 설정을 로그인 시 서비스가 읽으며 GUI는 별도 writer를 만들지 않습니다."""
        enabled = bool(self.data_manager.global_settings.run_on_startup)
        self._record_status_event(f"로그인 시 자동 실행: {'활성' if enabled else '비활성'}", 3000)

    def run_process_monitor_check(self):
        """GUI 소유 입력을 확정하고 느린 psutil 스캔을 coalesce합니다."""
        self._check_and_toggle_game_mode()
        if not self._timer_registry.is_enabled("monitor"):
            return
        self._submit_telemetry(
            "process_scan",
            scan_running_processes,
            self.process_monitor.process_scan_targets(),
            run_as_admin=bool(self.data_manager.global_settings.run_as_admin),
        )

    def _apply_process_scan_snapshot(self, snapshot: ProcessScanSnapshot) -> None:
        """OS snapshot을 GUI cache에 적용하고 lifecycle DB 작업만 FIFO로 보냅니다."""
        detected = {item.process_id: item for item in snapshot.detected}
        active = self.process_monitor.active_monitored_processes
        processes = {item.id: item for item in self.data_manager.managed_processes}
        changed = False

        for process_id, entry in tuple(active.items()):
            observed = detected.get(process_id)
            same_instance = bool(
                observed is not None
                and int(entry.get("pid") or 0) == observed.pid
                and abs(float(entry.get("start_time_approx") or 0.0) - observed.create_time) <= 0.001
            )
            if same_instance:
                continue
            process = processes.get(process_id)
            if process is not None:
                event = ProcessLifecycleEvent(
                    process_id=process.id,
                    process_name=process.name,
                    session_id=int(entry["session_id"]) if entry.get("session_id") is not None else None,
                    timestamp=float(snapshot.observed_at),
                    pid=int(entry.get("pid") or 0),
                    stamina_at_end=process.stamina_current,
                    resource_percent_at_end=process.get_resource_percentage(now=float(snapshot.observed_at)),
                    resource_target=resource_target(process),
                )
                command = _LifecycleCommand(
                    "stop",
                    event,
                    int(entry.get("pid") or 0),
                    float(entry.get("start_time_approx") or 0.0),
                    str(entry.get("runtime_token") or ""),
                )
                for coordinator in self._resource_reconcilers.values():
                    coordinator.mark_process_stopped(event)
                self._work_coordinator.submit_lifecycle(
                    process.id, self._persist_lifecycle_command, command
                )
            active.pop(process_id, None)
            changed = True

        for process_id, observed in detected.items():
            if process_id in active:
                continue
            process = processes.get(process_id)
            if process is None:
                continue
            runtime_token = (
                f"{self._app_instance_id}:{process.id}:"
                f"{observed.pid}:{observed.create_time:.6f}"
            )
            active[process.id] = {
                "pid": observed.pid,
                "exe": observed.executable,
                "start_time_approx": observed.create_time,
                "session_id": None,
                "runtime_token": runtime_token,
            }
            event = ProcessLifecycleEvent(
                process_id=process.id,
                process_name=process.name,
                session_id=None,
                timestamp=observed.create_time,
                pid=observed.pid,
            )
            self._work_coordinator.submit_lifecycle(
                process.id,
                self._persist_lifecycle_command,
                _LifecycleCommand("start", event, observed.pid, observed.create_time, runtime_token),
            )
            changed = True

        if changed:
            # 등록된 소전2 실행이 사라지면 다음 heartbeat 응답을 기다리지 않고 시스템 프록시를 되돌린다.
            # 이번 스캔을 모두 반영한 실행 목록으로 판단하므로 같은 스캔에서 교체된 실행은 끄지 않는다.
            if self._gfl2_runtime is not None and not _gfl2_capture_wanted(self.data_manager, active):
                self._gfl2_runtime.sync(running=False)
            self._record_status_event("프로세스 상태 변경 감지됨.", 2000)
            self.update_process_statuses_only()
            controller = getattr(self, "_sidebar_controller", None)
            if controller is not None:
                controller.refresh_game_rows()
        self._check_and_toggle_game_mode()

        self._publish_media_targets()
        if self._media_startup_pending:
            self._media_startup_pending = False
            if is_windows():
                self.configure_media_center(MediaOptions(auto_bgm=self.data_manager.global_settings.media_auto_bgm))

    def _check_and_toggle_game_mode(self):
        """실행 중인 게임이 있는지 확인하고, 그에 따라 창을 숨기거나 표시합니다."""
        # 게임 감지 시 창 숨기기 기능이 비활성화된 경우 게임 모드 플래그만 갱신
        hide_enabled = getattr(self.data_manager.global_settings, 'hide_on_game', True)

        # 현재 모니터링 중인 프로세스 중 ProcessMonitor가 실제 실행 중으로
        # 보유한 항목을 직접 확인합니다. Scheduler의 시각 상태도 이 캐시를
        # 0순위로 보지만, 여기서는 사이드바를 열 대상 process/pid까지 같은
        # 스냅샷에서 얻어야 하므로 active cache를 기준으로 삼습니다.
        running_process = None
        running_pid = None
        for p in self.data_manager.managed_processes:
            entry = self.process_monitor.active_monitored_processes.get(p.id)
            if entry is not None:
                running_process = p
                running_pid = entry.get('pid')
                break

        any_game_running = running_process is not None

        if any_game_running and not self._is_game_mode_active:
            # 게임이 실행되었고, 아직 게임 모드가 활성화되지 않았다면
            self._is_game_mode_active = True
            if hide_enabled:
                self._hide_main_window_to_tray("game_started")
                self._record_status_event("게임 실행 중: 창이 트레이로 숨겨졌습니다.", 3000)
            if hasattr(self, '_sidebar_controller') and running_process is not None:
                self._sidebar_controller.activate_for_game(
                    running_process,
                    pid=running_pid,
                    game_start_timestamp=None,
                )
                # 스크린샷 매니저 시작
                self._start_screenshot_manager()
                # 사이드바 생성 직후 RecordingManager의 현재 상태를 즉시 동기화
                # (앱 시작 시 연결 시도가 사이드바 생성보다 먼저 완료되는 경우
                #  상태 변경 신호가 버려지므로, 여기서 강제로 한 번 재전송)
                if hasattr(self, '_recording_manager'):
                    self._recording_state_sig.emit(self._recording_manager.get_state())
        elif not any_game_running and self._is_game_mode_active:
            # 모든 게임이 종료되었고, 게임 모드가 활성화되어 있었다면
            self._is_game_mode_active = False
            if hasattr(self, '_sidebar_controller'):
                self._sidebar_controller.deactivate()
            if hide_enabled:
                self.activate_and_show() # 창을 다시 표시
                self._record_status_event("모든 게임 종료: 창이 다시 표시되었습니다.", 3000)

    @staticmethod
    def _resource_monitoring_slot(now: datetime.datetime) -> tuple[int, int, int]:
        kst = now.astimezone(_RESOURCE_MONITORING_TIMEZONE)
        return kst.date().toordinal(), kst.hour, kst.minute // 30

    def _maybe_refresh_periodic_resources(self, now: datetime.datetime | None = None) -> None:
        """KST 정규 분에 도달한 회차만 처리하고 기동·절전 중 누락은 보충하지 않는다."""
        if self._shutting_down or getattr(self, "_beholder_restore_runtime_suspended", False):
            return
        coordinators = self._resource_reconcilers.values()
        for coordinator in coordinators:
            coordinator.expire_exit_windows()
        kst = (now or datetime.datetime.now(_RESOURCE_MONITORING_TIMEZONE)).astimezone(_RESOURCE_MONITORING_TIMEZONE)
        slot = self._resource_monitoring_slot(kst)
        if slot <= self._last_resource_monitoring_slot:
            return
        self._last_resource_monitoring_slot = slot
        # 10:47 복귀로 알게 된 10:30 회차 등은 실행하지 않는다.
        if kst.minute not in (0, 30):
            return
        for coordinator in coordinators:
            coordinator.request_periodic_refreshes()

    def run_scheduler_check(self):
        """스케줄러 검사를 실행하고 상태 변경이 있을 때만 카드 목록을 업데이트합니다."""
        start_time = time.time()

        # 스케줄러 검사 실행 (알림 발송 등)
        status_changed = self.scheduler.run_all_checks() # 게임 관련 스케줄 검사
        if hasattr(self, "_daily_checkin"):
            self._daily_checkin.maybe_run_periodic()
        self._maybe_refresh_periodic_resources()

        if status_changed:
            self.update_process_statuses_only()

        # 웹 버튼 상태는 별도 타이머(_refresh_web_button_states)로 주기적으로 체크하므로 여기서 호출하지 않음

        # 타이머 실행 시간 로깅 (100ms 이상 걸리면 경고)
        execution_time = (time.time() - start_time) * 1000
        if execution_time > 100:
            logger.warning(f"scheduler_timer 실행 시간 초과: {execution_time:.1f}ms")

    def populate_process_list_slot(self):
        """게임 표 새로고침 시그널에 연결된 슬롯입니다."""
        self.populate_process_list()

    def update_process_statuses_only(self):
        """표의 상태만 업데이트하여 실행 버튼 포커스를 유지합니다."""
        if not hasattr(self, "process_table"):
            return
        processes_by_id = {
            process.id: process
            for process in self.data_manager.managed_processes
        }
        if self.process_table.rowCount() != len(processes_by_id):
            self.populate_process_list()
            return

        now_dt = datetime.datetime.now()
        gs = self.data_manager.global_settings
        has_changes = False
        for row in range(self.process_table.rowCount()):
            name_item = self.process_table.item(row, self.COL_NAME)
            if name_item is None:
                self.populate_process_list()
                return
            process_id = name_item.data(Qt.ItemDataRole.UserRole)
            p = processes_by_id.get(process_id)
            if p is None:
                self.populate_process_list()
                return

            st_str = self.scheduler.determine_process_visual_status(p, now_dt, gs)
            status_item = self.process_table.item(row, self.COL_STATUS)
            if status_item is not None and status_item.text() != st_str:
                status_item.setText(st_str)
                self._apply_table_status(status_item, st_str)
                has_changes = True
            pid = self._get_active_pid(p.id)
            self._sync_default_volume_state(p, pid)

        self._refresh_progress_bars()
        if has_changes:
            self._record_status_event("프로세스 상태 업데이트됨.", 2000)

    def _create_centered_app_icon_cell(self, icon: QIcon) -> QLabel:
        """아이콘 전용 셀 안에 앱 아이콘을 중앙 정렬합니다."""
        icon_size = self._TABLE_ICON_LOGICAL_SIZE
        label = GameIconLabel(icon_size)
        label.setObjectName("gameAppIcon")
        label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        label.setContentsMargins(0, 0, 0, 0)
        label.setMinimumSize(icon_size, icon_size)
        label.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        if icon and not icon.isNull():
            label.setPixmap(icon.pixmap(QSize(icon_size, icon_size)))
        return label

    def _create_centered_resource_icon_label(self, icon_path: Optional[str], *, size: int = 18, pixmap_size: int = 16) -> QLabel:
        """진행률/자원 아이콘을 고정 공간 중앙에 배치하는 라벨을 생성합니다."""
        icon_label = QLabel()
        icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        icon_label.setContentsMargins(0, 0, 0, 0)
        icon_label.setFixedSize(size, size)
        if icon_path and os.path.exists(icon_path):
            icon_label.setPixmap(
                QPixmap(icon_path).scaled(
                    pixmap_size,
                    pixmap_size,
                    Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                )
            )
        return icon_label

    def _create_launch_button_cell(self, process: ManagedProcess) -> QWidget:
        """고정 높이 실행 버튼을 표 셀 정중앙에 배치합니다."""
        container = QWidget()
        layout = QHBoxLayout(container)
        layout.setContentsMargins(2, 0, 2, 0)
        button = QPushButton("실행", container)
        button.setProperty("hhRole", "primaryAction")
        button.setFixedHeight(self._TABLE_LAUNCH_BUTTON_HEIGHT)
        button.clicked.connect(functools.partial(self.handle_launch_button_in_row, process.id))
        if process.monitoring_path != process.launch_path and process.launch_path:
            button.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            button.customContextMenuRequested.connect(
                functools.partial(self._show_launch_context_menu, process.id, button)
            )
            current_pref = getattr(process, "preferred_launch_type", "shortcut")
            if current_pref == "auto":
                current_pref = "shortcut"
            pref_label = "바로가기 선호" if current_pref == "shortcut" else "프로세스 선호"
            button.setToolTip(f"좌클릭: 실행 / 우클릭: 기본 실행 방식 설정 (현재: {pref_label})")
        layout.addWidget(button, 1, Qt.AlignmentFlag.AlignVCenter)
        return container

    def populate_process_list(self):
        """관리 대상 프로세스를 기존 행·열 구조의 게임 표로 표시합니다."""
        self.process_table.setSortingEnabled(False)
        processes = sorted(
            self.data_manager.managed_processes,
            key=ManagedProcess.name_sort_key,
        )
        self.process_table.setRowCount(len(processes))
        now_dt = datetime.datetime.now()
        gs = self.data_manager.global_settings
        default_background, default_foreground = self._table_default_colors()

        for row, p in enumerate(processes):
            qi = get_qicon_for_file(
                p.monitoring_path,
                icon_size=self._TABLE_ICON_LOGICAL_SIZE,
                process_id=p.id,
            )
            icon_item = QTableWidgetItem()
            icon_item.setBackground(default_background)
            icon_item.setForeground(default_foreground)
            self.process_table.setItem(row, self.COL_ICON, icon_item)
            self.process_table.setCellWidget(row, self.COL_ICON, self._create_centered_app_icon_cell(qi))

            name_item = QTableWidgetItem(p.name)
            name_item.setData(Qt.ItemDataRole.UserRole, p.id)
            name_item.setBackground(default_background)
            name_item.setForeground(default_foreground)
            name_item.setTextAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
            self.process_table.setItem(row, self.COL_NAME, name_item)

            progress = calculate_process_progress(p, now_dt)
            progress_widget = self._create_progress_bar_widget(p, progress)
            self.process_table.setCellWidget(row, self.COL_LAST_PLAYED, progress_widget)

            self.process_table.setCellWidget(row, self.COL_LAUNCH_BTN, self._create_launch_button_cell(p))

            status = self.scheduler.determine_process_visual_status(p, now_dt, gs)
            status_item = QTableWidgetItem(status)
            status_item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            self._apply_table_status(status_item, status)
            self.process_table.setItem(row, self.COL_STATUS, status_item)

            pid = self._get_active_pid(p.id)
            self._sync_default_volume_state(p, pid)

        self.scheduler.invalidate_visual_status_snapshot()
        QTimer.singleShot(0, self._adjust_window_size_to_content)

    def show_table_context_menu(self, pos: QPoint) -> None:
        item = self.process_table.itemAt(pos)
        if item is None:
            return
        name_item = self.process_table.item(item.row(), self.COL_NAME)
        if name_item is None:
            return
        pid = name_item.data(Qt.ItemDataRole.UserRole)
        if not pid:
            return
        menu = QMenu(self)
        edit_act = QAction("편집", self)
        del_act = QAction("삭제", self)
        edit_act.triggered.connect(functools.partial(self.handle_edit_action_for_row, pid))
        del_act.triggered.connect(functools.partial(self.handle_delete_action_for_row, pid))
        menu.addActions([edit_act, del_act])
        menu.exec(self.process_table.viewport().mapToGlobal(pos))

    def handle_edit_action_for_row(self, pid:str): # 게임 수정
        """선택된 게임 프로세스의 정보를 수정하는 대화 상자를 엽니다."""
        p_edit = self.data_manager.get_process_by_id(pid) # ID로 프로세스 정보 가져오기
        if not p_edit: QMessageBox.warning(self, "오류", f"ID '{pid}' 프로세스 없음."); return

        dialog = ProcessDialog(self, existing_process=p_edit) # 프로세스 수정 대화 상자 생성
        if dialog.exec(): # 'OK' 클릭 시
            data = dialog.get_data() # 수정된 데이터 가져오기
            if data:
                name = data["name"].strip() or p_edit.name # 이름이 비었으면 기존 이름 사용
                # 업데이트된 프로세스 객체 생성 (원본 경로 보존)
                upd_p = ManagedProcess(id=p_edit.id, name=name, monitoring_path=data["monitoring_path"],
                                       launch_path=data["launch_path"], server_reset_time_str=data["server_reset_time_str"],
                                       user_cycle_hours=data["user_cycle_hours"], mandatory_times_str=data["mandatory_times_str"],
                                       is_mandatory_time_enabled=data["is_mandatory_time_enabled"],
                                       last_played_timestamp=p_edit.last_played_timestamp,  # 마지막 플레이 시간은 유지
                                       original_launch_path=getattr(p_edit, 'original_launch_path', data["launch_path"]),  # 원본 경로 보존
                                       preferred_launch_type=data.get("preferred_launch_type", "shortcut"),  # 실행 방식 선택
                                       launch_args_enabled=data.get("launch_args_enabled", False),
                                       launch_args=data.get("launch_args", ""),
                                       user_preset_id=data.get("user_preset_id"),  # 사용자 프리셋 ID
                                       stamina_tracking_enabled=data.get("stamina_tracking_enabled", False),  # 스태미나 추적
                                       hoyolab_game_id=data.get("hoyolab_game_id"),  # 호요랩 게임 ID
                                       stamina_current=getattr(p_edit, 'stamina_current', None),  # 기존 스태미나 정보 유지
                                       stamina_max=getattr(p_edit, 'stamina_max', None),
                                       stamina_updated_at=getattr(p_edit, 'stamina_updated_at', None),
                                       resource_tracking_enabled=data.get("resource_tracking_enabled", False),
                                       resource_provider=data.get("resource_provider"),
                                       resource_key=data.get("resource_key"),
                                       resource_label=data.get("resource_label"),
                                       resource_percent=getattr(p_edit, 'resource_percent', None) if data.get("resource_tracking_enabled", False) else None,
                                       resource_updated_at=getattr(p_edit, 'resource_updated_at', None) if data.get("resource_tracking_enabled", False) else None,
                                       resource_status=getattr(p_edit, 'resource_status', None) if data.get("resource_tracking_enabled", False) else None,
                                       resource_current=getattr(p_edit, 'resource_current', None),
                                       resource_max=getattr(p_edit, 'resource_max', None),
                                       resource_reserve_current=getattr(p_edit, 'resource_reserve_current', None),
                                       resource_reserve_max=getattr(p_edit, 'resource_reserve_max', None),
                                       default_volume=getattr(p_edit, 'default_volume', None))  # 기존 볼륨 설정 보존

                if self.data_manager.update_process(upd_p): # 프로세스 정보 업데이트
                    saved_process = self.data_manager.get_process_by_id(upd_p.id)
                    for coordinator in self._resource_reconcilers.values():
                        coordinator.handle_process_saved(p_edit, saved_process)
                    self.populate_process_list()
                    QTimer.singleShot(0, self._adjust_window_size_to_content)
                    self._record_status_event(f"'{upd_p.name}' 수정 완료.", 3000)
                else: QMessageBox.warning(self, "오류", "프로세스 수정 실패.")

    def handle_delete_action_for_row(self, pid:str): # 게임 삭제
        """선택된 게임 프로세스를 삭제합니다."""
        p_del = self.data_manager.get_process_by_id(pid) # ID로 프로세스 정보 가져오기
        if not p_del: QMessageBox.warning(self, "오류", f"ID '{pid}' 프로세스 없음."); return

        # 삭제 확인 대화 상자 표시
        reply = QMessageBox.question(self, "삭제 확인", f"'{p_del.name}' 삭제?",
                                     QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                     QMessageBox.StandardButton.No) # 기본 선택은 'No'
        if reply == QMessageBox.StandardButton.Yes: # 'Yes' 클릭 시
            if self.data_manager.remove_process(pid): # 프로세스 삭제
                for coordinator in self._resource_reconcilers.values():
                    coordinator.cancel_changed_targets()
                self.populate_process_list()
                QTimer.singleShot(0, self._adjust_window_size_to_content)
                self._record_status_event(f"'{p_del.name}' 삭제 완료.", 3000)
            else: QMessageBox.warning(self, "오류", "프로세스 삭제 실패.")

    def _launch_args_for_process(self, process: ManagedProcess, launch_mode: str, launch_target: str | None) -> str | None:
        """직접 실행 대상에만 저장된 추가 인자를 적용합니다."""
        return resolve_launch_args(process, launch_mode, launch_target)

    def _resolve_process_launch_target(self, process: ManagedProcess, mode: str | None = None):
        mode = resolve_launch_mode(process, mode)
        if mode != "launcher":
            return resolve_launch_target(process, mode)
        preset = self.preset_manager.get_preset_by_id(process.user_preset_id) if process.user_preset_id else None
        patterns = preset_launcher_patterns(preset)
        existing = tuple(item for item in launcher_candidates(process, patterns) if os.path.exists(item))
        return resolve_launch_target(process, mode, launcher_patterns=patterns, existing_paths=existing)

    def handle_launch_button_in_row(self, pid:str): # 게임 실행
        """선택된 게임 프로세스를 실행합니다."""
        p_launch = self.data_manager.get_process_by_id(pid) # ID로 프로세스 정보 가져오기
        if not p_launch: QMessageBox.warning(self, "오류", f"ID '{pid}' 프로세스 없음."); return

        launch_target, launch_type = self._resolve_process_launch_target(p_launch)

        if not launch_target: QMessageBox.warning(self, "오류", f"'{p_launch.name}' 실행 경로 없음."); return

        launch_args = self._launch_args_for_process(p_launch, launch_type, launch_target)

        if self.launcher.launch_process(launch_target, args=launch_args, managed_process_id=pid, launch_mode=launch_type): # 프로세스 실행 시도
            self._record_status_event(f"'{p_launch.name}' 실행 시도.", 3000)
            # 실행 성공 시 즉시 상태 업데이트
            self.update_process_statuses_only()
        else: # 실행 실패 시
            self._record_status_event(self.launcher.last_error or f"'{p_launch.name}' 실행 실패.", 5000)

    def _launch_with_specific_path(self, pid: str, use_shortcut: bool):
        """특정 경로로 프로세스 실행 (우클릭 메뉴용)"""
        p_launch = self.data_manager.get_process_by_id(pid)
        if not p_launch: return

        launch_mode = "shortcut" if use_shortcut else "direct"
        launch_target, launch_mode = self._resolve_process_launch_target(p_launch, launch_mode)
        if not launch_target:
            QMessageBox.warning(self, "오류", f"해당 경로가 없습니다.")
            return

        launch_mode = "shortcut" if use_shortcut else "direct"
        launch_args = self._launch_args_for_process(p_launch, launch_mode, launch_target)

        if self.launcher.launch_process(launch_target, args=launch_args, managed_process_id=pid, launch_mode=launch_mode):
            path_type = "바로가기" if use_shortcut else "직접 실행"
            self._record_status_event(f"'{p_launch.name}' {path_type}으로 실행 시도.", 3000)
            self.update_process_statuses_only()
        else:
            self._record_status_event(self.launcher.last_error or f"'{p_launch.name}' 실행 실패.", 5000)

    def _set_launch_preference(self, pid: str, preference: str):
        """기본 실행 방식을 영구 저장"""
        p = self.data_manager.get_process_by_id(pid)
        if not p or preference not in ("shortcut", "direct"):
            return

        current_pref = getattr(p, "preferred_launch_type", "shortcut") or "shortcut"
        if current_pref == "auto":
            current_pref = "shortcut"

        if current_pref == preference:
            self._record_status_event(f"이미 '{('바로가기' if preference == 'shortcut' else '프로세스')}' 선호로 설정되어 있습니다.", 3000)
            return

        updated_data = p.to_dict() if hasattr(p, "to_dict") else p.__dict__.copy()
        updated_data["preferred_launch_type"] = preference
        updated_process = ManagedProcess(**updated_data)

        if self.data_manager.update_process(updated_process):
            self.populate_process_list()
            self._record_status_event(
                f"기본 실행 방식이 '{('바로가기 선호' if preference == 'shortcut' else '프로세스 선호')}'로 저장되었습니다.",
                4000
            )
        else:
            QMessageBox.warning(self, "저장 실패", "기본 실행 방식을 저장하지 못했습니다.")

    def _show_launch_context_menu(self, pid: str, button: QPushButton, pos):
        """실행 버튼 우클릭 시 컨텍스트 메뉴 표시"""
        from PySide6.QtWidgets import QMenu

        p = self.data_manager.get_process_by_id(pid)
        if not p: return

        current_pref = getattr(p, "preferred_launch_type", "shortcut") or "shortcut"
        if current_pref == "auto":
            current_pref = "shortcut"

        menu = QMenu(button)

        shortcut_action = menu.addAction("바로가기 선호 (기본 실행)")
        shortcut_action.setCheckable(True)
        shortcut_action.setChecked(current_pref == "shortcut")
        shortcut_action.triggered.connect(
            functools.partial(self._set_launch_preference, pid, "shortcut")
        )
        if not p.launch_path:
            shortcut_action.setEnabled(False)

        direct_action = menu.addAction("프로세스 선호 (직접 실행)")
        direct_action.setCheckable(True)
        direct_action.setChecked(current_pref == "direct")
        direct_action.triggered.connect(
            functools.partial(self._set_launch_preference, pid, "direct")
        )
        if not p.monitoring_path:
            direct_action.setEnabled(False)

        menu.exec(button.mapToGlobal(pos))

    def open_add_process_dialog(self): # "새 게임 추가" 버튼에 연결
        """새 게임 프로세스를 추가하는 대화 상자를 엽니다."""
        dialog = ProcessDialog(self) # 새 프로세스 추가 대화 상자 생성
        if dialog.exec(): # 'OK' 클릭 시
            data = dialog.get_data() # 입력 데이터 가져오기
            if data:
                name = data["name"].strip()
                # 이름이 비어있고 모니터링 경로가 있으면 파일명으로 자동 생성
                if not name and data["monitoring_path"]:
                    name = os.path.splitext(os.path.basename(data["monitoring_path"]))[0] or "새 프로세스"
                # 새 프로세스 객체 생성 (원본 경로 보존)
                new_p = ManagedProcess(name=name, monitoring_path=data["monitoring_path"],
                                       launch_path=data["launch_path"], server_reset_time_str=data["server_reset_time_str"],
                                       user_cycle_hours=data["user_cycle_hours"], mandatory_times_str=data["mandatory_times_str"],
                                       is_mandatory_time_enabled=data["is_mandatory_time_enabled"],
                                       original_launch_path=data["launch_path"],  # 원본 경로 보존
                                       preferred_launch_type=data.get("preferred_launch_type", "shortcut"),  # 실행 방식 선택
                                       launch_args_enabled=data.get("launch_args_enabled", False),
                                       launch_args=data.get("launch_args", ""),
                                       user_preset_id=data.get("user_preset_id"),  # 사용자 프리셋 ID
                                       stamina_tracking_enabled=data.get("stamina_tracking_enabled", False),  # 스태미나 추적
                                       hoyolab_game_id=data.get("hoyolab_game_id"),  # 호요랩 게임 ID
                                       resource_tracking_enabled=data.get("resource_tracking_enabled", False),
                                       resource_provider=data.get("resource_provider"),
                                       resource_key=data.get("resource_key"),
                                       resource_label=data.get("resource_label"))
                saved_process = self.data_manager.add_process(new_p)
                if saved_process is not None:
                    for coordinator in self._resource_reconcilers.values():
                        coordinator.handle_process_saved(None, saved_process)
                    self.populate_process_list()
                    QTimer.singleShot(0, self._adjust_window_size_to_content)
                    self._record_status_event(f"'{saved_process.name}' 추가 완료.", 3000)
                else:
                    QMessageBox.warning(self, "오류", "프로세스 추가 실패.")

    # --- 웹 바로 가기 버튼 관련 메소드들 ---
    def _clear_layout(self, layout: QHBoxLayout):
        """주어진 QHBoxLayout의 모든 위젯을 제거하고 삭제합니다."""
        if layout is not None:
            while layout.count(): # 레이아웃에 아이템이 있는 동안 반복
                item = layout.takeAt(0) # 첫 번째 아이템 가져오기 (제거됨)
                if item is None:
                    continue
                widget = item.widget() # 아이템에서 위젯 가져오기
                if widget is not None:
                    widget.deleteLater() # 위젯 나중에 삭제 (메모리 누수 방지)

    def _determine_web_button_state(self, shortcut: WebShortcut, current_dt: datetime.datetime) -> str:
        """웹 바로가기 버튼의 현재 상태 (RED, GREEN, DEFAULT)를 결정합니다."""
        if not shortcut.refresh_time_str: return "DEFAULT" # 초기화 시간 없으면 기본 상태

        try:
            # 문자열 형식의 초기화 시간을 datetime.time 객체로 변환
            rt_hour, rt_minute = map(int, shortcut.refresh_time_str.split(':'))
            refresh_time_today_obj = datetime.time(rt_hour, rt_minute)
        except (ValueError, TypeError): # 변환 실패 시 기본 상태
            return "DEFAULT"

        # 오늘의 초기화 이벤트 시각
        todays_refresh_event_dt = datetime.datetime.combine(current_dt.date(), refresh_time_today_obj)
        # 마지막 초기화 타임스탬프 (없으면 None)
        last_reset_dt = datetime.datetime.fromtimestamp(shortcut.last_reset_timestamp) if shortcut.last_reset_timestamp else None

        if current_dt >= todays_refresh_event_dt: # 현재 시각이 오늘의 초기화 시각 이후인 경우
            # 마지막 초기화가 없거나, 오늘의 초기화 시각 이전이면 RED (리셋 필요)
            # 그렇지 않으면 GREEN (오늘 리셋 완료)
            return "RED" if last_reset_dt is None or last_reset_dt < todays_refresh_event_dt else "GREEN"
        else: # 현재 시각이 오늘의 초기화 시각 이전인 경우
            if last_reset_dt is None: return "DEFAULT" # 마지막 초기화 기록 없으면 기본
            # 어제의 초기화 이벤트 시각
            yesterdays_refresh_event_dt = datetime.datetime.combine(current_dt.date() - datetime.timedelta(days=1), refresh_time_today_obj)
            # 마지막 초기화가 어제의 초기화 시각 이후면 GREEN (어제 리셋 완료)
            # 그렇지 않으면 DEFAULT (어제 리셋 안 함 또는 해당 없음)
            return "GREEN" if last_reset_dt >= yesterdays_refresh_event_dt else "DEFAULT"

    def _apply_button_style(self, button: QPushButton, state: str):
        """웹 바로가기 상태를 공통 테마의 semantic 속성으로 적용합니다."""
        semantic = {"RED": "danger", "GREEN": "success"}.get(state, "default")
        button.setProperty("hhState", semantic)
        button.style().unpolish(button)
        button.style().polish(button)

    def _refresh_web_button_states(self):
        """동적으로 생성된 모든 웹 바로가기 버튼의 상태를 새로고침합니다."""
        # print(f"[{datetime.datetime.now().strftime('%H:%M:%S')}] 웹 버튼 상태 새로고침") # 디버그용 로그
        current_dt = datetime.datetime.now()
        for i in range(self.dynamic_web_buttons_layout.count()): # 레이아웃 내 모든 위젯에 대해 반복
            item = self.dynamic_web_buttons_layout.itemAt(i)
            if item is None:
                continue
            widget = item.widget()
            if isinstance(widget, QPushButton): # 위젯이 QPushButton인 경우
                button = widget
                shortcut_id = button.property("shortcut_id") # 버튼 속성에서 바로가기 ID 가져오기
                if shortcut_id:
                    shortcut = self.data_manager.get_web_shortcut_by_id(shortcut_id) # ID로 바로가기 정보 가져오기
                    if shortcut:
                        state = self._determine_web_button_state(shortcut, current_dt) # 상태 결정
                        self._apply_button_style(button, state) # 스타일 적용

    def _refresh_status_columns(self):
        """게임 카드의 상태 칩만 새로고침합니다."""
        start_time = time.time()
        self.update_process_statuses_only()

        # 타이머 실행 시간 로깅 (100ms 이상 걸리면 경고)
        execution_time = (time.time() - start_time) * 1000
        if execution_time > 100:
            logger.warning(f"_refresh_status_columns 실행 시간 초과: {execution_time:.1f}ms")

    def _refresh_status_columns_immediate(self):
        """상태 컬럼을 즉시 새로고침합니다 (중요한 시각 변경 시 호출)."""
        self._refresh_status_columns()

    def refresh_presets_and_ui(self):
        """프리셋 매니저를 다시 로드하고 UI를 새로고침합니다 (프리셋 편집 후 호출)."""
        # 프리셋 매니저 새로고침
        self.preset_manager.reload()

        # 프로세스 목록 새로고침 (아이콘 변경사항 반영)
        self.populate_process_list()

    def _load_and_display_web_buttons(self):
        """저장된 웹 바로가기 정보를 불러와 동적 버튼으로 UI에 표시합니다."""
        self._clear_layout(self.dynamic_web_buttons_layout) # 기존 버튼들 모두 제거
        shortcuts = self.data_manager.web_shortcuts # 모든 웹 바로가기 정보 가져오기
        current_dt = datetime.datetime.now()

        for sc_data in shortcuts: # 각 바로가기에 대해 버튼 생성
            button = QPushButton(sc_data.name) # 버튼 텍스트는 바로가기 이름
            # 버튼 크기를 텍스트에 맞게 최적화
            button.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
            # 버튼 클릭 시 _handle_web_button_clicked 메소드 호출 (ID와 URL 전달)
            button.clicked.connect(functools.partial(self._handle_web_button_clicked, sc_data.id, sc_data.url))
            button.setProperty("shortcut_id", sc_data.id) # 버튼에 바로가기 ID 저장 (나중에 참조용)
            button.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu) # 컨텍스트 메뉴 사용 설정
            # 컨텍스트 메뉴 요청 시 _show_web_button_context_menu 메소드 호출 (버튼 객체 전달)
            button.customContextMenuRequested.connect(functools.partial(self._show_web_button_context_menu, button))

            state = self._determine_web_button_state(sc_data, current_dt) # 버튼 초기 상태 결정
            self._apply_button_style(button, state) # 스타일 적용
            self.dynamic_web_buttons_layout.addWidget(button) # 레이아웃에 버튼 추가

        # 웹 버튼 로드 완료 후 창 너비 조절
        self._adjust_window_size_to_content()
        QTimer.singleShot(0, self._adjust_window_size_to_content)

    def _handle_web_button_clicked(self, shortcut_id: str, url: str):
        """웹 바로가기 버튼 클릭 시 호출됩니다. URL을 열고, 필요한 경우 상태를 업데이트합니다."""
        shortcut = self.data_manager.get_web_shortcut_by_id(shortcut_id) # 바로가기 정보 가져오기
        if not shortcut: # 바로가기 정보 없으면 경고 후 URL 열기 시도
            QMessageBox.warning(self, "오류", "해당 웹 바로 가기 정보를 찾을 수 없습니다.")
            self.open_webpage(url) # URL 열기 시도
            return

        self.open_webpage(url) # URL 열기

        # 초기화 시간이 설정된 바로가기인 경우, 마지막 초기화 타임스탬프 업데이트
        if shortcut.refresh_time_str:
            if hasattr(self.data_manager, "mark_web_shortcut_opened"):
                saved = self.data_manager.mark_web_shortcut_opened(shortcut.id)
            else:
                shortcut.last_reset_timestamp = datetime.datetime.now().timestamp() # 현재 시각으로 업데이트
                saved = self.data_manager.update_web_shortcut(shortcut) # legacy 데이터 매니저 폴백
            if saved:
                self._refresh_web_button_states() # 버튼 상태 즉시 새로고침

    def _open_add_web_shortcut_dialog(self):
        """새 웹 바로가기를 추가하는 대화 상자를 엽니다."""
        dialog = WebShortcutDialog(self) # 웹 바로가기 추가/편집 대화 상자 생성
        if dialog.exec(): # 'OK' 클릭 시
            data = dialog.get_data() # 입력 데이터 가져오기
            if data:
                # 새 웹 바로가기 객체 생성
                new_shortcut = WebShortcut(name=data["name"], url=data["url"],
                                           refresh_time_str=data.get("refresh_time_str")) # refresh_time_str은 선택 사항
                if self.data_manager.add_web_shortcut(new_shortcut): # 데이터 매니저에 추가
                    self._load_and_display_web_buttons() # 버튼 목록 새로고침
                    self._adjust_window_size_to_content()
                    self._record_status_event(f"웹 바로 가기 '{new_shortcut.name}' 추가됨.", 3000)
                else:
                    QMessageBox.warning(self, "추가 실패", "웹 바로 가기 추가에 실패했습니다.")

    def _show_web_button_context_menu(self, button: QPushButton, position):
        """웹 바로가기 버튼의 컨텍스트 메뉴 (편집, 삭제)를 표시합니다."""
        shortcut_id = button.property("shortcut_id") # 버튼에서 바로가기 ID 가져오기
        if not shortcut_id: return

        menu = QMenu(self) # 컨텍스트 메뉴 생성
        edit_action = QAction("편집", self) # 편집 액션
        delete_action = QAction("삭제", self) # 삭제 액션

        # 액션 트리거 시 해당 메소드 호출 (바로가기 ID 전달)
        edit_action.triggered.connect(functools.partial(self._edit_web_shortcut, shortcut_id))
        delete_action.triggered.connect(functools.partial(self._delete_web_shortcut, shortcut_id))

        menu.addActions([edit_action, delete_action]) # 메뉴에 액션 추가
        menu.exec(button.mapToGlobal(position)) # 컨텍스트 메뉴 표시 (버튼 기준 전역 좌표)

    def _edit_web_shortcut(self, shortcut_id: str):
        """선택된 웹 바로가기를 편집하는 대화 상자를 엽니다."""
        shortcut_to_edit = self.data_manager.get_web_shortcut_by_id(shortcut_id) # 편집할 바로가기 정보 가져오기
        if not shortcut_to_edit:
            QMessageBox.warning(self, "오류", "편집할 웹 바로 가기를 찾을 수 없습니다.")
            return

        # 기존 데이터로 채워진 웹 바로가기 편집 대화 상자 생성
        dialog = WebShortcutDialog(self, shortcut_data=shortcut_to_edit.to_dict())
        if dialog.exec(): # 'OK' 클릭 시
            data = dialog.get_data() # 수정된 데이터 가져오기
            if data:
                # 업데이트된 웹 바로가기 객체 생성 (ID와 마지막 초기화 시간은 유지 또는 조건부 업데이트)
                updated_shortcut = WebShortcut(id=shortcut_id, name=data["name"], url=data["url"],
                                               refresh_time_str=data.get("refresh_time_str"),
                                               last_reset_timestamp=shortcut_to_edit.last_reset_timestamp)
                # 초기화 시간이 제거되면 마지막 초기화 타임스탬프도 제거
                if not updated_shortcut.refresh_time_str:
                    updated_shortcut.last_reset_timestamp = None

                if self.data_manager.update_web_shortcut(updated_shortcut): # 데이터 매니저 통해 정보 업데이트
                    self._load_and_display_web_buttons() # 버튼 목록 새로고침
                    self._adjust_window_size_to_content()
                    self._record_status_event(f"웹 바로 가기 '{updated_shortcut.name}' 수정됨.", 3000)
                else:
                    QMessageBox.warning(self, "수정 실패", "웹 바로 가기 수정에 실패했습니다.")

    def _delete_web_shortcut(self, shortcut_id: str):
        """선택된 웹 바로가기를 삭제합니다."""
        shortcut_to_delete = self.data_manager.get_web_shortcut_by_id(shortcut_id) # 삭제할 바로가기 정보 가져오기
        if not shortcut_to_delete:
            QMessageBox.warning(self, "오류", "삭제할 웹 바로 가기를 찾을 수 없습니다.")
            return

        # 삭제 확인 대화 상자 표시
        reply = QMessageBox.question(self, "삭제 확인",
                                     f"웹 바로 가기 '{shortcut_to_delete.name}'을(를) 정말 삭제하시겠습니까?",
                                     QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                                     QMessageBox.StandardButton.No) # 기본 선택은 'No'
        if reply == QMessageBox.StandardButton.Yes: # 'Yes' 클릭 시
            if self.data_manager.remove_web_shortcut(shortcut_id): # 데이터 매니저 통해 삭제
                self._load_and_display_web_buttons() # 버튼 목록 새로고침
                self._adjust_window_size_to_content()
                self._record_status_event(f"웹 바로 가기 '{shortcut_to_delete.name}' 삭제됨.", 3000)
            else:
                QMessageBox.warning(self, "삭제 실패", "웹 바로 가기 삭제에 실패했습니다.")

    def _position_on_cursor_screen_bottom_right(self) -> None:
        """창을 열 때 커서가 있는 모니터를 선택합니다."""
        screen = QApplication.screenAt(QCursor.pos()) or QApplication.primaryScreen()
        self._position_window_in_work_area(screen, placement="bottom_right")

    def _position_window_in_work_area(
        self, screen=None, *, placement: Literal["bottom_right", "snap", "contain"] = "contain",
    ) -> None:
        """표시는 우하단, 이동은 근접 스냅, 갱신은 영역 밖 부분만 보정합니다."""
        if not self.isVisible() or self.isMinimized():
            return
        try:
            screen = screen or self.screen() or QApplication.primaryScreen()
            if screen is None:
                return
            origin = screen.geometry().topLeft()
            if position_windows_window_in_work_area(int(self.winId()), (origin.x(), origin.y()), placement=placement):
                return
            available = screen.availableGeometry()
            frame = self.frameGeometry()
            placed = place_window_rect_in_work_area(
                (frame.left(), frame.top(), frame.right() + 1, frame.bottom() + 1),
                (available.left(), available.top(), available.right() + 1, available.bottom() + 1),
                placement=placement,
            )
            target = QPoint(placed[0], placed[1])
            if frame.topLeft() != target:
                # QWidget.move의 창 좌표는 프레임을 포함한다.
                self.move(target)
        except Exception:
            logger.debug("메인 창 작업 영역 배치 실패: 의도=%s", placement, exc_info=True)

    def closeEvent(self, event: QEvent):
        """창 닫기 이벤트를 처리합니다. 트레이 관리자가 있으면 트레이로 숨깁니다."""
        if hasattr(self, 'tray_manager') and self.tray_manager:
            self.tray_manager.handle_window_close_event(event) # 트레이 관리자에게 이벤트 처리 위임
        else: # 트레이 관리자 없으면 기본 동작 (숨기기)
            event.ignore()
            self._hide_main_window_to_tray("window_close_no_tray")

    def initiate_quit_sequence(self):
        """애플리케이션 종료 절차를 시작합니다 (타이머 중지, 아이콘 숨기기, 리소스 정리 등)."""
        if self._shutting_down:
            return
        self._shutting_down = True
        deadline = time.monotonic() + _GUI_CLEANUP_DEADLINE_SECONDS

        def remaining_ms() -> int:
            return max(0, int((deadline - time.monotonic()) * 1000))

        heartbeat_prepared = self._timer_registry.is_enabled("heartbeat") and not self._beholder_restore_runtime_suspended
        self._timer_registry.shutdown()
        self._lifecycle_shutdown_event.set()
        # 소녀전선2 캡처 프록시를 끄고 변경한 시스템 프록시 설정을 원래대로 되돌린다.
        gfl2_runtime = getattr(self, "_gfl2_runtime", None)
        if gfl2_runtime is not None:
            try:
                gfl2_runtime.shutdown()
            except Exception:
                logger.debug("소녀전선2 런타임 종료 중 예외", exc_info=True)
        self._stop_media_center(remaining_ms())
        app_instance = QApplication.instance()
        if app_instance is not None and sys.platform == "win32":
            try:
                app_instance.removeNativeEventFilter(self._power_event_filter)
            except RuntimeError:
                pass
        try:
            if heartbeat_prepared:
                self._background_transport.post_json(
                    "/api/beholder/runtime/heartbeat",
                    {
                        "app_instance_id": self._app_instance_id,
                        "runtime_kind": "pyside6",
                        "shutdown": True,
                    },
                    timeout=max(0.05, min(1.0, remaining_ms() / 1000.0)),
                )
        except Exception:
            logger.debug("종료 heartbeat 전송 실패", exc_info=True)

        # 2. 트레이 아이콘 숨기기
        if hasattr(self, 'tray_manager') and self.tray_manager:
            self.tray_manager.hide_tray_icon()

        # 3. 인스턴스 매니저 리소스 정리 (단일 인스턴스 실행 관련)
        if self._instance_manager and hasattr(self._instance_manager, 'cleanup'):
            self._instance_manager.cleanup()

        # 3-1. 볼륨 패널 정리 (대기 중인 볼륨 저장 타이머 플러시)
        if hasattr(self, '_volume_panel') and self._volume_panel:
            self._volume_panel.cleanup(remaining_ms())

        # 3-2. 사이드바 컨트롤러 정리
        if hasattr(self, '_sidebar_controller'):
            self._sidebar_controller.cleanup(remaining_ms())

        # 3-2. 녹화 매니저 종료
        if hasattr(self, '_recording_manager'):
            self._recording_manager.shutdown()

        for coordinator in getattr(self, "_resource_reconcilers", {}).values():
            coordinator.shutdown(remaining_ms())
        if hasattr(self, '_daily_checkin'):
            self._daily_checkin.shutdown(remaining_ms())
        drained = self._work_coordinator.shutdown(
            deadline_seconds=remaining_ms() / 1000.0
        )
        if not drained:
            logger.warning("GUI background work가 종료 기한 뒤에도 drain 중입니다.")

        # 3-3. Game Bar 설정 복원
        self._restore_gamebar_setting()

        # 정리가 끝난 명시적 앱 종료는 창 닫기의 트레이 숨김 정책이
        # 거부할 수 있는 quit 요청과 구분한다. GUI 루프가 반환되어야
        # entrypoint의 기존 API child 종료 절차가 실행된다.
        app_instance = QApplication.instance()
        if app_instance:
            logger.info("GUI cleanup completed; exiting application event loop")
            app_instance.exit(0)

    def _cell_content_width(self, row: int, column: int) -> int:
        if column == self.COL_ICON:
            return self._TABLE_ICON_LOGICAL_SIZE + self._TABLE_ICON_COLUMN_PADDING
        widget = self.process_table.cellWidget(row, column)
        widget_width = widget.sizeHint().width() if widget is not None else 0
        item = self.process_table.item(row, column)
        item_width = 0
        if item is not None:
            item_width = self.process_table.fontMetrics().horizontalAdvance(f"  {item.text()}  ")
        return max(widget_width, item_width)

    def _resize_table_to_contents(self, target_width: Optional[int] = None) -> QSize:
        """모든 행을 표시하고 선택 폭의 여유는 진행률 열에만 배분합니다."""
        table = self.process_table
        self._configure_table_header()
        table.setMinimumSize(0, 0)
        table.setMaximumSize(self._QWIDGETSIZE_MAX, self._QWIDGETSIZE_MAX)
        for row in range(table.rowCount()):
            table.setRowHeight(row, self._TABLE_ROW_HEIGHT)

        spacing = 4
        for column in range(table.columnCount()):
            width = max(
                (self._cell_content_width(row, column) for row in range(table.rowCount())),
                default=0,
            )
            if column == self.COL_ICON:
                table.setColumnWidth(column, width)
            else:
                table.setColumnWidth(column, width + spacing)

        frame = table.frameWidth() * 2
        natural_width = frame + sum(table.columnWidth(column) for column in range(table.columnCount()))
        width = max(natural_width, target_width or 0)
        if width > natural_width:
            table.setColumnWidth(
                self.COL_LAST_PLAYED,
                table.columnWidth(self.COL_LAST_PLAYED) + width - natural_width,
            )
        if table.rowCount():
            height = frame + sum(table.rowHeight(row) for row in range(table.rowCount()))
        else:
            height = frame + self._TABLE_ROW_HEIGHT
        target = QSize(max(1, width), max(1, height))
        table.setFixedSize(target)
        table.updateGeometry()
        return target

    def _adjust_window_size_to_content(self):
        """상단·표·상태 표시 폭을 통일한 뒤 전체 콘텐츠에 창을 정확히 맞춥니다."""
        self.setMinimumSize(0, 0)
        self.setMaximumSize(self._QWIDGETSIZE_MAX, self._QWIDGETSIZE_MAX)
        central = self.centralWidget()
        if central is None or central.layout() is None:
            return

        for widget in (self.top_button_area, self.readiness_strip):
            widget.setMinimumWidth(0)
            widget.setMaximumWidth(self._QWIDGETSIZE_MAX)
            if widget.layout() is not None:
                widget.layout().invalidate()
                widget.layout().activate()

        natural_table = self._resize_table_to_contents()
        margins = central.layout().contentsMargins()
        horizontal_margins = margins.left() + margins.right()
        menu_width = max(0, self.menuBar().sizeHint().width() - horizontal_margins)
        minimum_content_width = max(1, self._MIN_WINDOW_WIDTH - horizontal_margins)
        shared_width = max(
            natural_table.width(),
            self.top_button_area.sizeHint().width(),
            self.readiness_strip.sizeHint().width(),
            menu_width,
            minimum_content_width,
        )
        self.top_button_area.setFixedWidth(shared_width)
        self.readiness_strip.setFixedWidth(shared_width)
        self._resize_table_to_contents(shared_width)

        central.layout().invalidate()
        central.layout().activate()
        target = self.sizeHint().expandedTo(QSize(self._MIN_WINDOW_WIDTH, self._MIN_WINDOW_HEIGHT))
        self.setFixedSize(target)
        self.updateGeometry()
        self.update()
        if self._pending_bottom_right_placement and self.isVisible():
            self._pending_bottom_right_placement = False
            QTimer.singleShot(0, self._position_on_cursor_screen_bottom_right)
        else:
            QTimer.singleShot(0, self._position_window_in_work_area)

    # ───────── 볼륨 패널 ─────────

    def _on_media_options_changed(self, options: MediaOptions) -> bool:
        if self._shutting_down or self._beholder_restore_runtime_suspended or self._media_center is None:
            return False
        current = self.data_manager.global_settings
        if options.auto_bgm != current.media_auto_bgm:
            updated = GlobalSettings.from_dict(current.to_dict())
            updated.media_auto_bgm = options.auto_bgm
            saved = self.data_manager.save_global_settings(updated, actor="media_bgm_toggle")
            if not saved or self.data_manager.global_settings.media_auto_bgm != options.auto_bgm:
                logger.warning("BGM 자동 재생 설정을 저장하지 못했습니다.")
                return False
        return self.configure_media_center(options)

    def configure_media_center(self, options: MediaOptions | None) -> bool:
        """미디어 기능을 시작하거나 현재 실행에 옵션을 적용한다."""
        if self._shutting_down or self._beholder_restore_runtime_suspended:
            return False
        # 먼저 사용자가 고른 옵션을 이후 초기화의 기본값으로 덮지 않는다.
        self._media_startup_pending = False
        if options is None:
            return self._stop_media_center()
        if not is_windows():
            logger.warning("미디어 센터는 Windows 사용자 세션에서만 사용할 수 있습니다.")
            return False
        if self._media_center is None:
            runtime = MediaCenterRuntime(
                on_change=lambda snapshot: self._media_center_sig.emit((runtime, snapshot)))
            self._media_center = runtime
            self._publish_media_targets()
            if not runtime.start(options):
                logger.warning("미디어 센터 시작 실패: %s", runtime.snapshot.error)
                self._media_center = None
                self._media_center_snapshot = runtime.snapshot
                self._sidebar_controller.dispatch_media_state(self.media_center_state())
                return False
        else:
            if not self._media_center.configure(options):
                logger.warning("종료 또는 정리 중인 미디어 센터의 설정은 변경할 수 없습니다.")
                return False
        # 이전 단독 writer의 준비 지연 재시도가 자동 정책을 뒤늦게 덮지 못하게 한다.
        for process in self.data_manager.managed_processes:
            self._mute_retry_tokens[process.id] = self._mute_retry_tokens.get(process.id, 0) + 1
            self._volume_retry_tokens[process.id] = self._volume_retry_tokens.get(process.id, 0) + 1
        return True

    def request_media_command(self, action: str, session_id: str | None = None, *, value=None) -> bool:
        if self._shutting_down or self._beholder_restore_runtime_suspended:
            return False
        runtime = self._media_center
        return bool(runtime is not None and runtime.request(action, session_id, value=value))

    def media_center_state(self) -> MediaCenterSnapshot | None:
        """사이드바에 최신 저장 선택과 미디어 관측을 함께 전달한다."""
        snapshot = self._media_center_snapshot
        if snapshot is None:
            return None
        auto_bgm = self.data_manager.global_settings.media_auto_bgm
        if snapshot.options.auto_bgm == auto_bgm:
            return snapshot
        return replace(snapshot, options=replace(snapshot.options, auto_bgm=auto_bgm))

    @Slot(object)
    def _on_media_center_snapshot(self, event) -> None:
        if self._shutting_down or self._beholder_restore_runtime_suspended or self._media_center is None:
            return
        owner, snapshot = event
        if owner is not self._media_center:
            return
        if snapshot.audio_released:
            self._release_media_center(snapshot)
            for process in self.data_manager.managed_processes:
                self._sync_default_volume_state(process, self._get_active_pid(process.id))
            return
        self._media_center_snapshot = snapshot
        self._sidebar_controller.dispatch_media_state(self.media_center_state())

    def _publish_media_targets(self, changed_process: ManagedProcess | None = None, *,
                               apply_volume: bool = False) -> None:
        runtime = getattr(self, "_media_center", None)
        if runtime is None:
            return
        active = self.process_monitor.active_monitored_processes
        targets = []
        volume_change = None
        for process in self.data_manager.managed_processes:
            if changed_process is not None and changed_process.id == process.id:
                process = changed_process
            entry = active.get(process.id)
            if entry is None:
                continue
            target = GameAudioTarget(
                process.id, int(entry["pid"]), float(entry["start_time_approx"]),
                str(entry.get("exe") or process.monitoring_path),
                bool(process.default_muted), process.default_volume,
            )
            targets.append(target)
            if apply_volume and process is changed_process:
                volume_change = target
        if volume_change is None:
            runtime.update_targets(tuple(targets))
        else:
            runtime.update_targets(tuple(targets), volume_change=volume_change)

    def _media_game_audio_state(self, process_id: str):
        active = self._media_center is not None
        snapshot = self._media_center_snapshot
        observation = next((item for item in getattr(snapshot, "game_audio", ())
                            if item.target.process_id == process_id), None)
        return active, observation

    def _on_game_audio_preferences_changed(self, process: ManagedProcess, *,
                                           apply_volume: bool = False) -> bool:
        if self._media_center is None or self._media_center.snapshot.audio_released:
            return False
        self._publish_media_targets(process, apply_volume=apply_volume)
        return True

    def _stop_media_center(self, deadline_ms: int = 2000) -> bool:
        runtime = getattr(self, "_media_center", None)
        if runtime is None:
            return True
        stopped = runtime.stop(timeout_seconds=max(0, deadline_ms) / 1000.0)
        if stopped:
            self._release_media_center()
        else:
            logger.warning("미디어 센터 종료 또는 사용자 음소거 복원이 완료되지 않았습니다.")
        return stopped

    def _release_media_center(self, snapshot: MediaCenterSnapshot | None = None) -> None:
        """정리 완료 후 기존 음량 처리에 소유권을 돌려준다."""
        self._media_center = None
        self._media_center_snapshot = snapshot
        self._volume_applied_pids.clear()
        self._sidebar_controller.dispatch_media_state(self.media_center_state())

    def _toggle_volume_panel(self):
        """볼륨 팝오버 패널을 토글합니다."""
        if self._volume_panel.isVisible():
            self._volume_panel.hide()
            self._volume_btn.setChecked(False)
        else:
            all_entries = []
            for p in self.data_manager.managed_processes:
                pid = self._get_active_pid(p.id)  # 실행 중이 아니면 None
                all_entries.append((p, pid))
            self._volume_panel.refresh(all_entries)
            self._volume_panel.show_below(self._volume_btn)
            self._volume_btn.setChecked(True)

    def _on_volume_panel_hidden(self):
        """볼륨 패널이 숨겨질 때 (외부 클릭 포함) 토글 버튼 상태를 초기화합니다."""
        self._volume_btn.setChecked(False)

    def _get_active_pid(self, process_id: str) -> Optional[int]:
        """process_id에 대해 현재 활성 PID를 반환합니다. 실행 중이 아니면 None."""
        pm_entry = self.process_monitor.active_monitored_processes.get(process_id)
        if pm_entry:
            return pm_entry.get('pid')
        return None

    def _sync_default_volume_state(self, process: ManagedProcess, pid: Optional[int]) -> None:
        """프로세스의 기본 볼륨을 시스템에 적용하거나 추적 상태를 정리합니다."""
        runtime = getattr(self, "_media_center", None)
        if runtime is not None and not runtime.snapshot.audio_released:
            self._mute_retry_tokens[process.id] = self._mute_retry_tokens.get(process.id, 0) + 1
            self._volume_retry_tokens[process.id] = self._volume_retry_tokens.get(process.id, 0) + 1
            self._publish_media_targets()
            return
        if not pid:
            self._volume_applied_pids.pop(process.id, None)
            self._volume_retry_tokens.pop(process.id, None)
            self._mute_retry_tokens.pop(process.id, None)
            return

        process_id = process.id
        default_volume = getattr(process, "default_volume", None)
        already_applied = self._volume_applied_pids.get(process.id) == pid

        def safe_set_app_volume(target_pid: int, volume_percent: int) -> bool:
            try:
                return audio_control.set_app_volume(target_pid, volume_percent / 100.0)
            except Exception:
                logger.exception("기본 볼륨 적용 중 예외 발생: process_id=%s pid=%s", process_id, target_pid)
                return False

        def safe_set_mute(target_pid: int, muted: bool) -> bool:
            try:
                return audio_control.set_mute(target_pid, muted)
            except Exception:
                logger.exception("기본 음소거 적용 중 예외 발생: process_id=%s pid=%s", process_id, target_pid)
                return False

        if not already_applied and default_volume is not None:
            volume_token = self._volume_retry_tokens.get(process_id, 0) + 1
            self._volume_retry_tokens[process_id] = volume_token
            target_volume = max(0, min(100, int(default_volume)))

            def get_current_default_volume() -> Optional[int]:
                for managed in getattr(self.data_manager, "managed_processes", []):
                    if managed.id == process_id:
                        current = getattr(managed, "default_volume", None)
                        return None if current is None else max(0, min(100, int(current)))
                return None

            def try_set_volume(
                target_pid: int,
                volume_percent: int,
                delays: list[int],
                token: int,
            ) -> None:
                if self._volume_retry_tokens.get(process_id) != token:
                    return
                if self._get_active_pid(process_id) != target_pid:
                    return
                current_volume = get_current_default_volume()
                if current_volume is None or current_volume != volume_percent:
                    return
                if safe_set_app_volume(target_pid, volume_percent):
                    self._volume_applied_pids[process_id] = target_pid
                    return
                if not delays:
                    return
                next_delay = delays[0]
                QTimer.singleShot(
                    next_delay,
                    lambda p=target_pid, v=volume_percent, d=delays[1:], t=token: try_set_volume(p, v, d, t),
                )

            try_set_volume(pid, target_volume, [500, 1000, 3000, 5000], volume_token)

        # default_muted 적용 (default_volume 미설정이어도 항상 적용)
        # 게임 시작 직후 오디오 세션이 없을 수 있으므로 실패 시 재시도
        default_muted = getattr(process, "default_muted", False)
        retry_token = self._mute_retry_tokens.get(process_id, 0) + 1
        self._mute_retry_tokens[process_id] = retry_token
        if not safe_set_mute(pid, default_muted):
            remaining_delays = [1000, 3000, 5000]

            def get_current_default_muted() -> Optional[bool]:
                for managed in getattr(self.data_manager, "managed_processes", []):
                    if managed.id == process_id:
                        return getattr(managed, "default_muted", False)
                return None

            def try_set_mute(
                target_pid: int,
                muted: bool,
                delays: list[int],
                token: int,
            ) -> None:
                if self._mute_retry_tokens.get(process_id) != token:
                    return
                if self._get_active_pid(process_id) != target_pid:
                    return
                current_muted = get_current_default_muted()
                if current_muted is None or current_muted != muted:
                    return
                if safe_set_mute(target_pid, muted) or not delays:
                    return
                next_delay = delays[0]
                QTimer.singleShot(
                    next_delay,
                    lambda p=target_pid, m=muted, d=delays[1:], t=token: try_set_mute(p, m, d, t),
                )

            try_set_mute(pid, default_muted, remaining_delays, retry_token)

    # ── 스크린샷 ────────────────────────────────────────────────

    def _get_screenshot_target_hwnd(self) -> Optional[int]:
        """포커스된 등록 게임 창의 HWND 반환. 등록 게임이 아니면 None."""
        import ctypes
        import ctypes.wintypes as wt
        hwnd = ctypes.windll.user32.GetForegroundWindow()
        if not hwnd:
            return None
        pid_c = wt.DWORD()
        ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_c))
        pid = pid_c.value
        active_pids = set()
        if self.process_monitor:
            active_snapshot = dict(self.process_monitor.active_monitored_processes)
            active_pids = {
                entry.get('pid')
                for entry in active_snapshot.values()
                if entry.get('pid')
            }
        return hwnd if pid in active_pids else None

    def _get_screenshot_game_name(self) -> str:
        """포커스된 등록 게임의 이름 반환. 없으면 빈 문자열."""
        import ctypes
        import ctypes.wintypes as wt
        hwnd = ctypes.windll.user32.GetForegroundWindow()
        if not hwnd or not self.process_monitor:
            return ""
        pid_c = wt.DWORD()
        ctypes.windll.user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_c))
        pid = pid_c.value
        active = dict(self.process_monitor.active_monitored_processes)
        managed_map = {p.id: p for p in getattr(self.data_manager, 'managed_processes', [])}
        for proc_id, entry in active.items():
            if entry.get('pid') == pid:
                proc = managed_map.get(proc_id)
                if proc:
                    return proc.name
        return ""

    def _apply_screenshot_settings(self, *, sync_runtime: bool = True) -> None:
        """GlobalSettings의 스크린샷 설정을 ScreenshotManager에 반영합니다."""
        gs = getattr(self.data_manager, 'global_settings', None)
        if gs is None or self._screenshot_manager is None:
            return
        save_dir = getattr(gs, 'screenshot_save_dir', '') or None
        self._screenshot_manager.set_save_dir(save_dir)
        self._screenshot_manager.set_capture_mode(
            getattr(gs, 'screenshot_capture_mode', 'fullscreen')
        )
        self._screenshot_manager.set_long_press_threshold(
            getattr(gs, 'recording_hold_threshold_ms', 800)
        )
        self._screenshot_manager.set_trigger_vk(
            getattr(gs, 'screenshot_trigger_vk', 0xB2)
        )
        if getattr(gs, 'screenshot_disable_gamebar', False):
            self._set_gamebar_capture(False)
        else:
            self._restore_gamebar_setting()
        if sync_runtime:
            self._sync_screenshot_manager_state(gs)

    def _apply_recording_settings(self) -> None:
        """GlobalSettings의 녹화 설정을 RecordingManager에 반영합니다."""
        gs = getattr(self.data_manager, 'global_settings', None)
        if gs is None or not hasattr(self, '_recording_manager'):
            return
        self._recording_manager.apply_settings(gs)

    def _on_recording_state_changed(self, state: str) -> None:
        """RecordingManager 상태 변경 콜백 — 백그라운드 스레드에서 호출될 수 있음.
        Signal을 통해 메인 스레드로 안전하게 릴레이."""
        self._recording_state_sig.emit(state)

    def _dispatch_recording_state_to_sidebar(self, state: str) -> None:
        """메인 스레드에서 실행되는 실제 사이드바 업데이트."""
        if hasattr(self, '_sidebar_controller'):
            self._sidebar_controller.dispatch_recording_state(state)

    def _on_gamepad_long_press(self) -> None:
        """게임패드 롱프레스(800ms+) 처리 — 훅 스레드에서 호출될 수 있음.

        녹화 중이면 즉시 중지, idle이면 카운트다운 후 시작.
        """
        if not hasattr(self, '_recording_manager'):
            return
        state = self._recording_manager.get_state()
        if state == "recording":
            self._recording_manager.stop_recording()
        elif state == "idle":
            self._gamepad_countdown_sig.emit()  # 메인 스레드로 릴레이
        else:
            # obs_offline / connecting: 기존 동작 (자동 연결 + 녹화)
            self._recording_manager.on_recording_toggle()

    def _show_countdown_then_record(self) -> None:
        """3초 카운트다운 오버레이를 표시하고 완료 시 녹화를 시작합니다.
        반드시 메인 스레드에서 호출해야 합니다.
        """
        if not hasattr(self, '_recording_manager'):
            return
        from src.gui.countdown_overlay import CountdownOverlay
        from PySide6.QtWidgets import QApplication
        screen = QApplication.primaryScreen()
        self._countdown_overlay = CountdownOverlay(
            on_complete=self._recording_manager.start_recording,
            screen=screen,
        )
        self._countdown_overlay.start()

    def _refresh_recording_info(self) -> None:
        if hasattr(self, '_sidebar_controller'):
            self._sidebar_controller.refresh_recording_directory()

    def _get_recording_output_dir(self) -> str:
        gs = getattr(self.data_manager, 'global_settings', None)
        if gs is None or not getattr(gs, 'obs_watch_output_dir', True):
            return ""
        return self._recording_manager.get_output_directory()

    def _start_screenshot_manager(self) -> None:
        """현재 설정 기준으로 스크린샷 매니저 상태를 동기화합니다."""
        if self._screenshot_manager is None:
            return
        self._apply_screenshot_settings(sync_runtime=True)

    def _sync_screenshot_manager_state(self, gs: Optional[GlobalSettings] = None) -> None:
        """스크린샷 훅의 런타임 시작/중지 상태를 현재 설정과 맞춥니다."""
        if self._screenshot_manager is None:
            return
        if gs is None:
            gs = getattr(self.data_manager, 'global_settings', None)
        if gs is None:
            self._screenshot_manager.stop()
            return
        should_run = bool(
            getattr(gs, 'screenshot_enabled', True)
            and getattr(gs, 'screenshot_gamepad_trigger', True)
        )
        if should_run:
            self._screenshot_manager.start()
        else:
            self._screenshot_manager.stop()

    def _on_screenshot_captured(self, path: str) -> None:
        """캡처 완료 콜백 — 사이드바 썸네일 갱신."""
        logger.info("스크린샷 저장됨: %s", path)
        if self._sidebar_controller is not None:
            self._sidebar_controller.notify_screenshot_captured(path)

    _gamebar_original_value: Optional[int] = None
    _gamebar_original_value_key = "system/gamebar_original_value"

    def _persist_gamebar_original_value(self) -> None:
        """Game Bar 원래 값을 QSettings에 저장하거나 제거합니다."""
        if self._gamebar_original_value is None:
            self._settings.remove(self._gamebar_original_value_key)
        else:
            self._settings.setValue(self._gamebar_original_value_key, self._gamebar_original_value)
        self._settings.sync()

    def _load_persisted_gamebar_original_value(self) -> Optional[int]:
        """QSettings에 저장된 Game Bar 원래 값을 로드합니다."""
        value = self._settings.value(self._gamebar_original_value_key)
        if value in (None, ""):
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            logger.warning("저장된 Game Bar 원래 값이 잘못되었습니다: %r", value)
            self._settings.remove(self._gamebar_original_value_key)
            self._settings.sync()
            return None

    def _recover_gamebar_setting_if_needed(self) -> None:
        """이전 비정상 종료로 남은 Game Bar 설정이 있으면 앱 시작 시 복원합니다."""
        if sys.platform != "win32":
            return
        if self._gamebar_original_value is not None:
            return
        persisted_value = self._load_persisted_gamebar_original_value()
        if persisted_value is None:
            return
        self._gamebar_original_value = persisted_value
        logger.info("이전 세션의 Game Bar 설정을 복원합니다.")
        self._restore_gamebar_setting()

    def _set_gamebar_capture(self, enabled: bool) -> None:
        """Game Bar 스크린샷 캡처 활성화 여부를 레지스트리로 제어합니다."""
        if sys.platform != "win32":
            return
        try:
            import winreg
            key_path = r"Software\Microsoft\Windows\CurrentVersion\GameDVR"
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_READ | winreg.KEY_WRITE
            ) as key:
                if self._gamebar_original_value is None:
                    try:
                        val, _ = winreg.QueryValueEx(key, "AppCaptureEnabled")
                        self._gamebar_original_value = int(val)
                    except FileNotFoundError:
                        self._gamebar_original_value = 1
                    self._persist_gamebar_original_value()
                winreg.SetValueEx(key, "AppCaptureEnabled", 0, winreg.REG_DWORD,
                                  1 if enabled else 0)
            logger.info("Game Bar AppCaptureEnabled → %d", 1 if enabled else 0)
        except Exception as exc:
            logger.warning("Game Bar 레지스트리 설정 실패: %s", exc, exc_info=True)

    def _restore_gamebar_setting(self) -> None:
        """Game Bar 설정을 원래 값으로 복원합니다."""
        if sys.platform != "win32":
            return
        if self._gamebar_original_value is None:
            self._gamebar_original_value = self._load_persisted_gamebar_original_value()
            if self._gamebar_original_value is None:
                return
        try:
            import winreg
            key_path = r"Software\Microsoft\Windows\CurrentVersion\GameDVR"
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, key_path, 0, winreg.KEY_WRITE
            ) as key:
                winreg.SetValueEx(key, "AppCaptureEnabled", 0, winreg.REG_DWORD,
                                  self._gamebar_original_value)
            logger.info("Game Bar AppCaptureEnabled 복원 → %d", self._gamebar_original_value)
            self._gamebar_original_value = None
            self._persist_gamebar_original_value()
        except Exception as exc:
            logger.warning("Game Bar 레지스트리 복원 실패: %s", exc, exc_info=True)

    # ─────────────────────────────

    def _create_progress_bar_widget(self, process, progress: dict) -> QWidget:
        """우측 값 행과 셀 전체 폭의 얇은 트랙을 가진 진행률 위젯을 생성합니다."""
        container = QWidget()
        layout = QVBoxLayout(container)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(3)

        value_row = QWidget(container)
        value_layout = QHBoxLayout(value_row)
        value_layout.setContentsMargins(0, 0, 0, 0)
        value_layout.setSpacing(4)
        icon_path = self._get_stamina_icon_path(process)
        if icon_path and os.path.exists(icon_path):
            value_layout.addWidget(self._create_centered_resource_icon_label(icon_path))
        value_layout.addStretch(1)

        expects_bar = progress["status"] == "ok"
        display_text = progress["gauge_text"]
        text_label = QLabel(display_text, value_row)
        text_label.setObjectName("progressText")
        text_label.setProperty("hhRole", "muted")
        text_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        value_layout.addWidget(text_label)
        layout.addWidget(value_row)

        if expects_bar:
            progress_bar = CapsuleProgressBar(container)
            progress_bar.set_progress(progress["percentage"], display_text)
            progress_bar.set_reserve_progress(progress.get("overlay_percentage"))
            description = resource_gauge_description(progress)
            if description:
                container.setToolTip(description)
                progress_bar.setAccessibleDescription(description)
            layout.addWidget(progress_bar)

        return container

    def _get_stamina_icon_path(self, process) -> Optional[str]:
        """프로세스에 해당하는 스태미나/재화 아이콘 경로 반환 (프리셋 기반)"""
        from src.utils.icon_helper import resolve_preset_icon_path

        if not process.user_preset_id:
            return None

        preset = self.preset_manager.get_preset_by_id(process.user_preset_id)
        if not preset:
            return None

        icon_path = preset.get("icon_path")
        icon_type = preset.get("icon_type")

        # icon_path가 없으면 None 반환 (공란 표시)
        if not icon_path:
            return None

        return resolve_preset_icon_path(icon_path, icon_type)

    def _refresh_progress_bars(self):
        """표의 진행률 셀을 값이 바뀐 경우에만 갱신합니다."""
        start_time = time.time()
        now_dt = datetime.datetime.now()
        processes = {process.id: process for process in self.data_manager.managed_processes}
        updated_count = 0

        for row in range(self.process_table.rowCount()):
            name_item = self.process_table.item(row, self.COL_NAME)
            if name_item is None:
                continue
            process_id = name_item.data(Qt.ItemDataRole.UserRole)
            process = processes.get(process_id)
            if not process:
                continue
            current_widget = self.process_table.cellWidget(row, self.COL_LAST_PLAYED)
            if not current_widget:
                continue
            progress = calculate_process_progress(process, now_dt)
            percentage = progress["percentage"]
            progress_bar = current_widget.findChild(CapsuleProgressBar)
            expects_progress_widget = progress["status"] == "ok"
            if expects_progress_widget != (progress_bar is not None):
                replacement = self._create_progress_bar_widget(process, progress)
                self.process_table.setCellWidget(row, self.COL_LAST_PLAYED, replacement)
                updated_count += 1
                continue

            new_format = progress["gauge_text"]
            text_label = current_widget.findChild(QLabel, "progressText")
            if text_label is not None and text_label.text() != new_format:
                text_label.setText(new_format)
                updated_count += 1

            if progress_bar is not None:
                if progress_bar.set_progress(percentage, new_format):
                    updated_count += 1
                if progress_bar.set_reserve_progress(progress.get("overlay_percentage")):
                    updated_count += 1
                description = resource_gauge_description(progress)
                if description:
                    current_widget.setToolTip(description)
                    progress_bar.setAccessibleDescription(description)

        if updated_count > 0:
            self.process_table.viewport().update()
            QTimer.singleShot(0, self._adjust_window_size_to_content)

        # 타이머 실행 시간 로깅 (100ms 이상 걸리면 경고)
        execution_time = (time.time() - start_time) * 1000
        if execution_time > 100:
            logger.warning(f"_refresh_progress_bars 실행 시간 초과: {execution_time:.1f}ms (업데이트: {updated_count}개)")

    def _on_launcher_restart_request(self, launcher_name: str) -> bool:
        """
        게임 런처 재시작 요청 시 사용자 확인 대화상자를 표시합니다.

        Args:
            launcher_name: 재시작할 런처 프로세스명 (예: "Steam.exe")

        Returns:
            True: 사용자가 재시작에 동의
            False: 사용자가 재시작 거부
        """
        from PySide6.QtWidgets import QMessageBox

        # 런처명을 사용자 친화적으로 변환
        friendly_name = launcher_name.replace('.exe', '').replace('Launcher', ' Launcher')

        msg_box = QMessageBox(self)
        msg_box.setIcon(QMessageBox.Icon.Warning)
        msg_box.setWindowTitle("게임 런처 재시작 필요")
        msg_box.setText(f"{friendly_name}가 일반 권한으로 실행 중입니다.")
        msg_box.setInformativeText(
            f"게임을 관리자 권한으로 실행하려면 {friendly_name}를 재시작해야 합니다.\n\n"
            f"재시작하시겠습니까?\n\n"
            f"참고: 현재 실행 중인 게임이 있다면 저장 후 진행하세요."
        )
        msg_box.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        msg_box.setDefaultButton(QMessageBox.StandardButton.No)

        result = msg_box.exec()
        return result == QMessageBox.StandardButton.Yes
