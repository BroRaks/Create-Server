# Raks Create Server — 서버 런처/모니터

Minecraft 1.21.1 / NeoForge 모드팩 서버를 관리하는 Windows GUI 프로그램입니다.
[BroRaks/Create](https://github.com/BroRaks/Create) 모드팩과 함께 쓰는 것을 전제로 만들었습니다.

## UI — CS-A · Obsidian Server Hub (v1.0.19)

- 옵시디언(짙은 남색·초록 포인트) 테마로 리디자인했습니다. 왼쪽 사이드바에 7개 메뉴(콘솔·유저 채팅·유저 명령어·접속내역·플레이어 · 모니터링·백업·설정)와
  개수 배지를 두고, 오른쪽은 옵시디언 히어로 배너·상태 pill·서버 제어 버튼·스탯 카드 5장·콘솔 패널로 구성됩니다.
- `tkinter + Pillow` 기반입니다. 버튼은 Pillow 로 만든 9-patch 이미지, 아이콘은 Lucide(ISC) SVG를 미리 PNG로 구워 `assets/icons_png/`에 둔 것을 씁니다.
  `assets/hero_obsidian.png` 는 히어로 배너 원본입니다.
- PyInstaller 빌드는 워크플로를 바꾸지 않아도 되도록(`--add-data` 없이) 같은 리소스를 `cs_assets.py` 모듈에 zlib+base64 로 내장합니다.
  개발 실행에서는 `assets/` 폴더를 먼저 읽고, 없으면(번들 exe) `cs_assets.py` 를 읽습니다. 리소스를 바꾼 뒤에는 `python scripts/embed_assets.py` 로 다시 만드세요.
- Pillow 가 없거나 리소스를 못 읽으면 텍스트/단색 폴백 UI로 동작합니다. 폰트는 Windows 기본 `Malgun Gothic` / `Consolas` 를 씁니다.
- 기존 v1.0.19 콘솔 성능 최적화(표시 줄 500자 캡·40줄/8,000자 청크·`_poll_queue` 10ms 예산·250줄 분할 트림·비동기 파일/입출력)는 그대로 유지합니다. 콘솔은 계속 `tk.Text` 입니다.

## 다운로드 / 실행

1. [Releases](../../releases)에서 `CreateServer.zip`을 받습니다.
2. 원하는 폴더에 압축을 풀고 그 안의 `CreateServer.exe`를 실행합니다.
   `exe`와 `_internal` 폴더는 한 세트라서, exe만 따로 옮기면 실행되지 않습니다.
   설정은 exe 옆 `config.json`에 저장됩니다.
3. **설정** 탭에서 서버 폴더를 지정하고 저장한 뒤 **서버 시작**을 누릅니다.

> v1.0.3 이하(onefile exe)를 쓰던 경우: **업데이트 확인** 버튼으로 v1.0.4까지
> 올린 뒤, 다시 켜지면 **업데이트 확인**을 한 번 더 눌러 폴더형(onedir)으로
> 전환하세요. 전환하면 업데이트 후 `Failed to load Python DLL` 오류가 사라지고
> `config.json` 설정은 그대로 유지됩니다. 직접 설치하려면 zip을 새 폴더에 풀고
> 기존 `config.json`을 그 폴더로 복사하면 됩니다.

Java 21이 필요합니다 (서버 실행용). 프로그램 자체는 별도 설치가 없습니다.

## 기능

### 서버 제어
- 시작 / 중지(`stop` 명령) / 재시작 / 강제 종료
- 실행 방식 자동 감지: NeoForge `win_args.txt` → jar → `run.bat`
  (설정에서 `win_args` / `jar` / `bat` / `custom`으로 강제 지정 가능)
- 최소/최대 RAM, 추가 JVM 인자 설정 (`user_jvm_args.txt`가 있으면 함께 적용)

### 콘솔
- 실시간 로그 (INFO/WARN/ERROR/채팅 색상 구분), 명령어 입력 + 히스토리(↑/↓)
- 빠른 명령 버튼: `list`, `tps`, `save-all`, `say`, 날씨/시간

### 모니터링
- 접속 플레이어 목록 (로그의 입장/퇴장 + `list` 응답 파싱)
- TPS 주기 조회 (`neoforge tps` 응답 파싱, 자동 조회 응답은 콘솔에 표시하지 않음)
- 서버 프로세스 RAM/CPU, 시스템 RAM (psutil)

### 백업
- 월드 폴더를 타임스탬프 zip으로 백업
- 실행 중이면 `save-off` → `save-all flush` → 백업 → `save-on` 순서로 안전하게
- 보관 개수 초과 시 오래된 백업 자동 삭제, 자동 백업 간격(시간) 설정 가능

### 자동 재시작
- 크래시(비정상 종료) 시 지정한 시간 뒤 자동 재시작
  (10분 안에 3번 재시작했는데 계속 죽으면 루프 방지로 중단하고 알립니다)
- 매일 정해진 시각 정기 재시작 (1분 전 `say` 공지)

### 고아 서버 감지 / 로그 파일
- 서버 시작·동기화 전에, 서버 폴더를 사용 중인 자바 프로세스(이전에
  프로그램만 강제 종료돼 서버만 남은 경우)를 감지해 종료시킬지 묻습니다.
- 콘솔 전체(서버 로그 + 앱 메시지)가 exe 옆 `logs/console-<시각>.log`에
  실행마다 자동 저장됩니다. 오류가 나면 이 파일 하나만 보내면 됩니다.
- 동기화는 스테이징에 먼저 풀고 교체하며, 파일 잠금(WinError 32)으로
  실패하면 재시도 후 전체 롤백해 반쯤 적용된 상태가 남지 않습니다.

### NeoForge 업데이트
- 상단 [NeoForge 업데이트] 버튼(또는 설정 탭)으로 서버의 NeoForge를
  업데이트합니다. 설정 탭에 현재 설치된 버전이 표시됩니다.
- Minecraft 1.21.1용 최신 안정 버전과 모드팩이 쓰는 버전(manifest)을
  함께 보여주고, 둘이 다르면 어느 쪽으로 설치할지 고를 수 있습니다.
  모드팩 버전과 다르게 설치하면 클라이언트와 어긋나 접속이 안 될 수
  있어 기본은 모드팩 버전을 권장합니다.
- 서버가 실행 중이면 중단 안내를 띄웁니다. 설치 전에 `run.bat`과
  `user_jvm_args.txt`를 백업하고, `user_jvm_args.txt` 설정은 그대로
  유지합니다.

### 모드팩 동기화
- BroRaks/Create 최신 릴리스의 `pack.zip`을 받아 서버 폴더에
  `mods` / `config` / `kubejs` / `defaultconfigs`를 동기화합니다.
- 기존 `mods`는 교체 전에 `_mods_backup_<시각>` 폴더로 백업합니다 (설정에서 끄기 가능).
- **전용 서버 시작을 막는 모드만 자동으로 비활성화**합니다. 삭제가 아니라
  `.jar.disabled`로 이름만 바꿔서 되돌릴 수 있습니다. 추측으로 빼지 않고,
  실제로 전용 서버를 켜서 확인한 것만 끕니다.
  - 실측 (2026-12-14, Create 1.4.33 팩 모드 132개 → NeoForge 21.1.268
    전용 서버 부팅): 아래 5개만 끄면 나머지 127개는 전부 켜진 상태로
    서버가 정상 시작(`Done`)됩니다.
    - `sodium` — 부트스트랩이 LWJGL 클래스를 찾다 `NoClassDefFoundError`
    - `cwb` — 클라이언트 전용 클래스 로드 (`invalid dist DEDICATED_SERVER`)
    - `wi_zoom` — 정적 초기화에서 `net/minecraft/client/Minecraft` 로드 시도
    - `irisflw` (Iris Flywheel Compat) — 초기화에서 클라이언트 GUI 클래스 로드 시도
    - `status-effect-bars` — 순수 Fabric 클라이언트 모드라 Connector가
      서버에서 로드를 거부
  - FancyMenu, Iris, EntityCulling, Xaero 월드맵/미니맵,
    unified-xaero-worldmap 등 나머지는 서버에서 켜져 있어도 시작을
    막지 않으므로 **빼지 않습니다**.
  - 판정 방식: 각 jar의 `META-INF/neoforge.mods.toml`(또는 `mods.toml`)을
    읽어 modId가 위 실측 목록에 있으면 비활성화합니다. 순수 Fabric jar
    (`fabric.mod.json`만 있는 경우)의 `environment`가 `"client"`여도
    비활성화합니다 (NeoForge 메타데이터가 같이 있는 듀얼 로더 jar는
    서버에서 정상 로드되므로 제외).
  - 설정의 **수동 제외 패턴**에 걸리면 비활성화, **강제 포함 패턴**에 걸리면
    무조건 유지 (강제 포함이 우선)
  - 파일명 패턴만 비슷하거나 의존성 side가 전부 CLIENT인 등 판정이 애매하면
    **비활성화하지 않고** 결과 화면에 목록으로만 알려줍니다.

### 크래시 리포트 바로 보기
- 콘솔 헤더의 **크래시 리포트** 버튼으로 서버 폴더 `crash-reports/*.txt` 중 가장 최근 리포트를 찾아 팝업으로 보여줍니다.
- `Exception`·`Error`·`Watchdog`·`Caused by`·`at com. ...`/`KubeJS` 줄을 자동으로 색강조하고, 맨 위에 원인 요약(Description · Caused by)을 띄웁니다.
- **[원문 복사]**(파일 전체 원문) · **[파일 목록 선택]**(다른 리포트 골라 보기) · **[폴더 열기]** 버튼이 있습니다. 파일 읽기·탐색은 작업 스레드에서 합니다.

### 접속 유저 관리
- **유저 채팅** 탭 오른쪽과 **플레이어 · 모니터링** 탭의 접속 중 유저 목록에서 우클릭(또는 더블클릭)하면 관리 메뉴가 뜹니다.
  `OP 부여(/op)` · `OP 해제(/deop)` · `킥(/kick)` · `밴(/ban)` · `관전/서바이벌/크리에이티브 모드 전환(/gamemode ...)` · `닉네임 복사`.
- 킥·밴은 확인 다이얼로그에서 사유(선택)를 입력한 뒤 실행합니다. 명령은 기존 비동기 stdin 라이터(`_write_stdin`)로 나갑니다.

### 실시간 미니 그래프
- 상단 스탯 카드(TPS·접속자·서버 RAM)와 **플레이어 · 모니터링** 탭에 최근 15분(5초 간격, 최대 180포인트) 추이를 가벼운 `tk.Canvas` 스파크라인으로 그립니다.
  TPS는 저하 알림 기준선, 접속자는 최대 인원선, 서버 RAM은 최대 힙의 90% 경고선을 함께 보여줍니다.
- 표본은 `_monitor_cache` 값을 5초에 한 번만 링버퍼에 쌓고 그때만 캔버스를 다시 그립니다.

### 크래시 자동 복구
- 설정 탭 **자동 복구 (크래시 자동 재시작)** 토글과 대기 시간(기본 10초)으로 켜고 끕니다(기본 켜짐).
- 비정상 종료를 감지하면 10초 카운트다운 배너(**[예약 취소]** 가능) 후 자동으로 다시 시작합니다.
- 10분 안에 3회 연속 크래시하면 무한 루프를 막기 위해 자동 복구를 중단하고 알립니다. 10분 이상 정상 가동하면 연속 횟수가 0으로 초기화됩니다.
- **[중지]·[강제 종료]·[재시작]** 을 직접 누른 경우에는 자동 복구하지 않습니다. 현재 상태는 **플레이어 · 모니터링** 탭에 옵니다.

### server.properties 핵심 설정 편집
- 설정 탭 **server.properties 핵심 설정** 카드에서 `motd`·`max-players`·`difficulty`·`gamemode`·`view-distance`·`simulation-distance`·`spawn-protection`·`online-mode`·`pvp`·`white-list`·`allow-flight` 를 읽고 저장합니다.
- 원본 파일의 다른 줄·주석·순서·줄바꿈(CRLF 포함)을 그대로 두고 바뀐 키의 값만 바꿔 tmp→replace 로 원자적 저장합니다.
- 서버가 실행 중이면 "재시작 후 적용됩니다" 배너를 띄웁니다. `view-distance`·`simulation-distance`·`max-players` 를 바꾸면 설정 탭 값도 함께 맞춰 다음 시작 때 최적화 적용이 방금 고친 값을 덮지 않습니다.

### 자가 업데이트
- 헤더의 **업데이트 확인** 버튼으로 이 레포의 최신 릴리스를 확인합니다.(CS-A UI에서는 왼쪽 사이드바 아래에 있습니다)
- 새 버전이 있으면 `CreateServer.zip`(폴더형 배포본)을 내려받아 검증한 뒤,
  프로그램을 종료하고 `CreateServer.exe`와 `_internal` 폴더만 교체해 다시
  실행합니다. `config.json` 등 설정 파일은 건드리지 않습니다.
  교체에 실패하면 이전 버전으로 자동 복원합니다. 서버 실행 중이면 먼저 경고합니다.
- 개발 모드(`python main.py`)에서는 동작하지 않습니다.

## 개발

```bash
pip install -r requirements.txt
python main.py
# UI 리소스(assets/)를 바꾼 뒤 내장 사본 갱신
python scripts/embed_assets.py
```

릴리스: `v1.0.4` 같은 태그를 푸시하면 GitHub Actions가
PyInstaller onedir 빌드를 `CreateServer.zip`으로 묶어 릴리스에 올립니다.
(v1.0.4 릴리스에만 구버전 업데이트용 onefile `CreateServer.exe`도 함께 올립니다.)
버전을 올릴 때는 `main.py`의 `APP_VERSION`도 함께 올려주세요
(자가 업데이트 비교에 쓰입니다).
