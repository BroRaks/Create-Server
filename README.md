# Raks Create Server — 서버 런처/모니터

Minecraft 1.21.1 / NeoForge 모드팩 서버를 관리하는 Windows GUI 프로그램입니다.
[BroRaks/Create](https://github.com/BroRaks/Create) 모드팩과 함께 쓰는 것을 전제로 만들었습니다.

## 다운로드 / 실행

1. [Releases](../../releases)에서 `CreateServer.exe`를 받습니다.
2. 서버 폴더 근처(또는 아무 폴더)에 두고 실행합니다. 설정은 exe 옆 `config.json`에 저장됩니다.
3. **설정** 탭에서 서버 폴더를 지정하고 저장한 뒤 **서버 시작**을 누릅니다.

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
- TPS 주기 조회 (`forge tps` 응답 파싱, 자동 조회 응답은 콘솔에 표시하지 않음)
- 서버 프로세스 RAM/CPU, 시스템 RAM (psutil)

### 백업
- 월드 폴더를 타임스탬프 zip으로 백업
- 실행 중이면 `save-off` → `save-all flush` → 백업 → `save-on` 순서로 안전하게
- 보관 개수 초과 시 오래된 백업 자동 삭제, 자동 백업 간격(시간) 설정 가능

### 자동 재시작
- 크래시(비정상 종료) 시 지정한 시간 뒤 자동 재시작
- 매일 정해진 시각 정기 재시작 (1분 전 `say` 공지)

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

### 자가 업데이트
- 헤더의 **업데이트 확인** 버튼으로 이 레포의 최신 릴리스를 확인합니다.
- 새 버전이 있으면 `CreateServer.exe`를 내려받아, 프로그램을 종료한 뒤
  교체하고 다시 실행합니다. 서버 실행 중이면 먼저 경고합니다.
- 개발 모드(`python main.py`)에서는 동작하지 않습니다.

## 개발

```bash
pip install -r requirements.txt
python main.py
```

릴리스: `v1.0.0` 같은 태그를 푸시하면 GitHub Actions가
PyInstaller로 `CreateServer.exe`를 빌드해 릴리스에 올립니다.
버전을 올릴 때는 `main.py`의 `APP_VERSION`도 함께 올려주세요
(자가 업데이트 비교에 쓰입니다).
