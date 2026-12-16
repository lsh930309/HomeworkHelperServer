# HomeworkHelper

**게임 실행부터 이용 기록, 원격 연결까지.**
Windows 게임 PC와 Mac을 연결하는 개인용 보조 앱입니다.

**호스트 릴리즈 [v1.7.0](https://github.com/lsh930309/HomeworkHelperServer/releases/tag/H%2Fv1.7.0)** · Windows 호스트 · macOS 원격 클라이언트

## 한눈에 보기

```mermaid
flowchart LR
    Mac["💻 Mac 클라이언트"] -->|"로그인 후 앱 기능"| Host["🖥️ Windows 호스트"]
    Host --> Games["🎮 게임 실행·종료"]
    Host --> Data["📊 이용 기록·게임 자원·가챠 기록"]
    Host --> Sidebar["🎛️ 사이드바"]
    Sidebar --> Capture["📷 스크린샷·갤러리"]
    Sidebar --> OBS["🎬 OBS 녹화·파일 보기"]
    Sidebar --> Audio["🔊 앱별 음량"]
    Sidebar --> Media["🎵 Spotify · 미디어 센터"]
    classDef client fill:#dbeafe,stroke:#2563eb,color:#172554
    classDef host fill:#ede9fe,stroke:#7c3aed,color:#2e1065
    classDef feature fill:#f1f5f9,stroke:#64748b,color:#0f172a
    class Mac client
    class Host,Sidebar host
    class Games,Data,Capture,OBS,Audio,Media feature
```

| 원하는 일 | 사용하는 곳 |
|---|---|
| 🎮 게임·프로그램 실행과 종료 | Windows 메인 창 · 사이드바 · Mac 클라이언트 |
| 🎛️ 게임별 창 전환·음량 조절 | Windows 사이드바의 통합 게임 목록 |
| 🎵 Spotify BGM·게임 소리 자동 전환 | Windows 사이드바의 미디어 센터 |
| ⏱️ 이용 시간·기록 확인 | 호스트 앱 · 대시보드 |
| 💾 [호스트 설정과 가챠 기록을 따로 백업·복구](docs/data-safety-policy.md#db-복원) | Windows의 Beholder 데이터 보호 안내 → 백업으로 복구 |
| 📚 명조·젠존제·스타레일 가챠 백업 미리보기와 가져오기 · [젠존제 StarDB와 rng.moe 백업 합치기](docs/data-safety-policy.md#백업-파일-가져오기) | [호스트 소스의 명령줄 도구](docs/guides/operations-guide.md#가챠-백업-미리보기와-가져오기) |
| 🗃️ 호스트 기록으로 [WuWa Tracker 뽑기 복원 파일](docs/guides/operations-guide.md#명조-wuwa-tracker-뽑기-복원-파일-생성) · [rng.moe 전체 복원 파일](docs/guides/operations-guide.md#젠존제-rngmoe-전체-복원-파일-생성) · [StarDB 제출 파일 생성과 반영 확인](docs/guides/operations-guide.md#젠존제-stardb-대조) | 호스트 소스의 명령줄 도구 |
| 🎫 젠존제 HoYoLAB 자동 갱신 · 명조 실행 중 기록 화면을 열면 자동 조회 · 소녀전선2 발주 수집 대상 지정 및 결과 저장 | [호스트에서 가챠 수집 대상 설정](docs/guides/operations-guide.md#가챠-수집-대상-설정과-조회) · 소녀전선2는 게임사 조회 기능이 별도로 필요 |
| 🖼️ 명조·젠존제·소녀전선2의 캐릭터 초상화와 일러스트, 무기 그림 자동 보완 · [픽업 대상 확인](docs/data-safety-policy.md#공개-배너-일정과-픽업-판정) | [가챠 기록의 한국어 이름과 그림](docs/data-safety-policy.md#품목-이름과-그림) · 소녀전선2의 새 무기는 한국판 설치본에서 고화질 그림을 우선 확인 · [기존 그림 교체 도구](docs/guides/operations-guide.md#소녀전선2-무기-고화질-그림-등록) |
| 🗂️ 배너별 기록·스택·픽업 보장과 캐릭터 중복 획득 차수 확인 · [평균 스택·반천 성공률과 기대값 비교, 원화 환산](docs/data-safety-policy.md#선택한-배너의-통계) · 품목 검색 · 자동 수집 상태 확인 | [호스트 통계 대시보드 → 가챠 기록](docs/data-safety-policy.md#대시보드의-가챠-기록-조회) |
| ↕️ [젠존제 신호 기록](docs/data-safety-policy.md#젠존제-사이트-동기화)을 rng.moe(기본) 또는 StarDB에 반영(↑)하거나 호스트에 저장(↓) | 가챠 기록 → 기존 젠존제 계정 선택 → [사이트 이름 확인](docs/guides/operations-guide.md#젠존제-사이트-선택과-처음-연결) 후 원하는 화살표 한 번 |
| 📁 [명조 WuWa Tracker](docs/data-safety-policy.md#명조-wuwa-tracker-바로가기) · [젠존제 StarDB와 rng.moe](docs/data-safety-policy.md#젠존제-stardb와-rngmoe-파일) 제출·복원 파일 만들기(↑)와 호스트에 백업 가져오기(↓) | 가챠 기록 → 기존 명조·젠존제 계정 선택 → 파일로 작업 |
| ↕️ [소녀전선2 EXILIUM 발주 기록](docs/data-safety-policy.md#소녀전선2-exilium-발주-기록)을 전용 Firefox에 반영(↑)하거나 호스트에 저장(↓) | 가챠 기록 → 소녀전선2 → [처음 연결](docs/guides/operations-guide.md#소녀전선2-exilium-처음-연결) 후 원하는 화살표 한 번 |
| ⚡ 게임 자원·회복 시간 확인 | Windows 메인 창 · 사이드바 · Mac 클라이언트 |
| 📷 촬영·갤러리·음량·녹화 | Windows 사이드바 |
| 🌙 원격 부팅·Moonlight 연결 | Mac 클라이언트 |

## v1.4의 원격 사용 흐름

```mermaid
flowchart LR
    subgraph Before["로그인 전"]
        Boot["PC 부팅"] --> Link["PC 연결"] --> Moonlight["Moonlight ON"]
    end
    subgraph After["로그인 후"]
        Login["Windows 로그인"] --> Ready["호스트 앱 준비"] --> Use["게임 제어·데이터 확인"]
    end
    Moonlight -->|"로그인 화면에 접근"| Login
    classDef before fill:#dbeafe,stroke:#2563eb,color:#172554
    classDef after fill:#dcfce7,stroke:#16a34a,color:#14532d
    class Boot,Link,Moonlight before
    class Login,Ready,Use after
```

- **로그인 전**: Tailscale·Apollo가 준비된 PC에 Moonlight로 연결합니다.
- **로그인 후**: 호스트 앱이 준비되면 게임 제어와 데이터 기능을 사용합니다.
- **평소 실행**: 앱은 일반 권한으로, 필요한 관리자 작업은 별도 Windows 서비스로 처리합니다.

스크린샷은 호스트 앱이 촬영하고, 녹화는 OBS와 연동합니다. 녹화 품질·저장 위치는 OBS에서 설정합니다.
지원하는 게임의 현재 자원은 한국 표준시 매시 00분·30분에 서버와 맞춥니다. 종료 후
10분 동안은 별도 추적으로 현재 자원과 해당 이용 기록을 보정하며, 예상 회복값과 같으면
기존 타이머를 유지합니다. 자세한 저장 범위는 [데이터 안전 정책](docs/data-safety-policy.md#게임-정체성과-종료-후-자원-추적)을 따릅니다.
명조 글로벌 아시아는 Windows 공식 런처 로그인으로 자원/출석 관리에서 계정을 연결하고,
게임 편집에서 추적을 켜면 일반 자원과 저장 자원을 조회합니다. 원격 클라이언트는
일반 자원의 완료 예상 시각을 표시합니다.
초과 자원을 제공하는 게임은 기본 자원이 가득 찼을 때 같은 게이지 위에 저장량을 겹쳐 표시합니다.
미디어 센터는 게임 포커스·음소거에 맞춰 Spotify BGM을 한 번씩 제어합니다. 다른 미디어가
멈췄을 때는 임의로 재개하지 않으며 사용자의 재생 조작을 유지합니다.
사이드바에서 곡·앨범 표지·재생 진행을 확인하고 Spotify의 Windows 믹서 음량을 조절합니다.
Spotify가 꺼져 있으면 한 번 실행을 요청하고 연결 준비 뒤 BGM을 재생합니다.

## 실행 환경과 의존성

| 구성 | 지원 환경 | 주요 기술 · 의존성 선언 |
|---|---|---|
| Windows 호스트 | Windows 10 이상 · x64 설치본 | PySide6 + Qt Widgets · FastAPI · SQLite/SQLAlchemy · [requirements.txt](requirements.txt) |
| 젠존제 StarDB·rng.moe 및 소녀전선2 EXILIUM 동기화 | [Playwright 지원 환경](https://playwright.dev/python/docs/intro#system-requirements) 기준 Windows 11 이상 · Windows Server 2019 이상 | 호스트에 포함된 Playwright 관리 Firefox · 전용 프로필 |
| Mac 원격 클라이언트 | macOS 26 이상 | SwiftUI · AppKit · [Package.swift](clients/macos/Package.swift) |
| 이용 시간·가챠 기록 대시보드 | 웹브라우저 | React · TypeScript · Vite · ECharts · [package.json](src/api/dashboard/frontend/package.json) · [package-lock.json](src/api/dashboard/frontend/package-lock.json) |

호스트의 주요 Python 의존성은 다음과 같습니다. 정확한 버전과 전체 목록은 `requirements.txt`를 따릅니다.

- **GUI·Windows 제어:** PySide6 6.11.1, pywin32, psutil, pycaw, winshell, PyWinRT.
- **API·데이터:** FastAPI, uvicorn, SQLAlchemy, pydantic, requests, jsonschema.
- **촬영·OBS·게임 연동:** mss, Pillow, websocket-client, genshin 1.7.26 이상, pycryptodome, playwright.
- **소녀전선2 무기 도감**에 쓰는 UnityPy와 lz4는 Windows 호스트에 포함됩니다.

### 기능별 외부 프로그램

| 프로그램 | 필요한 기능 · 설정 |
|---|---|
| Tailscale — 호스트와 Mac | 원격 PC 연결. 로그인 전 연결에는 호스트의 unattended 설정이 필요합니다. |
| Apollo — 호스트 · Moonlight — Mac | 원격 화면과 로그인 화면 접근. Apollo 서비스와 Moonlight 페어링을 사용합니다. |
| OpenSSH Server — 호스트 | 로그인 후 원격 절전·재시작·종료. 기존 SSH 키 인증을 사용합니다. |
| SmartThings CLI — Mac · 등록된 전원 장치 | 기존 원격 부팅/Wake 경로를 사용할 때 필요합니다. |
| OBS Studio — 호스트 | 녹화 연동을 사용할 때 필요합니다. 녹화 제어에는 OBS WebSocket 서버 설정이 필요하며, 스크린샷 촬영에는 OBS가 필요하지 않습니다. |
| Spotify — 호스트 | BGM 재생에 필요합니다. 설치 앱과 Windows 미디어 세션을 사용하며 별도 Web API 인증은 요구하지 않습니다. |
| 명조 공식 런처 — 호스트 | 명조 글로벌 아시아의 자원 연동에 필요합니다. 호스트의 Windows 사용자로 런처에 로그인합니다. |

### 개발·빌드 도구

| 대상 | 준비할 도구 |
|---|---|
| Windows 호스트 | Python **3.14**, PyInstaller, Node.js **20.19.x 이상인 20.x 또는 22.12 이상**과 npm, Inno Setup **6**. 배포 서명에는 Windows SDK의 `signtool`과 서명 인증서가 필요합니다. |
| Mac 클라이언트 | Python 3, Swift 개발 도구와 **macOS 26 SDK**, 코드 서명 identity. Swift 패키지의 tools-version은 **5.9**입니다. |

설치 패키지에는 앱 실행에 필요한 런타임과 빌드된 대시보드가 포함됩니다. 일반 사용에 Python·Node.js를
별도로 설치할 필요는 없습니다. 환경 준비·개발 실행은 [종합 작업 가이드](docs/WORK_GUIDE.md#실행-환경과-개발-시작),
패키지 생성은 [빌드 가이드](docs/guides/build-guide.md)를 따릅니다.

## 시작하기

| 안내 | 문서 |
|---|---|
| 🧭 설치·개발·진단·검증·배포의 시작점 | [종합 작업 가이드](docs/WORK_GUIDE.md) |
| 🔗 원격 연결과 페어링 | [원격 설정 가이드](docs/remote/setup-guide.md) |
| 📦 패키지 빌드 · Windows 설치 | [빌드 가이드](docs/guides/build-guide.md) · [Windows 설치 가이드](docs/guides/windows-package-install-guide.md) |

세부 동작은 [호스트 수명주기](docs/development/windows-host-lifecycle.md)와
[데이터 안전 정책](docs/data-safety-policy.md)이 소유합니다. README 유지관리 규칙은 [AGENTS.md](AGENTS.md)를 따릅니다.
