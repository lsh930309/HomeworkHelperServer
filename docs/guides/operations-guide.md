# 공용 운영 도구 가이드

[종합 가이드](../WORK_GUIDE.md)에서 작업과 소유 문서를 선택한 뒤 이 목록을 사용한다.
작업 권한·격리·직접 오류 보고·실화면 검수·중복 검증 제한은 [AGENTS.md](../../AGENTS.md)를 따른다.

## 도구와 책임

| 도구 | 책임과 실행 경계 |
|---|---|
| `tools/host_operations.py` | SSH로 읽기 전용 상태 수집, 공개 소스 준비, Windows 빌드·설치, 격리 운영 도구 검사, 요청받은 데스크톱 관찰 |
| `tools/release_pr.py` | 맥에서 검토한 PR 병합, 정식 버전 배정과 패키지 포함 GitHub Release 게시 |
| `tools/windows_host_operations.ps1` | 고정 Windows 절차. 임의 PowerShell 명령을 사용자 입력으로 받지 않음 |
| `tools/windows_host_probe.py` | 읽기 전용 DB·API·프로세스/토큰·OBS 상태·payload 조회. 명시적 backup만 기존 writer, build만 `build.py` 호출 |
| `tools/windows_session_probe.py` | 일회성 InteractiveToken에서 비활성 데스크톱 관찰 또는 설치에 필요한 OBS 정상 종료. SYSTEM 토큰 복제·강제 종료 없음 |
| `tools/windows_media_probe.py` | 설치 전 미디어·음량·포커스 검수와 격리된 실제 사이드바 렌더링. 운영 DB는 표시 필드만 읽고 조작은 명시한 시나리오만 수행 |
| `tools/ssh_host_testbench.py` | 설치 패키지 shadow copy의 격리 API 시험. 운영 설치·서비스·전원·게임 시험에 사용하지 않음 |
| `tools/gacha_history_probe.py` | 명조·젠존제·스타레일의 로컬 백업 진단과 [가져오기](#가챠-백업-미리보기와-가져오기), [젠존제 StarDB 대조·제출 파일 생성·반영 확인](#젠존제-stardb-대조), [가챠 수집 대상 설정과 조회](#가챠-수집-대상-설정과-조회), [공개 도감 등록](#가챠-품목의-공개-도감-등록) |
| `tools/gfl2_weapon_art.py` | [소녀전선2 무기 고화질 그림 등록](#소녀전선2-무기-고화질-그림-등록) 미리보기와 선택 적용 |
| `tools/wuwa_resource_testbench.py` | 명조 글로벌 아시아 런처 인증을 호스트 안에서만 사용해 일반·초과 자원 필드를 1회 읽고 허용한 수치·상태만 출력 |
| `tools/verify_remote_controller.py`, `tools/smoke_*.py` | 기존 원격 계약 자동 검증. 변경 범위에 필요한 검사만 선택 |
| `tools/diagnose_button.py` | 명시적으로 요청된 Windows 입력 이벤트 조사. 일반 진단에서 자동 실행하지 않음 |
| `tools/validate_commit_message.py` | 한국어 계층형 메시지 검사 |
| `tools/repository_audit.py` | 전체 checkout의 실제 파일 load 타임테이블과 소스 구조 수집. 삭제·제품 실행·비밀 값 출력 없음 |
| `build.py` | 각 OS의 전체 빌드·서명·패키징·버전·아카이브·정리. 운영 도구는 이 진입점을 호출할 뿐임 |

## 저장소 전체 감사와 작업 자료 정리

전체 감사는 Git 추적 목록에 한정하지 않는다. 다음 도구는 실행 시작 전에 checkout의 모든 파일과
링크를 목록화하고 각 파일의 실제 읽기 시작·완료 시각, 읽은 크기와 결과를 CSV에 기록한다.
이번 실행이 생성하는 보고서 디렉터리는 목록에서 제외해 자기 로그를 무한히 다시 읽지 않는다.
같은 보고서 디렉터리를 덮어쓰지 않으며 파일 삭제·앱 실행·Keychain 조작은 수행하지 않는다.

```bash
./.venv/bin/python tools/repository_audit.py \
  --output artifacts/repository-audit/<새 실행 이름>
```

`file-load-timetable.csv`는 실제 읽기 근거다. 같은 load 기록을 여러 형식으로 중복 보관하지 않는다.
`source-boundaries.json`은
Python을 실행하지 않고 import·함수·쓰기/실행 호출 경계를 추출한다. 소스 구조 추출과 파일 load는
사람이 제품 동작을 리뷰했다는 증거가 아니다. 파일별 소유권·사용처·정리 판단과 그 근거를 별도
검토 결과로 기록하고 미검토 항목을 PASS로 바꾸지 않는다. 기존 파일의 과거 load 시각을 소급 작성하지 않는다.

| 자료 | 확인할 근거와 처리 |
|---|---|
| 제품 소스·소유 문서·공용 도구·테스트·리소스 | 호출·문서 참조·실행 책임을 확인한다. 반복 절차는 기존 경계에 편입하고 임시 복사본을 정리한다. |
| `artifacts/`의 모든 자료 | 확장자에 상관없이 내용을 확인한다. 현재 PR·미해결 조사에 필요한 최소 근거를 선별한다. 완료된 조사 이미지 사본·해제 패키지·중복/빈 출력·과거 중간 자료는 정리 대상이다. |
| 의존성·빌드 캐시 | 선언 파일과 실제 빌드 사용처를 확인한다. 정상 `.venv`·대시보드 의존성·Swift 캐시는 유지한다. 폐기된 실험의 독립 의존성 사본을 정상 의존성과 구분한다. |
| 토큰·운영 데이터·서명 정보·Git·정식 릴리스 | 내용 값을 보고서에 노출하지 않고 보존한다. 프로젝트 정리로 운영 데이터나 build.py의 릴리스 보관을 대신 관리하지 않는다. |

파일별 검토·삭제 목록에는 경로·용도·판단 근거·실행 결과를 남긴다. 삭제할 근거 안에만 재사용
절차가 있으면 먼저 편입한다. 심볼릭 링크는 링크 자체만 기록하며 checkout 밖의 대상을 따라가지 않는다.
Git IPC 소켓 등 일반 파일이 아닌 항목은 열지 않았다는 결과를 명시한다. 읽기 실패·실행 중 변경과
목록 누락은 완료로 숨기지 않는다. 관련 검사는 `tests/test_repository_audit.py`를 사용한다.
Git 추적 파일이 디스크에 없더라도 감사 대상에 포함하며, 실제 읽기 실패와 종료 코드 1로 알린다.

파일별 처리 판단은 CSV의 `disposition` 열이 소유한다. 처리 변경 뒤에도 같은 표에서 현재 건수를
즉시 계산하며 수동으로 갱신하는 별도 집계 JSON을 유지하지 않는다.

```bash
./.venv/bin/python tools/repository_audit.py --summarize-dispositions '<파일별 처리표.csv>'
```

이 명령은 표를 읽어 집계만 출력하며 파일을 생성·수정하지 않는다. 완료된 일회성 보고 자료는
관련 판단을 공용 도구·계약과 이슈/PR에 반영한 뒤 사용자 요청과 보존 필요에 따라 정리한다.

## 공통 입력과 결과

`host_operations.py --help`로 실제 옵션을 확인한다. `--host`는 필수이며 `--user`,
`--identity`, `--ssh-port`로 기존 SSH 인증을 사용한다. Windows 빌드 checkout에는 기존 `.venv`가
필요하다. `--computer`와 `--owner` 기본값은 `LSH_DESKTOP`, `lsh93`이고 실제 컴퓨터·SID와 대조한다.
설치 위치는 권장 기본 `C:\Program Files\HomeworkHelper`만 지원한다.

### SSH 이름과 실제 연결 주소

`--host`에는 명시적 IP, Tailscale의 장치 이름·전체 DNS 이름 또는 일반 전체 도메인을 전달한다. Tailscale 이름 입력은
공용 SSH 실행 경계가 기존 `src/core/tailscale.py`의 최신 peer 목록에서 정확히 한 장치를
찾고, 그 장치의 현재 IPv4(없으면 IPv6)를 OpenSSH의 `HostName`에 지정한다. OS DNS를 먼저
시도하지 않으며 개인 IP를 코드·설정에 고정하지 않는다. 원래 SSH 대상·사용자·키·포트와
host key 검증은 유지한다. host-operations의 모든 명령과 SSH testbench가 같은 경계를 사용한다.
`--user`를 생략한 기존 `user@host` 입력도 지원한다. `.ts.net` 밖의 일반 전체 도메인 이름은
기존 SSH의 DNS 경로를 유지한다. 짧은 장치 이름과 MagicDNS 이름은 Tailscale 대상이다.

이름 비교는 장치 이름, 전체 DNS 이름, DNS 이름의 첫 부분에 대한 대소문자 무시 완전 일치다.
일치 대상 없음·복수 일치·주소 없음·Tailscale 미준비는 SSH 실행 전에 명확히 실패한다.
온라인인 다른 PC로 전환하지 않고 offline 표시만으로 다른 주소를 선택하거나 Wake하지 않는다.
명시적 IP는 Tailscale 조회 없이 그대로 사용하며, dry-run은 실제 주소 조회·연결을 하지 않는다.
실행 실패·인증 실패·시간 초과 뒤 다른 주소로 자동 재전송하지 않는다.

MagicDNS가 tailnet에서 켜져 있어도 Mac의 `Use Tailscale DNS settings`가 꺼져 있으면 OS의
이름 조회는 일반 네트워크 DNS로 전달되어 짧은 이름과 전체 Tailscale 이름이 모두 실패할 수 있다.
이는 IP 연결이나 Tailscale 내부 DNS의 실패와 구분한다
([Tailscale의 장치별 DNS 설정](https://tailscale.com/docs/features/magicdns#disabling-magicdns)).
공용 도구는 이 OS 설정과 독립적으로 주소를 조회한다. 회사 DNS·Tailscale 설정·`/etc/hosts`를
자동 변경하지 않는다. DNS와 내부 peer 조회의 구분은 [SSH 진단 가이드](../remote/host-ssh-diagnostics-runbook.md#dns와-tailscale-주소-조회를-구분한다)를 따른다.

### lsh-desktop의 고정 작업 저장소

제품 소스 준비·빌드·설치는 기존 `C:\VSCode\Projects\HomeworkHelperServer` 한 곳을 사용한다.
`host_operations.py`의 `WINDOWS_REPO`가 실행 경로를 소유하며 `--repo` 선택 옵션은 제공하지 않는다.
다른 checkout·Temp 저장소를 만들거나 대체 경로로 자동 전환하지 않는다. 기존 저장소 또는 `.venv`가
없으면 중단하여 원인을 확인한다. 설치 폴더 `C:\Program Files\HomeworkHelper`와 구분한다.

`build.py`는 이 저장소에서 실행하며 맥이 전달한 `build.version.json`, 최종 `release/`와
`release/archives/`를 계속 사용한다. 작업 저장소를 이전할 때는 기존 변경·로컬 Git 이력·버전·패키지·
사용자 설정·서명을 먼저 확인하고 보존한다. 같은 상대 경로의 파일은 내용이 같을 때만 합치며 다른
내용을 조용히 덮어쓰지 않는다. 이전 자료의 검증 완료 후에만 폐기 저장소를 제거한다.

```bash
./.venv/bin/python tools/host_operations.py inspect \
  --host lsh-desktop --user lsh93
```

각 실행은 `artifacts/host-operations/<UTC 시각-실행 ID>/`에 `result.json`, `stdout.log`, `stderr.log`를
남긴다. stdout에 명령·결과·보고서 경로를 출력하고 실패는 종료 코드 1이다. 상세 로그를 재사용하고
같은 정보를 여러 SSH 호출로 반복 수집하지 않는다. 실패를 성공으로 숨기지 않는다.
결과 파일은 실행 증거이며 제품 상태나 배포 권위가 아니다.
고정 진단·검증 소스는 무손실 압축하여 SSH 입력으로 전달한다. 임시 코드를 다시 생성하지 않으며
제품 패키지의 복사·재포장과는 별개의 소스 전달이다. 통신 시간 초과도 실패 보고서에 남긴다.
시간 초과 때까지 받은 stdout/stderr는 같은 로그 파일에 원본 바이트로 보존한다. 끝이 잘린 UTF-8을
치환하지 않는다. 원격 프로세스가 종료 코드 0을 반환했어도 응답을 JSON 객체로 해석할 수 없으면
받은 stdout/stderr와 실패 보고서를 남긴다. 실패한 작업을 자동 재시도하지 않는다.

## 읽기 전용 운영 상태 수집

`inspect`는 source HEAD/branch/dirty, 빌드 버전, 설치 실행파일 해시, PID·경로·생성 시각·SID·세션·
상승 여부, 열린 게임 세션, 안전한 설정 항목, OBS 출력·설정 파일 해시, `ping`·`health`를 수집한다.
DB는 `mode=ro`로 열고 설정·인증 정보를 변경하지 않는다. 앱의 DB 초기화 모듈을 import하지 않는다.
OBS 비밀번호는 기존 reader로 연결할 때만 메모리에서 사용하고 결과에는 포함하지 않는다.
녹화·장면·인코더·OBS 설정을 쓰는 요청도 보내지 않는다.

API가 꺼져 있거나 DB가 손상되면 각각의 관측 결과로 반환한다. 수집 성공이 앱 준비 성공을 뜻하지 않는다.
설치 커밋은 파일 해시와 해당 패키지 payload 일치로 확인한다. checkout의 버전만으로 설치 버전을 확정하지 않는다.
추가 GUI 로그는 다음 명령으로 최근 1 MiB 안에서 필요한 행만 읽는다. 기존 제품의 redactor를
재사용하며 UTF-8 오류를 치환하지 않는다. 상태 보존 전에 재시작하지 않는다.

```bash
./.venv/bin/python tools/host_operations.py logs \
  --host lsh-desktop --user lsh93 --log-lines 80 --contains 'process_scan'
```

inspect 결과에는 로컬 HEAD·실제 공개 브랜치 HEAD와 Windows source를 구분한다. 서비스 실행
계정·시작 모드도 확인한다. 서비스 오류는 Windows Application Event Log에 기록되며 별도의
service.log가 있다고 추측하지 않는다.
문자열 필터는 과거 오류도 찾을 수 있다. 반환된 로그 시각을 현재 상태와 구분하고 최근 상태는
해당 날짜를 contains로 지정하거나 현재 실행 시각 이후의 행에서 확인한다.

<a id="명조젠존제-가챠-기록-파일-확인"></a>

### 명조·젠존제·스타레일 가챠 기록 파일 확인

명조·젠존제·스타레일의 백업 파일을 지정한다. 인증값·쿠키·조회 링크는 입력하지 않는다.
기본 실행은 로컬 파일 진단이다. 호스트에 없는 기록은 [가져오기 미리보기](#가챠-백업-미리보기와-가져오기)에서 확인한다.
반대로 호스트 기록으로 파일을 보완하려면 [WuWa Tracker](#명조-wuwa-tracker-뽑기-복원-파일-생성),
[StarDB](#젠존제-stardb-대조), [rng.moe](#젠존제-rngmoe-전체-복원-파일-생성) 중 해당 절차를 따른다.

- **명조 WuWa Tracker**의 `playerId`와 `pulls`를 읽는다. 행의 `group`과 `isSorted`는 그대로
  보존하며 고유 기록 ID로 간주하지 않는다.
- **젠존제 rng.moe** 백업(`game=zzz`, `version=1`)은 입력한 UID와 `bindUid`가 일치하는 프로필에서
  `items`를 가진 저장소가 하나여야 한다. `--server`에는 그 저장소의 `region` 코드를 그대로 쓴다.
  행의 `uid`는 기록 ID다. 계정 UID가 확인되지 않으면 자동으로 연결하지 않는다.
  원본 배너 유형과 13자리 `timestamp`를 보존한다. 밀리초를 UTC로 표현하며 게임 표시 시각과의 일치는 별도 확인한다.
- **StarDB 등 [UIGF 4 계열](https://uigf.org/en/standards/uigf.html) JSON**에서는 젠존제의
  `nap`, 스타레일의 `hkrpg` 중 지정한 게임과 UID에 맞는 프로필을 읽는다. `timezone`은
  UTC와의 시차를 시간 단위로 나타낸다.
  **신호 검색 원본 페이지**는 `list`의 각 행에 계정 `uid`가 필요하며 `region_time_zone`은 UTC+8과의
  차이로 해석한다. 원본 페이지는 게임을 자동 식별할 수 없으므로 젠존제 자료만 지정한다.
- **Star Rail Station DAT**는 `srs`로 시작하는 압축 백업의 워프 기록을 읽는다.
  `--game hsr`로 실행하고 `--srs-profile`을 생략하면 선택 가능한 프로필 번호를 안내한다.
  로컬 프로필 번호는 게임 UID와 별개다. 사용자가 해당 프로필과 연결할 실제 UID를 직접 입력하고
  서버를 확인한다. 게임 재설치는 필요 없다.
- 소녀전선2 발주 기록은 [EXILIUM을 처음 연결](#소녀전선2-exilium-처음-연결)한 뒤 호스트 대시보드에서 다룬다.
  이 명령줄 도구의 `--game gfl2`는 [공개 도감 등록](#가챠-품목의-공개-도감-등록)에만 사용한다.

예시의 서버와 파일명을 실제 대상에 맞게 바꾸고 UID는 실행 후 숨김 입력창에 입력한다.
비대화식 실행에서는 표준 입력 한 줄로 전달한다. UID를 명령행이나 파일명에 넣지 않는다.

```bash
python tools/gacha_history_probe.py --game wuwa --server asia --file wuwa.json
python tools/gacha_history_probe.py --game zzz --server asia --file zzz.json
python tools/gacha_history_probe.py --game zzz --server prod_gf_jp --file rngmoe.json
```

성공 시 종료 코드 0과 함께 선택 계정의 행 수(`record_count`)와 시간대·품목 ID·개별 배너 ID·
기록 ID가 각각 없는 행 수(`missing_*`)를 출력한다. 한 행에 여러 누락이 있을 수 있다.
`server_verified=false`이면 파일만으로 서버를 확인할 수 없다. 파일이나 계정 확인 실패 시
종료 코드 2와 고정 오류 문구를 반환한다. 이 검사는 통신·저장 없이 파일만 읽으므로
전체 이력의 완전성과 자동 갱신 여부는 확인할 수 없다(`automation=unverified`).

#### 가챠 백업 미리보기와 가져오기

이 기능을 포함한 호스트 API가 실행 중인 PC에서 사용한다. 파일은 한 번 읽고 같은 PC의
호스트 API에만 보낸다. 백업 파일은 최대 16 MiB이며 DAT의 압축 해제 결과에도 크기 제한이 있다.
호스트 API의 포트는 기존 `HH_API_PORT` 설정을 따른다.

```bash
python tools/gacha_history_probe.py --game wuwa --server asia --file wuwa.json --preview
python tools/gacha_history_probe.py --game zzz --server prod_gf_jp --file rngmoe.json --apply
python tools/gacha_history_probe.py --game hsr --server asia --file warps.dat --srs-profile 1 --confirm-server --apply
```

- `--preview`는 마스킹된 UID, 게임·서버, UTC 기준 기간, 전체·신규·중복·보류 건수와 사유를 보여 준다.
  서버가 파일에 없으면 사용자가 해당 계정의 서버를 직접 확인한 뒤 `--confirm-server`를 추가한다.
  파일에 명시된 서버나 계정과 선택이 다르면 이 옵션을 사용해도 가져올 수 없다.
- 젠존제의 StarDB와 rng.moe 백업은 같은 계정에 하나씩 가져온다. 미리보기에 `time_shifted`가
  보이면 시각이 8시간 달라도 기존 기록을 유지한 건수이며 이미 중복(`duplicates`)에 포함되어 있다.
  같은 [중복 판정](../data-safety-policy.md#백업-파일-가져오기)은 [rng.moe 전체 복원 파일 생성](#젠존제-rngmoe-전체-복원-파일-생성)에도 적용한다.
- `--apply`도 먼저 미리보기를 표시한다. 보류가 없을 때만 확인 문구가 나온다.
  정확히 `가져오기`를 입력하면 반영된 신규 건수(`inserted`)가 표시된다.
  다른 입력이나 입력 종료는 취소로 처리하며 종료 코드 0을 반환한다.
- 보류, 충돌, 연결 오류 등으로 반영을 확인할 수 없으면 종료 코드 2를 반환한다.
  연결이 끊긴 경우 같은 파일을 다시 미리 보고 [저장 및 복원 규칙](../data-safety-policy.md#가챠-기록의-저장과-복원)에
  따라 신규·중복 건수를 확인한다. 가져온 기록을 외부 사이트에 업로드하지 않는다.

#### 명조 WuWa Tracker 뽑기 복원 파일 생성

[WuWa Tracker 데이터 설정](https://wuwatracker.com/ko/settings?category=data)에서 **뽑기 전용 JSON**을
내려받아 원본을 보관한다. 프로필 백업은 사용할 수 없다. 호스트 API가 실행 중인 PC에서 서버와 파일명을
바꾸고 UID는 숨김 입력창에 입력한다. 아래 예시는 파일에 서버가 없어 직접 아시아 서버임을 확인한 경우다.
서버를 확인하기 전에는 `--confirm-server`를 생략한다. 이때 파일에 서버가 없으면 대조가 보류된다.

```bash
python tools/gacha_history_probe.py --game wuwa --server asia --file wuwatracker-pulls.json --confirm-server --wuwatracker-preview
```

선택한 계정의 호스트 기록(`total`) 중 일치(`matched`), 추가 가능(`ready`), 보류(`held`) 건수와 사유를
확인한다. [배너와 시각이 같은 묶음](../data-safety-policy.md#명조-wuwa-tracker-뽑기-백업-보완)을 통째로
보완할 수 있을 때만 아래 명령으로 새 파일을 만든다.

```bash
python tools/gacha_history_probe.py --game wuwa --server asia --file wuwatracker-pulls.json --confirm-server --wuwatracker-export restored-wuwatracker-pulls.json
```

다시 표시된 집계를 확인하고 `저장`을 입력한다. 저장 성공, 취소, 추가할 기록 없음은 종료 코드 0이다.
보류·충돌·입력 오류·연결 실패·저장 실패는 종료 코드 2다. 기존 파일은 덮어쓰지 않는다.
위 파일명은 예시다. **로컬 기록을 복원하려면** [WuWa Tracker 데이터 설정](https://wuwatracker.com/ko/settings?category=data)에서
[튜닝 기록 가져오기](https://github.com/wuwatracker/i18n/blob/main/ko.json#L560-L575)를 열고 새 파일을 선택한다.
도구가 파일을 업로드하거나 사이트 통계에 반영하지 않는다.

#### 젠존제 StarDB 대조

StarDB에 빠진 기록을 찾아 제출 파일을 만든다. [대조 기준과 공개 범위](../data-safety-policy.md#젠존제-기록과-stardb-내보내기-파일-대조)를
먼저 확인한다. 도구가 직접 사이트에 로그인하거나 기록을 올리지는 않는다.

| 보충할 기록 | 대조·저장 옵션 | 제출 파일 예시 | 직접 제출할 화면 |
|---|---|---|---|
| 과거 기록 | 기본값 또는 `--stardb-format uigf` | `past-pulls.json` | [StarDB의 UIGF 가져오기](https://stardb.gg/en/uigf-import) |
| 최근 기록까지 포함 | `--stardb-format rng` | `recent-pulls.json` | [StarDB의 rng.moe 가져오기](https://stardb.gg/ko/zzz/rngmoe-import) |

두 형식 모두 `--file`에는 StarDB에서 내려받은 UIGF 4.1 JSON 파일을 지정한다. RNG 제출 파일은
호스트가 StarDB용으로 만든 호환 파일이므로 rng.moe 백업 복원에는 사용할 수 없다.
아래 예시의 서버와 파일명을 바꾸고 **단계마다 선택한 형식에 해당하는 한 줄만** 실행한다.
UID는 숨김 입력창에 입력한다. 사이트 파일에 서버 정보가 없으면 계정의 서버를 직접 확인한 뒤
해당 명령에 `--confirm-server`를 추가한다.

**1. 호스트 API가 실행 중인 PC에서 먼저 대조한다.**

```bash
python tools/gacha_history_probe.py --game zzz --server prod_gf_jp --file stardb.json --stardb-preview
python tools/gacha_history_probe.py --game zzz --server prod_gf_jp --file stardb.json --stardb-preview --stardb-format rng
```

종료 코드 0이면 호스트 기록의 전체·일치·후보·보류 건수와 보류 사유를 확인할 수 있다.
후보 수는 사이트 파일을 내보낸 시점을 기준으로 한다.

**2. 같은 PC에서 제출할 기록을 새 파일로 저장한다.**

```bash
python tools/gacha_history_probe.py --game zzz --server prod_gf_jp --file stardb.json --stardb-export past-pulls.json
python tools/gacha_history_probe.py --game zzz --server prod_gf_jp --file stardb.json --stardb-export recent-pulls.json --stardb-format rng
```

도구가 응답의 형식·계정·후보 건수를 확인한다. 현재 대조 결과와 공개 안내를 확인한 뒤
정확히 `내보내기`를 입력한다. 제출 파일에는 선택한 계정의
UID와 개별 획득 기록이 들어가므로 안전하게 보관한다. 보류된 항목은 제외하고 기존 파일은 덮어쓰지 않는다.
저장 성공, 취소 또는 모두 일치하여 후보가 없으면 종료 코드 0이다. 취소하거나 후보가 없으면 파일을
만들지 않는다. 보류 사유로 후보가 전혀 없거나 파일 생성에 실패하면 종료 코드 2다.

**업로드한 기록은 다른 사용자에게 공개될 수 있다.** 사이트에 로그인해 일반 가져오기로 해당 UID를 미리
연결하고, 공개 범위에 동의할 때만 위 표에서 선택한 화면을 열어 해당 파일을 직접 제출한다.
RNG 화면에서 프로필을 고를 때는 `HomeworkHelperServer`를 선택한다.
제출 전에 받은 `stardb.json`과 실제 제출 파일은 그대로 두고, 사이트에서 다시 내보낸 백업을
별도 파일 `stardb-after.json`으로 받는다.

**3. 제출한 파일과 새 백업을 로컬에서 비교한다.**

```bash
python tools/gacha_history_probe.py --game zzz --server prod_gf_jp --file stardb-after.json --stardb-verify past-pulls.json
python tools/gacha_history_probe.py --game zzz --server prod_gf_jp --file stardb-after.json --stardb-verify recent-pulls.json
```

이 단계에는 호스트 연결이 필요 없다. 제출 파일 형식을 자동으로 판별하므로 `--stardb-format`은 제외한다.
위 명령은 이전부터 있던 기록도 일치 건수에 포함한다.

**신규 추가와 기존 이력 보존을 함께 확인하려면** 다음처럼 `--stardb-before`에 제출 전 백업을 지정한다.
`--stardb-verify`에는 실제 제출 파일, `--file`에는 제출 후 다시 받은 백업을 지정한다.
이 옵션은 `--stardb-verify`와 함께만 쓸 수 있으며 UIGF 제출 파일에도 같은 방식으로 적용한다.

```bash
python tools/gacha_history_probe.py --game zzz --server prod_gf_jp --file stardb-after.json --stardb-verify recent-pulls.json --stardb-before stardb.json
```

[선택한 대조 기준](../data-safety-policy.md#젠존제-기록과-stardb-내보내기-파일-대조)을 모두 충족하면
`status=confirmed`와 종료 코드 0을 반환한다. 일부만 일치하면 `partial`, 일치하지 않거나 모두 일치해도
신규 추가·기존 이력 보존 기준을 통과하지 못하면 `unverified`로 표시하며 종료 코드는 2다.
다른 기록의 추가나 기존 기록의 변경·유실 등으로 결과가 불확실하면 추가 제출과 재전송을 멈추고
전후 백업과 제출 파일을 확인한다. 입력 오류로 종료 코드 2가 나오면 파일·계정·서버를 확인하고,
대조나 생성 단계라면 로컬 호스트 연결도 확인한다.

#### 젠존제 rng.moe 전체 복원 파일 생성

[rng.moe 설정](https://zzz.rng.moe/en/settings)에서 **최신 전체 백업**을 내려받아 원본을 보관한다.
호스트에서 만든 StarDB 제출용 RNG 파일은 여기서 쓸 수 없다. 호스트 API가 실행 중인 PC에서
서버와 백업 파일명을 바꿔 아래 명령을 실행한다. UID는 숨김 입력창에 입력한다.

```bash
python tools/gacha_history_probe.py --game zzz --server prod_gf_jp --file rng-backup.json --rngmoe-preview
```

선택한 계정의 호스트 기록(`total`) 중 백업과 일치(`matched`), 추가 가능(`ready`), 보류(`held`) 건수와 사유를
확인한다. 해당하는 경우 8시간 차이가 있는 중복(`time_shifted`)과 순번이 바뀌는 기존 기록(`renumbered`)도
나온다. [대조와 보존 기준](../data-safety-policy.md#젠존제-rngmoe-전체-백업-보완)에 따라 추가할 기록이
있으면 공개 배너 설정을 조회한다. 미리보기는 파일을 쓰지 않는다.

```bash
python tools/gacha_history_probe.py --game zzz --server prod_gf_jp --file rng-backup.json --rngmoe-export rng-restored.json
```

내보내기는 다시 대조한 결과를 보여 준다. **rng.moe에서 이 파일을 복원하면 모든 프로필이 교체된다.**
백업 이후 기록이나 설정이 바뀌었다면 최신 백업을 다시 받아 진행한다. `저장`을 입력하면 표시된 결과를
새 파일로 저장한다. 도구가 사이트에 제출하거나 복원하지 않는다.

저장 성공, 신규 없음, 취소는 종료 코드 0이다. 보류·충돌, 입력·연결 오류, 기존 파일명 지정이나
쓰기 실패는 종료 코드 2다. 일부 기록만 추가한 파일은 만들지 않는다.

### 젠존제 사이트 선택과 처음 연결

Windows 호스트의 **가챠 기록 → 젠레스 존 제로**에서 기존 계정을 선택한다.
계정이 없으면 [수집 대상을 지정](#가챠-수집-대상-설정과-조회)하거나 [백업을 가져온다](#가챠-백업-미리보기와-가져오기).
소스에서 실행할 때는 [Windows 개발 환경 준비](build-guide.md#windows-개발-환경-준비)를 먼저 마친다.

처음에는 **rng.moe ▾** 옆에 **↑**와 **↓**가 보인다. 화살표를 누르면 표시된 사이트로 즉시 실행한다.
**↓**는 사이트에서 호스트로, **↑**는 호스트에서 사이트로 누락된 기록을 보충한다.

1. 처음 연결하거나 로그인이 만료됐다면 사이트 이름을 눌러 중앙 대화상자를 연다.
   **rng.moe** 또는 **StarDB**를 선택하고 **Firefox 연결**을 누른다.
2. 호스트에서 열린 전용 Firefox에서 **rng.moe**에 로그인해 기존 기록을 동기화하거나 전체 백업을 직접 복원한다.
   **StarDB**는 로그인해 같은 계정의 기록을 확인한다. **복원하거나 ↑로 보완하면 rng.moe의 모든
   프로필과 설정이 교체되고 연결된 Google Drive에도 영향을 줄 수 있다.** 최신 백업을 따로 보관한다.
3. 계정과 서버, 기록을 확인하고 10분 안에 창을 닫는다. 이때는 아직 호스트와 기록을 주고받지 않는다.
   **StarDB**로 바꾸려면 서버와 계정, 기록 공개 가능성을 확인하고 **이 사이트 사용**을 누른다.
   계정 화면을 다시 열면 기본 사이트인 rng.moe가 표시된다.
4. 표시된 사이트를 확인한 뒤 원하는 화살표를 한 번 누른다. 추가·보류 건수와 기존 기록의 중복 또는 일치 건수를 확인한다.
   결과가 불확실하면 다시 누르기 전에 양쪽의 기록을 확인한다. 다른 사이트로 자동 전송하지 않는다.

직접 파일을 쓰려면 사이트 이름을 눌러 **↑ 파일 만들기** 또는 **↓ 파일 가져오기**를 선택한다.
[파일로 작업하기](../data-safety-policy.md#젠존제-stardb와-rngmoe-파일)와
[사이트 동기화의 적용 범위와 확인 기준](../data-safety-policy.md#젠존제-사이트-동기화)을 구분한다.

### 소녀전선2 EXILIUM 처음 연결

Windows 호스트의 **가챠 기록 → 소녀전선2**에서 시작한다. 설치본은 전용 Firefox를 포함한다.
소스에서 실행할 때는 [Windows 개발 환경 준비](build-guide.md#windows-개발-환경-준비)를 먼저 마친다.

1. **↓**를 누른다. 전용 브라우저에 기록이 없거나 연결이 필요하면 중앙 대화상자에서 **Firefox 연결**을 누른다.
2. Windows 호스트에 열린 전용 창에서 EXILIUM에 로그인하고 기존 기록을 동기화한다.
   로그인하기 어려우면 [EXILIUM 설정](https://exilium.xyz/ko/settings)에서 본인의 최신 전체 백업을 한 번 직접 복원할 수 있다.
   전체 복원은 그 창의 모든 프로필을 교체하므로 기존 자료부터 확인한다.
3. 발주가 있는 계정과 기록을 확인하고 10분 안에 전용 창을 닫는다. 대화상자를 닫고 **↓**를 다시 누른다.
   창을 닫았다는 안내가 뜬 시점에는 아직 가져오기를 실행하지 않은 상태다.

이후에는 **↑** 또는 **↓**를 한 번 누르면 중앙 대화상자에 추가 건수와 이미 일치한 건수가 표시된다.
결과를 확인할 수 없다는 안내가 나오면 재시도 전에 양쪽의 기록을 확인한다.
[계정 선택·전송 범위와 반영 확인 기준](../data-safety-policy.md#소녀전선2-exilium-발주-기록)을 따른다.

### 가챠 품목의 공개 도감 등록

명조·젠존제·소녀전선2는 저장된 가챠 기록을 기준으로 [품목 이름과 그림](../data-safety-policy.md#품목-이름과-그림)을
호스트가 자동으로 보완한다. 평소에는 따로 실행할 명령이 없다.

특정 품목을 직접 등록하거나 갱신하려면 호스트 API를 실행한 PC에서 다음 명령 중 하나를 사용한다.
순서대로 명조 기염, 젠존제 엘렌, 소녀전선2 보이마스티나의 예다. 계정 연결이나 게임 실행은 필요 없다.

```bash
python tools/gacha_history_probe.py --game wuwa --catalog-item 1404
python tools/gacha_history_probe.py --game zzz --catalog-item 1191
python tools/gacha_history_probe.py --game gfl2 --catalog-item 1066
```

`--catalog-item`에는 공개 도감의 품목 ID를 넣는다. 서버·백업 파일·수집 설정 옵션은 함께 쓸 수 없다.
스타레일은 도감 등록을 지원하지 않는다.

성공하면 한국어 이름(`name`), 종류(`kind`), 등급 코드(`rank`), 큰 그림 유무(`hero`)를 출력한다.
대시보드를 새로고침하면 해당 품목의 과거 기록에도 반영된다. 종료 코드 2가 나오면
호스트 연결과 공개 도감의 품목 ID를 확인하고 같은 명령으로 다시 등록할 수 있다.

### 소녀전선2 무기 고화질 그림 등록

호스트는 [도감에 없는 무기 그림](../data-safety-policy.md#품목-이름과-그림)을 자동으로 찾는다.
이미 등록된 공개 그림을 고화질로 교체하거나 특정 무기를 미리 등록하려면 아래 도구를 쓴다.
게임 실행, 호스트 API, 계정 연결은 필요 없다. `gfl2-client` 출처를 인식하지 못하는 구버전 호스트는
새 그림을 표시하지 못하고 자동 보완 중에 기존 파일을 분리할 수 있다. 구버전을 쓰는 동안에는
`--catalog-dir`로 지정한 도감 사본에서만 적용한다.

도구는 [호스트 의존성](../../requirements.txt)을 설치한 Python 가상환경에서 실행한다.
Windows 설치본의 자동 보완에는 별도 패키지 설치가 필요 없다.

아래 명령은 차례대로 현재 도감의 무기 전체를 미리 보고, 두 품목만 미리 보고, 두 품목을 저장한다.
처음 등록하는 무기도 `--item-id`로 지정할 수 있다. 전체를 적용하려면 첫 명령에 `--apply`를 붙인다.

```bash
python tools/gfl2_weapon_art.py
python tools/gfl2_weapon_art.py --item-id 10331 --item-id 10332
python tools/gfl2_weapon_art.py --item-id 10331 --item-id 10332 --apply
```

- `--data-dir`로 `GF2_Exilium_Data` 폴더를 지정한다. 생략하면 마지막 실행 경로를 찾는다.
  그 아래 `LocalCache/Data/Table`의 품목표와 `LocalCache/Data/AssetBundles_Windows` 바로 아래의
  `.bundle` 파일을 사용한다. 현재 판독 대상은 한국판 Unity 2019.4.29f1 형식이다.
- `--catalog-dir`은 `gfl2` 폴더를 담는 도감 루트다. 생략하면 앱 데이터의 `gacha_catalog`를 쓴다.
- `적용 가능`은 미리보기 결과다. 저장한 품목은 다음 실행부터 `기존 유지`로 표시하며 다시 추출하지 않는다.
  `보류`가 나오면 품목표와 그림이 일치하는지, 설치 데이터가 모두 내려받아졌는지, 도감이 바뀌었는지 확인한 뒤
  해당 ID만 다시 실행한다. 다른 품목의 저장 결과는 유지된다.
- 종료 코드 0은 정상 종료, 1은 보류 품목 있음, 2는 입력·경로·실행 환경 오류다.

### 가챠 수집 대상 설정과 조회

Windows 호스트 앱과 로컬 API가 실행 중인 PC에서 해당 게임을 등록한다. 명조와 젠존제는 프리셋을 사용한다.
게임별로 수집할 캐릭터를 한 번 지정한다. [수집과 복원 규칙](../data-safety-policy.md#가챠-수집-대상과-갱신)에
따라 호스트를 다시 켜도 선택이 유지된다. 스타레일은 위의 백업 가져오기를 사용한다.

```bash
python tools/gacha_history_probe.py --game zzz --server prod_gf_jp --enable-auto
python tools/gacha_history_probe.py --game wuwa --server asia --enable-auto
python tools/gacha_history_probe.py --game gfl2 --server haoplay-kr --enable-auto
```

원하는 게임의 명령만 실행한다. 예시의 서버 코드를 실제 서버에 맞게 바꾸고 숨김 입력창에
UID를 입력한 뒤 `활성화`로 확인한다. 다른 캐릭터로 변경할 때도 같은 명령을 쓴다.
출력의 `enabled`는 해당 게임의 수집 허용 여부를 나타낸다. 이력 조회의 성공 여부는 별도로 확인한다.

- **소녀전선2**는 결과를 받을 계정을 지정한다. 위 서버 코드는 예시다. 게임사에서 발주 결과를
  가져오는 기능은 별도로 연결해야 한다. [호스트의 등록 및 저장 조건](../data-safety-policy.md#가챠-수집-대상과-갱신)을 확인한다.
- **젠존제**는 기존 HoYoLAB에 연결된 캐릭터의 서버 코드를 지정한다. 호스트에서 게임이
  꺼져 있어도 자동으로 갱신한다. 이전에 가져온 이력과 합치려면 같은 서버 코드와 UID를 쓴다.
- **명조 글로벌 PC판**은 아시아(`asia`), 동남아시아(`sea`), 홍콩·마카오·대만(`hmt`)을 지원한다.
  Windows 호스트는 게임이 실행 중일 때 게임 로컬 로그를 확인해, 게임 안에서 기록 화면을 열면
  다음 30초 주기 안에 자동으로 조회한다. 게임 경로는 프리셋에 등록한 실행 경로에서 찾는다.
  호스트가 실행을 확인하기 전에 연 기록 화면은 쓰지 않으므로, 반영되지 않았다면 기록 화면을 다시 연다.
  수동으로 한 번 조회하려면 기록 화면을 열고 아래 명령을 실행한 뒤 본인의 현재 기록 링크를 숨김
  입력창에 전달한다. 비대화식 실행은 표준 입력 한 줄을 읽는다. 링크를 명령행 인수나
  파일, 채팅, 로그에 남기지 않는다.

```bash
python tools/gacha_history_probe.py --game wuwa --live
```

명조는 한 번 실행할 때 게임사 서버에서 배너 유형 1~13을 조회하고 추가한 건수(`inserted`)를 출력한다.
게임을 다시 실행했거나 링크가 만료됐다면 현재 실행에서 연 기록으로 다시 시도한다.

수집을 중단하려면 아래에서 해당 게임의 명령을 실행하고 `해제`를 입력한다.
해제 후에도 과거 기록은 남는다.

```bash
python tools/gacha_history_probe.py --game zzz --disable-auto
python tools/gacha_history_probe.py --game wuwa --disable-auto
python tools/gacha_history_probe.py --game gfl2 --disable-auto
```

#### 실제 게임의 갱신 확인

실제 연동을 시험할 때는 게임별로 아래 네 조건에서 필요한 동작과 일치 여부만 남긴다.
기록 화면을 열기 전에 갱신 결과를 먼저 확인하고, 이후 게임의 같은 계정·서버에서
배너별 품목·시각·순서와 같은 시각의 중복 횟수를 대조한다.

| 조건 | 확인할 동작 |
|---|---|
| 첫 연결 | 명조에서 기록 화면을 열어야 하는지, 젠존제에서 계정 연결만으로 조회되는지 확인한다. |
| 같은 실행 중 재조회 | 게임을 켜 둔 채 새로 반영된 이력이 별도 명령 없이 보이는지 확인한다. |
| 게임 재실행 | 다시 실행한 뒤 기록 화면을 열거나 재연결하지 않아도 새 기록이 반영되는지 확인한다. |
| 조회 권한 만료 후 | 실제 만료가 확인된 뒤 재인증 없이 다음 기록이 반영되는지 확인한다. |

첫 연결 이후 세 조건이 모두 일치하면 무인 갱신으로 판정한다. 조작해야 갱신되면 해당 동작을,
파일로만 확인했으면 파일 전용으로 기록한다. 새 이력이나 만료를 관찰하지 못한 조건은 미검증으로 남긴다.

### 명조 글로벌 아시아 자원 읽기 시험

제품의 명조 연동은 Windows 공식 런처에 로그인한 뒤 자원/출석 관리 → 계정/토큰 →
명조 / 글로벌 아시아에서 `런처에서 계정 확인` → 계정 선택 → `선택 계정 연결`로 설정한다.
연결 변경과 `연동 해제`도 같은 관리 화면에서 수행한다. 게임 편집에서는 추적 사용 여부와
명조 자원만 선택하며, 저장 후 현재 자원을 조회한다. 이미 추적 중인 게임은 계정 연결을
확정하면 바로 갱신되므로 게임 편집을 다시 저장하지 않는다. 이전 버전의 게임별 계정 선택은
기존 게임 ID와 세션 기록을 유지한 채 제공자 설정으로 옮긴다. 해제는 앱 연결만 끊고 공식
런처의 로그인 캐시는 유지한다.

기본 실행은 캐시·네트워크·SSH에 접근하지 않는 dry-run이다. 실계정 읽기 시험이 승인된
경우에만 `--live`를 붙이고, 기존 SSH 대상·사용자와 런처 캐시를 소유한 Windows 사용자를
`--host`, `--user`, `--owner`로 명시한다. 이 도구는 위 공용 SSH 경계와 고정 저장소의
`.venv` Python을 재사용하며 동일 소스를 stdin으로 전달한다. 원격 파일·checkout·예약 작업을
만들지 않고, 지정 사용자의 SID·프로필에서 Roaming AppData를 확인한다.

```bash
./.venv/bin/python tools/wuwa_resource_testbench.py
./.venv/bin/python tools/wuwa_resource_testbench.py --live \
  --host "$HOST_TARGET" --user "$SSH_USER" --owner "$WINDOWS_OWNER"
```

실행은 고정 글로벌 서버의 계정 조회·아시아 자원 조회 두 번으로 제한한다. 여러 캐시 계정이
있으면 `account_selection_required`로 중단하며 `--account-index`에 1부터 시작하는 번호를
명시해야 한다. 각 HTTPS 대기 제한은 기본 10초(`--timeout`, 1~20초)이며 자동 재시도·로그인·
토큰 갱신·게임 조작·DB/캐시 저장은 하지 않는다. 인증값·UID·닉네임·캐시 경로·원본 응답·
전송 예외는 출력하지 않는다. 성공은 일반·저장 자원의 수량·최대치·회복 관련 시간 6개 필드가
모두 숫자로 확인된 경우이며, 회복 시간의 단위·응답 신선도·인증 수명까지 검증했다는 뜻은 아니다.

## 소스 준비·빌드·설치

### 설치 전 미디어·사이드바 검수

명시적으로 실호스트 검수가 허용되면 공개된 현재 커밋을 `prepare-source`로 준비한 뒤 실행한다.
설치본은 교체하지 않으며 지정 사용자 InteractiveToken에서 일반 권한으로 실행한다.

```bash
./.venv/bin/python tools/host_operations.py media-qa \
  --host lsh-desktop --user lsh93 --scenario observe --prepare-runtime
./.venv/bin/python tools/host_operations.py media-qa \
  --host lsh-desktop --user lsh93 --scenario preview
```

`--prepare-runtime`은 처음 필요한 경우에만 고정 저장소 `.venv`에 `requirements.txt`를 설치한다.
제품 빌드·서명·설치는 수행하지 않는다. pip 전체 출력은 Windows 저장소의
`artifacts/media-qa-requirements.log`에서 확인한다. `observe`는 자동 옵션을 모두 끈 실제
미디어 runtime·전경 창·WASAPI 세션을 관측하고 종료한다. GSMTC에서 빈 세션 목록을 정상적으로
받으면 유효한 관측으로 처리하며, 성공 응답을 한 번도 받지 못하면 `gsmtc` 단계의 실패를 기록한다.
`preview`는 실제 SidebarWidget에
표시 필드만 읽은 fixture를 주입하며 모든 조작을 차단한다. AppData·LocalAppData·앱 상태 경로를
제품 모듈 import 전에 격리하고, 운영 자격 증명과 DB writer를 사용하지 않는다.

결과에는 단계별 native 오류·정리 결과 또는 작업 영역/760/1080 높이의 PNG·DPR·컨트롤 좌표·
스크롤 범위가 포함된다. 미디어 JSON에는 표지 원본 바이트 대신 `artwork_bytes` 크기만 기록하고,
곡 정보·타임라인·실제 Spotify 믹서 관측값을 함께 보존한다. PNG는 같은 로컬 실행 보고서에 저장한다. 위젯 PNG는 실제 Windows
폰트·레이아웃의 근거이며 DWM이 배경과 합성한 Acrylic 품질의 증거는 아니다.
`audio`는 매우 낮은 소리의 자기 소유 WAV 프로세스로 실제 WASAPI의 전경·배경·사용자 음소거·
0%와 55%를 확인하고 초기 음량을 복원한다. `focus`는 자기 소유 비활성 Qt 창에 한 번 전환한 뒤
실제 foreground PID와 중복 요청 부재를 확인하고 원래 창을 복원한다. 두 fixture는 정상 종료하며
90초 자체 상한을 둔다. 운영 게임 실행·DB 이용 기록을 만들지 않는다.

`focus-compare`는 실제 게임 시험을 명시적으로 허용받은 경우에만 사용한다. 운영 DB의 등록 ID·
이름·감시 경로를 읽기 전용으로 읽고, 같은 사용자 세션에서 정확히 하나의 실행 대상을 선택한다.
게임이 없으면 최대 60초 동안 시작을 관측하며, 제품과 같이 동일한 후보 창이 1초간 유지된 뒤
비교한다. 게임 실행·종료 자체는 수행하지 않는다.
같은 일반 권한 검수 프로세스에서 입력 없는 GUI/worker 호출과 검수 창의 실제 버튼 클릭 후
GUI/worker 호출을 비교한다. API 반환값과 250ms 뒤 실제 foreground를 따로 기록하며, 스레드
차이와 입력 문맥 차이를 혼동하지 않는다. `focus-progress.json`은 같은 원격 검수 폴더의 중간
진행 근거이며 최종 결과는 공통 보고서에 남긴다. 전체 90초 안에 창을 닫고 원래 foreground
복원을 한 번 시도한다. 게임·설치본은 종료하지 않으며 가짜 입력이나 OS 정책 변경을 사용하지 않는다.

`focus-uia`는 같은 실제 게임과 자기 소유 일반 권한 Qt 창에 Windows UI Automation의
`SetFocus`를 각각 한 번 요청한다. 별도 MTA 스레드에서 연결 500ms·작업 1500ms 제한을
설정하고, 오류/HRESULT·정상 반환·250ms와 1초 뒤 실제 foreground를 구분한다. 게임 대상은
위와 같은 읽기 전용 등록·실행 identity 검증을 거치며 보이는 창이 하나인 경우에만 요청한다.
정리 완료를 뜻하는 `ok`를 전환 성공으로 해석하지 않는다. 가짜 입력·UIAccess·권한·Windows
설정 변경이나 제품 대체 경로를 추가하지 않으며, 시험 창 종료 후 원래 foreground 복원을 시도한다.

`focus-lifecycle`은 게임 실행 전에 시작한다. 읽기 전용 등록 목록과 빈 baseline에서 최대 20초
동안 새 실행을 기다린 뒤 같은 실행의 창을 125초 동안 250ms 간격으로 관측한다. 실제 제품의
120초 자동 포커싱 정책을 그대로 실행하고 첫 창 출현에서 멈추지 않는다. HWND·owner·style·
cloaked·전경과 입력 시각의 변화, 검증된 자식 관계, 요청 수락과 250ms 뒤 실제 전경 및 최초
마감 경과를 같은 `focus-lifecycle-progress.json`에 남긴다. 입력 시각으로 사용자 의도를 단정하지 않는다.
총 150초 이내 종료하며 게임 실행·종료·추가 전환·가짜 입력·운영 설정 변경은 수행하지 않는다.
처음 전경이 설치 GUI라면 기본 설치 경로·현재 SID·세션이 일치할 때만 해당 PID를 UI 소유자로
사용하고, 실제 네이티브 호출자인 검수 PID와 구분한다. 호스트 자동 숨김 흐름을 같은 조건으로 관찰한다.
실제 게임 실행·종료는 승인된 기존 제품 경로로 따로 수행한다. 관측 완료를 포커싱 성공이나
최종 로그인 화면 인식 성공으로 확대하지 않는다.

`prepare-spotify`는 실제 제품의 명시적 준비 요청을 한 번 실행하고 최대 60초 동안 실제 Spotify
세션 또는 준비 오류를 기다린다. 기존 프로세스가 있으면 URI 실행 0회도 정상이다.
`uri_requested=false`일 때 `uri_accepted=null`이며, 새 실행을 요청했다면 수락 여부를 별도로
기록한다. 세션 관측과 정리 성공만으로 준비 오류를 숨기지 않는다. 재생은 요청하지 않는다.

Spotify의 시작 창 표시 문제를 명시적으로 조사할 때는 `spotify-window-observe`로 현재
사용자 세션의 검증된 Spotify 프로세스·창·미디어 상태를 먼저 기록한다. UI Automation의
메뉴 이름은 제한된 시간 안에서 읽기만 하며 클릭·재생·프로필 설정 변경은 하지 않는다.
`spotify-window-open`은 고정 URI를 한 번 열고 기본 10초 동안 관측한다. 최초 관측에서 Spotify가
완전히 종료돼 있었다면 기동 지연을 포함해 최대 60초까지 관측하며, 10초 이후 같은 창이 마지막
3개 관측에서 표시·복원된 상태로 유지되면 종료한다. 추가 URI 요청이나 자동 재시작은 하지 않는다.
이 시나리오는 격리된 실제 미디어 패널의 Spotify 버튼을 눌러 `open` 명령과 제품 runtime을
거쳐 일반 표시 URI를 요청한다. `[BGM 자동]`의 우클릭 메뉴 구성과 토글 불변도 같은 패널에서
확인하며 검수 메뉴의 화면 표시는 억제한다. URI 수락과 실제 Spotify 창의 표시·최소화 해제를
구분한다. Play·DJ·음량 요청은 적용하지 않으며 시작 전 프로세스 유무로 cold/warm을 구분한다.
`spotify-window-minimize`와 `spotify-window-close`는 유일한 표시 창의 identity를 재확인한 뒤
각각 비활성 최소화 또는 정상 닫기를 한 번 요청하고 약 5초 동안 관측한다.
닫기는 Spotify 자체 설정에 따라 트레이로 이동하거나 종료될 수 있다. 창의 표시·최소화 상태와
프로세스·실제 재생 상태를 따로 남겨 명령 접수·관측 완료를 최소화 유지나 트레이 재생 성공으로
해석하지 않는다. 이 창 시험은 명시적으로 승인된 범위에서만 진행하며 시작 전 상태와
시험 뒤 남긴 상태를 별도로 보고한다. Play·음량·설정 변경·강제 종료·자동 재전송은 수행하지 않는다.
완전 종료가 필요한 시작 시험에서는 Spotify 자체 메뉴의 정상 종료와 실제 프로세스 부재를
확인한다. UI Automation 메뉴가 정상 동작하지 않으면 사용자에게 정상 종료를 요청하며,
이름 없는 버튼·종료 명령 ID·단축키를 추측하거나 강제 종료하지 않는다.
`spotify-window-startup`은 기존 Spotify가 없을 때만 실제 준비·DJ URI·Play 경계를 실행한다.
첫 최소화 뒤의 복원을 관측하고, 최초 최소화에서 5초 뒤 최소화·10초 뒤 닫기를 각각 한 번
비교한 후 15초까지 상태를 기록한다. 전체 45초 상한이며 새 프로세스의 identity만 사용한다.
이 시나리오는 실제 재생을 요청하므로 별도 미디어가 재생 중이면 시작하지 않는다.
시험 뒤 Spotify의 실행·표시·재생 상태를 명시하며 자동 재시작이나 기존 설정 변경은 하지 않는다.
`spotify-window-startup-close`는 같은 cold 준비 흐름에서 첫 표시 창에 닫기만 한 번 요청한 뒤
15초 동안 추가 창 조작 없이 관측한다. 첫 닫기가 시작 중의 복원을 막는지와 재생 유지 여부를
별도로 판단하며, 창이 다시 나타나도 자동으로 다시 닫지 않는다.
`spotify-window-startup-delayed-close`는 첫 표시 창에서 최소 5초가 지나고 Spotify의 실제
Playing을 확인한 뒤 닫기를 한 번 요청한다. 이후 15초 동안 추가 창 조작 없이 관측한다.
너무 이른 닫기와 준비 후 닫기의 영향을 같은 제품 준비 경계에서 분리하는 비교다.

`bgm`은 이미 있는 명확한 단일 playing/paused Spotify 세션에서
Play/Pause 전환을 관측한 뒤 원래 재생 상태로 복원한다. 세션 없음·복수·unknown·stopped처럼
복원할 수 없는 조건에서는 실패 사유를 반환하고 임의 재생하지 않는다. 로그인이나 곡 선택은
제품에서 사용자가 준비해야 하며 자격 증명을 도구가 읽거나 대신 입력하지 않는다.
관측·렌더링 성공을 실제 재생·음량·포커스 전환 성공으로 확대하지 않는다. 자동 정책 입력의 합성
검증과 실제 Windows I/O 검증을 각각 기록하며 Firefox의 탭 종료를 추정하지 않는다.
`triggers`는 전경 입력만 고정하고 실제 Spotify·WASAPI·runtime으로 자동 켜기 → 게임 음성 →
사용자 음소거 → 수동 일시정지의 연결을 검증한다. 자동 포커스는 이 시나리오에서 끈다.
관측한 명령·재생 변화와 고정 입력을 구분하고 원래 Spotify 상태와 시험 음량을 복원한다.
`firefox`는 설치된 Firefox를 별도 임시 프로필과 로컬 HTML/WAV로 실행해 실제 GSMTC의
재생 → 일시정지 → 시험 브라우저 종료와 Spotify 보류를 관측한다. autoplay 허용은 그 프로필에만
적용한다. 운영 프로필·확장·원격 디버깅·외부 콘텐츠·HTTP 서버를 사용하지 않는다. Firefox 자체의
배경 네트워크까지 차단했다는 뜻은 아니다. 종료는 실행 identity와 전용 프로필이 확인된 자기 창에만
정상 요청하며, 끝나면 원래 Spotify 재생 상태를 복원한다. 로컬 파일 시험을 실제 YouTube 사이트의
모든 플레이어 동작이나 사용자 프로필의 autoplay 정책 검수로 확대하지 않는다.
native 검수가 실패하면 원격 fixture 디렉터리도 보존한다. 실행 identity와 종료 결과를 확인한 뒤
정리하며, 살아 있는 브라우저 프로필이나 음원 파일을 실패 보고보다 먼저 지우지 않는다.

먼저 [빌드](build-guide.md)와 [Windows 설치](windows-package-install-guide.md) 가이드를 읽는다.
배포가 승인된 작업에서 관련 검증·커밋·해당 브랜치 푸시 후 순서대로 호출한다.

```bash
./.venv/bin/python tools/host_operations.py prepare-source \
  --host lsh-desktop --user lsh93
./.venv/bin/python tools/host_operations.py build \
  --host lsh-desktop --user lsh93
./.venv/bin/python tools/host_operations.py install \
  --host lsh-desktop --user lsh93
```

로컬의 깨끗한 브랜치 HEAD와 실제 `origin` 브랜치의 공개 HEAD가 같아야 한다. `prepare-source`는
고정 Windows 저장소에서 같은 브랜치를 fetch하고 `FETCH_HEAD`가 대상 커밋과 같은지 확인한 뒤
`checkout --detach <커밋>`으로 이동한다. 맥에서 확정한 버전과 전체 소스 SHA를 `build.version.json`에
동기화하고 Windows에서 현재 checkout과 대조한다. 단순 pull·merge로 바꾸지 않고 기존 변경을 덮어쓰지 않는다.
자동 push나 Git bundle 예외는 선택하지 않는다. build/install도 공개 소스·Windows HEAD 일치를 확인한다.
`--commit`은 현재 HEAD를 명시할 때 사용하며 다른 커밋을 조용히 배포하지 않는다.
install은 동일한 빌드 버전과 SHA를 확인하고 `build.py`가 정한 패키지 이름을 사용한다.

사용자가 이전 설치본으로 복귀를 요청하면 `install --archived-release <정확한 릴리스 ID>`를 사용한다.
고정 저장소의 `release/archives/windows-host/`에서 같은 ID의 Setup·Portable이 각각 하나여야 하며,
기존 서명·CRC/payload·사용 상태·정상 백업·정상 종료·설치 후 검증을 그대로 수행한다. 이 경로는 이미
생성된 보관 패키지를 설치하므로 현재 소스 HEAD 공개·checkout 변경·재빌드를 요구하지 않는다.
`--commit`과 함께 지정하지 않는다. DB·사용자 설정을 과거 백업으로 복원하거나 로컬 빌드 버전을
낮추지 않으며, 설치 버전은 선택한 Portable의 payload와 실제 설치 파일을 대조해 판정한다.
보호 시간 예외 승인과 게임·녹화 중단 조건은 일반 설치와 같다.

build는 Windows의 `build.py --no-prune-archives`를 호출한다.
기존 설치본의 유효한 서명 인증서·개인키를 사용하며 재발급·개인키 복사·수동 서명은 하지 않는다.
Windows checkout의 `artifacts/host-operations-build.log`에 전체 출력을 남긴다.

install은 release·서명/payload·DB·게임·OBS 출력·지정 사용자 세션을 확인하고 기존 writer로 정상
백업한 뒤에만 종료·Setup·일반 사용자 앱 시작을 수행한다. 설치 전후 파일·서명·API·안전한 설정을 대조한다.
명조 구버전 연결 정보의 오프라인 복구까지 승인받은 경우에만 `install --repair-wuwa-link`를
사용한다. 수정본 설치와 앱 실행 사이의 복구·보존 확인 순서는
[Windows 설치 가이드](windows-package-install-guide.md#3-setup-적용)를 따른다.
설치는 Setup, 자동 시작·OBS 준비는 기존 제품이 소유한다. 녹화·방송·가상 카메라·활성 리플레이·상태
미확인이면 중단한다. 강제 종료·자동 재시도·전원 조작은 포함하지 않는다.

11:45~13:00 한국 시각에는 설치를 유예한다. `--allow-protected-time`은 해당 실행에 사용자의 명시적
예외 승인이 있을 때만 사용한다. 사용 중인 게임·녹화는 이 옵션으로 우회하지 않는다.
세션 작업 결과가 없으면 자동 재실행하지 않고 잔여 임시 경로를 보고한다. 작업 등록은 제거하며 완료된
임시 실행 파일을 정리한다. 파일 잠금 실패는 직접 보고한다.

macOS 패키지는 해당 Mac의 build.py로 준비한다. 설치 관리자 인증은 사용자가 입력한다.
이 Windows 도구는 Mac Keychain·인증·앱 재시작을 조작하지 않는다.
소스 공개·패키지 빌드·설치·API/로그 확인·사용자 실사용 검수 결과를 구분한다.

## 맥에서 PR 병합과 릴리즈

두 제품의 패키징 전환을 마친 뒤, 깨끗한 맥 `main`과 GitHub `main`이 가리키는 동일한 커밋에서
아래 명령으로 `H/v1.6.0`과 `C/v1.0.0`을 함께 등록한다. 최초에는 `--dry-run`으로 태그와 커밋을 확인한다.
명령은 두 제품의 새 버전으로 패키지 경로를 계산할 수 있는지 확인한다. 확인한 같은 커밋에서 `--dry-run`을 빼고
실행하면 두 태그가 함께 등록된다.

```bash
python tools/release_pr.py bootstrap --commit '<main 전체 SHA>' --dry-run
```

그 이후 PR의 정확한 head와 base 사이의 변경을 리뷰한다. 모든 지적의 해결을 확인한 뒤, 같은 PR을 병합해도
된다는 사용자의 별도 명시 동의를 받는다. 이전 요청이나 관행을 이번 병합 동의로 간주하지 않는다. head 또는
base가 바뀌면 변경을 다시 확인하고 동의를 받는다.

맥 `main`에서 검토한 PR의 전체 head SHA, GitHub `main`의 전체 base SHA와
[규칙에 맞는 병합 메시지](../development/commit-message-policy.md)를 명시한다. 호스트 PR에는 기존 SSH 대상과 인증 옵션을 추가한다.

```bash
python tools/release_pr.py merge 123 --head '<검토한 PR의 전체 SHA>' \
  --base '<검토한 main의 전체 SHA>' \
  --message-file '<병합 메시지 파일>' --host '<Windows 호스트>' --user '<SSH 사용자>'
```

`merge --dry-run`은 기존 `main` 이력의 버전 규칙을 확인하고 변경 제품과 버전업 유형을 보여준다.
이 과정에서 버전 원장은 읽기만 한다. 실제 병합 전에는
맥의 `gh` 인증과 대상 저장소 쓰기 권한을 조회한다. 기본 `merge` 명령은 병합을 확인한 뒤
버전 발급, 빌드, 게시를 순서대로 실행한다. `merge --merge-only`는 승인한 커밋의 병합과 실제
부모 확인에서 종료한다. 이때 Windows 연결과 릴리즈 준비는 후속 단계에서 시작한다.

이미 병합된 PR에서는 같은 PR 번호와 검토한 `--head`로 `version`, `build`, `publish`를 각각
실행할 수 있다. `version`은 병합 이력에 맞춰 맥 원장에 버전을 발급한다. `build`는 이미 발급된
버전으로 패키지를 만들고, `publish`는 그 원본을 검증해 태그와 릴리즈에 첨부한다. 호스트의
`build`와 `publish`에는 기존 SSH 옵션을 사용한다. `--base`를 지정하면 각 단계가 병합의
첫 부모와 다시 대조한다.

Windows의 읽기 전용 점검은 빌드 단계에서 고정 저장소의 `origin`, 작업 트리, 원격 `main`
조회 가능 여부를 확인한다. 아래 명령으로도 같은 점검을 실행할 수 있다. 이 점검은 알려진
결과만 출력하고 별도 로그 파일을 만들지 않는다.

```bash
python tools/host_operations.py release-preflight --host '<Windows 호스트>' \
  --release-repo '<owner/repository>'
```

사용자에게 메이저 승인을 받은 PR만 `--approved-major`를 지정한다. GitHub 웹의 병합과 일반 `gh pr merge`는 이 흐름의 시작점이 아니다.
열린 PR은 미리보기에서도 `--head`와 `--base`를 요구한다. 실제 병합 직전에 원격 `main`을 다시 조회하며,
병합 뒤에는 결과의 첫 부모와 PR head를 대조한다. GitHub의 병합 요청은 head SHA에만 일치를 강제할 수
있으므로, 마지막 조회와 실제 병합 사이에 base가 바뀌면 병합 결과 확인에서 중단한다.
제품 패키지 변경이 있는 마이너·메이저만 제품 태그를 등록하고 PR 제목·본문을 바탕으로 릴리즈를 작성한다.
릴리즈 설명에 인용되는 PR 본문에는 게시해도 되는 내용만 남긴다. `main`에 직접 반영한 패치 버전은 로컬 버전 기록에 남는다.

호스트는 기존 SSH 경로로 고정 Windows 작업 저장소에서 서명된 Setup EXE와 Portable ZIP을
만든다. 게시 단계는 패키지 원본의 크기·SHA-256을 파일을 연 상태에서 다시 확인한 뒤 SSH의
이진 표준 출력으로 맥의 `gh` 업로드 표준 입력에 연결한다. 두 제품의 GitHub 게시에는 맥의
기존 `gh` 인증을 사용한다. 필수 패키지의 파일명과 SHA-256을 GitHub 응답과 대조한 뒤 draft를
공개한다. 호스트 패키지의 크기도 대조한다. 게시와 앱 설치는 별도 작업이다.

병합 뒤 빌드나 게시가 실패하면 같은 PR 번호와 검토한 head SHA로 명령을 다시 실행한다.
이미 병합된 PR은 `--base`를 생략해 재개할 수 있고, `--base`를 주면 병합 커밋의 첫 부모와 대조한다.
병합 커밋과 버전은 그대로 사용한다. 초안에 이미 있는 패키지는 빌드 환경의 같은 버전 파일과 SHA-256이 같을 때 재사용한다.
로컬 파일을 찾을 수 없거나 SHA-256이 다르면 기존 첨부를 보존하고 중단하므로, 원래 패키지를 확인한 뒤 재개한다.
맥 `main`이 클라이언트의 릴리즈 커밋보다 앞서 간 경우에는
릴리즈 커밋을 가리키는 깨끗한 detached checkout에서 재개한다.

## 관련 검증 선택

| 변경 경계 | 기존 검사 시작점 |
|---|---|
| 공용 운영·SSH | `tests/test_host_operations.py`, `tests/test_ssh_host_testbench.py` |
| DB 보호·복구·writer | `tests/test_gui_database_recovery.py`, `tests/test_database_access_coordination.py`, `tests/test_data_safety_policy.py` |
| 감시·게임 실행/종료·권한 | `tests/test_managed_process_control.py`, `tests/test_sidebar_process_stop.py`, `tests/test_host_service_transport.py`, `tests/test_host_service_windows_backend.py` |
| OBS 준비·설정 | `tests/test_obs_preparation.py`, `tests/test_pyside_runtime_and_widgets.py` |
| Sidebar·Widgets·모니터 | `tests/test_gui_layout.py`, `tests/test_gui_work_stability.py` |
| 자원·종료 follow-up | `tests/test_resource_followup_lifecycle.py`, `tests/test_game_resource_integrations.py`, `tests/test_resource_manual_gui.py` |
| 빌드·설치 | `tests/test_build_release.py`, `tests/test_installer_tailscale.py`, `tests/test_installer_postinstall_exit.py` |
| macOS 원격 | `tests/test_remote_macos_client_static.py`, 해당 `tools/smoke_macos_*.py`, `swift build --package-path clients/macos` |

표는 선택의 시작점이며 자동 의존성 분석이나 모든 기능의 PASS를 뜻하지 않는다. 실제 변경 경로·
호출자·불변식으로 필요한 검사만 선정한다. macOS 인증 smoke는 임시 preferences/cache와 메모리
TokenStore 주입을 확인한 뒤 실행한다. 운영 Keychain은 fixture로 사용하지 않는다.

공용 도구의 Windows 고유 구문·단계 중단 검증:

```bash
./.venv/bin/python tools/host_operations.py verify \
  --host lsh-desktop --user lsh93
```

고정 도구·관련 테스트만 Windows 임시 폴더에 전달한다. 이 폴더는 제품 빌드·배포 저장소가 아닌
격리 테스트 fixture이며 제품 패키지를 만들거나 설치하지 않는다. AppData를 격리하고 실제 Windows PowerShell에서
OS 조작을 모의한 설치 흐름을 검사한다. 운영 앱·DB·서비스·작업·OBS는 변경하지 않는다. 테스트 폴더는 제거한다.
실제 설치/UAC/다음 로그온/녹화 성공을 증명하는 검사가 아니다. 설치 패키지의 API 시험은 기존
ssh_host_testbench.py를 사용하며 자세한 격리는 SSH 진단 문서가 소유한다.

## 사용자 세션·작업 표시줄 관찰

요청받은 창 문제에서만 desktop을 사용한다. duration 0은 한 번의 스냅샷이고 최대 120초 관측할 수 있다.
각 창의 실제 위치·표시 여부와 DPI·입력 투명 스타일을 함께 수집하며, 커서 아래의 실제
Windows 창도 기록한다. 클릭 실패를 조사할 때는 클릭이 손잡이에 도달했는지와 사이드바가
화면 안으로 이동했는지를 먼저 구분한다. 이 관찰만으로 Qt 내부 상태나 오류 원인을 확정하지 않는다.
실제 화면·창 geometry, 전경·표시/위치 이벤트와 사이드바를 기록한다. 제품 네이티브 작업 영역 계산을
재사용하며 가짜 SidebarWidget이나 별도 판정식을 만들지 않는다. 키·마우스를 보내거나 창을 활성화하지 않는다.
Moonlight 연결은 요청받았을 때 제품의 Moonlight ON을 사용한다.

```bash
./.venv/bin/python tools/host_operations.py desktop \
  --host lsh-desktop --user lsh93 --duration 30
```

로그인 사용자 세션·GUI 의존성이 필요하다. 실패 시 SSH의 빈 창 목록을 실제 창 부재로 해석하지 않는다.
추가 UI 조작·전원 시험으로 확대하지 않는다.
