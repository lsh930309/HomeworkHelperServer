# -*- mode: python ; coding: utf-8 -*-

# HomeworkHelper - PyInstaller spec (onedir 모드)
# Label Studio Helper 분리 후 정리된 버전

import os
import subprocess
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_data_files
from PyInstaller.utils.hooks.qt import pyside6_library_info

# 공식 Playwright 동기 API 훅은 패키지 내부에 설치한 브라우저까지 수집한다.
# 현재 Python 환경의 드라이버와 일치하는 Firefox만 Windows 패키지에 넣는다.
if sys.platform == 'win32':
    import playwright
    from playwright.sync_api import sync_playwright

    os.environ['PLAYWRIGHT_BROWSERS_PATH'] = '0'
    subprocess.run([sys.executable, '-m', 'playwright', 'install', 'firefox'], check=True)
    with sync_playwright() as pw:
        firefox = Path(pw.firefox.executable_path)
    if not firefox.is_file():
        raise RuntimeError('EXILIUM용 Firefox 실행 파일이 없습니다.')
    firefox_entry = firefox.relative_to(Path(playwright.__file__).parent.parent)
    browser_root = next(path for path in firefox_entry.parents if path.name == '.local-browsers')
    firefox_tree = browser_root / firefox_entry.relative_to(browser_root).parts[0]

# The Windows wheel's platforminputcontexts contains only Qt Virtual Keyboard.
# QtGui's default hook collects it even for Widgets, pulling Quick/QML back into
# the binary dependency graph. Keep native platform, style, SVG and network
# plugins; exclude this unused QML input frontend at the collection boundary.
qt_gui_info = pyside6_library_info.python_modules['QtGui']
qt_gui_info.plugins = [
    plugin_type for plugin_type in qt_gui_info.plugins
    if plugin_type != 'platforminputcontexts'
]


def collect_tree(src, dest, excludes=()):
    src_path = Path(src)
    rows = []
    for path in src_path.rglob('*'):
        rel = path.relative_to(src_path)
        rel_posix = rel.as_posix()
        if path.is_dir():
            continue
        if any(path.match(pattern) or rel_posix.startswith(pattern.rstrip('/') + '/') for pattern in excludes):
            continue
        rows.append((str(path), str(Path(dest) / rel.parent)))
    return rows

a = Analysis(
    ['homework_helper.pyw'],
    pathex=[],
    binaries=[],
    datas=[
        # 소전2 그림 판독 시 UnityPy와 astc_encoder가 패키지 내부 자료를 읽는다.
        *collect_data_files('UnityPy', includes=['resources/lzma.tpk']),
        *collect_data_files('archspec', includes=['json/cpu/*.json']),
        *collect_tree('assets', 'assets'),
        *collect_tree('src', 'src', excludes=(
            'api/dashboard/frontend',
            'api/dashboard/static',
            '**/__pycache__',
            '**/*.pyc',
            '**/tsconfig.tsbuildinfo',
        )),
        # 도감 보완 시 웹과 동일한 품목 ID를 사용한다. 같은 그림은 Vite에서 합쳐질 수 있다.
        *[(f'src/api/dashboard/frontend/src/assets/gacha/{game}/{game}-labels.json',
           f'src/api/dashboard/frontend/src/assets/gacha/{game}') for game in ('wuwa', 'zzz')],
        *collect_tree('build/dashboard-static', 'src/api/dashboard/static'),
    ],
    hiddenimports=[
        # FastAPI/Backend
        'uvicorn', 'fastapi', 'sqlalchemy', 'starlette',
        
        # GUI
        'PySide6', 'PySide6.QtWidgets', 'PySide6.QtCore', 'PySide6.QtGui',
        'PySide6.QtNetwork',
        
        # Windows
        'win32api', 'win32security', 'win32process', 'win32con', 'win32com.client',
        'win32com.shell.shell', 'pythoncom',
        'winshell', 'psutil',
        
        # Network
        'requests', 'playwright.sync_api',
        'websocket', 'websocket._app', 'websocket._core', 'websocket._http',
        
        # Data
        'pydantic', 'jsonschema', 'UnityPy.resources',

        # Audio (pycaw - Windows WASAPI)
        'pycaw', 'pycaw.pycaw',
        'winrt.windows.media.control',
        'winrt.runtime', 'winrt.system',
        'winrt.windows.foundation', 'winrt.windows.foundation.collections',
        'winrt.windows.media', 'winrt.windows.storage.streams',
        'comtypes', 'comtypes.client',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        # PyTorch 관련 (LSH로 이동)
        'torch', 'torchvision', 'torchaudio',
        
        # 영상/이미지 처리 (LSH로 이동)
        'cv2', 'av', 'skimage', 'scipy', 'matplotlib',
        'numpy', 'imageio',
        'PySide6.QtQml', 'PySide6.QtQuick', 'PySide6.QtQuick3D',
        'PySide6.QtQuickControls2', 'PySide6.QtQuickTest', 'PySide6.QtQuickWidgets',
        'PySide6.QtWebEngineQuick',
    ],
    noarchive=False,
    optimize=0,
)

if sys.platform == 'win32':
    packaged_data = {Path(entry[0]).as_posix() for entry in a.datas}
    if not {'UnityPy/resources/lzma.tpk', 'archspec/json/cpu/microarchitectures.json',
            'archspec/json/cpu/cpuid.json'} <= packaged_data:
        raise RuntimeError('소녀전선2 무기 그림 판독에 필요한 자료가 패키지에 없습니다.')
    # 기존 개발 환경에 다른 엔진·이전 버전이 있더라도 배포물에는 포함하지 않는다.
    for entries in (a.datas, a.binaries):
        entries[:] = [
            entry for entry in entries if not Path(entry[0]).is_relative_to(browser_root)
            or Path(entry[0]).is_relative_to(firefox_tree)
        ]
    if not any(Path(entry[0]) == firefox_entry for entry in (*a.datas, *a.binaries)):
        raise RuntimeError('EXILIUM용 Firefox가 패키지에 포함되지 않았습니다.')

pyz = PYZ(a.pure)

# The service has its own import graph. It never imports the desktop entrypoint
# or database writer, and shares only immutable runtime binaries in onedir.
service_analysis = Analysis(
    ['homework_helper_service.py'],
    pathex=[], binaries=[], datas=[],
    hiddenimports=[
        'win32api', 'win32security', 'win32process', 'win32con', 'win32ts',
        'win32service', 'win32serviceutil', 'servicemanager',
        # pywintypes imports this dynamically when native token times are materialized.
        'win32pipe', 'win32file', 'win32event', 'win32timezone', 'pywintypes', 'psutil',
    ],
    excludes=['PySide6', 'fastapi', 'uvicorn', 'sqlalchemy', 'tkinter'],
    noarchive=False, optimize=0,
)
service_exe = EXE(
    PYZ(service_analysis.pure), service_analysis.scripts, [],
    exclude_binaries=True, name='homework_helper_service',
    debug=False, strip=False, upx=False, console=True,
    icon=['assets/icons/app/app_icon.ico'],
)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name='homework_helper',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['assets/icons/app/app_icon.ico'],
)

coll = COLLECT(
    exe,
    service_exe,
    a.binaries,
    service_analysis.binaries,
    a.datas,
    service_analysis.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name='homework_helper'
)
