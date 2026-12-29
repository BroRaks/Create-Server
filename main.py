#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Raks Create Server — 서버 런처/모니터

Minecraft 1.21.1 / NeoForge 모드팩 서버를 관리하는 GUI 프로그램.
- 서버 시작/중지/재시작, 콘솔, 유저 채팅/유저 명령어/접속내역만 따로 보는 탭,
  유저 채팅 탭 오른쪽 접속 중 유저 리스트(실시간 갱신)와 [관리자] 메시지 전송,
  플레이어/TPS/RAM 모니터링
- 월드 백업(수동/간격/지정 시각 자동), 크래시 자동 재시작, 정기 재시작,
  TPS 저하 알림(연속 측정·쿨다운·회복 알림)
- BroRaks/Create 모드팩(pack.zip) 동기화
- BroRaks/Create-Server 릴리스 기반 자가 업데이트
- CS-A (Obsidian Server Hub) UI: tkinter + Pillow(9-patch 버튼·Lucide 아이콘·
  옵시디언 히어로 배너, 리소스는 assets/ 와 내장 cs_assets.py), 사이드바 7개 메뉴,
  TPS·RAM·접속자 실시간 스파크라인, 크래시 리포트 바로 보기/분석,
  접속 유저 우클릭 관리(OP/킥/밴/모드/닉네임 복사), 크래시 자동 복구
  카운트다운·취소·루프 차단, server.properties 핵심 설정 편집

실행: python main.py
배포본은 PyInstaller onedir 빌드(CreateServer.exe + _internal 폴더)를
CreateServer.zip으로 묶어 릴리스한다. onefile은 실행할 때마다 임시
폴더(_MEI)에 풀리는데, 자가 업데이트 직후 그 추출이 경합해
"Failed to load Python DLL" 오류가 날 수 있어 onedir로 전환했다.
"""

import atexit
import collections
import fnmatch
import io
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import urllib.error
import zipfile
from datetime import datetime, timedelta

APP_NAME = "Raks Create Server"
APP_VERSION = "1.0.19"
UPDATE_REPO = "BroRaks/Create-Server"   # 자가 업데이트 확인 레포
PACK_REPO = "BroRaks/Create"            # 모드팩(pack.zip) 레포
ZIP_ASSET_NAME = "CreateServer.zip"     # onedir 배포 자산 (워크플로와 일치)
# 구버전(<=1.0.3) 업데이트 로직은 이 exe 자산만 찾는다. 전환기인
# v1.0.4 릴리스에만 onefile exe를 함께 올려 구버전이 업데이트 버튼으로
# 1.0.4까지 올라올 수 있게 하고, 다음 릴리스부터는 zip만 올린다.
EXE_ASSET_NAME = "CreateServer.exe"
INTERNAL_DIR_NAME = "_internal"         # PyInstaller onedir 라이브러리 폴더
UPDATE_STAGING_NAME = ".createserver-update-staging"
UPDATE_BACKUP_NAME = ".createserver-backup"
# NeoForge 21.1의 TPS 명령. 구 Forge의 "forge tps"는 Unknown command로 거부된다.
# 근거: neoforge-21.1.268-universal.jar의 TPSCommand 클래스와
# lang 키 commands.neoforge.tps.overall/dimension 확인 (2026-12-14).
TPS_COMMAND = "neoforge tps"
# NeoForge 업데이트: Minecraft 1.21.1용 NeoForge는 21.1.x 계열이다.
# (21.11.x 같은 다른 마인크래프트 버전용과 섞이지 않게 접두사로 거른다)
NEOFORGE_MC_VERSION = "1.21.1"
NEOFORGE_VERSION_PREFIX = "21.1."
NEOFORGE_MAVEN_API = ("https://maven.neoforged.net/api/maven/versions/"
                      "releases/net%2Fneoforged%2Fneoforge")
NEOFORGE_INSTALLER_URL = ("https://maven.neoforged.net/releases/net/"
                          "neoforged/neoforge/{v}/neoforge-{v}-installer.jar")
LOG_DIR_NAME = "logs"                   # exe 옆 콘솔 로그 저장 폴더
LOG_KEEP_FILES = 30                     # 보관할 로그 파일 수
# 크래시 자동 재시작 루프 방지: 이 시간 안에 이 횟수까지만 재시작
CRASH_RESTART_LIMIT = 3
CRASH_RESTART_WINDOW_SEC = 600

try:
    import psutil
except Exception:
    psutil = None

try:
    from PIL import Image, ImageDraw, ImageTk, ImageEnhance, ImageChops
    _PIL_AVAILABLE = True
except Exception:   # Pillow 미설치: 텍스트/단색 폴백 UI로 동작
    Image = ImageDraw = ImageTk = ImageEnhance = ImageChops = None
    _PIL_AVAILABLE = False

try:
    import cs_assets as _EMBEDDED_ASSETS
except Exception:
    _EMBEDDED_ASSETS = None

# ----------------------------------------------------------------------
# 한글 인코딩
# Windows에서 파이프로 연결된 Java 서버의 stdout은 콘솔 코드페이지
# (한국어 Windows = CP949)로 나올 수 있다. 앱이 UTF-8로만 디코딩하면
# 한글 로그/채팅이 깨지거나 사라진다. 그래서 (1) JVM에 UTF-8 출력을
# 강제하고, (2) 그래도 CP949로 오는 줄은 바이트 단위로 폴백 디코딩한다.
# ----------------------------------------------------------------------
UTF8_JVM_ARGS = [
    "-Dfile.encoding=UTF-8",
    "-Dsun.stdout.encoding=UTF-8",
    "-Dsun.stderr.encoding=UTF-8",
    "-Dstdout.encoding=UTF-8",
    "-Dstderr.encoding=UTF-8",
    "-Dlog4j2.charset=UTF-8",
]


def decode_console_bytes(raw):
    """서버/인스톨러 출력 한 줄(bytes)을 문자열로. UTF-8 우선, CP949 폴백."""
    if raw is None:
        return ""
    if isinstance(raw, str):
        return raw
    for enc in ("utf-8", "cp949"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def utf8_java_env(base_env=None, extra_jvm_args=None):
    """run.bat/사용자 지정 명령처럼 JVM 인자를 직접 못 넣는 경우용 환경.

    JAVA_TOOL_OPTIONS로 모든 java 실행에 UTF-8 인코딩을 강제한다.
    이미 file.encoding이 지정돼 있으면 건드리지 않는다.
    """
    env = dict(os.environ if base_env is None else base_env)
    existing = env.get("JAVA_TOOL_OPTIONS", "")
    parts = [existing] if existing else []
    if "file.encoding" not in existing:
        parts += UTF8_JVM_ARGS
    # run.bat 방식은 JVM 인자를 직접 못 넣으므로 여기로 전달한다.
    # bat/user_jvm_args.txt에 같은 옵션이 있으면 그쪽(나중)이 우선한다.
    for tok in (extra_jvm_args or []):
        if tok not in existing:
            parts.append(tok)
    if parts:
        env["JAVA_TOOL_OPTIONS"] = " ".join(parts)
    # cmd.exe 자식 프로세스 코드페이지도 UTF-8로 (한글 경로/출력)
    env.setdefault("PYTHONUTF8", "1")
    return env


# ----------------------------------------------------------------------
# 경로 / 설정
# ----------------------------------------------------------------------
def app_dir():
    """exe(또는 main.py)가 있는 폴더. config.json은 여기에 저장한다."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


CONFIG_PATH = os.path.join(app_dir(), "config.json")

# 전용 서버 시작을 막는다고 실측으로 확인된 모드의 파일명 패턴
# (파일명 fnmatch, 소문자 비교). 메타데이터(modId)를 못 읽었을 때
# 애매 판정 힌트로만 쓴다 — 이것만으로는 비활성화하지 않는다.
# 2026-12-14, Create 1.4.33 팩(모드 132개)을 NeoForge 21.1.268
# 전용 서버에 전부 넣고 부팅해 확인했다. 아래 5개만 끄면 Done 도달.
# FancyMenu, Iris, EntityCulling, Xaero 계열 등 나머지는 전부 켜진
# 상태로 서버가 정상 시작되므로 빼지 않는다.
# 2026-12-16 추가: Epic Fight Auto Combat(클라이언트 전용)도 전용
# 서버 부팅 크래시를 실측 확인했다. Epic Fight 본체(epic-fight-*.jar)는
# 서버 모드라 켜진 상태로 Done 도달 — 패턴이 본체를 잡지 않게 주의.
DEFAULT_EXCLUDE_PATTERNS = [
    "sodium-*.jar",
    "cwb-*.jar",
    "wi-zoom-*.jar",
    "iris-flywheel-compat-*.jar",
    "status-effect-bars-*.jar",
    "epic-fight-auto-combat-*.jar",
]


# ----------------------------------------------------------------------
# JVM 최적화 (Aikar flags)
# 마인크래프트 서버용으로 널리 검증된 G1GC 튜닝. 힙 12GB 이상이면
# Aikar의 대용량 힙 변형(NewSize/RegionSize 등)을 쓴다.
# 단, 같은 PC에서 클라이언트도 같이 돌리는 환경을 고려해
# AlwaysPreTouch(힙 전체를 시작 시점에 강제로 점유)는 넣지 않는다.
# Xms=Xmx로 힙 크기 변경 GC만 막고, 실제 페이지는 필요할 때 잡힌다.
# PerfDisableSharedMem도 spark/jps 같은 모니터링을 막을 수 있어 제외.
# ----------------------------------------------------------------------
OLD_DEFAULT_EXTRA_JVM_ARGS = (
    "-XX:+UseG1GC -XX:+ParallelRefProcEnabled -XX:MaxGCPauseMillis=200")

_OTHER_GC_FLAGS = (
    "-XX:+UseZGC", "-XX:+UseShenandoahGC", "-XX:+UseParallelGC",
    "-XX:+UseSerialGC", "-XX:+UseEpsilonGC", "-XX:+UseConcMarkSweepGC")


def aikar_jvm_args(heap_gb):
    """힙 크기에 맞는 Aikar flags 목록 (Xms/Xmx는 별도)."""
    if heap_gb >= 12:
        new_size, max_new_size = 40, 50
        region_size, reserve, ihop = "16M", 15, 20
    else:
        new_size, max_new_size = 30, 40
        region_size, reserve, ihop = "8M", 20, 15
    return [
        "-XX:+UseG1GC",
        "-XX:+ParallelRefProcEnabled",
        "-XX:MaxGCPauseMillis=200",
        "-XX:+UnlockExperimentalVMOptions",
        "-XX:+DisableExplicitGC",
        f"-XX:G1NewSizePercent={new_size}",
        f"-XX:G1MaxNewSizePercent={max_new_size}",
        f"-XX:G1HeapRegionSize={region_size}",
        f"-XX:G1ReservePercent={reserve}",
        "-XX:G1HeapWastePercent=5",
        "-XX:G1MixedGCCountTarget=4",
        f"-XX:InitiatingHeapOccupancyPercent={ihop}",
        "-XX:G1MixedGCLiveThresholdPercent=90",
        "-XX:G1RSetUpdatingPauseTimePercent=5",
        "-XX:SurvivorRatio=32",
        "-XX:MaxTenuringThreshold=1",
        "-Dusing.aikars.flags=https://mcflags.emc.gs",
        "-Daikars.new.flags=true",
    ]


def _is_default_extra_jvm_args(tokens):
    """예전 기본값/현재 기본값 그대로인지 (힙 크기에 맞춰 재생성 대상)."""
    if not tokens:
        return True
    if tokens == OLD_DEFAULT_EXTRA_JVM_ARGS.split():
        return True
    return tokens in (aikar_jvm_args(8), aikar_jvm_args(16))


def optimized_jvm_args(cfg, heap_gb):
    """추가 JVM 인자 최종 목록.

    - 최적화 끔(aikar_flags=False): 사용자가 적은 인자 그대로.
    - 기본값 그대로거나 비어 있음: 힙 크기에 맞는 Aikar flags.
    - 다른 GC를 직접 지정함: 사용자 선택 존중, 건드리지 않음.
    - 그 외 사용자 인자: Aikar 뒤에 붙여 사용자 값이 우선하게 함.
    """
    extra = (cfg.get("extra_jvm_args") or "").split()
    if not cfg.get("aikar_flags", True):
        return extra
    if any(tok in _OTHER_GC_FLAGS for tok in extra):
        return extra
    base = aikar_jvm_args(heap_gb)
    if _is_default_extra_jvm_args(extra):
        return base
    return base + extra


def heap_gb_of(cfg):
    """실제로 쓸 힙(GB). 최적화 켜짐이면 Xms=Xmx=최대값."""
    def _gb(key, default):
        try:
            return max(1, min(64, int(cfg.get(key, default))))
        except (TypeError, ValueError):
            return default
    ram_min = _gb("ram_min_gb", 16)
    ram_max = _gb("ram_max_gb", 16)
    if cfg.get("aikar_flags", True):
        heap = max(ram_min, ram_max)
        return heap, heap
    return ram_min, ram_max


# ----------------------------------------------------------------------
# server.properties 최적화
# 5600X + RAM 128GB(힙 16GB) + 10명 + Create 모드팩 기준.
# 서버 시작 직전 server_dir/server.properties의 아래 키만 직접 고친다.
# 나머지 줄/주석/순서는 그대로 보존하고, 바뀌는 경우에만
# server.properties.createserver.bak 백업을 남긴다.
# 설정 탭 체크박스로 전체를 끌 수 있고, 개별 값은 config.json에서
# 바꿀 수 있다(view_distance, simulation_distance, max_players,
# network_compression_threshold, entity_broadcast_range_percentage,
# max_tick_time, sync_chunk_writes, region_file_compression).
# 켜진 상태에선 server.properties를 손으로 고쳐도 다음 시작 때
# 설정값으로 덮이므로, 바꾸려면 설정 탭/config.json에서 바꿔야 한다.
#
# 값 근거 (바닐라 기본 -> 적용):
# - view-distance 10 -> 8: 21x21=441청크 -> 17x17=289청크(-35%).
#   128블록까지 보이므로 체감 시야는 유지하면서 청크 전송/로딩
#   부하를 줄인다.
# - simulation-distance 10 -> 6: 441청크 틱 -> 13x13=169청크(-62%).
#   Create 기계/몹/레드스톤 틱이 서버 CPU의 주 부하라 여기가
#   핵심이다. 96블록 반경 안 공장은 그대로 돌고, 포스로드 청크는
#   거리와 무관하게 틱하므로 FTB 포스로드 공장은 영향받지 않는다.
# - network-compression-threshold 256 -> 512: 512바이트 미만 패킷은
#   압축하지 않아 압축 CPU를 아낀다. 대역폭은 소폭 늘지만 10명
#   규모에선 CPU가 병목이다. -1(압축 끔)은 인터넷 접속자 대역폭이
#   폭증할 수 있어 쓰지 않고, 설정값이 0 이하면 기본값으로 되돌린다.
# - entity-broadcast-range-percentage 100 -> 80: 엔티티 위치 전송
#   부하 감소. [게임플레이 영향] 몹/기계 엔티티가 보이는 거리가
#   약 20% 짧아진다.
# - max-tick-time 60000 유지(강제): 워치독을 끄지 않는다. 틱이
#   60초 넘게 멈추면 서버를 강제 종료해 크래시 자동 재시작이 걸리게
#   하는 안전장치라, 최적화라는 이유로 -1(끔)로 두면 행이 영원히
#   안 풀린다. 설정값도 60000~300000으로 제한한다(60초 미만은
#   무거운 청크 생성/모드 작업에도 서버가 죽을 수 있다).
# - sync-chunk-writes true -> false: 청크 저장을 비동기로 돌려 저장
#   스파이크를 없앤다. [위험] 크래시/정전 시 최근 청크 저장 유실·
#   손상 가능성이 조금 늘어난다. 월드 백업이 전제이며, 불안하면
#   설정 탭 체크박스로 다시 켤 수 있다.
# - max-players 20 -> 12: 10명 + 여유 2. 상한 자체가 성능을 먹진
#   않지만 과접속으로 인한 과부하를 막는다. [영향] 13번째부터
#   접속 불가(설정 탭에서 변경 가능).
# - region-file-compression deflate -> lz4: 청크 압축/해제가 훨씬
#   빨라 저장·로딩 CPU가 준다. 파일 크기는 소폭 증가한다. 서버는
#   청크마다 저장된 압축 방식을 읽으므로 기존 월드와 섞여도 되고
#   되돌릴 수도 있다. [주의] 일부 외부 월드 편집 도구는 lz4 청크를
#   못 읽을 수 있다.
#
# 건드리지 않는 것: 난이도/게임모드/pvp/스폰/스폰보호/allow-flight/
# player-idle-timeout/max-chained-neighbor-updates 등 게임플레이를
# 바꾸는 항목, online-mode/white-list/권한 등 보안 항목,
# enable-rcon/query/command-block 등 다른 도구가 쓸 수 있는 항목,
# rate-limit(모드 패킷 오탐으로 킥될 위험).
# ----------------------------------------------------------------------
OPTIMAL_VIEW_DISTANCE = 8
OPTIMAL_SIMULATION_DISTANCE = 6
OPTIMAL_MAX_PLAYERS = 20
OPTIMAL_NETWORK_COMPRESSION_THRESHOLD = 512
OPTIMAL_ENTITY_BROADCAST_RANGE_PERCENTAGE = 100
OPTIMAL_MAX_TICK_TIME = 60000
OPTIMAL_SYNC_CHUNK_WRITES = False
OPTIMAL_REGION_FILE_COMPRESSION = "lz4"
_REGION_FILE_COMPRESSIONS = ("deflate", "gzip", "none", "lz4")


def _clamp_int(value, default, lo, hi):
    try:
        return max(lo, min(hi, int(float(value))))
    except (TypeError, ValueError):
        return default


def _clamp_distance(value, default):
    return _clamp_int(value, default, 2, 32)


def _valid_bool(value, default):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("true", "1", "yes", "on"):
            return True
        if text in ("false", "0", "no", "off"):
            return False
    if isinstance(value, (int, float)):
        return bool(value)
    return default


def _valid_region_file_compression(value):
    text = str(value or "").strip().lower()
    if text in _REGION_FILE_COMPRESSIONS:
        return text
    return OPTIMAL_REGION_FILE_COMPRESSION


def optimized_server_properties(cfg):
    """적용할 server.properties 키 -> 값(문자열) 순서 dict.

    config.json 값이 이상하면 항목별 기본값/안전 범위로 되돌린다.
    특히 network-compression-threshold 0 이하(압축 끔)와
    max-tick-time 60000 미만(워치독 끔/과민)은 허용하지 않는다.
    """
    cfg = cfg or {}
    try:
        compression = int(float(cfg.get(
            "network_compression_threshold",
            OPTIMAL_NETWORK_COMPRESSION_THRESHOLD)))
    except (TypeError, ValueError):
        compression = OPTIMAL_NETWORK_COMPRESSION_THRESHOLD
    if compression <= 0:
        compression = OPTIMAL_NETWORK_COMPRESSION_THRESHOLD
    sync_writes = _valid_bool(
        cfg.get("sync_chunk_writes", OPTIMAL_SYNC_CHUNK_WRITES),
        OPTIMAL_SYNC_CHUNK_WRITES)
    return {
        "view-distance": str(_clamp_distance(
            cfg.get("view_distance", OPTIMAL_VIEW_DISTANCE),
            OPTIMAL_VIEW_DISTANCE)),
        "simulation-distance": str(_clamp_distance(
            cfg.get("simulation_distance",
                    OPTIMAL_SIMULATION_DISTANCE),
            OPTIMAL_SIMULATION_DISTANCE)),
        "network-compression-threshold": str(_clamp_int(
            compression, OPTIMAL_NETWORK_COMPRESSION_THRESHOLD,
            64, 4096)),
        "entity-broadcast-range-percentage": str(_clamp_int(
            cfg.get("entity_broadcast_range_percentage",
                    OPTIMAL_ENTITY_BROADCAST_RANGE_PERCENTAGE),
            OPTIMAL_ENTITY_BROADCAST_RANGE_PERCENTAGE, 10, 200)),
        "max-tick-time": str(_clamp_int(
            cfg.get("max_tick_time", OPTIMAL_MAX_TICK_TIME),
            OPTIMAL_MAX_TICK_TIME, OPTIMAL_MAX_TICK_TIME, 300000)),
        "sync-chunk-writes": "true" if sync_writes else "false",
        "max-players": str(_clamp_int(
            cfg.get("max_players", OPTIMAL_MAX_PLAYERS),
            OPTIMAL_MAX_PLAYERS, 1, 100)),
        "region-file-compression": _valid_region_file_compression(
            cfg.get("region_file_compression",
                    OPTIMAL_REGION_FILE_COMPRESSION)),
    }


def apply_server_properties_values(server_dir, targets):
    """server.properties의 targets 키만 직접 수정.

    반환 dict: path, created, changed, old{키:이전값|None},
    values{키:적용값}, changes[(키, 이전값|None, 적용값), ...],
    old_view, old_sim, view, sim(하위 호환).
    파일이 없으면 targets 키만 담은 파일로 새로 만든다(나머지 항목은
    서버가 기본값으로 채운다). 중복 키는 첫 줄만 남기고 제거한다
    (Java properties는 마지막 값이 이기므로 중복을 남기면 안 된다).
    이전값은 중복 중 마지막 값(실제로 적용되던 값)으로 기록한다.
    """
    targets = {str(k): str(v) for k, v in (targets or {}).items()}
    path = os.path.join(server_dir, "server.properties")
    old = {key: None for key in targets}
    created = not os.path.isfile(path)
    lines = []
    if not created:
        with open(path, "r", encoding="utf-8", errors="replace",
                  newline="") as f:
            lines = f.read().splitlines()
    seen = set()
    out = []
    for line in lines:
        stripped = line.strip()
        key = None
        if stripped and not stripped.startswith(("#", "!")):
            m = re.match(r"([A-Za-z0-9_.-]+)\s*[=:]\s*(.*)$", stripped)
            if m and m.group(1) in targets:
                key = m.group(1)
                old[key] = m.group(2).strip()
        if key is None:
            out.append(line)
        elif key not in seen:
            seen.add(key)
            out.append(f"{key}={targets[key]}")
        # 중복 키 줄은 버린다
    for key in targets:
        if key not in seen:
            out.append(f"{key}={targets[key]}")
    new_text = "\n".join(out) + "\n"
    changed = created
    if not created:
        with open(path, "r", encoding="utf-8", errors="replace",
                  newline="") as f:
            changed = f.read().replace("\r\n", "\n") != new_text
    if changed:
        if not created:
            shutil.copyfile(path, path + ".createserver.bak")
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(new_text)
        if not created:
            try:
                shutil.copymode(path, tmp)
            except OSError:
                pass
        os.replace(tmp, path)
    changes = [(key, old[key], targets[key]) for key in targets
               if old[key] != targets[key]]
    return {"path": path, "created": created, "changed": changed,
            "old": old, "values": targets, "changes": changes,
            "old_view": old.get("view-distance"),
            "old_sim": old.get("simulation-distance"),
            "view": targets.get("view-distance"),
            "sim": targets.get("simulation-distance")}


def apply_view_simulation_distances(server_dir, view_distance,
                                    simulation_distance):
    """server.properties의 view/simulation-distance만 직접 수정.

    하위 호환용 래퍼. 반환 dict는 apply_server_properties_values와
    같고 old_view/old_sim/view/sim도 포함한다.
    """
    view = _clamp_distance(view_distance, OPTIMAL_VIEW_DISTANCE)
    sim = _clamp_distance(simulation_distance,
                          OPTIMAL_SIMULATION_DISTANCE)
    return apply_server_properties_values(server_dir, {
        "view-distance": view, "simulation-distance": sim})


def apply_server_properties_optimization(cfg):
    """설정이 켜져 있으면 server.properties 최적화 적용, 아니면 None."""
    if not cfg.get("view_distance_optimization", True):
        return None
    server_dir = (cfg.get("server_dir") or "").strip()
    if not server_dir or not os.path.isdir(server_dir):
        return None
    return apply_server_properties_values(
        server_dir, optimized_server_properties(cfg))


# ----------------------------------------------------------------------
# FTB Chunks 월드 설정 강제 동기화
# 팩 config/ftbchunks-world.snbt(클레임 18 / 포스로드 6)를 넣어도
# <월드>/serverconfig/ftbchunks-world.snbt 가 이미 있으면 그쪽이
# 우선해서, 인당 512/32 같은 옛 값이 그대로 남는다. 그래서 서버
# 시작 직전 월드 쪽 파일의 아래 키만 팩 값으로 직접 맞춘다.
# 나머지 줄/주석/순서는 보존하고, 바뀔 때만 .createserver.bak
# 백업을 남긴다. config.json의 ftb_world_config_sync=false 로 끌
# 수 있다(끄면 월드 파일을 손으로 고쳐야 한다).
# ----------------------------------------------------------------------
FTB_WORLD_TARGETS = (
    # (섹션, 키, 값) 섹션 None = 최상위
    (None, "location_mode_override", "true"),
    (None, "long_range_tracker_interval", "40"),
    ("claiming", "max_claimed_chunks", "18"),
    ("claiming", "party_limit_mode", '"sum"'),
    ("claiming", "hard_team_claim_limit", "512"),
    ("force_loading", "max_force_loaded_chunks", "6"),
    ("force_loading", "hard_team_force_limit", "32"),
    ("force_loading", "force_load_mode", '"never"'),
    ("force_loading", "max_idle_days_before_unforce", "14.0d"),
    ("fake_players", "fake_players", '"allow"'),
)


def _ftb_level_name(server_dir):
    level = "world"
    try:
        with open(os.path.join(server_dir, "server.properties"),
                  encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.strip().startswith("level-name="):
                    level = line.strip().split("=", 1)[1].strip() or level
    except OSError:
        pass
    return level


def _snbt_sections(lines):
    """줄마다 소속 섹션 경로(tuple)와 섹션 닫는 줄 위치를 계산.

    반환: (line_section, section_close) - line_section[i]는 i줄이
    속한 섹션 경로, section_close[path]는 그 섹션을 닫는 '}' 줄
    번호. 문자열/주석 안의 중괄호는 세지 않는다(단순 스캔)."""
    line_section = []
    section_close = {}
    stack = []
    root_seen = False
    for i, line in enumerate(lines):
        stripped = line.strip()
        line_section.append(tuple(stack))
        if stripped.startswith("#"):
            continue
        # 문자열 제거 후 중괄호만 본다
        code = re.sub(r'"(?:[^"\\]|\\.)*"', '""', line)
        m = re.match(r"\s*([A-Za-z0-9_.-]+)\s*:\s*\{", code)
        if m and code.count("{") > code.count("}"):
            stack.append(m.group(1))
            continue
        for ch in code:
            if ch == "{":
                if not root_seen and not stack:
                    root_seen = True  # 최상위 { 는 섹션이 아니다
                else:
                    stack.append("")
            elif ch == "}":
                if stack:
                    section_close[tuple(stack)] = i
                    stack.pop()
                else:
                    section_close[()] = i  # 최상위 닫는 줄
    return line_section, section_close


def apply_ftb_world_config(server_dir):
    """월드 serverconfig/ftbchunks-world.snbt의 팩 키만 맞춘다.

    반환 dict: path, created, changed, changes[(키, 이전값|None, 새값)]
    파일이 없으면 팩 값만 담은 파일로 새로 만든다(나머지는 FTB가
    기본값으로 채운다)."""
    level = _ftb_level_name(server_dir)
    path = os.path.join(server_dir, level, "serverconfig",
                        "ftbchunks-world.snbt")
    created = not os.path.isfile(path)
    if created:
        lines = ["{"]
        section = None
        for sec, key, value in FTB_WORLD_TARGETS:
            if sec != section:
                if section is not None:
                    lines.append("\t}")
                section = sec
                if sec is not None:
                    lines.append(f"\t{sec}: {{")
            indent = "\t\t" if sec else "\t"
            lines.append(f"{indent}{key}: {value}")
        if section is not None:
            lines.append("\t}")
        lines.append("}")
        new_text = "\n".join(lines) + "\n"
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(new_text)
        os.replace(tmp, path)
        return {"path": path, "created": True, "changed": True,
                "changes": [(k, None, v) for _, k, v in FTB_WORLD_TARGETS]}

    with open(path, "r", encoding="utf-8", errors="replace",
              newline="") as f:
        original = f.read()
    lines = original.replace("\r\n", "\n").split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    changes = []
    for sec, key, value in FTB_WORLD_TARGETS:
        want = (sec,) if sec else ()
        line_section, section_close = _snbt_sections(lines)
        found = None
        for i, line in enumerate(lines):
            if line_section[i] != want:
                continue
            m = re.match(r"(\s*)" + re.escape(key) + r"\s*:\s*([^#\n]*?)\s*$",
                         line)
            if m:
                found = (i, m.group(1), m.group(2).strip())
                break
        if found is not None:
            i, indent, old = found
            if old != value:
                lines[i] = f"{indent}{key}: {value}"
                changes.append((key, old, value))
            continue
        # 키가 없으면 섹션 안에 넣고, 섹션도 없으면 만들어 넣는다
        changes.append((key, None, value))
        if sec and (sec,) in section_close:
            at = section_close[(sec,)]
            lines.insert(at, f"\t\t{key}: {value}")
        elif sec:
            root_close = section_close.get((), len(lines))
            lines[root_close:root_close] = [
                f"\t{sec}: {{", f"\t\t{key}: {value}", "\t}"]
        else:
            root_close = section_close.get((), len(lines))
            lines.insert(root_close, f"\t{key}: {value}")
    new_text = "\n".join(lines) + "\n"
    changed = new_text != original.replace("\r\n", "\n")
    if changed:
        shutil.copyfile(path, path + ".createserver.bak")
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(new_text)
        try:
            shutil.copymode(path, tmp)
        except OSError:
            pass
        os.replace(tmp, path)
    return {"path": path, "created": False, "changed": changed,
            "changes": changes}


def apply_ftb_world_config_sync(cfg):
    """설정이 켜져 있으면 FTB 월드 설정 동기화, 아니면 None."""
    if not cfg.get("ftb_world_config_sync", True):
        return None
    server_dir = (cfg.get("server_dir") or "").strip()
    if not server_dir or not os.path.isdir(server_dir):
        return None
    return apply_ftb_world_config(server_dir)

DEFAULT_CONFIG = {
    "server_dir": "",
    "java_path": "java",
    "launch_mode": "auto",          # auto | win_args | jar | bat | custom
    "jar_file": "",                 # launch_mode=jar 일 때 (서버 폴더 기준 상대경로 가능)
    "custom_command": "",           # launch_mode=custom 일 때 전체 명령
    "ram_min_gb": 16,   # 10명+Create 기준 기본 힙 (128GB PC에서도 16GB면 충분, 그 이상은 GC만 길어짐)
    "ram_max_gb": 16,
    "extra_jvm_args": " ".join(aikar_jvm_args(16)),
    "aikar_flags": True,   # Aikar 최적화 + Xms=Xmx (설정에서 끌 수 있음)
    "view_distance_optimization": True,  # 시작 시 server.properties 최적화 직접 수정
    "ftb_world_config_sync": True,  # 시작 시 월드 FTB 청크 설정을 팩 값(18/6)으로 맞춤
    "view_distance": OPTIMAL_VIEW_DISTANCE,            # 시야 거리 (청크)
    "simulation_distance": OPTIMAL_SIMULATION_DISTANCE,  # 시뮬레이션 거리 (청크)
    "max_players": OPTIMAL_MAX_PLAYERS,  # 최대 인원 (10명 + 여유 2)
    "network_compression_threshold":
        OPTIMAL_NETWORK_COMPRESSION_THRESHOLD,  # 패킷 압축 기준 (바이트)
    "entity_broadcast_range_percentage":
        OPTIMAL_ENTITY_BROADCAST_RANGE_PERCENTAGE,  # 엔티티 전송 거리 %
    "max_tick_time": OPTIMAL_MAX_TICK_TIME,  # 워치독 (ms, 60000 미만 불가)
    "sync_chunk_writes": OPTIMAL_SYNC_CHUNK_WRITES,  # 청크 동기 쓰기
    "region_file_compression":
        OPTIMAL_REGION_FILE_COMPRESSION,  # 청크 파일 압축 방식
    "auto_restart_crash": True,
    "auto_restart_delay_sec": 10,
    "scheduled_restart_time": "",   # "04:00" 형식, 비우면 끔
    "backup_dir": "",               # 비우면 서버폴더/backups
    "world_dirs": "world",          # 쉼표 구분
    "backup_keep": 10,
    "auto_backup_hours": 0,         # 간격 자동 백업 (시간), 0이면 끔
    "auto_backup_times": "",        # 지정 시각 자동 백업 "04:00, 16:00", 비우면 끔
    "tps_poll_sec": 30,             # 0이면 끔 (끄면 TPS 저하 알림도 안 옴)
    "tps_alert_threshold": 18.0,    # 이 값 미만이면 저하, 0이면 알림 끔
    "tps_alert_consecutive": 3,     # 연속 이 횟수 미만일 때 알림 (순간 하락 무시)
    "tps_alert_cooldown_min": 10,   # 저하 지속 시 재알림 간격 (분), 0=회복 전까지 1회
    "tps_alert_sound": True,        # 알림 시 벨소리
    "tps_alert_ingame": False,      # 게임 채팅에도 공지 (기본 끔)
    "sync_exclude_patterns": [],  # 수동 제외 패턴 (사용자 지정)
    "force_include_patterns": [],  # 강제 포함 패턴
    "sync_backup_old_mods": True,   # 동기화 전 기존 mods 백업
    "last_pack_version": "",
}


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            cfg.update(data)
    except FileNotFoundError:
        pass
    except Exception:
        pass
    # 예전 기본 JVM 인자 그대로면 새 기본값으로 바꿔 설정 화면에도
    # 실제 적용될 값이 보이게 한다. 사용자가 직접 바꾼 값은 유지.
    if (cfg.get("extra_jvm_args") or "").split() == \
            OLD_DEFAULT_EXTRA_JVM_ARGS.split():
        cfg["extra_jvm_args"] = DEFAULT_CONFIG["extra_jvm_args"]
    return cfg


def save_config(cfg):
    tmp = CONFIG_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(cfg, f, ensure_ascii=False, indent=2)
    os.replace(tmp, CONFIG_PATH)


# ----------------------------------------------------------------------
# 고아 서버 프로세스 감지 / 파일 잠금 / 로그 파일 / 재시작 제한
# ----------------------------------------------------------------------
JAVA_PROCESS_NAMES = {"java", "javaw", "java.exe", "javaw.exe"}


def _norm_path(path):
    """경로 비교용 정규화 (대소문자/슬래시/끝 슬래시 통일)."""
    if not path:
        return ""
    text = str(path).replace("\\", "/")
    if not re.match(r"^[a-zA-Z]:/", text) and not text.startswith("/"):
        text = os.path.abspath(text).replace("\\", "/")
    return text.lower().rstrip("/")


def cmdline_matches_server_dir(cmdline, server_dir):
    """java 명령줄에 서버 폴더 경로가 들어 있는지.

    win_args 방식은 상대경로(@libraries/...)만 써서 명령줄에 서버
    폴더가 없을 수 있다. 그 경우는 프로세스 cwd로 판정한다.
    """
    target = _norm_path(server_dir)
    if not target or not cmdline:
        return False
    if isinstance(cmdline, (list, tuple)):
        joined = " ".join(str(x) for x in cmdline)
    else:
        joined = str(cmdline)
    joined = joined.replace("\\", "/").lower()
    return target in joined


def _proc_info(proc):
    """psutil Process(또는 테스트용 가짜 객체)에서 정보 dict 추출."""
    info = getattr(proc, "info", None)
    if isinstance(info, dict) and info:
        return info
    out = {}
    for key in ("pid", "name", "cmdline", "cwd", "create_time"):
        val = getattr(proc, key, None)
        try:
            out[key] = val() if callable(val) else val
        except Exception:
            out[key] = None
    return out


def find_orphan_server_processes(server_dir, exclude_pids=(),
                                 process_iter=None):
    """서버 폴더를 사용 중인 java 프로세스 목록.

    앱이 강제 종료되면 자바 서버만 남아 모드 jar를 잠그고(동기화
    WinError 32), 새 서버 시작도 월드 잠금으로 실패한다. java/javaw
    프로세스 중 cwd가 서버 폴더이거나 명령줄에 서버 폴더 경로가
    들어 있는 것을 찾는다. exclude_pids(앱이 직접 띄운 서버 트리)는
    제외한다. 반환: [{pid, name, cmdline, cwd, create_time}, ...]
    """
    if not server_dir:
        return []
    exclude = {int(x) for x in exclude_pids if x}
    target = _norm_path(server_dir)
    if process_iter is None:
        if not psutil:
            return []
        process_iter = psutil.process_iter(
            ["pid", "name", "cmdline", "cwd", "create_time"])
    found = []
    for proc in process_iter:
        try:
            info = _proc_info(proc)
        except Exception:
            continue
        pid = info.get("pid")
        if not pid or int(pid) in exclude or int(pid) == os.getpid():
            continue
        name = (info.get("name") or "").lower()
        if name not in JAVA_PROCESS_NAMES:
            continue
        cwd = info.get("cwd")
        if _norm_path(cwd) == target or \
                cmdline_matches_server_dir(info.get("cmdline"), server_dir):
            found.append({"pid": int(pid), "name": info.get("name"),
                          "cmdline": info.get("cmdline"), "cwd": cwd,
                          "create_time": info.get("create_time")})
    return found


def kill_processes(pids, timeout=10):
    """PID 목록(자식 포함) 강제 종료. 종료 확인된 PID 목록 반환."""
    killed = []
    if not psutil:
        return killed
    procs = []
    for pid in pids:
        try:
            parent = psutil.Process(int(pid))
            procs.extend(parent.children(recursive=True))
            procs.append(parent)
        except Exception:
            pass
    for proc in procs:
        try:
            proc.kill()
        except Exception:
            pass
    try:
        _gone, alive = psutil.wait_procs(procs, timeout=timeout)
    except Exception:
        alive = []
    alive_pids = {x.pid for x in alive}
    return [int(pid) for pid in pids if int(pid) not in alive_pids]


def world_session_lock_path(server_dir):
    """server.properties의 level-name 기준 session.lock 경로."""
    level = "world"
    try:
        with open(os.path.join(server_dir, "server.properties"),
                  encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.strip().startswith("level-name="):
                    level = line.strip().split("=", 1)[1].strip() or level
    except OSError:
        pass
    return os.path.join(server_dir, level, "session.lock")


def is_session_locked(server_dir):
    """월드 session.lock이 실제로 잠겨 있는지 (보조 신호).

    파일 존재만으로는 부족하다(서버 꺼져도 파일은 남는다). 잠금을
    직접 걸어 보고 실패하면 다른 서버가 월드를 열고 있는 것이다.
    """
    path = world_session_lock_path(server_dir)
    if not os.path.isfile(path):
        return False
    try:
        f = open(path, "r+b")
    except OSError:
        return True
    try:
        if sys.platform == "win32":
            import msvcrt
            try:
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError:
                return True
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            try:
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return True
            fcntl.flock(f.fileno(), fcntl.LOCK_UN)
        return False
    finally:
        f.close()


class SyncLockedError(RuntimeError):
    """동기화 중 파일이 잠겨 있어 중단한 경우 (WinError 32 등)."""

    def __init__(self, path, original=None):
        self.path = path
        msg = (f"파일이 사용 중이라 동기화를 중단했습니다: {path}\n"
               "서버(자바) 프로세스가 아직 실행 중일 가능성이 큽니다. "
               "작업 관리자에서 java 프로세스를 종료한 뒤 다시 시도하세요. "
               "(반쯤 적용된 상태는 롤백했습니다)")
        super().__init__(msg)
        self.original = original


def _is_lock_error(exc):
    if isinstance(exc, PermissionError):
        return True
    return getattr(exc, "winerror", None) in (32, 33) or \
        getattr(exc, "errno", None) in (13, 32)


def retry_file_op(fn, path, attempts=4, base_delay=0.5, sleep=time.sleep):
    """파일 작업을 잠금 오류 시 몇 번 재시도. 끝내 실패하면
    SyncLockedError로 바꿔 던진다."""
    last = None
    for i in range(attempts):
        try:
            return fn()
        except OSError as e:
            if not _is_lock_error(e):
                raise
            last = e
            if i + 1 < attempts:
                sleep(base_delay * (2 ** i))
    raise SyncLockedError(path, last)


def should_auto_restart(history, now, limit=CRASH_RESTART_LIMIT,
                        window=CRASH_RESTART_WINDOW_SEC):
    """크래시 재시작 루프 방지 판정.

    history: 최근 자동 재시작 시각 목록. 반환: (허용 여부, 정리된 목록)
    """
    pruned = [t for t in history if now - t < window]
    return len(pruned) < limit, pruned


class ConsoleLogFile:
    """exe 옆 logs 폴더에 실행마다 콘솔 전체를 파일로 저장.

    서버 콘솔(TPS 조회 응답 포함)과 앱 메시지를 모두 기록해,
    사용자가 파일 하나만 보내면 전체 에러를 볼 수 있게 한다.

    write()는 호출한 스레드(UI/리더/작업)에서 디스크를 건드리지 않고
    대기 목록에 문자열만 넣는다. 실제 파일 쓰기와 주기 flush는 이 객체
    전용 데몬 스레드가 맡으므로, 디스크가 느려지거나 막혀도 UI가
    멈추지 않는다. flush()는 호출 시점까지의 내용이 파일에 반영될 때까지
    기다리는 동기 경계(복사/저장/종료/테스트용)다.
    """

    def __init__(self, base_dir=None, keep=LOG_KEEP_FILES,
                 flush_interval=None):
        self.path = None
        self._fh = None
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._pending = collections.deque()
        self._flush_requested = 0      # flush() 요청 누적 번호
        self._flushed_upto = 0         # 파일에 반영 완료된 요청 번호
        self._closed = False
        self._writer = None
        self._flush_interval = (LOG_FLUSH_INTERVAL_SEC
                                if flush_interval is None
                                else flush_interval)
        try:
            log_dir = os.path.join(base_dir or app_dir(), LOG_DIR_NAME)
            os.makedirs(log_dir, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            self.path = os.path.join(log_dir, f"console-{stamp}.log")
            # 줄마다 flush하지 않고 블록 단위로 버퍼링한다. 전용 스레드가
            # 주기적으로 flush하고, 복사/저장/종료 직전에 flush()로 반영한다.
            self._fh = open(self.path, "a", encoding="utf-8",
                            buffering=LOG_FILE_BUFFER_BYTES)
            self._prune(log_dir, keep)
            self._writer = threading.Thread(
                target=self._writer_loop, name="ConsoleLogFileWriter",
                daemon=True)
            self._writer.start()
        except Exception:
            if self._fh is not None:
                try:
                    self._fh.close()
                except Exception:
                    pass
            self.path = None
            self._fh = None
            self._writer = None
        # 창을 어떤 경로로 닫아도 마지막 버퍼가 유실되지 않게 한다.
        atexit.register(self.close)

    def _prune(self, log_dir, keep):
        try:
            files = sorted(
                (f for f in os.listdir(log_dir)
                 if f.startswith("console-") and f.endswith(".log")),
                reverse=True)
            for old in files[keep:]:
                try:
                    os.remove(os.path.join(log_dir, old))
                except OSError:
                    pass
        except OSError:
            pass

    def write(self, text):
        """대기 목록에만 넣는다(디스크 I/O 없음). 어느 스레드에서 불러도 된다."""
        if not self._fh:
            return
        stamp = datetime.now().strftime("%H:%M:%S")
        s = str(text)
        # 보통 한 줄(초장문 포함)은 splitlines 목록/복사 없이 바로 붙인다.
        if "\n" not in s and "\r" not in s:
            out = f"[{stamp}] {s}\n"
        else:
            out = "".join(f"[{stamp}] {line}\n"
                          for line in (s.splitlines() or [""]))
        with self._cond:
            if self._closed or self._fh is None or self._writer is None:
                return
            self._pending.append(out)
            self._cond.notify()

    def _writer_loop(self):
        """전용 스레드: 대기 로그를 파일에 쓰고 주기/요청 시 flush한다."""
        last_flush = time.monotonic()
        try:
            while True:
                with self._cond:
                    while (not self._pending and not self._closed
                           and self._flush_requested == self._flushed_upto
                           and (self._flush_interval is None
                                or time.monotonic() - last_flush
                                < self._flush_interval)):
                        if self._flush_interval is None:
                            self._cond.wait()
                        else:
                            left = self._flush_interval - (
                                time.monotonic() - last_flush)
                            self._cond.wait(max(0.01, left))
                    chunks = list(self._pending)
                    self._pending.clear()
                    closing = self._closed
                    pending_flush = (self._flush_requested
                                     > self._flushed_upto)
                    flush_target = self._flush_requested
                    fh = self._fh
                if chunks and fh is not None:
                    try:
                        for chunk in chunks:
                            fh.write(chunk)
                    except (OSError, ValueError):
                        pass
                do_flush = (closing or pending_flush
                            or (self._flush_interval is not None
                                and time.monotonic() - last_flush
                                >= self._flush_interval))
                if fh is not None and do_flush:
                    try:
                        fh.flush()
                    except (OSError, ValueError):
                        pass
                if do_flush:
                    last_flush = time.monotonic()
                with self._cond:
                    if flush_target > self._flushed_upto:
                        self._flushed_upto = flush_target
                    self._cond.notify_all()
                    if closing and not self._pending:
                        return
        finally:
            with self._cond:
                if self._flush_requested > self._flushed_upto:
                    self._flushed_upto = self._flush_requested
                self._cond.notify_all()

    def flush(self):
        """대기 중인 로그를 파일에 반영되게 한다(동기).

        UI 주기 타이머(_poll_queue)에서는 부르지 않는다. 로그 복사/저장,
        창 종료, 테스트처럼 완전한 파일 내용이 꼭 필요할 때만 쓴다.
        """
        if not self._fh:
            return
        with self._cond:
            writer = self._writer
            if writer is None or not writer.is_alive():
                try:
                    if self._fh:
                        self._fh.flush()
                except (OSError, ValueError):
                    pass
                return
            self._flush_requested += 1
            target = self._flush_requested
            self._cond.notify_all()
            while (self._flushed_upto < target and writer.is_alive()
                   and not self._closed):
                self._cond.wait(0.05)

    def close(self):
        """대기 중인 로그까지 모두 쓰고 flush한 뒤 파일을 닫는다."""
        writer = self._writer
        with self._cond:
            if self._closed and self._fh is None:
                return
            self._closed = True
            self._cond.notify_all()
        if writer is not None and writer is not threading.current_thread():
            writer.join(timeout=5.0)
            if writer.is_alive():
                # 디스크가 막혀 writer가 못 끝난 예외 상황: 더 기다리지 않는다.
                return
        with self._cond:
            fh = self._fh
            if fh is None:
                return
            try:
                for chunk in list(self._pending):
                    fh.write(chunk)
                self._pending.clear()
                fh.flush()
            except (OSError, ValueError):
                pass
            try:
                fh.close()
            except Exception:
                pass
            self._fh = None


class StdinCommandWriter:
    """서버 stdin으로 명령을 보내는 단일 백그라운드 라이터.

    submit()은 큐에 넣기만 하므로, 서버가 아직 stdin을 읽지 않아 파이프가
    가득 차거나 자바가 멈춰 있어도 UI 스레드가 블록되지 않는다. 명령은
    하나의 스레드가 FIFO 순서대로 write/flush한다. 쓰기 예외가 나면
    스레드를 끝내고 이후 submit()은 False를 돌려준다.
    """

    def __init__(self, proc, on_error=None):
        self._proc = proc
        self._on_error = on_error
        self._queue = queue.Queue()
        self._lock = threading.Lock()
        self._closed = False
        self._dead = False
        self._thread = threading.Thread(
            target=self._run, name="StdinCommandWriter", daemon=True)
        self._thread.start()

    @property
    def alive(self):
        with self._lock:
            return not self._closed and not self._dead

    def submit(self, cmd):
        """명령을 순서대로 대기시킨다. 받을 수 없으면 False."""
        with self._lock:
            if self._closed or self._dead:
                return False
            try:
                self._queue.put_nowait(cmd)
            except Exception:
                return False
            return True

    def close(self):
        """새 명령을 막고, 이미 큐에 있는 명령까지 처리한 뒤 스레드를 끝낸다."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
        try:
            self._queue.put_nowait(None)
        except Exception:
            pass

    def _run(self):
        while True:
            cmd = self._queue.get()
            if cmd is None:
                return
            try:
                stdin = self._proc.stdin
                if stdin is None:
                    raise BrokenPipeError("stdin 없음")
                stdin.write((cmd + "\n").encode("utf-8"))
                stdin.flush()
            except Exception as e:
                with self._lock:
                    self._dead = True
                    notify = (not self._closed and self._on_error is not None)
                if notify:
                    try:
                        self._on_error(e)
                    except Exception:
                        pass
                return


# ----------------------------------------------------------------------
# 로그 파싱 (테스트 대상 핵심 로직)
# ----------------------------------------------------------------------
# 실제 로그는 "[시각] [Server thread/INFO] [minecraft/MinecraftServer]: ..."
# 처럼 로거 이름이 끼어 있다. 예전 정규식은 이 구간이 없어 접속/퇴장/채팅
# 분류가 실제로는 맞지 않았으므로, 로거 구간을 선택적으로 허용한다.
_LOG_PREFIX = (r"(?:\[(?P<time>\d{2}:\d{2}:\d{2})\]\s*)?"
               r"\[Server thread/INFO\](?:\s*\[[^\]]+\])?:\s*")
RE_JOIN = re.compile(_LOG_PREFIX + r"(?P<name>\w{1,16}) joined the game")
RE_LEAVE = re.compile(_LOG_PREFIX + r"(?P<name>\w{1,16}) left the game")
RE_LIST = re.compile(
    r"There are (\d+) of a max of (\d+) players online:?\s*(.*)$")
RE_TPS = re.compile(r"Mean TPS:\s*([0-9]+(?:\.[0-9]+)?)")
RE_TICK_MS = re.compile(r"Mean tick time:\s*([0-9]+(?:\.[0-9]+)?)\s*ms")
# NeoForge 21.1.268 실제 출력 (universal jar lang 파일 확인):
#   en: "Overall: 20.00 TPS (5.00 ms/tick)"
#       "minecraft:overworld: 20.00 TPS (5.00 ms/tick)"
#   ko: "전체: 20.00 TPS(초당 5.00틱)"  (두 번째 값은 ms/tick인데 번역이 이렇다)
RE_TPS_OVERALL = re.compile(
    r"(?:Overall|전체):\s*([0-9]+(?:[.,][0-9]+)?)\s*TPS\s*"
    r"\(\s*(?:초당\s*)?([0-9]+(?:[.,][0-9]+)?)\s*(?:ms/tick|틱)\)")
RE_TPS_DIMENSION = re.compile(
    r":\s*[0-9]+(?:[.,][0-9]+)?\s*TPS\s*"
    r"\(\s*(?:초당\s*)?[0-9]+(?:[.,][0-9]+)?\s*(?:ms/tick|틱)\)")
RE_DONE = re.compile(r'Done \([0-9.]+s\)! For help, type "help"')
# 유저 채팅: "<이름> 내용". 서명 없는 채팅은 "[Not Secure] <이름> 내용".
# 이름 자리에는 칭호/닉네임이 섞일 수 있어 '>' 전까지를 이름으로 본다.
RE_CHAT = re.compile(
    _LOG_PREFIX + r"(?:\[Not Secure\]\s*)?<(?P<name>[^>\n]{1,64})>\s"
    r"(?P<message>.*)$")
# 이 팩의 커스텀 채팅(Profile_Server)은 바닐라 "<이름> 내용"이 아니라
# "[칭호] 닉네임 : 내용" / "닉네임 : 내용"으로 server.tell 한다.
# 그래서 위 정규식만으로는 유저 채팅 탭이 비어 있었다.
RE_CHAT_CUSTOM = re.compile(
    _LOG_PREFIX + r"(?P<name>(?:\[[^\]\n]{1,32}\]\s*)?[^:\[\]\n]{1,48}?)"
    r"\s:\s(?P<message>.*)$")
_CHAT_SYSTEM_NAMES = {"server", "[server]", "kubejs", "[kubejs]"}
# 유저 명령어: 바닐라가 남기는 "이름 issued server command: /명령 ..." 줄.
# 앱 콘솔에서 직접 친 명령("> ...")은 유저 명령어가 아니므로 넣지 않는다.
RE_USER_COMMAND = re.compile(
    _LOG_PREFIX + r"(?P<name>[A-Za-z0-9_]{2,16}) issued server command:\s*"
    r"(?P<command>/.*)$")
RE_WARN = re.compile(r"/WARN\]")
RE_ERROR = re.compile(r"/(ERROR|FATAL)\]")


def parse_chat_line(line):
    """서버 로그 줄 -> 유저 채팅 dict 또는 None.

    반환: {"kind": "chat", "time": "HH:MM:SS"|"", "name": 이름,
           "text": 내용}
    [Server] 공지(say)나 시스템 메시지는 유저 대화가 아니라 제외한다.
    파티/귓속말 탭 입력은 패킷으로 가서 콘솔 로그에 남지 않으므로
    여기에도 안 뜬다 (/파티·/w 같은 명령 형태는 명령어 탭에 남는다).
    """
    m = RE_CHAT.search(line) or RE_CHAT_CUSTOM.search(line)
    if not m:
        return None
    name = m.group("name").strip()
    if not name or name.lower() in _CHAT_SYSTEM_NAMES:
        return None
    # 시스템 안내문 오탐 방지: 이름에 문장 부호가 있거나 너무 길면 제외
    if any(c in name for c in ".!?/\\") or len(name.split()) > 4:
        return None
    return {"kind": "chat", "time": m.group("time") or "",
            "name": name, "text": m.group("message")}


# 관리자 채팅은 바닐라 채팅과 같은 길이로 제한한다. 입력칸에서 붙여넣은
# 줄바꿈이 서버 stdin의 다음 명령으로 실행되지 않도록 한 줄로 정규화한다.
ADMIN_CHAT_MAX_LENGTH = 256


def normalize_admin_chat_message(text):
    """관리자 채팅 입력 -> 한 줄 메시지 (빈 입력이면 빈 문자열)."""
    if text is None:
        return ""
    message = re.sub(r"[\r\n\t\f\v]+", " ", str(text))
    message = re.sub(r"[\x00-\x1f\x7f]", "", message).strip()
    return message[:ADMIN_CHAT_MAX_LENGTH].rstrip()


def build_admin_chat_command(text):
    """관리자 채팅 입력 -> 서버 콘솔 명령. 빈 입력이면 None.

    say의 인자로 넣으므로 내용이 '/'로 시작해도 별도 명령으로 실행되지
    않는다. 게임 안에서는 '[Server] [관리자] 내용'으로 보인다.
    """
    message = normalize_admin_chat_message(text)
    if not message:
        return None
    return f"say [관리자] {message}"


def admin_chat_entry(text, when=None):
    """전송한 관리자 채팅을 유저 채팅 탭에 남길 항목으로 만든다.

    say 로그 줄은 [Server] 공지라 parse_chat_line이 제외하므로, 전송에
    성공한 경우에만 이 항목을 로컬로 추가해 중복 없이 보여준다.
    """
    moment = when or datetime.now()
    return {"kind": "chat", "time": moment.strftime("%H:%M:%S"),
            "name": "관리자",
            "text": normalize_admin_chat_message(text), "admin": True}


def parse_user_command(line):
    """서버 로그 줄 -> 유저 명령어 dict 또는 None.

    반환: {"kind": "command", "time": ..., "name": 이름,
           "text": "/명령 ..."}
    """
    m = RE_USER_COMMAND.search(line)
    if not m:
        return None
    return {"kind": "command", "time": m.group("time") or "",
            "name": m.group("name"), "text": m.group("command").strip()}


def parse_presence_line(line, when=None):
    """서버 로그 줄 -> 접속/퇴장 항목 dict 또는 None.

    반환: {"kind": "presence", "date": "YYYY-MM-DD",
           "time": "HH:MM:SS", "name": 이름,
           "event": "join"|"leave", "text": "접속"|"퇴장"}
    로그 줄에는 시각만 있어 날짜는 수신 시점(when, 기본 지금)으로
    붙인다. 접속내역은 앱을 껐다 켜도 봐야 해서 날짜까지 남긴다.
    """
    m = RE_JOIN.search(line)
    event, text = "join", "접속"
    if not m:
        m = RE_LEAVE.search(line)
        event, text = "leave", "퇴장"
    if not m:
        return None
    moment = when or datetime.now()
    return {"kind": "presence",
            "date": moment.strftime("%Y-%m-%d"),
            "time": m.group("time") or moment.strftime("%H:%M:%S"),
            "name": m.group("name"), "event": event, "text": text}


def format_duration(seconds):
    """초 -> '1시간 23분' / '5분 12초' / '42초'."""
    total = max(0, int(seconds))
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}시간 {minutes}분"
    if minutes:
        return f"{minutes}분 {secs}초"
    return f"{secs}초"


def format_log_entry(entry):
    """채팅/명령어/접속내역 항목 한 줄 표시 문자열 (복사/검색 공용)."""
    if entry.get("kind") == "presence":
        stamp = f"[{entry.get('date', '')} {entry.get('time', '')}] "
        line = f"{stamp}{entry['name']} {entry['text']}"
        if entry.get("duration"):
            line += f" (접속 시간 {entry['duration']})"
        return line
    stamp = f"[{entry['time']}] " if entry.get("time") else ""
    if entry.get("kind") == "command":
        return f"{stamp}{entry['name']}: {entry['text']}"
    if entry.get("admin"):
        return f"{stamp}[{entry['name']}] {entry['text']}"
    return f"{stamp}<{entry['name']}> {entry['text']}"


# 접속내역은 채팅/명령어와 달리 앱을 껐다 켜도 남아야 해서
# exe 옆 logs/join-history.log에 한 줄씩 쌓고, 시작할 때 최근
# 항목을 읽어 탭에 채운다. 콘솔 로그 정리(_prune)는 console-*.log만
# 지우므로 이 파일은 건드리지 않는다.
PRESENCE_HISTORY_NAME = "join-history.log"
PRESENCE_HISTORY_LOAD_LIMIT = 1000
_RE_PRESENCE_HISTORY = re.compile(
    r"^\[(?P<date>\d{4}-\d{2}-\d{2}) (?P<time>\d{2}:\d{2}:\d{2})\]\s+"
    r"(?P<name>\w{1,16}) (?P<text>접속|퇴장)"
    r"(?: \(접속 시간 (?P<duration>[^)]+)\))?$")


def presence_history_path(base_dir=None):
    return os.path.join(base_dir or app_dir(), LOG_DIR_NAME,
                        PRESENCE_HISTORY_NAME)


def append_presence_history(entry, path=None):
    """접속/퇴장 항목을 내역 파일에 한 줄 추가. 실패해도 조용히 넘어간다."""
    try:
        target = path or presence_history_path()
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "a", encoding="utf-8") as f:
            f.write(format_log_entry(entry) + "\n")
    except OSError:
        pass


def load_presence_history(path=None,
                          limit=PRESENCE_HISTORY_LOAD_LIMIT):
    """내역 파일에서 최근 limit개 항목을 읽어 온다 (없으면 빈 목록)."""
    try:
        with open(path or presence_history_path(),
                  encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    except OSError:
        return []
    entries = []
    for line in lines[-limit:]:
        m = _RE_PRESENCE_HISTORY.match(line.strip())
        if not m:
            continue
        entry = {"kind": "presence", "date": m.group("date"),
                 "time": m.group("time"), "name": m.group("name"),
                 "event": "join" if m.group("text") == "접속" else "leave",
                 "text": m.group("text")}
        if m.group("duration"):
            entry["duration"] = m.group("duration")
        entries.append(entry)
    return entries


def clear_presence_history(path=None):
    """내역 파일을 비운다 (접속내역 탭 [비우기]용)."""
    try:
        target = path or presence_history_path()
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "w", encoding="utf-8"):
            pass
    except OSError:
        pass


def classify_line(line):
    """콘솔 색상 구분용 분류: error|warn|chat|command|info|plain"""
    if RE_ERROR.search(line):
        return "error"
    if RE_WARN.search(line):
        return "warn"
    if parse_chat_line(line):
        return "chat"
    if parse_user_command(line):
        return "command"
    if "[Server thread/INFO]" in line or "/INFO]" in line:
        return "info"
    return "plain"


def drain_queue_batch(q, max_items=300, time_budget=0.008):
    """큐에서 최대 max_items개 / time_budget초까지만 꺼낸다.

    UI 스레드 폴링에서 무제한으로 비우면 로그 폭주 시 한 번의
    콜백이 수 초~수 분 걸려 창이 '응답 없음'이 된다.
    """
    items = []
    deadline = time.monotonic() + time_budget
    while len(items) < max_items:
        try:
            items.append(q.get_nowait())
        except queue.Empty:
            break
        if len(items) % 50 == 0 and time.monotonic() >= deadline:
            break
    return items


def group_log_lines(batch):
    """연속된 같은 태그 줄들을 하나의 삽입 문자열로 묶는다."""
    groups = []
    for text, tag in batch:
        if groups and groups[-1][1] == tag:
            groups[-1][0].append(text)
        else:
            groups.append(([text], tag))
    return [("\n".join(lines) + "\n", tag) for lines, tag in groups]


def truncate_display_line(text, max_chars=None):
    """화면 표시용으로 한 줄을 앞부분만 남긴다(원본 로그 파일은 그대로).

    Windows Tk Text는 wrap="word"로 수만 자짜리 한 줄을 넣으면 그 줄의
    줄바꿈 레이아웃을 계산하느라 UI 스레드를 수백 ms~수 초 멈춘다.
    표시용 문자열만 자르고 저장 파일에는 원문 전체가 남는다.
    """
    if max_chars is None:
        max_chars = CONSOLE_DISPLAY_LINE_MAX_CHARS
    text = "" if text is None else str(text)
    if not max_chars or len(text) <= max_chars:
        return text
    # 생략 안내까지 포함해 전체 길이가 max_chars를 넘지 않게 앞부분을 자른다.
    template = " … (+{}자 생략)"
    omitted = len(text)
    for _ in range(2):
        keep = max(0, max_chars - len(template.format(omitted)))
        omitted = len(text) - keep
    keep = max(0, max_chars - len(template.format(omitted)))
    return text[:keep] + template.format(omitted)


def build_console_chunks(batch,
                         max_chars=None,
                         max_lines=None,
                         max_chunk_chars=None):
    """콘솔 배치를 (삽입 문자열, 태그, 원본 항목 수) 청크 목록으로 만든다.

    같은 태그가 이어지는 줄은 묶되, 한 번의 Tk insert가 너무 커지지 않게
    줄 수/글자 수로 잘라 UI 스레드가 한 호출에 얼지 않게 한다. 화면
    표시 문자열만 자르고 batch의 원본 항목은 건드리지 않는다.
    """
    if max_chars is None:
        max_chars = CONSOLE_DISPLAY_LINE_MAX_CHARS
    if max_lines is None:
        max_lines = CONSOLE_INSERT_CHUNK_LINES
    if max_chunk_chars is None:
        max_chunk_chars = CONSOLE_INSERT_CHUNK_CHARS
    chunks = []
    cur = []
    cur_tag = None
    cur_chars = 0
    for text, tag in batch:
        disp = truncate_display_line(text, max_chars)
        size = len(disp) + 1
        if cur and (tag != cur_tag or len(cur) >= max_lines
                    or cur_chars + size > max_chunk_chars):
            chunks.append(("\n".join(cur) + "\n", cur_tag, len(cur)))
            cur = []
            cur_chars = 0
        if not cur:
            cur_tag = tag
        cur.append(disp)
        cur_chars += size
    if cur:
        chunks.append(("\n".join(cur) + "\n", cur_tag, len(cur)))
    return chunks


# ----------------------------------------------------------------------
# 콘솔/로그 대량 출력 최적화
# ----------------------------------------------------------------------
# 콘솔 위젯에 남기는 줄 수(기존 값 유지). 넘으면 앞부분을 조금씩 지운다.
CONSOLE_MAX_LINES = 5000
CONSOLE_TRIM_TO_LINES = 4000
# 한 번에 지우는 최대 줄 수. Tk Text delete("1.0", "N.0")가 한 번에
# 너무 많은 줄을 지우면 그 자체로 UI를 막으므로 여러 틱에 나눠 지운다.
CONSOLE_TRIM_CHUNK_LINES = 250
# 리더 스레드 -> UI 스레드 콘솔 대기 링버퍼 상한. 서버가 이보다 빠르게
# 내보내면 가장 오래된 대기 줄을 버린다(전체 로그는 ConsoleLogFile에 남음).
CONSOLE_QUEUE_MAX_LINES = 6000
# 콘솔 배치 플러시 주기(ms). Windows 메시지 루프가 클릭/페인트를 먼저
# 처리할 틈을 주기 위해 33~50ms 이상으로 유지한다(80ms ≈ 12.5fps).
CONSOLE_FLUSH_INTERVAL_MS = 80
CONSOLE_MIN_FLUSH_INTERVAL_MS = 33
CONSOLE_POLL_IDLE_MS = 100
# _poll_queue 1회 실행의 총 시간 예산(초). 이 예산 안에서 UI 콜백/로그 탭/
# 콘솔을 나눠 처리하고, 못 다 한 항목은 링버퍼에 되돌려 다음 틱에 이어
# 처리한다. 한 번의 콜백이 길어져 Windows 메시지 루프를 굶기지 않게 한다.
POLL_TOTAL_BUDGET_SEC = 0.010
UI_QUEUE_BUDGET_SEC = 0.004
LOG_VIEW_BUDGET_SEC = 0.003
CONSOLE_BUDGET_SEC = 0.008
# 플러시 1회에 콘솔에 넣는 최대 줄 수.
CONSOLE_FLUSH_MAX_LINES = 400
# 콘솔 화면 표시용 한 줄 최대 글자 수. 원본은 ConsoleLogFile에 전체가
# 남고 Tk Text에는 앞부분만 넣는다(긴 스택 트레이스/JSON 줄 얼음 방지).
CONSOLE_DISPLAY_LINE_MAX_CHARS = 500
# 한 번의 Tk insert에 넣는 최대 줄/글자 수. 큰 배치를 잘게 나눠 예산
# 안에서 조금씩 넣는다.
CONSOLE_INSERT_CHUNK_LINES = 40
CONSOLE_INSERT_CHUNK_CHARS = 8000
# 유저 채팅/명령어/접속내역 탭 항목 상한(기존 값 유지)과 유지 개수.
LOG_VIEW_ENTRY_CAP = 3000
LOG_VIEW_KEEP_ENTRIES = 2500
LOG_VIEW_TEXT_MAX_LINES = 5000
# 채팅/명령어/접속내역 탭 표시용 한 항목 최대 글자 수(원본 항목은 그대로).
LOG_VIEW_DISPLAY_MAX_CHARS = 450
# 리더 스레드 -> UI 스레드 대기 항목 상한(탭 3개 x 항목 상한)과
# 플러시 1회 최대 항목 수.
LOG_VIEW_PENDING_MAX = LOG_VIEW_ENTRY_CAP * 3
LOG_VIEW_FLUSH_MAX = 80
# ConsoleLogFile 블록 버퍼 크기(바이트). 줄마다 flush하던 것을 전용
# 백그라운드 스레드가 주기적으로 flush하도록 바꿔 파일 I/O 시스템 콜을
# 줄이고 UI 스레드를 막지 않는다.
LOG_FILE_BUFFER_BYTES = 64 * 1024
# ConsoleLogFile 전용 스레드가 주기적으로 flush하는 간격(초).
LOG_FLUSH_INTERVAL_SEC = 0.5


class RingBuffer:
    """최근 maxlen개만 남기는 스레드 안전 링버퍼(여러 생산자 -> UI 소비자).

    queue.Queue 무제한 대기 대신 상한을 두어, 로그가 폭주해도 UI가
    따라가지 못할 때 메모리가 무한히 늘지 않게 한다. 꽉 차면 새 항목을
    막지 않고 가장 오래된 항목을 버린다(생산 스레드 = 서버 stdout 리더).
    """

    def __init__(self, maxlen):
        self._maxlen = max(1, int(maxlen))
        self._items = collections.deque()
        self._lock = threading.Lock()
        self.dropped = 0

    def put(self, item):
        with self._lock:
            if len(self._items) >= self._maxlen:
                self._items.popleft()
                self.dropped += 1
            self._items.append(item)

    def drain(self, max_items=None):
        """오래된 항목부터 최대 max_items개를 꺼내 목록으로 돌려준다."""
        with self._lock:
            count = len(self._items)
            if max_items is not None:
                count = min(count, max(0, int(max_items)))
            return [self._items.popleft() for _ in range(count)]

    def popleft(self):
        """가장 오래된 항목 하나를 꺼낸다. 없으면 (False, None)."""
        with self._lock:
            if not self._items:
                return False, None
            return True, self._items.popleft()

    def push_front(self, items):
        """처리하지 못한 항목을 원래 순서대로 맨 앞에 되돌린다.

        되돌리는 도중 상한을 넘으면 링버퍼 규칙과 같은 오래된 항목부터
        버린다(계속 밀려도 최신 로그가 남고, dropped가 증가해 생략 안내가
        표시된다).
        """
        items = list(items)
        if not items:
            return
        with self._lock:
            self._items.extendleft(reversed(items))
            while len(self._items) > self._maxlen:
                self._items.popleft()
                self.dropped += 1

    def clear(self):
        """대기 중인 항목을 모두 버린다."""
        with self._lock:
            self._items.clear()

    def empty(self):
        with self._lock:
            return not self._items

    def __len__(self):
        with self._lock:
            return len(self._items)


# `\s:\s`는 " : " 외에 탭/캐리지리턴 등 다른 공백이 낄 수도 있어 정규식으로
# 확인한다. 채팅 커스텀 형식(RE_CHAT_CUSTOM)을 매 줄 돌리지 않기 위한 사전 거름.
_RE_SPACED_COLON = re.compile(r"\s:\s")


def analyze_console_line(line):
    """콘솔 색상 태그와 채팅/명령어 항목을 한 번에 판정한다.

    classify_line() + (parse_chat_line() or parse_user_command())와 같은
    결과를 돌려주되, 같은 줄을 정규식으로 두 번 훑지 않도록 한 번에
    처리하고 값싼 부분 문자열로 먼저 거른다.
    반환: (태그, 항목 dict 또는 None)
    """
    entry = None
    if (("<" in line and ">" in line)
            or (":" in line and _RE_SPACED_COLON.search(line))):
        entry = parse_chat_line(line)
    if entry is None and "issued server command:" in line:
        entry = parse_user_command(line)
    if "/ERROR]" in line or "/FATAL]" in line:
        tag = "error"
    elif "/WARN]" in line:
        tag = "warn"
    elif entry is not None:
        tag = "chat" if entry.get("kind") == "chat" else "command"
    elif "[Server thread/INFO]" in line or "/INFO]" in line:
        tag = "info"
    else:
        tag = "plain"
    return tag, entry


def widget_at_bottom(widget):
    """스크롤이 맨 아래에 있는지 확인한다.

    사용자가 위로 스크롤해 과거 로그를 읽는 중이면 자동 스크롤을 하지
    않기 위한 판정. 아직 배치되지 않은 위젯은 (0.0, 1.0)을 돌려준다.
    """
    try:
        _first, last = widget.yview()[:2]
        return last >= 0.999
    except Exception:
        return True


def parse_join(line):
    m = RE_JOIN.search(line)
    return m.group("name") if m else None


def parse_leave(line):
    m = RE_LEAVE.search(line)
    return m.group("name") if m else None


def parse_list(line):
    """list 명령 응답 -> (현재, 최대, [이름...]) 또는 None"""
    m = RE_LIST.search(line)
    if not m:
        return None
    names = [n.strip() for n in m.group(3).split(",") if n.strip()]
    return int(m.group(1)), int(m.group(2)), names


def _to_float(text):
    return float(text.replace(",", "."))


def parse_tps(line):
    """
    neoforge tps 응답 -> (tps, tick_ms) 또는 None.
    차원별 줄이 전체 값을 덮어쓰지 않도록 Overall/전체 줄만 값으로 쓴다.
    구 Forge 형식(Mean TPS/Mean tick time)도 함께 받는다.
    """
    m = RE_TPS_OVERALL.search(line)
    if m:
        return _to_float(m.group(1)), _to_float(m.group(2))
    tps = RE_TPS.search(line)
    ms = RE_TICK_MS.search(line)
    if not tps and not ms:
        return None
    return (float(tps.group(1)) if tps else None,
            float(ms.group(1)) if ms else None)


def is_tps_line(line):
    """자동 조회 응답 숨김 대상인지 (전체/차원별/구 형식 모두)."""
    return bool(RE_TPS_OVERALL.search(line)
                or RE_TPS_DIMENSION.search(line)
                or "Mean TPS" in line or "Mean tick time" in line
                or line.rstrip().endswith("TPS from last 1m, 5m, 15m:"))


# 지정 시각 백업을 놓쳤을 때 따라잡는 유예 (초).
# 앱을 예약 시각 조금 뒤에 켜거나 다른 작업 중이었으면 이 안에 실행한다.
# 그보다 오래 지난 시각은 오늘 몫을 건너뛰고 내일 다시 한다.
BACKUP_TIME_GRACE_SEC = 30 * 60
# 다른 작업 때문에 미뤄진 예약 백업이 이보다 오래 밀리면 버린다.
BACKUP_PENDING_EXPIRE_SEC = 6 * 3600


def parse_backup_times(text):
    """'04:00, 16:30' -> [(4, 0), (16, 30)] 정렬·중복 제거.

    쉼표/공백 구분을 모두 받고, 형식이 틀리거나 범위를 벗어난
    항목(예: 25:00)은 버린다.
    """
    times = set()
    for part in re.split(r"[,\s]+", str(text or "").strip()):
        if not part:
            continue
        m = re.fullmatch(r"(\d{1,2}):(\d{2})", part)
        if not m:
            continue
        hour, minute = int(m.group(1)), int(m.group(2))
        if 0 <= hour <= 23 and 0 <= minute <= 59:
            times.add((hour, minute))
    return sorted(times)


def invalid_backup_time_tokens(text):
    """백업 시각 입력에서 버려질 항목 목록 (저장 시 경고용)."""
    bad = []
    for part in re.split(r"[,\s]+", str(text or "").strip()):
        if not part:
            continue
        m = re.fullmatch(r"(\d{1,2}):(\d{2})", part)
        if not m or not (0 <= int(m.group(1)) <= 23
                         and 0 <= int(m.group(2)) <= 59):
            bad.append(part)
    return bad


def format_backup_times(times):
    return ", ".join(f"{h:02d}:{m:02d}" for h, m in times)


def due_backup_times(times, now_dt, done_keys,
                     grace_sec=BACKUP_TIME_GRACE_SEC):
    """지금 실행해야 할 예약 백업 키 목록 ['2026-12-18 04:00', ...].

    예약 시각부터 grace_sec 안이고 오늘 아직 안 한 것만 돌려준다.
    자정을 넘긴 유예(예: 23:50 예약, 00:10 실행)도 어제 날짜 키로 잡는다.
    """
    due = []
    for day_offset in (0, -1):
        day = (now_dt + timedelta(days=day_offset)).date()
        for hour, minute in times:
            target = datetime(day.year, day.month, day.day, hour, minute)
            delta = (now_dt - target).total_seconds()
            key = target.strftime("%Y-%m-%d %H:%M")
            if 0 <= delta < grace_sec and key not in done_keys:
                due.append(key)
    return due


def next_backup_datetime(times, now_dt):
    """다음 예약 백업 시각 (오늘 남은 것 중 가장 이른 것, 없으면 내일)."""
    if not times:
        return None
    for day_offset in (0, 1):
        day = (now_dt + timedelta(days=day_offset)).date()
        for hour, minute in times:
            target = datetime(day.year, day.month, day.day, hour, minute)
            if target > now_dt:
                return target
    return None


class TpsAlertTracker:
    """TPS 저하 알림 상태기계.

    - 기준 미만 측정이 consecutive회 연속일 때 처음 알린다
      (순간 하락 한 번으로 울리지 않게).
    - 저하가 이어지면 cooldown_sec마다 다시 알린다.
      cooldown_sec가 0이면 회복 전까지 한 번만 알린다.
    - 기준 이상이 2회 연속이면 회복으로 보고 한 번 알린다.
      한 번 튀어 오른 값으로 회복 처리하지 않기 위해서다.
    """

    def __init__(self):
        self.reset()

    def reset(self):
        self.low_count = 0
        self.recovery_count = 0
        self.alerting = False
        self.last_alert_at = None

    def update(self, tps, now, threshold, consecutive=3,
               cooldown_sec=600):
        """측정값 하나를 넣고 'alert'|'recovered'|None을 돌려준다."""
        if tps is None or not threshold or threshold <= 0:
            self.low_count = 0
            self.recovery_count = 0
            self.alerting = False
            return None
        need = max(1, int(consecutive or 1))
        if tps < threshold:
            self.low_count += 1
            self.recovery_count = 0
            if self.low_count < need:
                return None
            if not self.alerting:
                self.alerting = True
                self.last_alert_at = now
                return "alert"
            if cooldown_sec and cooldown_sec > 0 \
                    and self.last_alert_at is not None \
                    and now - self.last_alert_at >= cooldown_sec:
                self.last_alert_at = now
                return "alert"
            return None
        self.low_count = 0
        if self.alerting:
            self.recovery_count += 1
            if self.recovery_count >= 2:
                self.alerting = False
                self.recovery_count = 0
                self.last_alert_at = None
                return "recovered"
        return None


def is_excluded(filename, patterns):
    name = filename.lower()
    return any(fnmatch.fnmatch(name, p.lower()) for p in patterns if p.strip())


def backup_filename(now=None):
    now = now or datetime.now()
    return now.strftime("world-backup-%Y%m%d-%H%M%S.zip")


def parse_version(tag):
    """'v1.2.3' -> (1,2,3). 비교 불가하면 None"""
    m = re.match(r"v?(\d+)\.(\d+)\.(\d+)", (tag or "").strip())
    if not m:
        return None
    return tuple(int(x) for x in m.groups())


def is_newer(latest_tag, current=APP_VERSION):
    a, b = parse_version(latest_tag), parse_version(current)
    if a is None or b is None:
        return False
    return a > b


def human_bytes(n):
    if n is None:
        return "-"
    units = ["B", "KB", "MB", "GB", "TB"]
    v = float(n)
    for u in units:
        if v < 1024 or u == units[-1]:
            return f"{v:.1f} {u}" if u != "B" else f"{int(v)} B"
        v /= 1024
    return f"{v:.1f} TB"


def fmt_uptime(sec):
    sec = int(sec)
    h, r = divmod(sec, 3600)
    m, s = divmod(r, 60)
    return f"{h:02d}:{m:02d}:{s:02d}"


# ----------------------------------------------------------------------
# GitHub 릴리스 조회/다운로드
# ----------------------------------------------------------------------
def github_latest_release(repo, timeout=15):
    url = f"https://api.github.com/repos/{repo}/releases/latest"
    req = urllib.request.Request(url, headers={
        "Accept": "application/vnd.github+json",
        "User-Agent": f"{APP_NAME}/{APP_VERSION}",
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def find_asset(release, name):
    for a in release.get("assets", []):
        if a.get("name") == name:
            return a
    return None


def download_file(url, dest, progress_cb=None, timeout=60):
    req = urllib.request.Request(url, headers={
        "User-Agent": f"{APP_NAME}/{APP_VERSION}"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        total = int(resp.headers.get("Content-Length") or 0)
        done = 0
        with open(dest, "wb") as f:
            while True:
                chunk = resp.read(1024 * 256)
                if not chunk:
                    break
                f.write(chunk)
                done += len(chunk)
                if progress_cb:
                    progress_cb(done, total)
    if total and done != total:
        raise RuntimeError(
            f"다운로드가 불완전합니다: {done}/{total} bytes")
    return dest


# ----------------------------------------------------------------------
# 모드 jar 메타데이터 판정 (서버에서 못 쓰는 모드 자동 비활성화)
# ----------------------------------------------------------------------
# 전용 서버 시작을 실제로 막는다고 부팅 테스트로 확인된 modId만 넣는다.
# 추측으로 빼지 않는다. 실측: 2026-12-14, Create 1.4.33 팩 모드 132개를
# NeoForge 21.1.268 전용 서버에 전부 넣고 켜서, 크래시 원인이 된 것만
# 하나씩 비활성화했다. 아래 5개만 끄면 나머지 127개(FancyMenu, Iris,
# EntityCulling, Xaero 월드맵/미니맵/unified-xaero-worldmap 등 포함)는
# 전부 켜진 상태로 서버가 Done까지 정상 시작된다.
# 2026-12-16 추가 실측: Epic Fight 21.17.3.1 본체는 켜진 상태로 Done
# 도달(CuriosCompat 자동 로드). Auto Combat 1.1.1은 클라이언트 전용이라
# 서버에서 net/minecraft/client/player/LocalPlayer 로드를 시도해
# ModLoadingException(invalid dist DEDICATED_SERVER)으로 크래시 —
# 아래 epicfightautocombat 만 끄고 본체 epicfight 는 켠다.
SERVER_BLOCKING_MODIDS = {
    # SodiumWorkarounds 부트스트랩이 org.lwjgl.Version을 찾다
    # NoClassDefFoundError로 메인 스레드 종료
    "sodium",
    # CWB$NeoForge 클래스 로드 시 invalid dist DEDICATED_SERVER
    "cwb",
    # WiZoom 정적 초기화에서 net/minecraft/client/Minecraft 로드 시도
    "wi_zoom",
    # Iris Flywheel Compat 초기화에서 client/gui Screen 로드 시도
    "irisflw",
    # Fabric environment=client — Connector가 서버에서 로드 거부,
    # 모드 로딩 실패로 처리됨
    "status-effect-bars",
    # Epic Fight Auto Combat — 클라이언트 전용. 전용 서버에서
    # LocalPlayer 클래스 로드 시도로 ModLoadingException 크래시 (실측)
    "epicfightautocombat",
}


def _parse_mods_toml(text):
    """neoforge.mods.toml/mods.toml에서 modId, displayTest, 의존성 side 추출."""
    info = {"mod_ids": [], "display_test": None, "dep_sides": []}
    try:
        import tomllib
        data = tomllib.loads(text)
        for mod in data.get("mods", []) or []:
            if isinstance(mod, dict):
                if mod.get("modId"):
                    info["mod_ids"].append(str(mod["modId"]).lower())
                if mod.get("displayTest"):
                    info["display_test"] = str(mod["displayTest"])
        deps = data.get("dependencies", {}) or {}
        if isinstance(deps, dict):
            for entries in deps.values():
                if isinstance(entries, list):
                    for e in entries:
                        if isinstance(e, dict) and e.get("side"):
                            info["dep_sides"].append(str(e["side"]).upper())
        return info
    except Exception:
        pass
    # tomllib 실패 시 정규식 폴백
    info["mod_ids"] = [m.lower() for m in
                       re.findall(r'^\s*modId\s*=\s*"([^"]+)"', text, re.M)]
    m = re.search(r'displayTest\s*=\s*"([^"]+)"', text)
    if m:
        info["display_test"] = m.group(1)
    info["dep_sides"] = [s.upper() for s in
                         re.findall(r'^\s*side\s*=\s*"([^"]+)"', text, re.M)]
    return info


def inspect_jar(path):
    """jar 메타데이터 읽기. 실패해도 예외 없이 빈 정보 반환."""
    info = {"mod_ids": [], "display_test": None, "dep_sides": [],
            "fabric_env": None, "fabric_id": None, "source": None}
    try:
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            for cand in ("META-INF/neoforge.mods.toml", "META-INF/mods.toml"):
                if cand in names:
                    text = z.read(cand).decode("utf-8", "replace")
                    parsed = _parse_mods_toml(text)
                    info.update(parsed)
                    info["source"] = cand
                    break
            if "fabric.mod.json" in names:
                try:
                    raw = z.read("fabric.mod.json").decode("utf-8", "replace")
                    # Fabric json은 주석/후행 쉼표가 있을 수 있어 느슨하게 파싱
                    try:
                        fj = json.loads(raw)
                    except Exception:
                        fj = {}
                        m = re.search(r'"environment"\s*:\s*"([^"]+)"', raw)
                        if m:
                            fj["environment"] = m.group(1)
                        m = re.search(r'"id"\s*:\s*"([^"]+)"', raw)
                        if m:
                            fj["id"] = m.group(1)
                    info["fabric_env"] = fj.get("environment")
                    if fj.get("id"):
                        info["fabric_id"] = str(fj["id"]).lower()
                        if info["fabric_id"] not in info["mod_ids"]:
                            info["mod_ids"].append(info["fabric_id"])
                    if not info["source"]:
                        info["source"] = "fabric.mod.json"
                except Exception:
                    pass
    except Exception:
        pass
    return info


def decide_mod(filename, info, manual_exclude, force_include,
               hint_patterns=None):
    """
    반환: (action, reason)
      action = 'disable' | 'keep' | 'ambiguous'
    - 강제 포함 패턴에 걸리면 무조건 keep
    - 수동 제외 패턴 / 실측으로 확인된 서버 시작 차단 modId /
      순수 Fabric jar의 environment=client(Connector가 서버에서 로드
      거부 — NeoForge 메타데이터가 같이 있는 듀얼 로더 jar는 서버에서
      정상 로드되므로 제외)면 disable (이유 명시)
    - 힌트 패턴(기본 목록)에만 걸리면 ambiguous (비활성화하지 않음)
    """
    hint_patterns = hint_patterns if hint_patterns is not None \
        else DEFAULT_EXCLUDE_PATTERNS
    if is_excluded(filename, force_include or []):
        return "keep", "강제 포함 목록"
    if is_excluded(filename, manual_exclude or []):
        return "disable", "수동 제외 목록"
    for mid in info.get("mod_ids", []):
        if mid in SERVER_BLOCKING_MODIDS:
            return "disable", f"서버 시작을 막는 모드 (실측 확인, modId={mid})"
    if (info.get("fabric_env") or "").lower() == "client" \
            and info.get("source") == "fabric.mod.json":
        return "disable", "Fabric environment=client (순수 Fabric jar)"
    sides = info.get("dep_sides") or []
    if sides and all(s == "CLIENT" for s in sides):
        return "ambiguous", "의존성 side가 전부 CLIENT (애매)"
    if is_excluded(filename, hint_patterns):
        return "ambiguous", "파일명이 서버 차단 모드 패턴과 유사 (애매)"
    return "keep", ""


# ----------------------------------------------------------------------
# 서버 실행 명령 구성
# ----------------------------------------------------------------------
def find_win_args(server_dir):
    """NeoForge 서버의 win_args.txt 경로 탐색."""
    base = os.path.join(server_dir, "libraries", "net", "neoforged",
                        "neoforge")
    if os.path.isdir(base):
        for ver in sorted(os.listdir(base), reverse=True):
            cand = os.path.join(base, ver, "win_args.txt")
            if os.path.isfile(cand):
                return cand
    return None


def build_launch_command(cfg):
    """(명령 리스트 또는 문자열, 설명) 반환. 실패 시 ValueError."""
    server_dir = cfg.get("server_dir", "").strip()
    if not server_dir or not os.path.isdir(server_dir):
        raise ValueError("서버 폴더가 올바르지 않습니다. 설정에서 지정하세요.")
    mode = cfg.get("launch_mode", "auto")
    java = cfg.get("java_path", "java").strip() or "java"
    ram_min, ram_max = heap_gb_of(cfg)
    ram = [f"-Xms{ram_min}G", f"-Xmx{ram_max}G"]
    extra = optimized_jvm_args(cfg, ram_max)

    def win_args_cmd():
        wa = find_win_args(server_dir)
        if not wa:
            return None
        rel = os.path.relpath(wa, server_dir)
        cmd = [java]
        user_args = os.path.join(server_dir, "user_jvm_args.txt")
        if os.path.isfile(user_args):
            # user_jvm_args.txt를 먼저 읽고, 앱 설정(RAM/최적화)이
            # 뒤에서 덮게 한다. 예전 순서에서는 파일 안의 -Xmx 등이
            # 설정 화면 값을 조용히 무시할 수 있었다.
            cmd.append("@user_jvm_args.txt")
        cmd += ram + extra + UTF8_JVM_ARGS + [f"@{rel}", "nogui"]
        return cmd

    def jar_cmd():
        jar = (cfg.get("jar_file") or "").strip()
        if not jar:
            # 서버 폴더에서 그럴듯한 jar 자동 탐색
            cands = [f for f in os.listdir(server_dir)
                     if f.lower().endswith(".jar")
                     and "installer" not in f.lower()]
            if len(cands) == 1:
                jar = cands[0]
            else:
                return None
        return ([java] + ram + extra + UTF8_JVM_ARGS
                + ["-jar", jar, "nogui"])

    if mode == "custom":
        cmd = (cfg.get("custom_command") or "").strip()
        if not cmd:
            raise ValueError("사용자 지정 실행 명령이 비어 있습니다.")
        return cmd, "사용자 지정 명령"
    if mode == "bat":
        bat = os.path.join(server_dir, "run.bat")
        if not os.path.isfile(bat):
            raise ValueError("서버 폴더에 run.bat이 없습니다.")
        return ["cmd", "/c", "run.bat"], "run.bat"
    if mode == "win_args":
        cmd = win_args_cmd()
        if not cmd:
            raise ValueError("NeoForge win_args.txt를 찾지 못했습니다.")
        return cmd, f"NeoForge win_args.txt, 힙 {ram_max}GB"
    if mode == "jar":
        cmd = jar_cmd()
        if not cmd:
            raise ValueError("실행할 jar를 찾지 못했습니다. 설정에서 지정하세요.")
        return cmd, f"jar 직접 실행, 힙 {ram_max}GB"
    # auto: win_args > jar > run.bat
    cmd = win_args_cmd()
    if cmd:
        return cmd, f"NeoForge win_args.txt (자동), 힙 {ram_max}GB"
    cmd = jar_cmd()
    if cmd:
        return cmd, f"jar 직접 실행 (자동), 힙 {ram_max}GB"
    if os.path.isfile(os.path.join(server_dir, "run.bat")):
        return ["cmd", "/c", "run.bat"], "run.bat (자동)"
    raise ValueError("서버 실행 방법을 찾지 못했습니다. "
                     "서버 폴더와 실행 방식을 확인하세요.")


# ----------------------------------------------------------------------
# 백업
# ----------------------------------------------------------------------
def prune_backups(backup_dir, keep):
    if keep is None or keep <= 0 or not os.path.isdir(backup_dir):
        return []
    files = sorted(
        (os.path.join(backup_dir, f) for f in os.listdir(backup_dir)
         if f.startswith("world-backup-") and f.endswith(".zip")),
        key=lambda p: os.path.getmtime(p))
    removed = []
    while len(files) > keep:
        old = files.pop(0)
        try:
            os.remove(old)
            removed.append(old)
        except OSError:
            pass
    return removed


def make_backup(server_dir, world_dirs, backup_dir, progress_cb=None):
    os.makedirs(backup_dir, exist_ok=True)
    dest = os.path.join(backup_dir, backup_filename())
    targets = []
    for wd in world_dirs:
        wd = wd.strip()
        if not wd:
            continue
        full = wd if os.path.isabs(wd) else os.path.join(server_dir, wd)
        if os.path.isdir(full):
            targets.append((wd, full))
    if not targets:
        raise ValueError("백업할 월드 폴더를 찾지 못했습니다.")
    total_files = sum(len(files) for _, full in targets
                      for _, _, files in os.walk(full))
    done = 0
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED,
                         compresslevel=6) as z:
        for wd, full in targets:
            for root, _dirs, files in os.walk(full):
                for fn in files:
                    fp = os.path.join(root, fn)
                    arc = os.path.join(wd, os.path.relpath(fp, full))
                    try:
                        z.write(fp, arc)
                    except OSError:
                        pass  # 잠긴 파일은 건너뜀
                    done += 1
                    if progress_cb and total_files:
                        progress_cb(done, total_files)
    return dest


# ----------------------------------------------------------------------
# 모드팩 동기화 (BroRaks/Create pack.zip)
# ----------------------------------------------------------------------
SYNC_DIRS = ["mods", "config", "kubejs", "defaultconfigs"]


def fetch_pack_info():
    """최신 릴리스에서 버전/manifest/pack.zip/server-pack.zip 정보 조회.

    server-pack.zip(2026-12-22~): kubejs/server_scripts 전용 자산.
    클라이언트 pack.zip에는 서버 스크립트가 더 이상 들어 있지 않으므로
    동기화 때 이 자산을 함께 받아 서버 kubejs에 합친다. 없는 릴리스
    (구버전)에서는 None — 기존 pack.zip만으로 동기화하는 폴백 경로.
    """
    rel = github_latest_release(PACK_REPO)
    tag = rel.get("tag_name", "")
    manifest_asset = find_asset(rel, "manifest.json")
    pack_asset = find_asset(rel, "pack.zip")
    server_pack_asset = find_asset(rel, "server-pack.zip")
    manifest = None
    if manifest_asset:
        try:
            req = urllib.request.Request(
                manifest_asset["browser_download_url"],
                headers={"User-Agent": f"{APP_NAME}/{APP_VERSION}"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                manifest = json.loads(resp.read().decode("utf-8"))
        except Exception:
            manifest = None
    return {"tag": tag, "release": rel, "manifest": manifest,
            "pack_asset": pack_asset,
            "server_pack_asset": server_pack_asset}


# ----------------------------------------------------------------------
# NeoForge 버전 감지/업데이트
# ----------------------------------------------------------------------
def neoforge_version_key(version):
    """'21.1.268' -> ((21,1,268), True). 베타 등은 안정판보다 낮게 본다.

    비교 불가한 문자열이면 None.
    """
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)(?:-(.+))?$",
                 (version or "").strip())
    if not m:
        return None
    nums = tuple(int(x) for x in m.groups()[:3])
    return nums, m.group(4) is None


def latest_stable_neoforge(versions, prefix=NEOFORGE_VERSION_PREFIX):
    """버전 목록에서 해당 마인크래프트 계열의 최신 안정판만 고른다."""
    best = None
    for v in versions or []:
        if not isinstance(v, str) or not v.startswith(prefix):
            continue
        key = neoforge_version_key(v)
        if key is None or not key[1]:   # -beta 등 사전 릴리스 제외
            continue
        if best is None or key > neoforge_version_key(best):
            best = v
    return best


def fetch_latest_neoforge(timeout=15):
    """NeoForge Maven API로 1.21.1용 최신 안정 버전 조회."""
    req = urllib.request.Request(NEOFORGE_MAVEN_API, headers={
        "Accept": "application/json",
        "User-Agent": f"{APP_NAME}/{APP_VERSION}",
    })
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    latest = latest_stable_neoforge(data.get("versions"))
    if not latest:
        raise RuntimeError("NeoForge 최신 버전을 찾지 못했습니다.")
    return latest


def pack_neoforge_version(manifest):
    """모드팩 manifest.json에서 NeoForge 버전 추출 (없으면 None)."""
    loader = (manifest or {}).get("loader") or {}
    if loader.get("type") not in (None, "neoforge"):
        return None
    version = loader.get("version")
    return version if neoforge_version_key(version) else None


def detect_installed_neoforge(server_dir):
    """서버 폴더에 설치된 NeoForge 버전 감지 (없으면 None).

    libraries/net/neoforged/neoforge/<버전>/win_args.txt가 있으면 그
    버전을, 없으면 같은 폴더의 버전 이름 폴더를 본다. 그것도 없으면
    run.bat/run.sh 내용에서 버전 문자열을 찾는다. 여러 개면 가장 높은
    버전을 현재 설치본으로 본다 (업데이트 후 옛 폴더가 남을 수 있음).
    """
    if not server_dir or not os.path.isdir(server_dir):
        return None
    found = []
    base = os.path.join(server_dir, "libraries", "net", "neoforged",
                        "neoforge")
    if os.path.isdir(base):
        for name in os.listdir(base):
            if neoforge_version_key(name) is None:
                continue
            if not os.path.isdir(os.path.join(base, name)):
                continue
            # win_args.txt가 있는 폴더를 우선한다 (실제 실행에 쓰이는 것)
            has_args = os.path.isfile(
                os.path.join(base, name, "win_args.txt"))
            found.append((has_args, neoforge_version_key(name), name))
    if found:
        found.sort()
        return found[-1][2]
    for fname in ("run.bat", "run.sh"):
        path = os.path.join(server_dir, fname)
        if not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8", errors="ignore") as f:
                text = f.read()
        except OSError:
            continue
        for m in re.finditer(
                r"neoforge[/\\-](\d+\.\d+\.\d+(?:-[\w.]+)?)", text):
            if neoforge_version_key(m.group(1)):
                return m.group(1)
    return None


def _run_installer(cmd, cwd, log_cb):
    """installer 실행, 출력을 줄 단위로 log_cb에 흘린다. 종료 코드 반환."""
    creationflags = 0
    if os.name == "nt":
        # 콘솔 없는 부모가 java를 띄우면 검은 cmd 창이 따로 뜬다
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(
        cmd, cwd=cwd, stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT, env=utf8_java_env(),
        creationflags=creationflags)
    for raw in proc.stdout:
        line = decode_console_bytes(raw).rstrip("\r\n")
        if line:
            log_cb(line)
    return proc.wait()


def update_neoforge(cfg, target_version, log_cb, progress_cb=None,
                    runner=None):
    """installer jar를 받아 서버 폴더에 NeoForge를 설치/업데이트한다.

    run.bat, run.sh, user_jvm_args.txt는 설치 전에 백업해 둔다.
    user_jvm_args.txt(RAM 등 사용자 설정)는 설치기가 덮어썼으면 원래
    내용으로 복원하고, run.bat은 새 버전을 가리키는 설치기 생성본을
    쓰되 백업 경로를 로그로 알려준다.
    """
    server_dir = (cfg.get("server_dir") or "").strip()
    if not server_dir or not os.path.isdir(server_dir):
        raise ValueError("서버 폴더가 올바르지 않습니다. 설정에서 지정하세요.")
    if neoforge_version_key(target_version) is None:
        raise ValueError(f"NeoForge 버전이 올바르지 않습니다: "
                         f"{target_version}")
    java = (cfg.get("java_path") or "java").strip() or "java"
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backups = {}
    for fname in ("run.bat", "run.sh", "user_jvm_args.txt"):
        src = os.path.join(server_dir, fname)
        if os.path.isfile(src):
            dest = os.path.join(server_dir, f"{fname}.bak-{stamp}")
            shutil.copy2(src, dest)
            backups[fname] = dest
            log_cb(f"[NeoForge] {fname} 백업: {os.path.basename(dest)}")
    installer = os.path.join(
        server_dir, f"neoforge-{target_version}-installer.jar")
    try:
        log_cb(f"[NeoForge] {target_version} installer 다운로드 중...")
        download_file(
            NEOFORGE_INSTALLER_URL.format(v=target_version), installer,
            progress_cb=(lambda d, t: progress_cb(d, t))
            if progress_cb else None, timeout=120)
        log_cb(f"[NeoForge] 설치 실행: {java} -jar "
               f"{os.path.basename(installer)} --installServer")
        run = runner or _run_installer
        code = run([java, "-jar", installer,
                    "--installServer", server_dir], server_dir, log_cb)
        if code != 0:
            raise RuntimeError(
                f"NeoForge installer가 오류로 종료됐습니다 (exit {code}). "
                "콘솔 로그를 확인하세요.")
    finally:
        try:
            os.remove(installer)
        except OSError:
            pass
        # installer 로그 파일도 서버 폴더에 남지 않게 정리
        for extra in (installer + ".log",):
            try:
                os.remove(extra)
            except OSError:
                pass
    # user_jvm_args.txt는 사용자 설정이라 덮어써졌으면 복원
    user_args = os.path.join(server_dir, "user_jvm_args.txt")
    backup = backups.get("user_jvm_args.txt")
    if backup and os.path.isfile(backup):
        with open(backup, "rb") as f:
            original = f.read()
        current = None
        if os.path.isfile(user_args):
            with open(user_args, "rb") as f:
                current = f.read()
        if current != original:
            shutil.copy2(backup, user_args)
            log_cb("[NeoForge] user_jvm_args.txt를 원래 설정으로 "
                   "복원했습니다.")
    installed = detect_installed_neoforge(server_dir)
    if installed != target_version:
        raise RuntimeError(
            f"설치는 끝났지만 설치된 버전 확인에 실패했습니다 "
            f"(감지: {installed or '없음'}, 목표: {target_version}).")
    return {"version": installed, "backups": backups}


def _extract_pack_entries(z, names, prefix, wanted_dirs):
    """pack.zip에서 wanted_dirs 항목만 (zip이름, 상대경로) 목록으로."""
    entries = []
    for name in names:
        if name.endswith("/"):
            continue
        rel = name[len(prefix):] if prefix else name
        parts = rel.split("/")
        if parts[0] not in wanted_dirs or ".." in parts:
            continue
        entries.append((name, rel))
    return entries


def _stage_entries(z, entries, staging, log_cb, progress_cb, total,
                   mod_decider=None):
    """항목을 스테이징 폴더에 풀어 둔다 (서버 폴더는 아직 안 건드림).

    mod_decider(파일명, 스테이징경로) -> (action, reason) 이 있으면
    mods jar 판정을 스테이징에서 끝낸다. 반환: (copied, disabled,
    ambiguous)
    """
    copied = 0
    disabled = []
    ambiguous = []
    for name, rel in entries:
        dest = os.path.join(staging, rel)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "wb") as f:
            f.write(z.read(name))
        copied += 1
        if mod_decider and rel.split("/")[0] == "mods" \
                and rel.lower().endswith(".jar"):
            action, reason = mod_decider(os.path.basename(rel), dest)
            if action == "disable":
                retry_file_op(lambda: os.rename(dest, dest + ".disabled"),
                              dest)
                disabled.append((os.path.basename(rel), reason))
                log_cb(f"[동기화] 비활성화: {os.path.basename(rel)}"
                       f" — {reason}")
            elif action == "ambiguous":
                ambiguous.append((os.path.basename(rel), reason))
                log_cb(f"[동기화] 애매(그대로 둠): "
                       f"{os.path.basename(rel)} — {reason}")
        if progress_cb and total:
            progress_cb(copied, total, "동기화")
    return copied, disabled, ambiguous


def _apply_staged(server_dir, staging, replace_dirs, overlay_dirs,
                  keep_backup, log_cb, label):
    """스테이징 내용을 서버 폴더에 적용. 실패 시 저널로 롤백.

    replace_dirs(mods/kubejs): 폴더 통째 교체. 기존 폴더는 백업
    이름으로 옮기고, keep_backup이면 성공 후에도 남긴다.
    overlay_dirs(config 등): 파일 단위 덮어쓰기. 서버에만 있는
    파일은 지우지 않고, 덮어쓴 원본은 롤백용으로 보관했다가
    성공하면 버린다.
    파일 잠금(WinError 32)은 retry_file_op가 재시도하고, 끝내
    실패하면 SyncLockedError + 전체 롤백으로 반쯤 적용된 상태를
    남기지 않는다.
    """
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    journal = []   # 롤백 동작 목록 (역순 실행)
    kept_backups = []

    def _rollback():
        for undo in reversed(journal):
            try:
                undo()
            except Exception as e:
                log_cb(f"[{label}] 롤백 중 오류(수동 확인 필요): {e}")

    try:
        for d in replace_dirs:
            staged = os.path.join(staging, d)
            if not os.path.isdir(staged):
                continue
            dest = os.path.join(server_dir, d)
            backup = None
            if os.path.isdir(dest) and os.listdir(dest):
                backup = os.path.join(server_dir, f"_{d}_backup_{stamp}")
                retry_file_op(lambda: shutil.move(dest, backup), dest)
                journal.append(
                    lambda b=backup, t=dest: shutil.move(b, t))
            elif os.path.isdir(dest):
                retry_file_op(lambda: os.rmdir(dest), dest)
                journal.append(lambda t=dest: os.makedirs(t, exist_ok=True))
            retry_file_op(lambda: shutil.move(staged, dest), dest)
            journal.append(
                lambda t=dest: shutil.rmtree(t, ignore_errors=True))
            if backup:
                if keep_backup:
                    kept_backups.append(backup)
                    log_cb(f"[{label}] 기존 {d}를 "
                           f"{os.path.basename(backup)} 로 백업했습니다.")
        for d in overlay_dirs:
            staged = os.path.join(staging, d)
            if not os.path.isdir(staged):
                continue
            for root, _dirs, files in os.walk(staged):
                for fname in files:
                    src = os.path.join(root, fname)
                    rel = os.path.relpath(src, staging)
                    dest = os.path.join(server_dir, rel)
                    os.makedirs(os.path.dirname(dest), exist_ok=True)
                    if os.path.isfile(dest):
                        saved = src + ".orig"
                        shutil.copy2(dest, saved)
                        journal.append(
                            lambda sv=saved, t=dest: shutil.copy2(sv, t))
                    else:
                        journal.append(
                            lambda t=dest: os.path.isfile(t)
                            and os.remove(t))
                    retry_file_op(lambda: shutil.copy2(src, dest), dest)
    except BaseException:
        _rollback()
        raise
    # 성공: 백업 유지 옵션이 꺼진 폴더 백업만 정리
    if not keep_backup:
        for d in replace_dirs:
            backup = os.path.join(server_dir, f"_{d}_backup_{stamp}")
            if os.path.isdir(backup):
                shutil.rmtree(backup, ignore_errors=True)
    return kept_backups


def _download_pack_zip(cfg, log_cb, progress_cb, label):
    """최신 pack.zip(+server-pack.zip) 다운로드.

    반환: (버전, pack 임시 zip 경로, server-pack 임시 zip 경로 또는 None)
    server-pack.zip이 없는 구버전 릴리스면 None을 돌려주고, 호출부는
    기존처럼 pack.zip만으로 동기화한다(폴백 — 동기화가 깨지지 않음).
    """
    server_dir = cfg.get("server_dir", "").strip()
    if not server_dir or not os.path.isdir(server_dir):
        raise ValueError("서버 폴더가 올바르지 않습니다.")
    info = fetch_pack_info()
    if not info["pack_asset"]:
        raise ValueError("최신 릴리스에 pack.zip이 없습니다.")
    version = (info["manifest"] or {}).get("version") or info["tag"]
    log_cb(f"[{label}] 모드팩 버전 {version} 다운로드 중...")
    tmp_zip = os.path.join(app_dir(), "_pack_download.zip")
    download_file(info["pack_asset"]["browser_download_url"], tmp_zip,
                  progress_cb=lambda d, t: progress_cb and progress_cb(
                      d, t, "다운로드"))
    tmp_server_zip = None
    if info.get("server_pack_asset"):
        tmp_server_zip = os.path.join(app_dir(),
                                      "_server_pack_download.zip")
        download_file(
            info["server_pack_asset"]["browser_download_url"],
            tmp_server_zip,
            progress_cb=lambda d, t: progress_cb and progress_cb(
                d, t, "다운로드"))
        log_cb(f"[{label}] server-pack.zip(서버 전용 스크립트)도 받았습니다.")
    else:
        log_cb(f"[{label}] server-pack.zip이 없는 릴리스입니다. "
               "pack.zip만으로 동기화합니다(구버전 폴백).")
    return version, tmp_zip, tmp_server_zip


def _stage_server_scripts(tmp_server_zip, staging, log_cb, progress_cb):
    """server-pack.zip의 kubejs/server_scripts를 스테이징에 합친다.

    반환: 넣은 파일 수. 자산이 없거나 비어 있으면 0.
    클라이언트 pack.zip 쪽에 같은 경로가 있어도 서버 자산이 이긴다
    (스테이징에 나중에 덮어씀).
    """
    if not tmp_server_zip or not os.path.isfile(tmp_server_zip):
        return 0
    with zipfile.ZipFile(tmp_server_zip) as z:
        names = z.namelist()
        entries = _extract_pack_entries(z, names, "", ["kubejs"])
        entries = [(n, r) for n, r in entries
                   if r.startswith("kubejs/server_scripts/")]
        if not entries:
            log_cb("[동기화] server-pack.zip에 "
                   "kubejs/server_scripts가 없습니다.")
            return 0
        copied, _d, _a = _stage_entries(
            z, entries, staging, log_cb, progress_cb, len(entries))
    log_cb(f"[동기화] 서버 전용 스크립트 {copied}개를 합쳤습니다.")
    return copied


def _remove_tmp(path):
    try:
        if path:
            os.remove(path)
    except OSError:
        pass


def sync_pack(cfg, log_cb, progress_cb=None):
    """
    pack.zip을 받아 서버 폴더에 동기화.
    스테이징에 먼저 풀고 교체하므로, 파일 잠금 등으로 실패해도
    반쯤 적용된 상태가 남지 않는다 (저널 롤백).
    반환: 결과 dict {version, disabled:[(파일,이유)], ambiguous:[...], copied:int}
    """
    server_dir = cfg.get("server_dir", "").strip()
    version, tmp_zip, tmp_server_zip = _download_pack_zip(
        cfg, log_cb, progress_cb, "동기화")
    result = {"version": version, "disabled": [], "ambiguous": [],
              "copied": 0, "skipped_dirs": [], "server_scripts": 0}
    manual_exclude = cfg.get("sync_exclude_patterns") or []
    force_include = cfg.get("force_include_patterns") or []
    staging = os.path.join(
        server_dir,
        "_sync_staging_" + datetime.now().strftime("%Y%m%d-%H%M%S"))
    try:
        with zipfile.ZipFile(tmp_zip) as z:
            names = z.namelist()
            prefix = ""
            if names and all(n.startswith("pack/") for n in names
                             if not n.endswith("/")):
                prefix = "pack/"
            present_dirs = {n[len(prefix):].split("/")[0] for n in names
                            if n.startswith(prefix) and "/" in n[len(prefix):]}
            for d in SYNC_DIRS:
                if d not in present_dirs:
                    result["skipped_dirs"].append(d)
            entries = _extract_pack_entries(z, names, prefix, SYNC_DIRS)

            def _decide(filename, staged_path):
                return decide_mod(filename, inspect_jar(staged_path),
                                  manual_exclude, force_include)

            copied, disabled, ambiguous = _stage_entries(
                z, entries, staging, log_cb, progress_cb, len(entries),
                mod_decider=_decide)
            result.update(copied=copied, disabled=disabled,
                          ambiguous=ambiguous)
        # 서버 전용 스크립트(server-pack.zip)를 같은 스테이징에 합친 뒤
        # kubejs 폴더 통째 교체가 한 번에 적용되게 한다
        result["server_scripts"] = _stage_server_scripts(
            tmp_server_zip, staging, log_cb, progress_cb)
        if result["server_scripts"] and "kubejs" not in present_dirs:
            present_dirs.add("kubejs")
        _apply_staged(
            server_dir, staging,
            replace_dirs=[d for d in ("mods", "kubejs")
                          if d in present_dirs],
            overlay_dirs=[d for d in ("config", "defaultconfigs")
                          if d in present_dirs],
            keep_backup=bool(cfg.get("sync_backup_old_mods", True)),
            log_cb=log_cb, label="동기화")
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        _remove_tmp(tmp_zip)
        _remove_tmp(tmp_server_zip)
    log_cb(f"[동기화] 완료: 파일 {result['copied']}개, "
           f"비활성화 {len(result['disabled'])}개, "
           f"애매 {len(result['ambiguous'])}개")
    return result


def sync_kubejs(cfg, log_cb, progress_cb=None):
    """
    pack.zip을 받아 kubejs 폴더만 서버 폴더에 동기화.
    mods/config는 건드리지 않고 모드 비활성화 판정도 하지 않는다.
    스테이징 교체 + 롤백이라 실패해도 기존 kubejs가 온전하다.
    반환: 결과 dict {version, copied:int}
    """
    server_dir = cfg.get("server_dir", "").strip()
    version, tmp_zip, tmp_server_zip = _download_pack_zip(
        cfg, log_cb, progress_cb, "KubeJS 동기화")
    staging = os.path.join(
        server_dir,
        "_sync_staging_" + datetime.now().strftime("%Y%m%d-%H%M%S"))
    try:
        with zipfile.ZipFile(tmp_zip) as z:
            names = z.namelist()
            prefix = ""
            if names and all(n.startswith("pack/") for n in names
                             if not n.endswith("/")):
                prefix = "pack/"
            entries = _extract_pack_entries(z, names, prefix, ["kubejs"])
            if not entries:
                raise ValueError("pack.zip에 kubejs 폴더가 없습니다.")
            copied, _d, _a = _stage_entries(
                z, entries, staging, log_cb, progress_cb, len(entries))
        server_copied = _stage_server_scripts(
            tmp_server_zip, staging, log_cb, progress_cb)
        copied += server_copied
        _apply_staged(
            server_dir, staging, replace_dirs=["kubejs"], overlay_dirs=[],
            keep_backup=bool(cfg.get("sync_backup_old_mods", True)),
            log_cb=log_cb, label="KubeJS 동기화")
    finally:
        shutil.rmtree(staging, ignore_errors=True)
        _remove_tmp(tmp_zip)
        _remove_tmp(tmp_server_zip)
    log_cb(f"[KubeJS 동기화] 완료: 파일 {copied}개")
    return {"version": version, "copied": copied,
            "server_scripts": server_copied}


# ----------------------------------------------------------------------
# 자가 업데이트 (BroRaks/Create-Server 릴리스)
# ----------------------------------------------------------------------
def is_onedir_install(directory=None, frozen=None):
    """onedir 배포본으로 실행 중인지 (exe 옆에 _internal 폴더가 있는지)."""
    if frozen is None:
        frozen = getattr(sys, "frozen", False)
    if not frozen:
        return False
    directory = directory or app_dir()
    return os.path.isdir(os.path.join(directory, INTERNAL_DIR_NAME))


def needs_onedir_conversion(directory=None, frozen=None):
    """onefile 배포본으로 실행 중이라 onedir 전환이 필요한지."""
    if frozen is None:
        frozen = getattr(sys, "frozen", False)
    return bool(frozen) and not is_onedir_install(directory, frozen)


def check_self_update(release=None, directory=None, frozen=None):
    """
    자가 업데이트 가능 여부 dict 반환:
      tag: 최신 릴리스 태그
      asset: 받을 자산 (zip 우선, 없으면 구형 exe 폴백)
      newer: 새 버전인지
      convert: 버전은 같아도 onefile -> onedir 전환이 필요한지
      available: 업데이트/전환을 실행할 수 있는지
    """
    rel = release if release is not None \
        else github_latest_release(UPDATE_REPO)
    tag = rel.get("tag_name", "")
    zip_asset = find_asset(rel, ZIP_ASSET_NAME)
    asset = zip_asset or find_asset(rel, EXE_ASSET_NAME)
    newer = is_newer(tag)
    # 전환은 zip 자산이 있을 때만 가능하다. 같은 버전이라도 onefile로
    # 실행 중이면 zip을 받아 onedir로 갈아타는 것이 목적이다.
    convert = bool(zip_asset) and not newer and \
        needs_onedir_conversion(directory, frozen)
    return {
        "tag": tag,
        "asset": asset,
        "newer": newer,
        "convert": convert,
        "available": bool(asset) and (newer or convert),
    }


def validate_downloaded_exe(path, expected_size=None, min_size=1024 * 1024):
    """
    다운로드한 exe가 완전한지 검증한다. 불완전하면 RuntimeError.
    - 릴리스 자산 크기와 정확히 일치하는지 (크기를 알 때)
    - 최소 크기, MZ 헤더, PE 시그니처 확인
    onedir exe는 부트로더만 담겨 onefile보다 작을 수 있어 min_size를
    낮춰 부를 수 있다.
    """
    try:
        size = os.path.getsize(path)
    except OSError as e:
        raise RuntimeError(f"다운로드한 파일을 찾을 수 없습니다: {e}")
    if expected_size:
        try:
            expected_size = int(expected_size)
        except (TypeError, ValueError):
            expected_size = None
    if expected_size and size != expected_size:
        raise RuntimeError(
            f"다운로드가 불완전합니다: {size}/{expected_size} bytes. "
            "교체하지 않았습니다. 다시 시도하세요.")
    if size < min_size:
        raise RuntimeError(
            f"다운로드한 파일이 너무 작습니다: {size} bytes. "
            "교체하지 않았습니다.")
    with open(path, "rb") as f:
        header = f.read(0x40)
        if len(header) < 0x40 or header[:2] != b"MZ":
            raise RuntimeError("다운로드한 파일이 exe 형식이 아닙니다. "
                               "교체하지 않았습니다.")
        pe_offset = int.from_bytes(header[0x3C:0x40], "little")
        if pe_offset <= 0 or pe_offset > size - 4:
            raise RuntimeError("다운로드한 exe 헤더가 손상됐습니다. "
                               "교체하지 않았습니다.")
        f.seek(pe_offset)
        if f.read(4) != b"PE\x00\x00":
            raise RuntimeError("다운로드한 exe 헤더가 손상됐습니다. "
                               "교체하지 않았습니다.")
    return size


def validate_downloaded_zip(path, expected_size=None):
    """다운로드한 zip이 완전한지 검증한다. 불완전하면 RuntimeError."""
    try:
        size = os.path.getsize(path)
    except OSError as e:
        raise RuntimeError(f"다운로드한 파일을 찾을 수 없습니다: {e}")
    if expected_size:
        try:
            expected_size = int(expected_size)
        except (TypeError, ValueError):
            expected_size = None
    if expected_size and size != expected_size:
        raise RuntimeError(
            f"다운로드가 불완전합니다: {size}/{expected_size} bytes. "
            "교체하지 않았습니다. 다시 시도하세요.")
    if size < 1024 * 1024:
        raise RuntimeError(
            f"다운로드한 파일이 너무 작습니다: {size} bytes. "
            "교체하지 않았습니다.")
    if not zipfile.is_zipfile(path):
        raise RuntimeError("다운로드한 파일이 zip 형식이 아닙니다. "
                           "교체하지 않았습니다.")
    return size


def _safe_zip_members(zf):
    """zip 항목 목록을 검증해 [(ZipInfo, 정규화경로)] 반환.

    절대경로/상위 폴더 탈출(..) 항목이 있으면 RuntimeError.
    """
    members = []
    for info in zf.infolist():
        name = info.filename.replace("\\", "/")
        if not name or name.endswith("/"):
            continue
        parts = [p for p in name.split("/") if p not in ("", ".")]
        if name.startswith("/") or ".." in parts or \
                (len(parts) and ":" in parts[0]):
            raise RuntimeError(
                f"zip에 안전하지 않은 경로가 있습니다: {info.filename}. "
                "교체하지 않았습니다.")
        members.append((info, "/".join(parts)))
    return members


def extract_update_zip(zip_path, dest_dir):
    """
    onedir zip을 dest_dir에 풀고, CreateServer.exe가 있는 루트 폴더를
    반환한다. zip 루트에 exe+_internal이 바로 있어도 되고,
    CreateServer/ 같은 상위 폴더 하나를 감싸고 있어도 된다.
    구조가 맞지 않으면 RuntimeError (기존 설치는 건드리지 않는다).
    """
    with zipfile.ZipFile(zip_path) as zf:
        bad = zf.testzip()
        if bad is not None:
            raise RuntimeError(
                f"zip이 손상됐습니다 (깨진 항목: {bad}). 교체하지 않았습니다.")
        members = _safe_zip_members(zf)
        names = [name for _, name in members]
        # exe 위치로 루트 접두사를 정한다
        prefix = None
        for name in names:
            if name == EXE_ASSET_NAME:
                prefix = ""
                break
            if name.endswith("/" + EXE_ASSET_NAME) and \
                    name.count("/") == 1:
                prefix = name.split("/")[0] + "/"
                break
        if prefix is None:
            raise RuntimeError(
                f"zip 안에 {EXE_ASSET_NAME}가 없습니다. 교체하지 않았습니다.")
        internal_prefix = prefix + INTERNAL_DIR_NAME + "/"
        if not any(n.startswith(internal_prefix) for n in names):
            raise RuntimeError(
                f"zip 안에 {INTERNAL_DIR_NAME} 폴더가 없습니다. "
                "onedir 배포본이 아닙니다. 교체하지 않았습니다.")
        os.makedirs(dest_dir, exist_ok=True)
        dest_abs = os.path.abspath(dest_dir)
        for info, name in members:
            target = os.path.abspath(os.path.join(dest_abs, *name.split("/")))
            if os.path.commonpath([dest_abs, target]) != dest_abs:
                raise RuntimeError(
                    f"zip에 안전하지 않은 경로가 있습니다: {info.filename}. "
                    "교체하지 않았습니다.")
            os.makedirs(os.path.dirname(target), exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
    root = os.path.join(dest_dir, *prefix.rstrip("/").split("/")) \
        if prefix else dest_dir
    validate_downloaded_exe(os.path.join(root, EXE_ASSET_NAME),
                            min_size=100 * 1024)
    internal = os.path.join(root, INTERNAL_DIR_NAME)
    if not os.path.isdir(internal) or not os.listdir(internal):
        raise RuntimeError(
            f"풀어낸 {INTERNAL_DIR_NAME} 폴더가 비어 있습니다. "
            "교체하지 않았습니다.")
    return root


def build_update_bat_script():
    """
    종료 후 교체+재실행 배치 스크립트 (순수 ASCII, 경로는 환경변수로 전달).
    - 기존 PID와 같은 이름의 프로세스(PyInstaller 부트로더 포함)가
      완전히 사라질 때까지 대기 (타임아웃 시 교체하지 않고 중단)
    - PyInstaller 임시 추출 폴더(_MEI) 정리 경합을 피하려 짧게 대기
    - 구 exe를 .old로 백업한 뒤 새 exe로 교체 (각각 재시도 루프)
    - 새 exe 실행 후 프로세스가 살아있는지 확인, 실패하면 .old로 복원
    - 성공하면 .old와 업데이트 잠금을 정리
    """
    lines = [
        "@echo off",
        "setlocal EnableExtensions",
        'set "NEW=%CS_UPDATE_NEW%"',
        'set "CUR=%CS_UPDATE_CUR%"',
        'set "OLD=%CUR%.old"',
        'set "DIR=%CS_UPDATE_DIR%"',
        'set "PID=%CS_UPDATE_PID%"',
        'set "IMAGE=%CS_UPDATE_IMAGE%"',
        'set "LOCK=%CS_UPDATE_LOCK%"',
        "set /a WAITED=0",
        ":wait_pid",
        'tasklist /FI "PID eq %PID%" /NH 2>nul | find "%PID%" >nul',
        "if errorlevel 1 goto pid_gone",
        "if %WAITED% GEQ 120 goto abort",
        "ping -n 2 127.0.0.1 >nul",
        "set /a WAITED+=1",
        "goto wait_pid",
        ":pid_gone",
        "set /a WAITED=0",
        ":wait_image",
        'tasklist /FI "IMAGENAME eq %IMAGE%" /NH 2>nul | find /I "%IMAGE%" >nul',
        "if errorlevel 1 goto image_gone",
        "if %WAITED% GEQ 30 goto abort",
        "ping -n 2 127.0.0.1 >nul",
        "set /a WAITED+=1",
        "goto wait_image",
        ":image_gone",
        "ping -n 3 127.0.0.1 >nul",
        'if exist "%OLD%" del /f /q "%OLD%" >nul 2>&1',
        "set /a TRIED=0",
        ":backup_old",
        'move /y "%CUR%" "%OLD%" >nul 2>&1',
        "if not errorlevel 1 goto install_new",
        "set /a TRIED+=1",
        "if %TRIED% GEQ 30 goto abort_replace",
        "ping -n 2 127.0.0.1 >nul",
        "goto backup_old",
        ":install_new",
        "set /a TRIED=0",
        ":move_new",
        'move /y "%NEW%" "%CUR%" >nul 2>&1',
        "if not errorlevel 1 goto launch_new",
        "set /a TRIED+=1",
        "if %TRIED% GEQ 30 goto restore_old",
        "ping -n 2 127.0.0.1 >nul",
        "goto move_new",
        ":launch_new",
        "ping -n 3 127.0.0.1 >nul",
        'start "" /D "%DIR%" "%CUR%"',
        "ping -n 9 127.0.0.1 >nul",
        'tasklist /FI "IMAGENAME eq %IMAGE%" /NH 2>nul | find /I "%IMAGE%" >nul',
        "if errorlevel 1 goto restore_old",
        # .old 백업은 여기서 지우지 않는다. 새 버전이 GUI까지 정상 기동하면
        # cleanup_update_backup()이 지우고, DLL 오류 대화상자처럼 프로세스만
        # 살아있는 실패에서는 백업이 남아 수동 복원이 가능하다.
        "goto cleanup",
        ":restore_old",
        'del /f /q "%CUR%" >nul 2>&1',
        'if exist "%OLD%" move /y "%OLD%" "%CUR%" >nul 2>&1',
        "ping -n 3 127.0.0.1 >nul",
        'if exist "%CUR%" start "" /D "%DIR%" "%CUR%"',
        "goto cleanup",
        ":abort_replace",
        'if exist "%CUR%" start "" /D "%DIR%" "%CUR%"',
        "goto cleanup",
        ":abort",
        ":cleanup",
        'if exist "%NEW%" del /f /q "%NEW%" >nul 2>&1',
        'if defined LOCK rmdir /s /q "%LOCK%" >nul 2>&1',
        '(goto) 2>nul & del "%~f0"',
        "exit /b 0",
    ]
    return "\r\n".join(lines) + "\r\n"


def build_zip_update_bat_script():
    """
    onedir(zip) 교체+재실행 배치 스크립트 (순수 ASCII, 경로는 환경변수).
    - 기존 PID와 같은 이름 프로세스가 완전히 사라질 때까지 대기
      (타임아웃 시 아무것도 바꾸지 않고 중단)
    - 현재 exe와 _internal을 백업 폴더로 옮긴 뒤 스테이징의 새
      exe+_internal을 제자리로 옮긴다. config.json 등 사용자 파일은
      건드리지 않는다. 스테이징/백업이 설치 폴더 안에 있어 같은
      볼륨 rename이라 이동이 빠르고 원자적이다.
    - 새 exe 실행 후 프로세스 생존 확인, 실패하면 백업으로 복원
    - 성공해도 백업은 남긴다. 새 버전이 GUI까지 정상 기동하면
      cleanup_update_backup()이 지운다.
    환경변수: CS_UPDATE_STAGE(새 파일 루트), CS_UPDATE_CUR(현재 exe),
    CS_UPDATE_DIR(설치 폴더), CS_UPDATE_PID, CS_UPDATE_IMAGE,
    CS_UPDATE_LOCK, CS_UPDATE_BACKUP, CS_UPDATE_STAGING(정리 대상)
    """
    lines = [
        "@echo off",
        "setlocal EnableExtensions",
        'set "STAGE=%CS_UPDATE_STAGE%"',
        'set "CUR=%CS_UPDATE_CUR%"',
        'set "DIR=%CS_UPDATE_DIR%"',
        'set "PID=%CS_UPDATE_PID%"',
        'set "IMAGE=%CS_UPDATE_IMAGE%"',
        'set "LOCK=%CS_UPDATE_LOCK%"',
        'set "BACKUP=%CS_UPDATE_BACKUP%"',
        'set "STAGING=%CS_UPDATE_STAGING%"',
        'set "INTERNAL=%DIR%\\_internal"',
        # 1이 되기 전 실패(구 _internal 백업 실패)에서는 복원 시
        # 제자리에 있는 구 _internal을 지우면 안 된다.
        'set "INTERNAL_TOUCHED=0"',
        "set /a WAITED=0",
        ":wait_pid",
        'tasklist /FI "PID eq %PID%" /NH 2>nul | find "%PID%" >nul',
        "if errorlevel 1 goto pid_gone",
        "if %WAITED% GEQ 120 goto abort",
        "ping -n 2 127.0.0.1 >nul",
        "set /a WAITED+=1",
        "goto wait_pid",
        ":pid_gone",
        "set /a WAITED=0",
        ":wait_image",
        'tasklist /FI "IMAGENAME eq %IMAGE%" /NH 2>nul | find /I "%IMAGE%" >nul',
        "if errorlevel 1 goto image_gone",
        "if %WAITED% GEQ 30 goto abort",
        "ping -n 2 127.0.0.1 >nul",
        "set /a WAITED+=1",
        "goto wait_image",
        ":image_gone",
        "ping -n 3 127.0.0.1 >nul",
        'if exist "%BACKUP%" rmdir /s /q "%BACKUP%" >nul 2>&1',
        'mkdir "%BACKUP%" >nul 2>&1',
        "set /a TRIED=0",
        ":backup_exe",
        'move /y "%CUR%" "%BACKUP%\\CreateServer.exe" >nul 2>&1',
        "if not errorlevel 1 goto backup_internal",
        "set /a TRIED+=1",
        "if %TRIED% GEQ 30 goto abort_replace",
        "ping -n 2 127.0.0.1 >nul",
        "goto backup_exe",
        ":backup_internal",
        'if not exist "%INTERNAL%" goto install_exe',
        "set /a TRIED=0",
        ":backup_internal_retry",
        'move /y "%INTERNAL%" "%BACKUP%\\_internal" >nul 2>&1',
        "if not errorlevel 1 goto install_exe",
        "set /a TRIED+=1",
        "if %TRIED% GEQ 30 goto restore_old",
        "ping -n 2 127.0.0.1 >nul",
        "goto backup_internal_retry",
        ":install_exe",
        'set "INTERNAL_TOUCHED=1"',
        "set /a TRIED=0",
        ":install_exe_retry",
        'move /y "%STAGE%\\CreateServer.exe" "%CUR%" >nul 2>&1',
        "if not errorlevel 1 goto install_internal",
        "set /a TRIED+=1",
        "if %TRIED% GEQ 30 goto restore_old",
        "ping -n 2 127.0.0.1 >nul",
        "goto install_exe_retry",
        ":install_internal",
        "set /a TRIED=0",
        ":install_internal_retry",
        'move /y "%STAGE%\\_internal" "%INTERNAL%" >nul 2>&1',
        "if not errorlevel 1 goto launch_new",
        "set /a TRIED+=1",
        "if %TRIED% GEQ 30 goto restore_old",
        "ping -n 2 127.0.0.1 >nul",
        "goto install_internal_retry",
        ":launch_new",
        "ping -n 3 127.0.0.1 >nul",
        'start "" /D "%DIR%" "%CUR%"',
        "ping -n 7 127.0.0.1 >nul",
        'tasklist /FI "IMAGENAME eq %IMAGE%" /NH 2>nul | find /I "%IMAGE%" >nul',
        "if errorlevel 1 goto restore_old",
        # 백업은 지우지 않는다. 새 버전 정상 기동 시
        # cleanup_update_backup()이 정리한다.
        "goto cleanup",
        ":restore_old",
        'del /f /q "%CUR%" >nul 2>&1',
        'if "%INTERNAL_TOUCHED%"=="1" if exist "%INTERNAL%" rmdir /s /q "%INTERNAL%" >nul 2>&1',
        'if exist "%BACKUP%\\CreateServer.exe" move /y "%BACKUP%\\CreateServer.exe" "%CUR%" >nul 2>&1',
        'if exist "%BACKUP%\\_internal" move /y "%BACKUP%\\_internal" "%INTERNAL%" >nul 2>&1',
        'rmdir /s /q "%BACKUP%" >nul 2>&1',
        "ping -n 3 127.0.0.1 >nul",
        'if exist "%CUR%" start "" /D "%DIR%" "%CUR%"',
        "goto cleanup",
        ":abort_replace",
        'rmdir /s /q "%BACKUP%" >nul 2>&1',
        'if exist "%CUR%" start "" /D "%DIR%" "%CUR%"',
        "goto cleanup",
        ":abort",
        ":cleanup",
        'if defined STAGING rmdir /s /q "%STAGING%" >nul 2>&1',
        'if defined LOCK rmdir /s /q "%LOCK%" >nul 2>&1',
        '(goto) 2>nul & del "%~f0"',
        "exit /b 0",
    ]
    return "\r\n".join(lines) + "\r\n"


def _acquire_update_lock():
    """업데이트 중복 실행 방지 잠금 폴더. 오래된 잠금은 회수한다."""
    import tempfile
    lock = os.path.join(tempfile.gettempdir(), "createserver-update.lock")
    try:
        os.mkdir(lock)
        return lock
    except FileExistsError:
        try:
            age = time.time() - os.path.getmtime(lock)
        except OSError:
            age = 0
        if age < 15 * 60:
            raise RuntimeError("이미 업데이트가 진행 중입니다. "
                               "잠시 후 다시 시도하세요.")
        shutil.rmtree(lock, ignore_errors=True)
        os.mkdir(lock)
        return lock


def cleanup_update_backup():
    """
    새 버전이 정상 기동했으면 지난 업데이트 백업을 정리한다.
    - 구형 onefile 업데이트의 CreateServer.exe.old
    - onedir(zip) 업데이트의 .createserver-backup 폴더
    - 중단된 업데이트가 남긴 스테이징 폴더
    """
    if not getattr(sys, "frozen", False):
        return
    try:
        os.remove(os.path.abspath(sys.executable) + ".old")
    except OSError:
        pass
    for name in (UPDATE_BACKUP_NAME, UPDATE_STAGING_NAME):
        shutil.rmtree(os.path.join(app_dir(), name), ignore_errors=True)


def _launch_update_bat(script, env_extra, cwd):
    import tempfile
    tmp_dir = tempfile.mkdtemp(prefix="createserver-update-")
    bat = os.path.join(tmp_dir, "update.bat")
    with open(bat, "w", encoding="ascii") as f:
        f.write(script)
    env = dict(os.environ)
    env.update(env_extra)
    subprocess.Popen(
        ["cmd", "/c", bat], env=env, cwd=cwd,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def _perform_zip_update(asset, lock, progress_cb=None):
    """
    onedir zip을 설치 폴더 안 스테이징에 받아 풀고 검증한 뒤,
    종료 후 exe+_internal을 교체+재실행하는 배치를 실행한다.
    config.json 등 사용자 파일은 건드리지 않는다.
    스테이징을 설치 폴더 안에 두는 이유: 같은 볼륨 rename으로
    교체할 수 있고, 쓰기 권한이 없으면 종료 전에 오류로 알 수 있다.
    """
    install_dir = app_dir()
    current_exe = os.path.abspath(sys.executable)
    staging = os.path.join(install_dir, UPDATE_STAGING_NAME)
    shutil.rmtree(staging, ignore_errors=True)
    try:
        os.makedirs(staging)
    except OSError as e:
        raise RuntimeError(
            f"설치 폴더에 쓸 수 없어 업데이트할 수 없습니다: {install_dir} "
            f"({e}). 프로그램을 쓰기 가능한 폴더로 옮긴 뒤 다시 시도하세요.")
    try:
        part_zip = os.path.join(staging, ZIP_ASSET_NAME + ".part")
        zip_path = os.path.join(staging, ZIP_ASSET_NAME)
        download_file(asset["browser_download_url"], part_zip,
                      progress_cb=lambda d, t: progress_cb
                      and progress_cb(d, t))
        validate_downloaded_zip(part_zip, expected_size=asset.get("size"))
        os.replace(part_zip, zip_path)
        stage_root = extract_update_zip(
            zip_path, os.path.join(staging, "app"))
        os.remove(zip_path)
    except Exception:
        shutil.rmtree(staging, ignore_errors=True)
        raise
    _launch_update_bat(build_zip_update_bat_script(), {
        "CS_UPDATE_STAGE": stage_root,
        "CS_UPDATE_STAGING": staging,
        "CS_UPDATE_BACKUP": os.path.join(install_dir, UPDATE_BACKUP_NAME),
        "CS_UPDATE_CUR": current_exe,
        "CS_UPDATE_DIR": install_dir,
        "CS_UPDATE_PID": str(os.getpid()),
        "CS_UPDATE_IMAGE": os.path.basename(current_exe),
        "CS_UPDATE_LOCK": lock,
    }, cwd=install_dir)


def _perform_legacy_exe_update(asset, lock, progress_cb=None):
    """
    구형 onefile exe 자산으로 교체한다 (zip 자산이 없는 릴리스용 폴백).
    v1.0.4 이후 릴리스는 zip만 올리므로 평소에는 쓰이지 않는다.
    """
    import tempfile
    tmp_dir = tempfile.mkdtemp(prefix="createserver-update-")
    part_exe = os.path.join(tmp_dir, EXE_ASSET_NAME + ".part")
    new_exe = os.path.join(tmp_dir, EXE_ASSET_NAME)
    download_file(asset["browser_download_url"], part_exe,
                  progress_cb=lambda d, t: progress_cb
                  and progress_cb(d, t))
    validate_downloaded_exe(part_exe, expected_size=asset.get("size"))
    os.replace(part_exe, new_exe)
    current_exe = os.path.abspath(sys.executable)
    _launch_update_bat(build_update_bat_script(), {
        "CS_UPDATE_NEW": new_exe,
        "CS_UPDATE_CUR": current_exe,
        "CS_UPDATE_DIR": os.path.dirname(current_exe),
        "CS_UPDATE_PID": str(os.getpid()),
        "CS_UPDATE_IMAGE": os.path.basename(current_exe),
        "CS_UPDATE_LOCK": lock,
    }, cwd=os.path.dirname(current_exe))


def perform_self_update(asset, progress_cb=None):
    """
    새 버전을 받아 검증한 뒤, 종료 후 교체+재실행하는 배치 스크립트를
    실행하고 True 반환 (호출자가 앱을 종료해야 한다).
    zip 자산이면 onedir 교체, exe 자산이면 구형 onefile 교체.
    검증에 실패하면 교체하지 않고 RuntimeError를 던진다.
    개발 모드(python 실행)에서는 RuntimeError.
    """
    if not getattr(sys, "frozen", False):
        raise RuntimeError("개발 모드(python main.py)에서는 자가 업데이트를 "
                           "할 수 없습니다. 릴리스 배포본에서 실행하세요.")
    if not asset:
        raise ValueError(
            f"릴리스에 {ZIP_ASSET_NAME} 자산이 없습니다. 릴리스 페이지에서 "
            f"{ZIP_ASSET_NAME}을 직접 받아 압축을 풀어 실행하세요.")
    lock = _acquire_update_lock()
    try:
        if (asset.get("name") or "").lower().endswith(".zip"):
            _perform_zip_update(asset, lock, progress_cb)
        else:
            _perform_legacy_exe_update(asset, lock, progress_cb)
    except Exception:
        shutil.rmtree(lock, ignore_errors=True)
        raise
    return True


# ----------------------------------------------------------------------
# GUI
# ----------------------------------------------------------------------

# ----------------------------------------------------------------------
# CS-A (Obsidian Server Hub) 공용 헬퍼
#   - 실시간 추이 링버퍼(TPS/RAM/접속자)와 스파크라인 좌표 계산
#   - 크래시 리포트 탐색/분석
#   - 접속 유저 관리 명령 생성
#   - server.properties 원본 보존 편집
# UI와 분리된 순수 함수로 두어 헤드리스 단위 테스트가 쉽도록 한다.
# ----------------------------------------------------------------------
HISTORY_MAX_POINTS = 180          # 스파크라인 링버퍼 최대 점 수
HISTORY_SAMPLE_INTERVAL_SEC = 5.0  # 샘플 간격(초) → 180개 ≈ 15분 추이
CRASH_HEALTHY_RESET_SEC = 600     # 10분 이상 정상 가동 시 크래시 카운터 리셋
CRASH_REPORT_DIR_NAME = "crash-reports"
CRASH_REPORT_DISPLAY_MAX_CHARS = 1200
CRASH_REPORT_DISPLAY_MAX_LINES = 20000
CRASH_REPORT_MAX_BYTES = 4 * 1024 * 1024
CRASH_REPORT_LIST_LIMIT = 40
SERVER_PROPERTIES_NAME = "server.properties"
# server.properties 편집 중 설정 탭의 시야/시뮬레이션 거리·최대 인원 값도
# 함께 맞춰, 다음 서버 시작 때 최적화 적용이 방금 고친 값을 덮지 않게 한다.
SERVER_PROPERTY_CFG_SYNC_KEYS = {
    "view-distance": "view_distance",
    "simulation-distance": "simulation_distance",
    "max-players": "max_players",
}


def resource_path(*parts):
    """PyInstaller(_MEIPASS) 번들/개발 폴더에서 리소스 경로를 찾는다."""
    base = getattr(sys, "_MEIPASS", None)
    if base:
        return os.path.join(base, *parts)
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), *parts)


class TimeSeries:
    """최근 maxlen개 값만 남기는 가벼운 링 버퍼(그래프용)."""

    def __init__(self, maxlen=HISTORY_MAX_POINTS):
        self._maxlen = max(1, int(maxlen))
        self._values = collections.deque(maxlen=self._maxlen)

    def append(self, value):
        if value is None:
            return
        self._values.append(float(value))

    def clear(self):
        self._values.clear()

    def values(self):
        return list(self._values)

    def __len__(self):
        return len(self._values)


def sparkline_points(values, width, height, vmin, vmax, pad_x=1.0, pad_y=2.0):
    """값 목록을 (x, y) 좌표 목록으로 바꾼다. 위가 vmax, 아래가 vmin."""
    vals = [float(v) for v in values if v is not None]
    if not vals or width <= 0 or height <= 0:
        return []
    span = float(vmax) - float(vmin)
    if span <= 0:
        span = 1.0
    n = len(vals)
    left = pad_x if n > 1 else (width - pad_x) / 2.0
    right = width - pad_x
    usable_w = max(0.0, right - left)
    usable_h = max(0.0, height - pad_y * 2.0)
    pts = []
    for i, v in enumerate(vals):
        t = (v - float(vmin)) / span
        t = max(0.0, min(1.0, t))
        x = left + (usable_w * (i / (n - 1)) if n > 1 else 0.0)
        y = pad_y + usable_h * (1.0 - t)
        pts.append((x, y))
    return pts


def value_to_y(value, height, vmin, vmax, pad_y=2.0):
    """값 하나를 스파크라인 세로 좌표로 바꾼다(임계선 표시용)."""
    span = float(vmax) - float(vmin)
    if span <= 0:
        span = 1.0
    t = (float(value) - float(vmin)) / span
    t = max(0.0, min(1.0, t))
    usable_h = max(0.0, float(height) - pad_y * 2.0)
    return pad_y + usable_h * (1.0 - t)


def tps_sparkline_axis(values, threshold=None):
    """TPS 미니 그래프 축 범위와 임계선 값(없으면 None)."""
    vals = [float(v) for v in values if v is not None]
    thr = None
    try:
        if threshold is not None and float(threshold) > 0:
            thr = float(threshold)
    except (TypeError, ValueError):
        thr = None
    cand = [15.0] + vals + ([thr] if thr is not None else [])
    lo = min(cand) - 0.2
    hi = max([20.2] + vals)
    if hi <= lo:
        hi = lo + 1.0
    return lo, hi, thr


def players_sparkline_axis(values, max_players=None):
    """접속자 미니 그래프 축 범위와 정원선 값(없으면 None)."""
    vals = [float(v) for v in values if v is not None]
    cap = None
    try:
        if max_players and float(max_players) > 0:
            cap = float(max_players)
    except (TypeError, ValueError):
        cap = None
    hi = max([1.0] + vals + ([cap] if cap is not None else []))
    lo = -0.25
    return lo, hi + 0.35, cap


def ram_sparkline_axis(values, max_bytes=None):
    """서버 RAM 미니 그래프 축 범위와 경고선(최대 힙 90%) 값."""
    vals = [float(v) for v in values if v is not None]
    cap = None
    try:
        if max_bytes and float(max_bytes) > 0:
            cap = float(max_bytes)
    except (TypeError, ValueError):
        cap = None
    hi = max([1.0] + vals + ([cap] if cap is not None else []))
    lo = 0.0
    warn = cap * 0.9 if cap is not None else None
    return lo, hi * 1.03, warn


# ---------- 크래시 리포트 ----------
def crash_reports_dir(server_dir):
    return os.path.join(server_dir or "", CRASH_REPORT_DIR_NAME)


def list_crash_reports(server_dir, limit=CRASH_REPORT_LIST_LIMIT):
    """crash-reports 폴더의 *.txt를 최신 수정순으로 돌려준다."""
    d = crash_reports_dir(server_dir)
    items = []
    try:
        with os.scandir(d) as it:
            for entry in it:
                try:
                    if not entry.is_file():
                        continue
                    if not entry.name.lower().endswith(".txt"):
                        continue
                    st = entry.stat()
                except OSError:
                    continue
                items.append({"name": entry.name, "path": entry.path,
                              "mtime": st.st_mtime, "size": st.st_size})
    except OSError:
        return []
    items.sort(key=lambda x: (x["mtime"], x["name"]), reverse=True)
    if limit:
        return items[:int(limit)]
    return items


def find_latest_crash_report(server_dir):
    items = list_crash_reports(server_dir, limit=1)
    return items[0] if items else None


_RE_CRASH_FRAME = re.compile(r"^\s*at\s+[\w$.<>/]+\(")


def classify_crash_line(line):
    """크래시 리포트 한 줄의 강조 태그를 고른다.

    crash_head: '---- Minecraft Crash Report ----' 머리줄
    crash_desc: 'Description: ...' 요약
    crash_cause: 'Caused by: ...'
    crash_section: '-- Watchdog --' 같은 구역 머리
    crash_error: Exception / Error / Watchdog 등 원인 핵심 줄
    crash_at: 스택 프레임(at com. ...) 또는 KubeJS 관련 줄
    """
    text = line or ""
    stripped = text.strip()
    if not stripped:
        return None
    low = stripped.lower()
    if stripped.startswith("----") and "crash report" in low:
        return "crash_head"
    if low.startswith("description:"):
        return "crash_desc"
    if low.startswith("caused by:"):
        return "crash_cause"
    if stripped.startswith("-- ") and stripped.endswith(" --"):
        return "crash_section"
    if _RE_CRASH_FRAME.match(text):
        return "crash_at"
    if "kubejs" in low or ".js:" in low:
        return "crash_at"
    if any(tok in stripped for tok in (
            "Exception", "Error", "FATAL", "Throwable")) \
            or "watchdog" in low:
        return "crash_error"
    return None


def read_crash_report(path, max_bytes=CRASH_REPORT_MAX_BYTES):
    """크래시 리포트 파일을 읽는다(작업 스레드에서 호출)."""
    st = os.stat(path)
    truncated = False
    with open(path, "r", encoding="utf-8", errors="replace") as fh:
        if max_bytes and st.st_size > max_bytes:
            text = fh.read(max_bytes)
            truncated = True
        else:
            text = fh.read()
    return {"path": path, "name": os.path.basename(path), "text": text,
            "size": st.st_size, "mtime": st.st_mtime, "truncated": truncated}


def crash_report_summary(text):
    """리포트 앞부분에서 원인 요약 한 줄(Description + Caused by/첫 예외)을 뽑는다."""
    desc, cause, first_error = "", "", ""
    for line in (text or "").splitlines()[:400]:
        s = line.strip()
        low = s.lower()
        if not desc and low.startswith("description:"):
            desc = s[len("description:"):].strip()
        elif not cause and low.startswith("caused by:"):
            cause = s
        elif not first_error and not s.startswith("at ") and (
                "exception" in low or "error" in low
                or "watchdog" in low):
            if not (low.startswith("----") or low.startswith("description:")):
                first_error = s
        if desc and cause:
            break
    parts = []
    if desc:
        parts.append(desc)
    if cause:
        parts.append(cause)
    elif first_error:
        parts.append(first_error)
    joined = " · ".join(parts)
    return joined[:260]


def crash_report_display_lines(text):
    """화면 표시용 줄 목록(초장문 줄/거대 파일 상한, 원문 복사는 원본 사용)."""
    lines = (text or "").splitlines()
    truncated = False
    if len(lines) > CRASH_REPORT_DISPLAY_MAX_LINES:
        lines = lines[:CRASH_REPORT_DISPLAY_MAX_LINES]
        truncated = True
    out = [truncate_display_line(ln, CRASH_REPORT_DISPLAY_MAX_CHARS)
           for ln in lines]
    return out, truncated


# ---------- 접속 유저 관리 ----------
PLAYER_NAME_RE = re.compile(r"^[A-Za-z0-9_]{1,16}$")
PLAYER_ACTION_SPECS = (
    # (action, menu label, danger, needs_confirm, needs_reason)
    ("op", "OP 부여  (/op)", False, False, False),
    ("deop", "OP 해제  (/deop)", False, False, False),
    ("kick", "킥  (/kick)", True, True, True),
    ("ban", "밴  (/ban)", True, True, True),
    ("spectator", "관전 모드로 전환", False, False, False),
    ("survival", "서바이벌 모드로 전환", False, False, False),
    ("creative", "크리에이티브 모드로 전환", False, False, False),
    ("copy", "닉네임 복사", False, False, False),
)
DANGEROUS_PLAYER_ACTIONS = {"kick", "ban"}


def sanitize_player_name(name):
    name = str(name or "").strip()
    if not PLAYER_NAME_RE.match(name):
        return None
    return name


def sanitize_action_reason(text, max_len=200):
    s = str(text or "").replace("\r", " ").replace("\n", " ")
    s = re.sub(r"\s+", " ", s).strip()
    return s[:max_len]


def player_action_command(action, name, reason=""):
    """유저 관리 메뉴 동작 -> 서버 명령 문자열(복사는 None)."""
    clean = sanitize_player_name(name)
    if clean is None:
        return None
    if action == "op":
        return f"op {clean}"
    if action == "deop":
        return f"deop {clean}"
    if action == "kick":
        r = sanitize_action_reason(reason)
        return f"kick {clean} {r}" if r else f"kick {clean}"
    if action == "ban":
        r = sanitize_action_reason(reason)
        return f"ban {clean} {r}" if r else f"ban {clean}"
    if action in ("spectator", "survival", "creative"):
        return f"gamemode {action} {clean}"
    return None


# ---------- 크래시 자동 복구 ----------
def crash_history_should_reset(started_at, now, history):
    """10분 이상 정상 가동했으면 연속 크래시 카운터를 0으로 리셋할지."""
    return bool(history) and started_at is not None \
        and (float(now) - float(started_at)) >= CRASH_HEALTHY_RESET_SEC


def restart_countdown_seconds(pending_at, now):
    """자동 재시작까지 남은 정수 초(올림). 예약이 없으면 None."""
    if pending_at is None:
        return None
    diff = float(pending_at) - float(now)
    if diff <= 0:
        return 0
    return int(diff) + (0 if float(int(diff)) == diff else 1)


# ---------- server.properties 핵심 설정 ----------
SERVER_PROPERTY_SPECS = [
    {"key": "motd", "label": "서버 설명 (motd)", "kind": "text",
     "default": "A Minecraft Server", "max_len": 256},
    {"key": "max-players", "label": "최대 인원 (max-players)", "kind": "int",
     "default": "20", "min": 1, "max": 100},
    {"key": "difficulty", "label": "난이도 (difficulty)", "kind": "choice",
     "choices": ["peaceful", "easy", "normal", "hard"], "default": "easy"},
    {"key": "gamemode", "label": "게임 모드 (gamemode)", "kind": "choice",
     "choices": ["survival", "creative", "adventure", "spectator"],
     "default": "survival"},
    {"key": "view-distance", "label": "시야 거리 (view-distance)", "kind": "int",
     "default": "10", "min": 3, "max": 32},
    {"key": "simulation-distance",
     "label": "시뮬레이션 거리 (simulation-distance)", "kind": "int",
     "default": "10", "min": 3, "max": 32},
    {"key": "spawn-protection", "label": "스폰 보호 반경 (spawn-protection)",
     "kind": "int", "default": "16", "min": 0, "max": 1000},
    {"key": "online-mode", "label": "정품 인증 (online-mode)", "kind": "bool",
     "default": "true"},
    {"key": "pvp", "label": "PvP 허용 (pvp)", "kind": "bool", "default": "true"},
    {"key": "white-list", "label": "화이트리스트 (white-list)", "kind": "bool",
     "default": "false"},
    {"key": "allow-flight", "label": "비행 허용 (allow-flight)", "kind": "bool",
     "default": "false"},
]
SERVER_PROPERTY_SPEC_BY_KEY = {s["key"]: s for s in SERVER_PROPERTY_SPECS}
_RE_PROPS_LINE = re.compile(r"^(\s*)([^=:\s]+)(\s*[=:])(.*)$")


def server_properties_path(server_dir):
    return os.path.join(server_dir or "", SERVER_PROPERTIES_NAME)


def parse_server_properties_text(text):
    """server.properties 텍스트 -> {키: 값}. 주석/빈 줄 무시, 마지막 값 우선."""
    values = {}
    for line in (text or "").splitlines():
        s = line.strip()
        if not s or s[0] in "#!":
            continue
        m = _RE_PROPS_LINE.match(line.rstrip("\r\n"))
        if not m:
            continue
        values[m.group(2)] = m.group(4).strip()
    return values


def validate_server_property_value(spec, raw):
    """필드 값 검증 -> (정규화 문자열, 오류 메시지 또는 None)."""
    kind = spec["kind"]
    if kind == "bool":
        if isinstance(raw, bool):
            return ("true" if raw else "false", None)
        v = _valid_bool(raw, None)
        if v is None:
            return ("", "true 또는 false만 입력할 수 있습니다.")
        return ("true" if v else "false", None)
    s = "" if raw is None else str(raw)
    if kind == "text":
        s = s.replace("\r", " ").replace("\n", " ").strip()
        max_len = int(spec.get("max_len", 256))
        if len(s) > max_len:
            return ("", f"{max_len}자 이하로 입력하세요.")
        return (s, None)
    if kind == "int":
        try:
            n = int(str(s).strip())
        except (TypeError, ValueError):
            return ("", f"{spec.get('min')}~{spec.get('max')} 사이 숫자를 "
                        "입력하세요.")
        lo, hi = int(spec.get("min", 0)), int(spec.get("max", 999999))
        if n < lo or n > hi:
            return ("", f"{lo}~{hi} 사이 숫자를 입력하세요.")
        return (str(n), None)
    if kind == "choice":
        v = str(s).strip()
        if v not in spec["choices"]:
            return ("", "다음 중 하나여야 합니다: "
                        + ", ".join(spec["choices"]))
        return (v, None)
    return (s, None)


def normalize_server_properties_updates(raw_updates):
    """{키: 입력값} -> ({키: 정규화값}, {키: 오류메시지})."""
    normalized, errors = {}, {}
    for key, raw in (raw_updates or {}).items():
        spec = SERVER_PROPERTY_SPEC_BY_KEY.get(key)
        if not spec:
            continue
        value, err = validate_server_property_value(spec, raw)
        if err:
            errors[key] = err
        else:
            normalized[key] = value
    return normalized, errors


def update_server_properties_text(text, updates):
    """원본 줄/주석/순서/줄바꿈을 그대로 두고 updates 키의 값만 바꾼다."""
    text = "" if text is None else str(text)
    eol = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines(keepends=True)
    found = set()
    out = []
    for line in lines:
        body = line.rstrip("\r\n")
        ending = line[len(body):]
        stripped = body.strip()
        if stripped and stripped[0] not in "#!":
            m = _RE_PROPS_LINE.match(body)
            if m and m.group(2) in updates:
                found.add(m.group(2))
                out.append(f"{m.group(1)}{m.group(2)}{m.group(3)}"
                           f"{updates[m.group(2)]}{ending}")
                continue
        out.append(line)
    missing = [k for k in updates if k not in found]
    if missing:
        if out and not out[-1].endswith(("\n", "\r")):
            out[-1] = out[-1] + eol
        for key in missing:
            out.append(f"{key}={updates[key]}{eol}")
    return "".join(out)


def save_server_properties(server_dir, updates):
    """updates 키만 바꿔 server.properties를 원자적(tmp→replace)으로 저장."""
    path = server_properties_path(server_dir)
    existed = os.path.isfile(path)
    original = ""
    if existed:
        with open(path, "r", encoding="utf-8", errors="replace",
                  newline="") as fh:
            original = fh.read()
    new_text = update_server_properties_text(original, updates)
    before = parse_server_properties_text(original)
    changes = [(k, before.get(k), updates[k]) for k in updates
               if before.get(k) != updates[k]]
    changed = (not existed) or (new_text != original)
    if changed:
        if not existed and server_dir:
            os.makedirs(server_dir, exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8", newline="") as fh:
            fh.write(new_text)
        if existed:
            try:
                shutil.copymode(path, tmp)
            except OSError:
                pass
        os.replace(tmp, path)
    return {"path": path, "existed": existed, "created": not existed,
            "changed": changed, "changes": changes}


def load_server_properties(server_dir):
    """server.properties 읽기 -> dict(exists, path, text, values)."""
    path = server_properties_path(server_dir)
    try:
        with open(path, "r", encoding="utf-8", errors="replace",
                  newline="") as fh:
            text = fh.read()
    except OSError:
        return {"exists": False, "path": path, "text": "", "values": {}}
    return {"exists": True, "path": path, "text": text,
            "values": parse_server_properties_text(text)}


def run_gui():
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox, scrolledtext
    try:
        import tkinter.font as tkfont
    except Exception:
        tkfont = None

    # ---------- CS-A · Obsidian Server Hub 팔레트 ----------
    BG = "#0B0F15"
    BG2 = "#090C11"
    SIDEBAR = "#0B0F16"
    SIDE_BORDER = "#1A2431"
    SURF = "#111823"
    SURF2 = "#16202C"
    BORDER = "#1F2C3B"
    BORDER2 = "#2A3B4F"
    TEXT = "#E7EEF6"
    TEXT2 = "#B9C7D6"
    DIM = "#8194A9"
    MUTED = "#5C6E83"
    ACCENT = "#3DDC97"
    ACCENT_SOFT = "#7BEFBE"
    SKY = "#7DD3FC"
    WARN = "#F5B759"
    ERR = "#F87171"
    VIOLET = "#A78BFA"
    BLUE = "#60A5FA"
    PANEL_BG = "#0D141D"
    LOG_BG = "#070B10"
    INPUT_BG = "#0A111A"
    # 기존 코드 호환 별칭
    FG = TEXT
    PANEL = SURF2
    CHAT = SKY
    FONT_SANS = "Malgun Gothic"
    FONT_MONO = "Consolas"
    SERVER_HOST = "raks.kro.kr"
    ASSET_DIR = resource_path("assets")

    def f_sans(size, bold=False):
        return (FONT_SANS, size, "bold") if bold else (FONT_SANS, size)

    def f_mono(size, bold=False):
        return (FONT_MONO, size, "bold") if bold else (FONT_MONO, size)

    def _is_real_tk(widget):
        return (widget is not None and hasattr(widget, "tk")
                and hasattr(widget.tk, "call"))

    def _hex_rgb(color):
        c = str(color or "#000000").lstrip("#")
        if len(c) == 3:
            c = "".join(ch * 2 for ch in c)
        try:
            return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16))
        except (ValueError, IndexError):
            return (0, 0, 0)

    def _smooth(t):
        t = max(0.0, min(1.0, float(t)))
        return t * t * (3.0 - 2.0 * t)

    class UIAssets:
        """Pillow 로 만든 아이콘·버튼 9-patch·히어로 배너를 캐시한다.

        Pillow/리소스가 없으면 enabled=False로 두고 호출부는 텍스트/단색
        폴백으로 동작한다.
        """

        def __init__(self, root):
            self.root = root
            has_files = os.path.isdir(ASSET_DIR)
            has_embedded = _EMBEDDED_ASSETS is not None
            self.enabled = bool(_PIL_AVAILABLE and _is_real_tk(root)
                                and (has_files or has_embedded))
            self.icon_dir = os.path.join(ASSET_DIR, "icons_png")
            self.hero_path = os.path.join(ASSET_DIR, "hero_obsidian.png")
            self._icons = {}
            self._masks = {}
            self._patches = {}
            self._photos = []
            self._hero_src = None
            self._hero_cache = {}
            self.styles_ready = False

        def _open_icon_image(self, name):
            """assets/icons_png/<name>.png → (없으면) 내장 cs_assets 사본."""
            path = os.path.join(self.icon_dir, name + ".png")
            try:
                if os.path.isfile(path):
                    return Image.open(path).convert("RGBA")
            except Exception:
                pass
            if _EMBEDDED_ASSETS is not None:
                data = _EMBEDDED_ASSETS.icon_png_bytes(name)
                if data:
                    return Image.open(io.BytesIO(data)).convert("RGBA")
            return None

        def _open_hero_image(self):
            """assets/hero_obsidian.png → (없으면) 내장 cs_assets 사본."""
            try:
                if os.path.isfile(self.hero_path):
                    return Image.open(self.hero_path).convert("RGB")
            except Exception:
                pass
            if _EMBEDDED_ASSETS is not None:
                try:
                    return Image.open(io.BytesIO(
                        _EMBEDDED_ASSETS.hero_png_bytes())).convert("RGB")
                except Exception:
                    return None
            return None

        # --- 아이콘 ---
        def icon(self, name, size, color):
            key = (name, int(size), str(color))
            if key in self._icons:
                return self._icons[key]
            photo = None
            if self.enabled and name:
                try:
                    mask = self._masks.get(name)
                    if mask is None:
                        im = self._open_icon_image(name)
                        if im is None:
                            raise FileNotFoundError(name)
                        mask = im.split()[3]
                        self._masks[name] = mask
                    side = max(6, int(size))
                    if mask.size != (side, side):
                        alpha = mask.resize((side, side), Image.LANCZOS)
                    else:
                        alpha = mask
                    rgb = _hex_rgb(color)
                    img = Image.new("RGBA", (side, side), rgb + (0,))
                    img.putalpha(alpha)
                    photo = ImageTk.PhotoImage(img, master=self.root)
                    self._photos.append(photo)
                except Exception:
                    photo = None
            self._icons[key] = photo
            return photo

        # --- 버튼 9-patch ---
        def patch(self, fill, outline, bg, radius, width=1):
            key = (fill, outline, bg, int(radius), int(width))
            if key in self._patches:
                return self._patches[key]
            photo, block = None, 0
            if self.enabled:
                try:
                    r = max(2, int(radius))
                    block = r + 1
                    side = block * 2 + 2
                    img = Image.new("RGBA", (side, side),
                                    _hex_rgb(bg) + (255,))
                    d = ImageDraw.Draw(img)
                    d.rounded_rectangle(
                        [0, 0, side - 1, side - 1], radius=r,
                        fill=_hex_rgb(fill) + (255,),
                        outline=_hex_rgb(outline) + (255,),
                        width=max(1, int(width)))
                    photo = ImageTk.PhotoImage(img.convert("RGB"),
                                               master=self.root)
                    self._photos.append(photo)
                except Exception:
                    photo, block = None, 0
            self._patches[key] = (photo, block)
            return photo, block

        # --- 브랜드 로고 ---
        def brand(self, side=32):
            key = "__brand__" + str(side)
            if key in self._patches:
                return self._patches[key]
            photo = None
            if self.enabled:
                try:
                    s = int(side)
                    grad = Image.new("RGBA", (s, s))
                    px = grad.load()
                    top = _hex_rgb("#4BE8A6")
                    bot = _hex_rgb("#22B77D")
                    for y in range(s):
                        t = y / max(1, s - 1)
                        col = tuple(int(top[i] + (bot[i] - top[i]) * t)
                                    for i in range(3))
                        for x in range(s):
                            px[x, y] = col + (255,)
                    mask = Image.new("L", (s, s), 0)
                    ImageDraw.Draw(mask).rounded_rectangle(
                        [0, 0, s - 1, s - 1], radius=max(4, s // 3),
                        fill=255)
                    out = Image.new("RGBA", (s, s), (0, 0, 0, 0))
                    out.paste(grad, (0, 0), mask)
                    icon_im = self._mask_image("layers", int(s * 0.5))
                    tint = Image.new("RGBA", icon_im.size,
                                     _hex_rgb("#041710") + (0,))
                    tint.putalpha(icon_im)
                    off = (s - icon_im.size[0]) // 2
                    out.alpha_composite(tint, (off, off))
                    photo = ImageTk.PhotoImage(out, master=self.root)
                    self._photos.append(photo)
                except Exception:
                    photo = None
            self._patches[key] = photo
            return photo

        def _mask_image(self, name, side):
            mask = self._masks.get(name)
            if mask is None:
                im = self._open_icon_image(name)
                if im is None:
                    raise FileNotFoundError(name)
                mask = im.split()[3]
                self._masks[name] = mask
            return mask.resize((max(4, int(side)), max(4, int(side))),
                               Image.LANCZOS)

        # --- 히어로 배너(옵시디언) ---
        def hero_photo(self, width, height):
            w, h = int(width), int(height)
            if w < 8 or h < 8:
                return None
            key = (w, h)
            if key in self._hero_cache:
                return self._hero_cache[key]
            photo = None
            if self.enabled:
                try:
                    if self._hero_src is None:
                        src0 = self._open_hero_image()
                        if src0 is None:
                            raise FileNotFoundError(self.hero_path)
                        self._hero_src = src0
                        self._hero_src.load()
                    src = self._hero_src
                    sw, sh = src.size
                    crop_h = max(1, int(round(sw * h / w)))
                    y0 = max(0, min(sh - crop_h, int(sh * 0.24)))
                    crop = src.crop((0, y0, sw, min(sh, y0 + crop_h)))
                    crop = crop.resize((w, h), Image.LANCZOS)
                    crop = ImageEnhance.Brightness(crop).enhance(1.22)
                    crop = crop.convert("RGBA")
                    hm_row = Image.new("L", (w, 1))
                    hm_row.putdata([
                        int(255 * (1.0 - _smooth(
                            ((i / max(1, w - 1)) - 0.28) / 0.40)))
                        for i in range(w)])
                    hm = hm_row.resize((w, h))
                    vb_col = Image.new("L", (1, h))
                    vb_col.putdata([
                        int(255 * _smooth(
                            (1.0 - (i / max(1, h - 1))) / 0.38))
                        for i in range(h)])
                    vm_b = vb_col.resize((w, h))
                    vt_col = Image.new("L", (1, h))
                    vt_col.putdata([
                        int(255 * _smooth(
                            ((i / max(1, h - 1)) + 0.02) / 0.16))
                        for i in range(h)])
                    vm_t = vt_col.resize((w, h))
                    mask = ImageChops.multiply(
                        ImageChops.multiply(hm, vm_b), vm_t)
                    mask = mask.point(lambda v: int(v * 0.94))
                    base = Image.new("RGBA", (w, h),
                                     _hex_rgb("#0C1119") + (255,))
                    base.paste(crop, (0, 0), mask)
                    photo = ImageTk.PhotoImage(base.convert("RGB"),
                                               master=self.root)
                    self._photos.append(photo)
                    if len(self._hero_cache) > 6:
                        self._hero_cache.clear()
                except Exception:
                    photo = None
            self._hero_cache[key] = photo
            return photo

        # --- ttk 스타일 ---
        def setup_styles(self, style):
            # 스타일: 이름 -> 9-patch 색/글자/여백
            defs = {
                "Ghost": dict(radius=7, bg=BG,
                              fill="#131B26", outline="#243244",
                              hover_fill="#1A2534", hover_outline="#2C3E53",
                              press_fill="#0F1620", press_outline="#243244",
                              dis_fill="#101823", dis_outline="#1B2735",
                              fg="#D3DDE9", dis_fg="#55677C",
                              padding=(5, 5), font=f_sans(9, True),
                              anchor="center"),
                "Teal": dict(radius=7, bg=BG,
                             fill="#121A25", outline="#223144",
                             hover_fill="#172231", hover_outline="#2C4056",
                             press_fill="#0D141D", press_outline="#223144",
                             dis_fill="#101823", dis_outline="#1B2735",
                             fg="#CBD7E5", dis_fg="#55677C",
                             padding=(5, 5), font=f_sans(9),
                             anchor="center"),
                "Accent": dict(radius=7, bg=BG,
                               fill="#3DDC97", outline="#6BF3BC",
                               hover_fill="#4CE7A7", hover_outline="#86F6C9",
                               press_fill="#2BBE84", press_outline="#3DDC97",
                               dis_fill="#102019", dis_outline="#1C3B2F",
                               fg="#052014", dis_fg="#4E7A66",
                               padding=(6, 5), font=f_sans(9, True),
                               anchor="center"),
                "Primary": dict(radius=7, bg=BG,
                                fill="#E9F0F7", outline="#E9F0F7",
                                hover_fill="#FFFFFF", hover_outline="#FFFFFF",
                                press_fill="#D5DEE8", press_outline="#D5DEE8",
                                dis_fill="#101823", dis_outline="#1B2735",
                                fg="#0A1018", dis_fg="#55677C",
                                padding=(5, 5), font=f_sans(9, True),
                                anchor="center"),
                "Danger": dict(radius=7, bg=BG,
                               fill="#251519", outline="#5A2A30",
                               hover_fill="#2E1A1F", hover_outline="#7A353D",
                               press_fill="#1E1114", press_outline="#5A2A30",
                               dis_fill="#101823", dis_outline="#1B2735",
                               fg="#FCA5A5", dis_fg="#55677C",
                               padding=(5, 5), font=f_sans(9),
                               anchor="center"),
                "Nav": dict(radius=9, bg=SIDEBAR,
                            fill=SIDEBAR, outline=SIDEBAR,
                            hover_fill="#101823", hover_outline="#16202C",
                            press_fill="#0D141C", press_outline="#1A2431",
                            dis_fill=SIDEBAR, dis_outline=SIDEBAR,
                            fg="#A8B8CA", dis_fg="#5C6E83",
                            padding=(13, 8), font=f_sans(10),
                            anchor="w"),
                "NavActive": dict(radius=9, bg=SIDEBAR,
                                  fill="#11261F", outline="#1F4C3C",
                                  hover_fill="#11261F",
                                  hover_outline="#1F4C3C",
                                  press_fill="#11261F",
                                  press_outline="#1F4C3C",
                                  dis_fill="#11261F",
                                  dis_outline="#1F4C3C",
                                  fg="#EAF2FA", dis_fg="#EAF2FA",
                                  padding=(13, 8), font=f_sans(10, True),
                                  anchor="w"),
                "Chip": dict(radius=13, bg=PANEL_BG,
                             fill="#121A26", outline="#233246",
                             hover_fill="#182331", hover_outline="#2E4157",
                             press_fill="#0C121C", press_outline="#233246",
                             dis_fill="#101823", dis_outline="#1B2735",
                             fg="#BAC9DA", dis_fg="#55677C",
                             padding=(7, 4), font=f_sans(8, True),
                             anchor="center"),
                "Header": dict(radius=7, bg=PANEL_BG,
                               fill=PANEL_BG, outline=PANEL_BG,
                               hover_fill="#16202C", hover_outline="#223043",
                               press_fill="#101823", press_outline="#1B2735",
                               dis_fill=PANEL_BG, dis_outline=PANEL_BG,
                               fg="#AFC0D2", dis_fg="#5C6E83",
                               padding=(7, 4), font=f_sans(8, True),
                               anchor="center"),
                "Small": dict(radius=6, bg=BG,
                              fill="#101823", outline="#1F2E40",
                              hover_fill="#162231", hover_outline="#2C4056",
                              press_fill="#0C121C", press_outline="#1F2E40",
                              dis_fill="#0E141D", dis_outline="#1B2735",
                              fg="#8FA2B8", dis_fg="#55677C",
                              padding=(6, 1), font=(FONT_SANS, 8),
                              anchor="center"),
                "Panel": dict(radius=8, bg=PANEL_BG,
                              fill="#131B26", outline="#243244",
                              hover_fill="#1A2534", hover_outline="#2C3E53",
                              press_fill="#0F1620", press_outline="#243244",
                              dis_fill="#101823", dis_outline="#1B2735",
                              fg="#D3DDE9", dis_fg="#55677C",
                              padding=(9, 4), font=f_sans(9),
                              anchor="center"),
                "PanelAccent": dict(radius=8, bg=PANEL_BG,
                                    fill="#3DDC97", outline="#6BF3BC",
                                    hover_fill="#4CE7A7",
                                    hover_outline="#86F6C9",
                                    press_fill="#2BBE84",
                                    press_outline="#3DDC97",
                                    dis_fill="#102019",
                                    dis_outline="#1C3B2F",
                                    fg="#052014", dis_fg="#4E7A66",
                                    padding=(10, 5), font=f_sans(9, True),
                                    anchor="center"),
            }
            can_image = bool(
                self.enabled and hasattr(style, "element_create")
                and hasattr(style, "layout"))
            for name, d in defs.items():
                sname = f"{name}.TButton"
                # configure 는 이미지 없이도 항상(폴백 색상)
                if name in ("Accent",):
                    fb_bg, fb_active, fb_fg = "#1F5C44", "#267055", "#EAFFF3"
                elif name == "Primary":
                    fb_bg, fb_active, fb_fg = "#E9F0F7", "#FFFFFF", "#0A1018"
                elif name == "Danger":
                    fb_bg, fb_active, fb_fg = "#3A1E22", "#4A262B", "#FCA5A5"
                elif name == "NavActive":
                    fb_bg, fb_active, fb_fg = "#11261F", "#11261F", "#EAF2FA"
                elif name == "Nav":
                    fb_bg, fb_active, fb_fg = SIDEBAR, "#101823", "#A8B8CA"
                elif name in ("Header", "Chip"):
                    fb_bg, fb_active, fb_fg = PANEL_BG, "#16202C", "#AFC0D2"
                elif name == "PanelAccent":
                    fb_bg, fb_active, fb_fg = "#1F5C44", "#267055", "#EAFFF3"
                elif name == "Panel":
                    fb_bg, fb_active, fb_fg = "#131B26", "#1A2534", "#D3DDE9"
                else:
                    fb_bg, fb_active, fb_fg = "#131B26", "#1A2534", "#D3DDE9"
                style.configure(
                    sname, foreground=d["fg"], padding=d["padding"],
                    font=d["font"], anchor=d["anchor"], borderwidth=0,
                    relief="flat", background=fb_bg,
                    focuscolor=fb_bg)
                style.map(
                    sname,
                    background=[("disabled", "#101823"),
                                ("pressed", fb_active),
                                ("active", fb_active)],
                    foreground=[("disabled", d["dis_fg"])])
                if not can_image:
                    continue
                try:
                    photos = {}
                    block = 0
                    for tag, (f, o) in {
                            "n": (d["fill"], d["outline"]),
                            "h": (d["hover_fill"], d["hover_outline"]),
                            "p": (d["press_fill"], d["press_outline"]),
                            "d": (d["dis_fill"], d["dis_outline"])}.items():
                        photos[tag], block = self.patch(
                            f, o, d["bg"], d["radius"])
                    if not photos.get("n"):
                        continue
                    el = f"Rcs{name}.Button"
                    style.element_create(
                        el, "image", photos["n"],
                        ("active", photos["h"]),
                        ("pressed", photos["p"]),
                        ("disabled", photos["d"]),
                        border=(block, block, block, block),
                        sticky="nsew")
                    style.layout(sname, [(
                        el, {"sticky": "nsew", "children": [
                            ("Button.padding", {
                                "sticky": "nsew", "children": [
                                    ("Button.label",
                                     {"sticky": "nsew"})]})]})])
                    # configure 를 한 번 더 적용해 padding/font 를 확정
                    style.configure(
                        sname, foreground=d["fg"], padding=d["padding"],
                        font=d["font"], anchor=d["anchor"], borderwidth=0,
                        relief="flat", background=d["bg"],
                        focuscolor=d["bg"])
                except Exception:
                    continue
            self.styles_ready = bool(can_image)

    class ScrollFrame:
        """세로 스크롤 가능한 컨테이너. Canvas 가 없는 헤드리스에선 Frame."""

        def __init__(self, parent, bg, canvas_cls):
            if canvas_cls is not None:
                self.outer = tk.Frame(parent, bg=bg)
                self.canvas = canvas_cls(self.outer, bg=bg,
                                         highlightthickness=0, bd=0)
                self.vbar = ttk.Scrollbar(self.outer, orient="vertical",
                                          command=self.canvas.yview)
                self.canvas.configure(yscrollcommand=self.vbar.set)
                self.vbar.pack(side="right", fill="y")
                self.canvas.pack(side="left", fill="both", expand=True)
                self.inner = tk.Frame(self.canvas, bg=bg)
                self._win = self.canvas.create_window((0, 0),
                                                      window=self.inner,
                                                      anchor="nw")
                self.inner.bind("<Configure>", self._on_inner)
                self.canvas.bind("<Configure>", self._on_canvas)
            else:
                self.outer = tk.Frame(parent, bg=bg)
                self.canvas = None
                self.inner = self.outer

        def pack(self, **kw):
            self.outer.pack(**kw)

        def _on_inner(self, _e=None):
            try:
                self.canvas.configure(scrollregion=self.canvas.bbox("all"))
            except Exception:
                pass

        def _on_canvas(self, e):
            try:
                self.canvas.itemconfigure(self._win, width=e.width)
            except Exception:
                pass

    def _canvas_round_rect(canvas, x1, y1, x2, y2, r, **kw):
        """Canvas 에 둥근 사각형 폴리곤(smooth)을 그린다."""
        r = max(0, min(r, (x2 - x1) / 2.0, (y2 - y1) / 2.0))
        pts = [x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r,
               x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2,
               x1, y2, x1, y2 - r, x1, y1 + r, x1, y1]
        return canvas.create_polygon(pts, smooth=True, splinesteps=12, **kw)


    class App:
        def __init__(self, root):
            self.root = root
            self.cfg = load_config()
            self.proc = None
            self.state = "stopped"      # stopped|starting|running|stopping
            self.started_at = None
            self.players = set()
            self.max_players = None
            self.tps = None
            self.tick_ms = None
            # 콘솔 줄과 채팅/명령어/접속내역 항목은 상한이 있는 링버퍼에 모았다가
            # _poll_queue 타이머로 배치 플러시한다(폭주에도 메모리/UI 상한 유지).
            self.log_queue = RingBuffer(CONSOLE_QUEUE_MAX_LINES)
            self._pending_log_entries = RingBuffer(LOG_VIEW_PENDING_MAX)
            self._console_dropped_seen = 0
            # 콘솔 Text의 논리 줄 수와 아직 지워야 할 앞줄 수. 매 틱
            # index("end-1c")로 Tk 레이아웃을 강제하지 않으려고 추적한다.
            self._console_line_count = 0
            self._console_trim_pending = 0
            # 접속 중 유저 Listbox에 마지막으로 그린 내용(불필요한 get 방지).
            self._chat_player_shown = None
            self._monitor_player_shown = None
            self.ui_queue = queue.Queue()   # 작업 스레드 -> UI 스레드 호출
            self._monitor_cache = {}
            self.stdin_writer = None
            self._last_progress_at = 0.0
            self.cmd_history = []
            self.cmd_hist_idx = None
            self.admin_chat_history = []
            self.admin_chat_hist_idx = None
            # 유저 채팅/명령어/접속내역 탭 상태 (kind -> 항목 목록/위젯 묶음)
            self._log_views = {}
            # 접속 시각 (이름 -> datetime). 퇴장 시 접속 시간 계산용.
            # 리더 스레드에서만 읽고 쓴다.
            self._join_times = {}
            # 유저 채팅 탭 오른쪽 접속 중 유저 리스트 위젯
            # (_build_log_view_tab에서 채워진다)
            self.chat_player_list = None
            self.chat_player_count_var = None
            self.suppress_tps_until = 0
            self.pending_restart_at = None
            self.restart_reason = ""
            # 사용자가 직접 끈 종료인지 표시. 강제 종료는 exit code가
            # 비정상으로 나와도 크래시 자동 재시작 대상이 아니다.
            self._intentional_stop = False
            self.last_backup_at = time.time()
            self._backup_times_done = set()   # 실행한 예약 백업 키
            self._pending_backup_since = None  # 작업 중이라 미뤄진 예약 백업
            self.tps_alert = TpsAlertTracker()
            self.last_tps_poll = 0
            self.last_sched_warn_date = None
            self.busy = False           # 백업/동기화/업데이트 작업 중
            self._start_worker_running = False  # 서버 시작 준비 스레드 중복 방지
            self.crash_restart_history = []   # 크래시 자동 재시작 시각들
            self.log_file = ConsoleLogFile()
            # ---------- CS-A UI 상태 ----------
            self.status_var = tk.StringVar(value="OFFLINE · 꺼짐")
            self.info_var = tk.StringVar(value="업타임 - · 플레이어 0 · TPS -")
            self.hero_sub_var = tk.StringVar(value="")
            self._pill_style = (DIM, SURF2, BORDER2, MUTED)
            self._pil_assets = UIAssets(root)
            self._canvas_cls = None
            self._nav_items = {}
            self._nav_active = "console"
            self._pages = {}
            self.hero_canvas = None
            self._hero_photo = None
            self._hero_width = 0
            self._hero_resize_job = None
            self._hero_pill_label = None
            self._neoforge_version = None
            self._stat_vars = {}
            self._stat_sub_labels = {}
            self._stat_sub_colors = {}
            self._spark_canvases = {"tps": [], "ram": [], "players": []}
            self._spark_big_canvases = {"tps": [], "ram": [], "players": []}
            self._hist_labels = {}
            self._hist_tps = TimeSeries(HISTORY_MAX_POINTS)
            self._hist_ram = TimeSeries(HISTORY_MAX_POINTS)
            self._hist_players = TimeSeries(HISTORY_MAX_POINTS)
            self._hist_last_sample = None
            self.update_note_var = tk.StringVar(
                value=f"최신 버전 v{APP_VERSION} 사용 중")
            self.restart_banner = None
            self.restart_banner_var = tk.StringVar(value="")
            self._restart_banner_visible = False
            self._restart_cancel_btn = None
            self._crash_popup = None
            self._player_menu = None
            self._toggle_canvas = None
            self._sp_vars = {}
            self._sp_bool_vars = {}
            self._sp_path_var = tk.StringVar(value="")
            self._sp_banner_var = tk.StringVar(value="")
            self._sp_banner_label = None
            self._sp_loaded = False
            self._sp_loaded_dir = None
            self._sp_missing = False
            self._sp_loading = False
            self._stats_frame = None
            self._build_ui()
            try:
                self.root.protocol("WM_DELETE_WINDOW",
                                   self._on_window_close)
            except Exception:
                pass
            threading.Thread(target=self._monitor_worker,
                             daemon=True).start()
            self.root.after(100, self._poll_queue)
            self.root.after(1000, self._tick)
            self.log(f"{APP_NAME} v{APP_VERSION} 준비 완료. "
                     "설정 탭에서 서버 폴더를 지정하고 [서버 시작]을 누르세요.",
                     "info")
            if self.log_file.path:
                self.log(f"[로그] 콘솔 전체를 {self.log_file.path} 에 "
                         "기록합니다. 오류가 나면 이 파일을 보내주세요.",
                         "system")
            if not getattr(sys, "frozen", False):
                self.log("개발 모드: 자가 업데이트는 릴리스 배포본에서만 동작합니다.",
                         "warn")

        # ---------- UI 구성 (CS-A · Obsidian Server Hub) ----------

        def _build_ui(self):
            root = self.root
            root.title(f"{APP_NAME} v{APP_VERSION}")
            root.geometry("1280x780")
            root.minsize(1240, 620)
            root.configure(bg=BG)
            try:
                root.option_add("*TCombobox*Listbox.background", "#0D141D")
                root.option_add("*TCombobox*Listbox.foreground", TEXT)
                root.option_add("*TCombobox*Listbox.selectBackground",
                                "#1F4C3C")
                root.option_add("*TCombobox*Listbox.selectForeground",
                                "#EAF2FA")
            except Exception:
                pass
            style = ttk.Style(root)
            try:
                style.theme_use("clam")
            except Exception:
                pass
            style.configure(".", background=BG, foreground=TEXT,
                            fieldbackground=PANEL, bordercolor=BORDER2,
                            font=f_sans(9))
            style.configure("TFrame", background=BG)
            style.configure("TLabel", background=BG, foreground=TEXT)
            style.configure("Dim.TLabel", foreground=DIM)
            style.configure("Panel.TLabel", background=PANEL_BG,
                            foreground=TEXT2)
            style.configure("PanelDim.TLabel", background=PANEL_BG,
                            foreground=DIM)
            style.configure("TButton", background=SURF2, foreground=TEXT,
                            padding=(10, 5))
            style.map("TButton", background=[("active", "#1E2B3B"),
                                             ("disabled", "#121A24")])
            style.configure("Accent.TButton", background="#1F5C44",
                            foreground="#EAFFF3")
            style.configure("Danger.TButton", background="#3A1E22",
                            foreground="#FCA5A5")
            # 보조(작은) 버튼: 모드팩 동기화 아래 [지우기] 등
            style.configure("Small.TButton", padding=(6, 1),
                            font=(FONT_SANS, 8))
            style.configure("TNotebook", background=BG, borderwidth=0)
            style.configure("TNotebook.Tab", background=SURF2,
                            foreground=DIM, padding=(14, 6))
            style.map("TNotebook.Tab",
                      background=[("selected", "#1E2B3B")],
                      foreground=[("selected", TEXT)])
            style.configure("TEntry", fieldbackground=INPUT_BG,
                            foreground=TEXT, insertcolor=TEXT,
                            bordercolor=BORDER2, lightcolor=BORDER2,
                            darkcolor=BORDER2, padding=(8, 5))
            style.map("TEntry",
                      fieldbackground=[("disabled", "#0D141D")],
                      foreground=[("disabled", MUTED)])
            style.configure("Obsidian.TEntry", fieldbackground=INPUT_BG,
                            foreground=TEXT, insertcolor=TEXT,
                            bordercolor=BORDER2, lightcolor=BORDER2,
                            darkcolor=BORDER2, padding=(8, 5))
            style.map("Obsidian.TEntry",
                      fieldbackground=[("disabled", "#0D141D")],
                      foreground=[("disabled", MUTED)])
            style.configure("TCombobox", fieldbackground=INPUT_BG,
                            background=SURF2, foreground=TEXT,
                            arrowcolor=DIM, bordercolor=BORDER2,
                            lightcolor=BORDER2, darkcolor=BORDER2,
                            padding=(6, 4))
            style.map("TCombobox",
                      fieldbackground=[("readonly", INPUT_BG),
                                       ("disabled", "#0D141D")],
                      foreground=[("readonly", TEXT)])
            style.configure("TCheckbutton", background=BG, foreground=TEXT)
            style.configure("Obsidian.TCheckbutton", background=BG,
                            foreground=TEXT2)
            style.map("Obsidian.TCheckbutton",
                      background=[("active", BG)],
                      foreground=[("active", TEXT)])
            style.configure("Panel.TCheckbutton", background=PANEL_BG,
                            foreground=TEXT2)
            style.map("Panel.TCheckbutton",
                      background=[("active", PANEL_BG)],
                      foreground=[("active", TEXT)])
            style.configure("Horizontal.TProgressbar", background=ACCENT,
                            troughcolor=PANEL)
            style.configure("Obsidian.Horizontal.TProgressbar",
                            background=ACCENT, troughcolor=SURF2,
                            bordercolor=BORDER, lightcolor=ACCENT,
                            darkcolor=ACCENT)
            style.configure("Vertical.TScrollbar", background="#1B2836",
                            troughcolor=LOG_BG, bordercolor=LOG_BG,
                            darkcolor="#1B2836", lightcolor="#1B2836",
                            arrowcolor=DIM, gripcount=0, relief="flat")
            style.map("Vertical.TScrollbar",
                      background=[("pressed", ACCENT),
                                  ("active", "#2C4056")],
                      arrowcolor=[("disabled", MUTED)])
            # 탭 머리줄은 숨기고(사이드바가 네비게이션) 페이지 전환만 쓴다.
            if hasattr(style, "layout"):
                try:
                    style.layout("TNotebook.Tab", [])
                except Exception:
                    pass
            try:
                self._pil_assets.setup_styles(style)
            except Exception:
                pass
            self.style = style
            ccls = getattr(tk, "Canvas", None)
            self._canvas_cls = ccls if (ccls is not None
                                        and _is_real_tk(root)) else None

            outer = tk.Frame(root, bg=BG)
            outer.pack(fill="both", expand=True)
            self._build_sidebar(outer)
            main = tk.Frame(outer, bg=BG)
            main.pack(side="left", fill="both", expand=True)
            self.main_area = main
            self._build_hero(main)
            self._build_controls(main)
            self._build_restart_banner(main)
            self._build_stats(main)
            self.progress = ttk.Progressbar(
                main, mode="determinate",
                style="Obsidian.Horizontal.TProgressbar")
            self.progress.pack_forget()

            nb = ttk.Notebook(main, style="TNotebook")
            nb.pack(fill="both", expand=True, padx=(24, 22), pady=(0, 14))
            self.notebook = nb
            self._build_console_tab(nb)
            self._build_log_view_tab(nb, "chat", "유저 채팅",
                                     "아직 유저 채팅이 없습니다. "
                                     "서버가 켜진 뒤 오간 일반 채팅만 "
                                     "여기에 모입니다. 아래 입력칸에서 "
                                     "[관리자] 메시지를 게임으로 보낼 수 "
                                     "있습니다.")
            self._build_log_view_tab(nb, "command", "유저 명령어",
                                     "아직 유저 명령어가 없습니다. "
                                     "플레이어가 친 /명령만 여기에 "
                                     "모입니다.")
            self._build_log_view_tab(nb, "presence", "접속내역",
                                     "아직 접속내역이 없습니다. "
                                     "플레이어가 접속/퇴장하면 날짜·시각과 "
                                     "함께 여기에 남고, 앱을 껐다 켜도 "
                                     "최근 내역이 그대로 보입니다.")
            self._build_monitor_tab(nb)
            self._build_backup_tab(nb)
            self._build_settings_tab(nb)
            try:
                nb.bind("<<NotebookTabChanged>>", self._on_notebook_changed)
            except Exception:
                pass
            self._select_page("console", select=False)
            self._apply_state_visual("stopped")

        def _build_console_tab(self, nb):
            import tkinter as tk
            from tkinter import ttk, scrolledtext
            tab = tk.Frame(nb, bg=BG)
            nb.add(tab, text="콘솔")
            self._pages["console"] = tab
            panel = tk.Frame(tab, bg=PANEL_BG, highlightthickness=1,
                             highlightbackground=BORDER)
            panel.pack(fill="both", expand=True)
            self.console_panel = panel
            header = tk.Frame(panel, bg=PANEL_BG, height=42)
            header.pack(fill="x", padx=14, pady=(8, 0))
            header.pack_propagate(False)
            self.console_header = header
            tic = self._pil_assets.icon("terminal", 16, ACCENT)
            if tic is not None:
                tk.Label(header, image=tic, bg=PANEL_BG, bd=0).pack(
                    side="left", padx=(2, 7))
            else:
                tk.Label(header, text="›_", bg=PANEL_BG, fg=ACCENT,
                         font=f_mono(10, True)).pack(side="left",
                                                     padx=(2, 7))
            tk.Label(header, text="실시간 콘솔", bg=PANEL_BG, fg=TEXT,
                     font=f_sans(10, True)).pack(side="left")
            tk.Label(header, text=" ● LIVE ", bg="#11291F",
                     fg=ACCENT_SOFT, font=f_mono(7, True)).pack(
                side="left", padx=(10, 0))
            # 오른쪽: 로그 폴더 열기 ← 로그 저장 ← 로그 복사 ← 크래시 리포트
            self.logdir_btn = self._btn(
                header, "로그 폴더 열기", command=self.on_open_log_dir,
                style="Header.TButton", icon="folder-open",
                icon_color="#8698AD", icon_size=13)
            self.logdir_btn.pack(side="right")
            self.save_log_btn = self._btn(
                header, "로그 저장", command=self.on_save_log,
                style="Header.TButton", icon="file-down",
                icon_color="#8698AD", icon_size=13)
            self.save_log_btn.pack(side="right")
            self.copy_log_btn = self._btn(
                header, "로그 복사", command=self.on_copy_log,
                style="Header.TButton", icon="copy",
                icon_color="#8698AD", icon_size=13)
            self.copy_log_btn.pack(side="right")
            self.crash_btn = self._btn(
                header, "크래시 리포트", command=self.on_open_crash_report,
                style="Header.TButton", icon="triangle-alert",
                icon_color=WARN, icon_size=13)
            self.crash_btn.pack(side="right")
            self.autoscroll = tk.BooleanVar(value=True)
            self._build_autoscroll_toggle(header)
            tk.Frame(panel, bg="#1A2534", height=1).pack(
                fill="x", padx=14, pady=(6, 0))
            wrap = tk.Frame(panel, bg=LOG_BG, highlightthickness=1,
                            highlightbackground="#17222F")
            self.console = scrolledtext.ScrolledText(
                wrap, bg=LOG_BG, fg=TEXT2, insertbackground=TEXT,
                font=f_sans(9), wrap="word", state="disabled",
                relief="flat", borderwidth=0, highlightthickness=0,
                padx=10, pady=8)
            self.console.pack(fill="both", expand=True)
            vbar = getattr(self.console, "vbar", None)
            if vbar is not None:
                try:
                    vbar.configure(bg=PANEL_BG, troughcolor=LOG_BG,
                                   activebackground=BORDER2, borderwidth=0,
                                   highlightthickness=0, width=10)
                except Exception:
                    pass
            for tag, color in (("error", ERR), ("warn", WARN),
                               ("chat", SKY), ("command", WARN),
                               ("info", "#BCCAD9"), ("plain", "#8A9BB0"),
                               ("system", ACCENT)):
                self.console.tag_configure(tag, foreground=color)
            # 아래쪽 고정 요소(빠른 명령·입력줄)를 먼저 bottom 으로 쌓아
            # 창이 작아도 잘리지 않게 하고, 로그 창이 남는 공간을 채운다.
            quick = tk.Frame(panel, bg=PANEL_BG)
            quick.pack(side="bottom", fill="x", padx=14, pady=(6, 0))
            tk.Label(quick, text="빠른 명령", bg=PANEL_BG, fg="#6A7E94",
                     font=f_sans(7, True)).pack(side="left", padx=(2, 6))
            chev = self._pil_assets.icon("chevron-right", 10, "#5E86A8")
            for label, cmd in (("list", "list"), ("tps", TPS_COMMAND),
                               ("save-all", "save-all"),
                               ("say 공지", "say "),
                               ("날씨 맑음", "weather clear"),
                               ("낮으로", "time set day")):
                btn = ttk.Button(quick, text=label,
                                 command=lambda c=cmd: self._quick(c),
                                 style="Chip.TButton")
                if chev is not None:
                    try:
                        btn.configure(image=chev, compound="left")
                    except Exception:
                        pass
                btn.pack(side="left", padx=(0, 6))
            row = tk.Frame(panel, bg=PANEL_BG)
            row.pack(side="bottom", fill="x", padx=12, pady=(8, 10),
                     before=quick)
            tk.Label(row, text="›", bg=PANEL_BG, fg=ACCENT,
                     font=f_mono(13, True)).pack(side="left", padx=(2, 4))
            self.cmd_var = tk.StringVar()
            self.cmd_entry = ttk.Entry(row, textvariable=self.cmd_var,
                                       style="Obsidian.TEntry")
            self.cmd_entry.pack(side="left", fill="x", expand=True)
            self.cmd_entry.bind("<Return>",
                                lambda e: self.on_send_command())
            self.cmd_entry.bind("<Up>", lambda e: self._hist_move(-1))
            self.cmd_entry.bind("<Down>", lambda e: self._hist_move(1))
            tk.Label(row, text="Enter 전송 · ↑↓ 히스토리", bg=PANEL_BG,
                     fg="#4F6379", font=f_sans(7)).pack(side="left",
                                                         padx=8)
            self.send_btn = self._btn(
                row, "전송", command=self.on_send_command,
                style="Accent.TButton", icon="send",
                icon_color="#041710", icon_size=12)
            self.send_btn.pack(side="left")
            wrap.pack(fill="both", expand=True, padx=12, pady=(8, 4))

        def _build_log_view_tab(self, nb, kind, title, empty_text):
            """콘솔에서 한 종류(유저 채팅/유저 명령어/접속내역)만 모아 보는 탭."""
            import tkinter as tk
            from tkinter import ttk, scrolledtext
            tab = tk.Frame(nb, bg=BG)
            nb.add(tab, text=title)
            self._pages[kind] = tab
            panel = tk.Frame(tab, bg=PANEL_BG, highlightthickness=1,
                             highlightbackground=BORDER)
            panel.pack(fill="both", expand=True)
            top = tk.Frame(panel, bg=PANEL_BG)
            top.pack(fill="x", padx=14, pady=(10, 6))
            icons = {"chat": "message-square",
                     "command": "square-terminal",
                     "presence": "history"}.get(kind, "terminal")
            head_icon = self._pil_assets.icon(icons, 15, ACCENT)
            if head_icon is not None:
                tk.Label(top, image=head_icon, bg=PANEL_BG, bd=0).pack(
                    side="left", padx=(2, 7))
            tk.Label(top, text=title, bg=PANEL_BG, fg=TEXT,
                     font=f_sans(10, True)).pack(side="left")
            count_var = tk.StringVar(value="0개")
            tk.Label(top, textvariable=count_var, bg=PANEL_BG, fg=DIM,
                     font=f_sans(8)).pack(side="left", padx=(8, 0))
            tk.Label(top, text="검색:", bg=PANEL_BG, fg=DIM,
                     font=f_sans(8)).pack(side="left", padx=(16, 4))
            search_var = tk.StringVar()
            search = ttk.Entry(top, textvariable=search_var, width=24,
                               style="Obsidian.TEntry")
            search.pack(side="left")
            autoscroll = tk.BooleanVar(value=True)
            ttk.Checkbutton(top, text="자동 스크롤", variable=autoscroll,
                            style="Obsidian.TCheckbutton").pack(
                side="right", padx=(8, 0))
            self._btn(top, "비우기",
                      command=lambda k=kind: self._clear_log_view(k),
                      style="Header.TButton").pack(side="right")
            self._btn(top, "복사",
                      command=lambda k=kind: self._copy_log_view(k),
                      style="Header.TButton", icon="copy",
                      icon_color="#8698AD", icon_size=12).pack(
                side="right")
            body = tk.Frame(panel, bg=PANEL_BG)
            body.pack(fill="both", expand=True, padx=12, pady=(0, 10))
            if kind == "chat":
                side = tk.Frame(body, width=200, bg=PANEL_BG)
                side.pack(side="right", fill="y", padx=(10, 0))
                side.pack_propagate(False)
                head = tk.Frame(side, bg=PANEL_BG)
                head.pack(fill="x", pady=(0, 6))
                tk.Label(head, text="접속 중 유저", bg=PANEL_BG, fg=TEXT,
                         font=f_sans(10, True)).pack(side="left")
                self.chat_player_count_var = tk.StringVar(value="0명")
                tk.Label(head, textvariable=self.chat_player_count_var,
                         bg=PANEL_BG, fg=DIM, font=f_sans(8)).pack(
                    side="right")
                list_row = tk.Frame(side, bg=LOG_BG, highlightthickness=1,
                                    highlightbackground="#17222F")
                list_row.pack(fill="both", expand=True)
                player_scroll = ttk.Scrollbar(list_row, orient="vertical")
                player_scroll.pack(side="right", fill="y")
                self.chat_player_list = tk.Listbox(
                    list_row, bg=LOG_BG, fg=TEXT, font=f_sans(9),
                    borderwidth=0, highlightthickness=0,
                    activestyle="none", exportselection=False,
                    selectbackground="#1F4C3C",
                    selectforeground="#EAF2FA",
                    yscrollcommand=player_scroll.set)
                self.chat_player_list.pack(side="left", fill="both",
                                           expand=True)
                player_scroll.configure(
                    command=self.chat_player_list.yview)
                self._bind_player_list_menu(self.chat_player_list)
                tk.Label(side, text="우클릭 · 더블클릭: 유저 관리",
                         bg=PANEL_BG, fg=MUTED,
                         font=f_sans(7)).pack(anchor="w", pady=(4, 0))
                self._btn(side, "목록 새로고침 (list)",
                          command=lambda: self.send_command("list"),
                          style="Panel.TButton").pack(fill="x", pady=(4, 0))
            main_col = tk.Frame(body, bg=PANEL_BG)
            main_col.pack(side="left", fill="both", expand=True)
            admin_row = None
            if kind == "chat":
                # 입력 행을 먼저 아래에 고정해야 채팅 텍스트의 요청
                # 높이가 커도 입력칸이 화면 밖으로 밀리지 않는다.
                admin_row = tk.Frame(main_col, bg=PANEL_BG)
                admin_row.pack(side="bottom", fill="x", pady=(6, 0))
            text_wrap = tk.Frame(main_col, bg=LOG_BG, highlightthickness=1,
                                 highlightbackground="#17222F")
            text_wrap.pack(fill="both", expand=True)
            text = scrolledtext.ScrolledText(
                text_wrap, bg=LOG_BG, fg=TEXT2, insertbackground=TEXT,
                font=f_sans(9), wrap="word", state="disabled",
                relief="flat", borderwidth=0, highlightthickness=0,
                padx=10, pady=8)
            text.pack(fill="both", expand=True)
            vbar = getattr(text, "vbar", None)
            if vbar is not None:
                try:
                    vbar.configure(bg=PANEL_BG, troughcolor=LOG_BG,
                                   activebackground=BORDER2, borderwidth=0,
                                   highlightthickness=0, width=10)
                except Exception:
                    pass
            text.tag_configure("time", foreground=MUTED)
            text.tag_configure("name", foreground=SKY)
            text.tag_configure("admin_name", foreground=WARN,
                               font=f_sans(9, True))
            text.tag_configure("cmd", foreground=WARN)
            text.tag_configure("join", foreground=ACCENT,
                               font=f_sans(9, True))
            text.tag_configure("leave", foreground=DIM,
                               font=f_sans(9, True))
            text.tag_configure("body", foreground=TEXT2)
            text.tag_configure("empty", foreground=MUTED)
            if kind == "chat":
                row = admin_row
                tk.Label(row, text="[관리자]", bg=PANEL_BG, fg=WARN,
                         font=f_sans(9, True)).pack(side="left",
                                                    padx=(0, 6))
                self.admin_chat_var = tk.StringVar()
                self.admin_chat_entry = ttk.Entry(
                    row, textvariable=self.admin_chat_var,
                    style="Obsidian.TEntry")
                self.admin_chat_entry.pack(side="left", fill="x",
                                           expand=True)
                self.admin_chat_entry.bind(
                    "<Return>", lambda e: self.on_send_admin_chat())
                self.admin_chat_entry.bind(
                    "<Up>", lambda e: self._admin_chat_hist_move(-1))
                self.admin_chat_entry.bind(
                    "<Down>", lambda e: self._admin_chat_hist_move(1))
                self._btn(row, "게임으로 전송",
                          command=self.on_send_admin_chat,
                          style="Accent.TButton").pack(side="left",
                                                       padx=(6, 0))
            view = {"tab": tab, "title": title, "text": text, "kind": kind,
                    # 접속내역은 지난 실행분까지 파일에서 읽어 채운다
                    "entries": (load_presence_history()
                                if kind == "presence" else []),
                    "search_var": search_var,
                    "count_var": count_var, "autoscroll": autoscroll,
                    "empty_text": empty_text, "shown": 0}
            self._log_views[kind] = view
            search_var.trace_add(
                "write", lambda *_a, k=kind: self._render_log_view(k))
            self._render_log_view(kind)
            if kind == "chat":
                self._refresh_chat_player_list()

        def _refresh_chat_player_list(self):
            """유저 채팅 탭 오른쪽 접속 중 유저 리스트를 다시 그린다.

            UI 스레드에서만 호출한다. self.players는 접속/퇴장/list
            응답으로 갱신되며, 변경 시점(_handle_server_line)과
            1초 틱(_refresh_monitor) 양쪽에서 여기로 들어온다.
            내용이 같으면 위젯을 건드리지 않아 선택/스크롤이 유지된다.
            """
            lst = self.chat_player_list
            if lst is None:
                return
            names = sorted(self.players)
            shown = names if names else ["접속 중인 유저 없음"]
            # 플레이어 목록이 그대로면 Listbox.get()조차 부르지 않는다.
            if (self._chat_player_shown != shown
                    or list(lst.get(0, "end")) != shown):
                lst.delete(0, "end")
                for name in shown:
                    lst.insert("end", name)
                if not names:
                    lst.itemconfig(0, foreground=DIM)
                self._chat_player_shown = list(shown)
            if self.chat_player_count_var is not None:
                if self.max_players:
                    count_text = f"{len(names)} / {self.max_players}명"
                else:
                    count_text = f"{len(names)}명"
                if self.chat_player_count_var.get() != count_text:
                    self.chat_player_count_var.set(count_text)

        def _log_view_matches(self, view, entry):
            needle = view["search_var"].get().strip().lower()
            if not needle:
                return True
            return needle in format_log_entry(entry).lower()

        def _insert_log_entry(self, view, entry):
            text = view["text"]
            if entry.get("kind") == "presence":
                text.insert("end",
                            f"[{entry.get('date', '')} "
                            f"{entry.get('time', '')}] ", "time")
                text.insert("end", f"{entry['name']} ", "name")
                text.insert("end", entry["text"],
                            "join" if entry.get("event") == "join"
                            else "leave")
                if entry.get("duration"):
                    text.insert(
                        "end",
                        f" (접속 시간 {entry['duration']})", "time")
                text.insert("end", "\n", "body")
                return
            if entry.get("time"):
                text.insert("end", f"[{entry['time']}] ", "time")
            body = truncate_display_line(entry.get("text", ""),
                                         LOG_VIEW_DISPLAY_MAX_CHARS)
            if entry.get("kind") == "command":
                text.insert("end", f"{entry['name']}: ", "name")
                text.insert("end", body + "\n", "cmd")
            elif entry.get("admin"):
                text.insert("end", f"[{entry['name']}] ", "admin_name")
                text.insert("end", body + "\n", "body")
            else:
                text.insert("end", f"<{entry['name']}> ", "name")
                text.insert("end", body + "\n", "body")

        def _render_log_view(self, kind):
            view = self._log_views.get(kind)
            if not view:
                return
            shown = [e for e in view["entries"]
                     if self._log_view_matches(view, e)]
            text = view["text"]
            text.configure(state="normal")
            text.delete("1.0", "end")
            if shown:
                for entry in shown:
                    self._insert_log_entry(view, entry)
            else:
                text.insert("end", view["empty_text"] + "\n", "empty")
            text.configure(state="disabled")
            if view["autoscroll"].get():
                text.see("end")
            view["shown"] = len(shown)
            total = len(view["entries"])
            if len(shown) == total:
                view["count_var"].set(f"{total}개")
            else:
                view["count_var"].set(f"{len(shown)} / {total}개")
            try:
                self.notebook.tab(
                    view["tab"],
                    text=f"{view['title']} ({total})" if total
                    else view["title"])
            except Exception:
                pass
            self._set_nav_badge(kind, total)

        # ---------- 크래시 리포트 바로 보기 · 분석 ----------

        def _add_log_entry(self, entry):
            """UI 스레드에서 바로 호출: 채팅/명령어/접속내역 탭에 항목 추가."""
            view = self._log_views.get(entry.get("kind"))
            if not view:
                return
            self._append_log_entries(view, [entry])

        def _flush_log_entries(self, deadline=None):
            """리더 스레드가 링버퍼에 모아 둔 항목을 배치로 반영한다.

            항목을 꺼내는 도중에도 시간 예산을 확인해, 예산이 끝나면
            나머지는 링버퍼에 그대로 두고 다음 틱에 이어서 처리한다.
            """
            if deadline is None:
                deadline = time.monotonic() + LOG_VIEW_BUDGET_SEC
            entries = []
            while len(entries) < LOG_VIEW_FLUSH_MAX:
                if entries and time.monotonic() >= deadline:
                    break
                ok, entry = self._pending_log_entries.popleft()
                if not ok:
                    break
                entries.append(entry)
            if not entries:
                return
            grouped = {}
            for entry in entries:
                grouped.setdefault(entry.get("kind"), []).append(entry)
            for kind, items in grouped.items():
                view = self._log_views.get(kind)
                if view:
                    self._append_log_entries(view, items)

        def _append_log_entries(self, view, new_entries):
            """뷰 하나에 새 항목 여러 개를 한 번에 반영한다(UI 스레드).

            항목마다 위젯을 깨우고 다시 그리던 것을 배치당 한 번으로
            합쳤다. 항목이 상한을 넘으면 오래된 항목을 버리고, 그 항목에
            해당하는 맨 앞줄만 지운다(전체 재렌더링 없음).
            """
            entries = view["entries"]
            entries.extend(new_entries)
            dropped_entries = []
            if len(entries) > LOG_VIEW_ENTRY_CAP:
                cut = len(entries) - LOG_VIEW_KEEP_ENTRIES
                dropped_entries = entries[:cut]
                del entries[:cut]
            needle = view["search_var"].get().strip().lower()
            if needle:
                dropped_shown = sum(
                    1 for e in dropped_entries
                    if needle in format_log_entry(e).lower())
                added = [e for e in new_entries
                         if needle in format_log_entry(e).lower()]
            else:
                dropped_shown = len(dropped_entries)
                added = list(new_entries)
            old_shown = view["shown"]
            new_shown = max(0, old_shown - dropped_shown + len(added))
            text = view["text"]
            if added or dropped_shown:
                follow = (view["autoscroll"].get()
                          and widget_at_bottom(text))
                text.configure(state="normal")
                if old_shown == 0:
                    if added:
                        text.delete("1.0", "end")   # 빈 안내 문구 제거
                elif dropped_shown:
                    # 항목 1개 = 텍스트 1줄. 버린 오래된 항목만큼 앞줄 삭제
                    text.delete("1.0", f"{dropped_shown + 1}.0")
                for entry in added:
                    self._insert_log_entry(view, entry)
                if new_shown == 0:
                    # 검색 결과가 비었으면 빈 안내 문구로 되돌린다
                    text.delete("1.0", "end")
                    text.insert("end", view["empty_text"] + "\n", "empty")
                else:
                    lines = int(text.index("end-1c").split(".")[0])
                    if lines > LOG_VIEW_TEXT_MAX_LINES:
                        text.delete(
                            "1.0",
                            f"{lines - CONSOLE_TRIM_TO_LINES}.0")
                text.configure(state="disabled")
                if new_shown > 0 and follow:
                    text.see("end")
            view["shown"] = new_shown
            total = len(entries)
            view["count_var"].set(
                f"{total}개" if new_shown == total
                else f"{new_shown} / {total}개")
            try:
                self.notebook.tab(
                    view["tab"],
                    text=f"{view['title']} ({total})" if total
                    else view["title"])
            except Exception:
                pass
            self._set_nav_badge(view.get("kind"), total)

        def _clear_log_view(self, kind):
            view = self._log_views.get(kind)
            if view:
                view["entries"] = []
                if kind == "presence":
                    # 파일까지 비워야 재실행 때 되살아나지 않는다
                    clear_presence_history()
                self._render_log_view(kind)

        def _copy_log_view(self, kind):
            view = self._log_views.get(kind)
            if not view:
                return
            lines = [format_log_entry(e) for e in view["entries"]
                     if self._log_view_matches(view, e)]
            if not lines:
                return
            self.root.clipboard_clear()
            self.root.clipboard_append("\n".join(lines))

        def _build_monitor_tab(self, nb):
            import tkinter as tk
            from tkinter import ttk
            tab = tk.Frame(nb, bg=BG)
            nb.add(tab, text="플레이어 · 모니터링")
            self._pages["monitor"] = tab
            body = tk.Frame(tab, bg=BG)
            body.pack(fill="both", expand=True)
            left = tk.Frame(body, bg=PANEL_BG, highlightthickness=1,
                            highlightbackground=BORDER)
            left.pack(side="left", fill="both", expand=True)
            lh = tk.Frame(left, bg=PANEL_BG)
            lh.pack(fill="x", padx=12, pady=(10, 4))
            ic = self._pil_assets.icon("users", 15, SKY)
            if ic is not None:
                tk.Label(lh, image=ic, bg=PANEL_BG, bd=0).pack(
                    side="left", padx=(0, 7))
            tk.Label(lh, text="접속 중 플레이어", bg=PANEL_BG, fg=TEXT,
                     font=f_sans(10, True)).pack(side="left")
            tk.Label(lh, text="우클릭 · 더블클릭: OP / 킥 / 밴 / 모드 / 복사",
                     bg=PANEL_BG, fg=MUTED, font=f_sans(7)).pack(
                side="right")
            list_wrap = tk.Frame(left, bg=LOG_BG, highlightthickness=1,
                                 highlightbackground="#17222F")
            list_wrap.pack(fill="both", expand=True, padx=12, pady=(0, 6))
            self.player_list = tk.Listbox(
                list_wrap, bg=LOG_BG, fg=TEXT, font=f_sans(9),
                borderwidth=0, highlightthickness=0, activestyle="none",
                selectbackground="#1F4C3C", selectforeground="#EAF2FA")
            self.player_list.pack(fill="both", expand=True)
            self._bind_player_list_menu(self.player_list)
            lr = tk.Frame(left, bg=PANEL_BG)
            lr.pack(fill="x", padx=12, pady=(0, 10))
            self._btn(lr, "목록 새로고침 (list)",
                      command=lambda: self.send_command("list"),
                      style="Panel.TButton").pack(side="left")
            right_outer = tk.Frame(body, bg=PANEL_BG, width=360,
                                   highlightthickness=1,
                                   highlightbackground=BORDER)
            right_outer.pack(side="left", fill="y", padx=(10, 0))
            right_outer.pack_propagate(False)
            sf = ScrollFrame(right_outer, PANEL_BG, self._canvas_cls)
            sf.pack(fill="both", expand=True)
            right = sf.inner
            tk.Label(right, text="서버 상태", bg=PANEL_BG, fg=TEXT,
                     font=f_sans(10, True)).pack(anchor="w", padx=12,
                                                 pady=(10, 2))
            self.monitor_var = tk.StringVar(value="-")
            tk.Label(right, textvariable=self.monitor_var, bg=PANEL_BG,
                     fg=TEXT2, font=f_sans(8), justify="left",
                     anchor="w", wraplength=320).pack(anchor="w",
                                                     padx=12)
            tk.Frame(right, bg="#1A2534", height=1).pack(fill="x",
                                                        padx=12,
                                                        pady=(8, 6))
            tk.Label(right, text="실시간 추이 · 최근 15분 (5초 간격)",
                     bg=PANEL_BG, fg=TEXT, font=f_sans(9, True)).pack(
                anchor="w", padx=12)
            for metric, col in (("tps", ACCENT), ("ram", WARN),
                                ("players", SKY)):
                if self._canvas_cls is None:
                    break
                lv = tk.StringVar(value="")
                tk.Label(right, textvariable=lv, bg=PANEL_BG, fg=DIM,
                         font=f_sans(7)).pack(anchor="w", padx=12,
                                              pady=(4, 0))
                self._hist_labels[metric] = lv
                cv = self._canvas_cls(right, width=316, height=52,
                                      bg="#0A111A", highlightthickness=1,
                                      bd=0)
                cv.pack(padx=12, pady=(2, 2))
                self._spark_big_canvases[metric].append(cv)
            tk.Frame(right, bg="#1A2534", height=1).pack(fill="x",
                                                        padx=12,
                                                        pady=(8, 6))
            tk.Label(right, text="TPS 저하 알림", bg=PANEL_BG, fg=TEXT,
                     font=f_sans(9, True)).pack(anchor="w", padx=12)
            alert_rows = [
                ("var_tps_threshold", "기준 TPS 미만이면 저하 (0=끔)",
                 "tps_alert_threshold"),
                ("var_tps_consecutive", "연속 측정 횟수",
                 "tps_alert_consecutive"),
                ("var_tps_cooldown", "재알림 간격 (분, 0=1회만)",
                 "tps_alert_cooldown_min"),
            ]
            for attr, label, key in alert_rows:
                row = tk.Frame(right, bg=PANEL_BG)
                row.pack(fill="x", padx=12, pady=2)
                tk.Label(row, text=label, bg=PANEL_BG, fg=TEXT2,
                         font=f_sans(8)).pack(side="left")
                var = tk.StringVar(value=str(self.cfg.get(key, "")))
                setattr(self, attr, var)
                ttk.Entry(row, textvariable=var, width=7,
                          style="Obsidian.TEntry").pack(side="right")
            self.var_tps_sound = tk.BooleanVar(
                value=bool(self.cfg.get("tps_alert_sound", True)))
            ttk.Checkbutton(right, text="알림 벨소리",
                            variable=self.var_tps_sound,
                            style="Panel.TCheckbutton").pack(
                anchor="w", padx=12, pady=2)
            self.var_tps_ingame = tk.BooleanVar(
                value=bool(self.cfg.get("tps_alert_ingame", False)))
            ttk.Checkbutton(right, text="게임 채팅에도 공지",
                            variable=self.var_tps_ingame,
                            style="Panel.TCheckbutton").pack(
                anchor="w", padx=12, pady=2)
            self._btn(right, "알림 설정 저장",
                      command=self.on_save_settings,
                      style="PanelAccent.TButton").pack(anchor="w",
                                                         padx=12,
                                                         pady=6)
            tk.Label(right, bg=PANEL_BG, fg=DIM, wraplength=316,
                     font=f_sans(7), justify="left",
                     text="설정 탭의 TPS 조회 간격이 0이면 측정값이 없어 "
                          "알림도 오지 않습니다.").pack(anchor="w", padx=12,
                                                       pady=(0, 12))

        def _build_backup_tab(self, nb):
            import tkinter as tk
            from tkinter import ttk
            tab = tk.Frame(nb, bg=BG)
            nb.add(tab, text="백업")
            self._pages["backup"] = tab
            panel = tk.Frame(tab, bg=PANEL_BG, highlightthickness=1,
                             highlightbackground=BORDER)
            panel.pack(fill="both", expand=True)
            head = tk.Frame(panel, bg=PANEL_BG)
            head.pack(fill="x", padx=14, pady=(10, 4))
            ic = self._pil_assets.icon("archive", 15, WARN)
            if ic is not None:
                tk.Label(head, image=ic, bg=PANEL_BG, bd=0).pack(
                    side="left", padx=(0, 7))
            tk.Label(head, text="월드 백업", bg=PANEL_BG, fg=TEXT,
                     font=f_sans(10, True)).pack(side="left")
            sched = tk.Frame(panel, bg=PANEL_BG)
            sched.pack(fill="x", padx=14, pady=(4, 0))
            tk.Label(sched, text="자동 백업 시각 (HH:MM, 쉼표 구분, 비우면 끔)",
                     bg=PANEL_BG, fg=TEXT2, font=f_sans(8)).pack(
                side="left")
            self.var_auto_backup_times = tk.StringVar(
                value=str(self.cfg.get("auto_backup_times", "") or ""))
            ttk.Entry(sched, textvariable=self.var_auto_backup_times,
                      width=24, style="Obsidian.TEntry").pack(
                side="left", padx=8)
            self._btn(sched, "백업 설정 저장",
                      command=self.on_save_settings,
                      style="Panel.TButton").pack(side="left")
            self.backup_next_var = tk.StringVar(value="")
            tk.Label(panel, textvariable=self.backup_next_var, bg=PANEL_BG,
                     fg=DIM, font=f_sans(8)).pack(anchor="w", padx=14,
                                                  pady=(4, 0))
            tk.Label(
                panel, bg=PANEL_BG, fg=MUTED, font=f_sans(7),
                justify="left", wraplength=920,
                text="예: 04:00, 16:00 · 앱이 켜져 있을 때만 실행됩니다. "
                     "설정 탭의 간격 자동 백업과 함께 쓸 수 있고, "
                     "서버가 꺼져 있어도 백업합니다.").pack(anchor="w",
                                                          padx=14)
            list_wrap = tk.Frame(panel, bg=LOG_BG, highlightthickness=1,
                                 highlightbackground="#17222F")
            list_wrap.pack(fill="both", expand=True, padx=14, pady=(8, 6))
            self.backup_list = tk.Listbox(
                list_wrap, bg=LOG_BG, fg=TEXT2, font=f_sans(9),
                borderwidth=0, highlightthickness=0, activestyle="none",
                selectbackground="#1F4C3C", selectforeground="#EAF2FA")
            self.backup_list.pack(fill="both", expand=True)
            row = tk.Frame(panel, bg=PANEL_BG)
            row.pack(fill="x", padx=14, pady=(0, 10))
            self._btn(row, "지금 백업", command=self.on_backup,
                      style="Panel.TButton", icon="archive",
                      icon_color=WARN, icon_size=12).pack(side="left")
            self._btn(row, "목록 새로고침",
                      command=self.refresh_backup_list,
                      style="Panel.TButton").pack(side="left", padx=6)
            self._btn(row, "백업 폴더 열기", command=self.open_backup_dir,
                      style="Panel.TButton", icon="folder-open",
                      icon_color="#8FA2B8", icon_size=12).pack(side="left")
            self.refresh_backup_list()

        def _build_settings_tab(self, nb):
            import tkinter as tk
            from tkinter import ttk, scrolledtext
            tab = tk.Frame(nb, bg=BG)
            nb.add(tab, text="설정")
            self._pages["settings"] = tab
            sf = ScrollFrame(tab, BG, self._canvas_cls)
            sf.pack(fill="both", expand=True)
            self._settings_scroll = sf
            root_frame = sf.inner

            def card(title, icon_name=None, icon_color=ACCENT):
                c = tk.Frame(root_frame, bg=PANEL_BG, highlightthickness=1,
                             highlightbackground=BORDER)
                c.pack(fill="x", padx=(0, 10), pady=(0, 10))
                h = tk.Frame(c, bg=PANEL_BG)
                h.pack(fill="x", padx=14, pady=(10, 2))
                if icon_name:
                    ic = self._pil_assets.icon(icon_name, 14, icon_color)
                    if ic is not None:
                        tk.Label(h, image=ic, bg=PANEL_BG, bd=0).pack(
                            side="left", padx=(0, 6))
                tk.Label(h, text=title, bg=PANEL_BG, fg=TEXT,
                         font=f_sans(10, True)).pack(side="left")
                body = tk.Frame(c, bg=PANEL_BG)
                body.pack(fill="x", padx=14, pady=(4, 12))
                return body

            self.vars = {}
            # 1) 서버 연결
            b = card("서버 연결", "server")
            for i, (key, label, kind) in enumerate((
                    ("server_dir", "서버 폴더", "dir"),
                    ("java_path", "Java 경로", "file"),
                    ("launch_mode",
                     "실행 방식 (auto/win_args/jar/bat/custom)", "entry"),
                    ("jar_file", "jar 파일 (jar 방식일 때)", "entry"),
                    ("custom_command", "사용자 지정 명령", "entry"))):
                self._settings_entry_row(b, i, key, label, kind)
            b.columnconfigure(1, weight=1)
            # 2) 메모리 · 성능
            b = card("메모리 · 성능", "memory-stick", WARN)
            r = 0
            for key, label, kind in (
                    ("ram_min_gb", "최소 RAM (GB)", "entry"),
                    ("ram_max_gb", "최대 RAM (GB)", "entry"),
                    ("extra_jvm_args", "추가 JVM 인자", "entry"),
                    ("view_distance", "시야 거리 view-distance (청크)",
                     "entry"),
                    ("simulation_distance",
                     "시뮬레이션 거리 simulation-distance (청크)", "entry"),
                    ("max_players", "최대 인원 max-players (명)", "entry")):
                self._settings_entry_row(b, r, key, label, kind)
                r += 1
            b.columnconfigure(1, weight=1)
            self.var_aikar = tk.BooleanVar(
                value=bool(self.cfg.get("aikar_flags", True)))
            ttk.Checkbutton(
                b, text="JVM 최적화 (Aikar flags + 최소/최대 RAM 동일 적용)",
                variable=self.var_aikar,
                style="Panel.TCheckbutton").grid(
                row=r, column=0, columnspan=3, sticky="w", pady=2)
            r += 1
            self.var_view_opt = tk.BooleanVar(
                value=bool(self.cfg.get("view_distance_optimization", True)))
            ttk.Checkbutton(
                b, text="시작 시 server.properties 최적화 적용",
                variable=self.var_view_opt,
                style="Panel.TCheckbutton").grid(
                row=r, column=0, columnspan=3, sticky="w", pady=2)
            r += 1
            self.var_sync_chunk_writes = tk.BooleanVar(
                value=_valid_bool(
                    self.cfg.get("sync_chunk_writes",
                                 OPTIMAL_SYNC_CHUNK_WRITES),
                    OPTIMAL_SYNC_CHUNK_WRITES))
            ttk.Checkbutton(
                b, text="청크 동기 쓰기 sync-chunk-writes "
                        "(끄면 빠르지만 크래시 시 저장 유실 위험)",
                variable=self.var_sync_chunk_writes,
                style="Panel.TCheckbutton").grid(
                row=r, column=0, columnspan=3, sticky="w", pady=2)
            # 3) 자동 복구 (크래시 자동 재시작)
            b = card("자동 복구 (크래시 자동 재시작)", "shield", ACCENT)
            self.var_auto_restart = tk.BooleanVar(
                value=bool(self.cfg.get("auto_restart_crash", True)))
            ttk.Checkbutton(
                b, text="비정상 종료(크래시) 시 자동으로 다시 시작",
                variable=self.var_auto_restart,
                style="Panel.TCheckbutton").grid(
                row=0, column=0, columnspan=3, sticky="w", pady=2)
            row1 = tk.Frame(b, bg=PANEL_BG)
            row1.grid(row=1, column=0, columnspan=3, sticky="w", pady=2)
            tk.Label(row1, text="재시작 대기 (초, 기본 10)", bg=PANEL_BG,
                     fg=TEXT2, font=f_sans(8)).pack(side="left")
            var = tk.StringVar(value=str(self.cfg.get(
                "auto_restart_delay_sec", "")))
            self.vars["auto_restart_delay_sec"] = var
            ttk.Entry(row1, textvariable=var, width=6,
                      style="Obsidian.TEntry").pack(side="left", padx=8)
            tk.Label(
                b, bg=PANEL_BG, fg=MUTED, font=f_sans(7),
                justify="left", wraplength=760,
                text="비정상 종료를 감지하면 설정한 초만큼 카운트다운 후 자동"
                     " 재시작합니다(예약 취소 가능). 10분 안에 3회 연속 "
                     "크래시하면 무한 루프를 막기 위해 자동 복구를 멈추고 "
                     "알립니다. [중지]·[강제 종료]·[재시작]을 직접 누른 "
                     "경우에는 자동 복구하지 않으며, 10분 이상 정상 가동하면 "
                     "연속 크래시 횟수가 0으로 초기화됩니다.").grid(
                row=2, column=0, columnspan=3, sticky="w", pady=(4, 0))
            # 4) 자동화 · 백업
            b = card("자동화 · 백업", "clock", VIOLET)
            for i, (key, label, kind) in enumerate((
                    ("scheduled_restart_time",
                     "정기 재시작 시각 (HH:MM, 비우면 끔)", "entry"),
                    ("backup_dir",
                     "백업 폴더 (비우면 서버폴더/backups)", "dir"),
                    ("world_dirs", "백업할 월드 폴더 (쉼표 구분)", "entry"),
                    ("backup_keep", "백업 보관 개수", "entry"),
                    ("auto_backup_hours",
                     "자동 백업 간격 (시간, 0=끔)", "entry"),
                    ("tps_poll_sec", "TPS 조회 간격 (초, 0=끔)", "entry"))):
                self._settings_entry_row(b, i, key, label, kind)
            b.columnconfigure(1, weight=1)
            # 5) 모드 동기화 필터
            b = card("모드 동기화 필터", "sliders-horizontal", SKY)
            self.var_sync_backup = tk.BooleanVar(
                value=bool(self.cfg.get("sync_backup_old_mods", True)))
            ttk.Checkbutton(
                b, text="모드팩 동기화 전 기존 mods 백업",
                variable=self.var_sync_backup,
                style="Panel.TCheckbutton").grid(
                row=0, column=0, columnspan=3, sticky="w", pady=2)
            tk.Label(b, text="수동 제외 패턴 (한 줄에 하나, 예: *sodium*)",
                     bg=PANEL_BG, fg=TEXT2, font=f_sans(8)).grid(
                row=1, column=0, sticky="nw", pady=4)
            self.exclude_text = scrolledtext.ScrolledText(
                b, height=4, bg=INPUT_BG, fg=TEXT, insertbackground=TEXT,
                font=f_sans(9), relief="flat", highlightthickness=1,
                highlightbackground=BORDER2)
            self.exclude_text.grid(row=1, column=1, columnspan=2,
                                   sticky="ew", pady=4, padx=(6, 0))
            self.exclude_text.insert(
                "1.0", "\n".join(self.cfg.get("sync_exclude_patterns")
                                 or []))
            tk.Label(b, text="강제 포함 패턴 (제외보다 우선)", bg=PANEL_BG,
                     fg=TEXT2, font=f_sans(8)).grid(
                row=2, column=0, sticky="nw", pady=4)
            self.include_text = scrolledtext.ScrolledText(
                b, height=3, bg=INPUT_BG, fg=TEXT, insertbackground=TEXT,
                font=f_sans(9), relief="flat", highlightthickness=1,
                highlightbackground=BORDER2)
            self.include_text.grid(row=2, column=1, columnspan=2,
                                   sticky="ew", pady=4, padx=(6, 0))
            self.include_text.insert(
                "1.0", "\n".join(self.cfg.get("force_include_patterns")
                                 or []))
            b.columnconfigure(1, weight=1)
            # 6) server.properties 핵심 설정
            b = card("server.properties 핵심 설정", "sliders-horizontal",
                     ACCENT)
            self._build_server_properties_card(b)
            # 7) NeoForge + 설정 저장
            b = card("NeoForge", "hammer", "#84D9B6")
            nf_row = tk.Frame(b, bg=PANEL_BG)
            nf_row.pack(fill="x")
            tk.Label(nf_row, text="설치된 NeoForge", bg=PANEL_BG, fg=TEXT2,
                     font=f_sans(8)).pack(side="left")
            self.neoforge_var = tk.StringVar(value="확인 중...")
            tk.Label(nf_row, textvariable=self.neoforge_var, bg=PANEL_BG,
                     fg=TEXT, font=f_sans(8)).pack(side="left", padx=10)
            self._btn(nf_row, "NeoForge 업데이트",
                      command=self.on_neoforge_update,
                      style="Panel.TButton", icon="hammer",
                      icon_color="#84D9B6", icon_size=12).pack(side="right")
            save_row = tk.Frame(root_frame, bg=BG)
            save_row.pack(fill="x", padx=(0, 10), pady=(0, 14))
            self._btn(save_row, "설정 저장",
                      command=self.on_save_settings,
                      style="Accent.TButton").pack(side="right")
            self._refresh_neoforge_label()


        # ---------- 상태 전환 ----------

        def _browse(self, key, kind):
            from tkinter import filedialog
            if kind == "dir":
                path = filedialog.askdirectory()
            else:
                path = filedialog.askopenfilename()
            if path:
                self.vars[key].set(path)

        # ---------- 설정 ----------

        def collect_settings(self):
            cfg = dict(self.cfg)
            for key, var in self.vars.items():
                val = var.get().strip()
                if key in ("ram_min_gb", "ram_max_gb",
                           "auto_restart_delay_sec", "backup_keep",
                           "tps_poll_sec", "view_distance",
                           "simulation_distance", "max_players"):
                    try:
                        val = int(float(val))
                    except ValueError:
                        val = DEFAULT_CONFIG[key]
                elif key == "auto_backup_hours":
                    try:
                        val = float(val)
                    except ValueError:
                        val = 0
                cfg[key] = val
            cfg["auto_restart_crash"] = bool(self.var_auto_restart.get())
            cfg["sync_backup_old_mods"] = bool(self.var_sync_backup.get())
            cfg["aikar_flags"] = bool(self.var_aikar.get())
            cfg["view_distance"] = _clamp_distance(
                cfg.get("view_distance"), OPTIMAL_VIEW_DISTANCE)
            cfg["simulation_distance"] = _clamp_distance(
                cfg.get("simulation_distance"),
                OPTIMAL_SIMULATION_DISTANCE)
            cfg["max_players"] = _clamp_int(
                cfg.get("max_players"), OPTIMAL_MAX_PLAYERS, 1, 100)
            cfg["view_distance_optimization"] = bool(
                self.var_view_opt.get())
            cfg["sync_chunk_writes"] = bool(
                self.var_sync_chunk_writes.get())
            if hasattr(self, "var_auto_backup_times"):
                cfg["auto_backup_times"] = format_backup_times(
                    parse_backup_times(
                        self.var_auto_backup_times.get()))
                # 화면에도 정규화된 값(04:00 형식)을 되돌려 보여준다
                self.var_auto_backup_times.set(cfg["auto_backup_times"])
            if hasattr(self, "var_tps_threshold"):
                try:
                    threshold = float(self.var_tps_threshold.get())
                except ValueError:
                    threshold = DEFAULT_CONFIG["tps_alert_threshold"]
                cfg["tps_alert_threshold"] = max(0.0, min(20.0, threshold))
                cfg["tps_alert_consecutive"] = _clamp_int(
                    self.var_tps_consecutive.get(),
                    DEFAULT_CONFIG["tps_alert_consecutive"], 1, 20)
                cfg["tps_alert_cooldown_min"] = _clamp_int(
                    self.var_tps_cooldown.get(),
                    DEFAULT_CONFIG["tps_alert_cooldown_min"], 0, 1440)
                cfg["tps_alert_sound"] = bool(self.var_tps_sound.get())
                cfg["tps_alert_ingame"] = bool(self.var_tps_ingame.get())
            cfg["sync_exclude_patterns"] = [
                ln.strip() for ln in
                self.exclude_text.get("1.0", "end").splitlines() if ln.strip()]
            cfg["force_include_patterns"] = [
                ln.strip() for ln in
                self.include_text.get("1.0", "end").splitlines() if ln.strip()]
            self.cfg = cfg
            return cfg

        def on_save_settings(self):
            if hasattr(self, "var_auto_backup_times"):
                bad = invalid_backup_time_tokens(
                    self.var_auto_backup_times.get())
                if bad:
                    self.log("[백업] 잘못된 자동 백업 시각은 버렸습니다: "
                             + ", ".join(bad)
                             + " (HH:MM 형식, 예: 04:00)", "warn")
            save_config(self.collect_settings())
            # 기준이 바뀌었으면 옛 측정 횟수로 바로 울리지 않게 초기화
            self.tps_alert.reset()
            self.log("[설정] 저장했습니다.", "system")
            self.refresh_backup_list()
            self._refresh_backup_next()
            self._refresh_neoforge_label()
            self._update_sparklines()
            _cur_dir = (self.cfg.get("server_dir")
                        or "").strip()
            if getattr(self, "_sp_loaded_dir", None) \
                    != _cur_dir:
                self._sp_loaded = False
                self._load_settings_server_properties()

        def _refresh_neoforge_label(self):
            """설치된 NeoForge 버전을 작업 스레드에서 읽어 라벨에 반영한다.

            서버 폴더가 느린 드라이브/네트워크일 수 있어 UI 스레드에서
            디렉터리를 훑지 않는다.
            """
            if not hasattr(self, "neoforge_var"):
                return
            server_dir = (self.cfg.get("server_dir") or "").strip()

            def _scan():
                try:
                    version = detect_installed_neoforge(server_dir)
                except Exception:
                    version = None

                def _apply(v=version):
                    try:
                        self.neoforge_var.set(
                            v or "감지 안 됨 (서버 폴더 확인)")
                        self._neoforge_version = v or None
                        if getattr(self, "sidebar_ver_label",
                                   None) is not None:
                            self.sidebar_ver_label.configure(
                                text=f"Minecraft {NEOFORGE_MC_VERSION}"
                                     f" · NeoForge {v or '-'}")
                    except Exception:
                        pass

                self._ui_call(_apply)

            threading.Thread(target=_scan, daemon=True).start()

        # ---------- 로그/콘솔 ----------

        def log(self, text, tag="plain", to_file=True):
            if to_file:
                self.log_file.write(text)
            self.log_queue.put((text, tag))

        def _ui_call(self, fn):
            """작업 스레드에서 UI를 건드릴 때 쓰는 유일한 통로.

            Tkinter는 스레드 안전하지 않아 작업 스레드에서 root.after나
            messagebox를 직접 부르면 Windows에서 창이 얼 수 있다.
            """
            self.ui_queue.put(fn)

        def _trim_console_chunk(self):
            """콘솔 앞줄을 한 조각만 지운다(delete 호출을 작게 유지)."""
            if self._console_trim_pending <= 0:
                return
            n = min(self._console_trim_pending,
                    CONSOLE_TRIM_CHUNK_LINES,
                    max(0, self._console_line_count))
            if n <= 0:
                self._console_trim_pending = 0
                return
            self.console.configure(state="normal")
            try:
                self.console.delete("1.0", f"{n + 1}.0")
            finally:
                self.console.configure(state="disabled")
            self._console_line_count = max(0,
                                           self._console_line_count - n)
            self._console_trim_pending = max(0,
                                             self._console_trim_pending - n)

        def _note_console_inserted(self, added_lines):
            added_lines = max(0, added_lines)
            self._console_line_count += added_lines
            if self._console_trim_pending > 0:
                self._console_trim_pending += added_lines
            elif self._console_line_count > CONSOLE_MAX_LINES:
                self._console_trim_pending = (
                    self._console_line_count - CONSOLE_TRIM_TO_LINES)

        def _append_console_batch(self, batch, deadline=None):
            """콘솔 배치를 예산 안에서 잘게 나눠 삽입한다.

            화면에는 줄마다 앞부분만 자르고(원본 로그 파일은 그대로),
            한 번의 insert도 줄/글자 수로 제한한다. 시간 예산이 끝나면
            못 넣은 줄은 순서를 지켜 링버퍼 앞에 되돌려 다음 틱에 넣는다.
            """
            if deadline is None:
                deadline = time.monotonic() + CONSOLE_BUDGET_SEC
            # 밀려 있는 앞줄 정리부터 조금씩 한다. 정리가 끝날 때까지는 새
            # 줄을 넣지 않아 콘솔 줄 수가 CONSOLE_MAX_LINES를 넘지 않는다.
            while (self._console_trim_pending > 0
                   and time.monotonic() < deadline):
                self._trim_console_chunk()
            if self._console_trim_pending > 0:
                if batch:
                    self.log_queue.push_front(batch)
                return
            if not batch:
                return
            chunks = build_console_chunks(batch)
            # 사용자가 위로 스크롤해 과거 로그를 보는 중이면 자동 스크롤하지 않는다
            follow = (self.autoscroll.get()
                      and widget_at_bottom(self.console))
            processed = 0
            inserted = False
            state_open = False
            try:
                for chunk_text, tag, source_count in chunks:
                    if processed > 0 and time.monotonic() >= deadline:
                        break
                    new_lines = chunk_text.count("\n")
                    if (self._console_line_count + new_lines
                            > CONSOLE_MAX_LINES):
                        # 다음 틱에 앞줄부터 정리한 뒤 이 청크를 넣는다.
                        self._console_trim_pending = (
                            self._console_line_count + new_lines
                            - CONSOLE_TRIM_TO_LINES)
                        break
                    if not state_open:
                        self.console.configure(state="normal")
                        state_open = True
                    self.console.insert("end", chunk_text, tag)
                    processed += source_count
                    inserted = True
                    self._note_console_inserted(new_lines)
            finally:
                if state_open:
                    self.console.configure(state="disabled")
            if processed < len(batch):
                self.log_queue.push_front(batch[processed:])
            if inserted and follow:
                self.console.see("end")

        def _drain_console_lines(self):
            """콘솔 대기 링버퍼에서 한 번에 꺼낼 배치를 만든다. """
            batch = self.log_queue.drain(CONSOLE_FLUSH_MAX_LINES)
            dropped = self.log_queue.dropped - self._console_dropped_seen
            self._console_dropped_seen = self.log_queue.dropped
            if dropped > 0:
                # 링버퍼가 꽉 차 오래된 대기 줄을 버렸으면 한 줄로 알린다.
                # 전체 로그는 ConsoleLogFile에 그대로 남아 있다.
                batch.insert(0, (
                    f"… 콘솔 표시가 밀려 오래된 {dropped}줄 생략 "
                    "(전체 로그는 로그 파일에 저장됨)", "system"))
            return batch

        def _poll_queue(self):
            deadline = time.monotonic() + POLL_TOTAL_BUDGET_SEC
            try:
                # 1) 작업 스레드가 요청한 UI 호출 (전체 예산 안에서 소량만)
                ui_deadline = min(deadline,
                                  time.monotonic() + UI_QUEUE_BUDGET_SEC)
                for fn in drain_queue_batch(
                        self.ui_queue, max_items=50,
                        time_budget=max(
                            0.0, ui_deadline - time.monotonic())):
                    try:
                        fn()
                    except Exception:
                        pass
                    if time.monotonic() >= deadline:
                        break
                # 2) 유저 채팅/명령어/접속내역 항목을 예산 안에서 반영
                if time.monotonic() < deadline:
                    self._flush_log_entries(
                        min(deadline,
                            time.monotonic() + LOG_VIEW_BUDGET_SEC))
                # 3) 콘솔은 남은 예산으로 배치 삽입(부족하면 다음 틱에 이어서)
                if time.monotonic() < deadline:
                    self._append_console_batch(self._drain_console_lines(),
                                               deadline)
                # ConsoleLogFile flush는 전용 백그라운드 스레드가 맡는다.
                # UI 스레드에서는 디스크 flush를 기다리지 않는다.
            except Exception:
                pass
            backlog = (not self.log_queue.empty()
                       or not self._pending_log_entries.empty()
                       or not self.ui_queue.empty()
                       or self._console_trim_pending > 0)
            # 다음 예약 간격은 최소 33ms 이상으로 두어 Windows 메시지 루프가
            # 클릭/드래그/페인트 이벤트를 먼저 처리할 틈을 남긴다.
            interval = (CONSOLE_FLUSH_INTERVAL_MS if backlog
                        else CONSOLE_POLL_IDLE_MS)
            interval = max(interval, CONSOLE_MIN_FLUSH_INTERVAL_MS)
            try:
                self.root.after(interval, self._poll_queue)
            except Exception:
                pass   # 창이 닫히는 중

        def _quick(self, cmd):
            if cmd.endswith(" "):
                self.cmd_var.set(cmd)
                self.cmd_entry.focus_set()
            else:
                self.send_command(cmd)

        def _full_log_text(self):
            """복사/저장용 로그 전체. 자동 저장 파일이 있으면 그쪽이
            완전하다(콘솔 위젯은 오래된 줄이 잘리고 숨긴 줄도 빠짐).
            파일이 없으면 콘솔 위젯 내용으로 대체한다."""
            path = getattr(self.log_file, "path", None)
            if path and os.path.isfile(path):
                self.log_file.flush()
                try:
                    with open(path, encoding="utf-8",
                              errors="replace") as fh:
                        return fh.read()
                except OSError:
                    pass
            return self.console.get("1.0", "end-1c")

        def on_copy_log(self):
            text = self._full_log_text()
            if not text.strip():
                self.log("[로그] 복사할 로그가 아직 없습니다.", "warn")
                return
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
            # update()는 대기 중인 모든 이벤트(재진입)를 처리하므로,
            # 클립보드 반영에 필요한 유휴 작업만 처리한다.
            try:
                self.root.update_idletasks()
            except Exception:
                pass
            self.log(f"[로그] 전체 로그 {len(text.splitlines())}줄을 "
                     "클립보드에 복사했습니다.", "system")

        def on_save_log(self):
            from tkinter import filedialog
            path = getattr(self.log_file, "path", None)
            has_file = bool(path and os.path.isfile(path))
            fallback = "" if has_file else self.console.get("1.0","end-1c")
            if not has_file and not fallback.strip():
                self.log("[로그] 저장할 로그가 아직 없습니다.", "warn")
                return
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            dest = filedialog.asksaveasfilename(
                title="로그 저장",
                defaultextension=".txt",
                initialfile=f"console-{stamp}.txt",
                filetypes=[("텍스트 파일", "*.txt"),
                           ("로그 파일", "*.log"),
                           ("모든 파일", "*.*")])
            if not dest:
                return

            def _worker():
                # 파일 flush/읽기/쓰기는 로그가 커도 UI를 막지 않게
                # 작업 스레드에서 한다.
                try:
                    if has_file:
                        self.log_file.flush()
                        with open(path, encoding="utf-8",
                                  errors="replace") as fh:
                            text = fh.read()
                    else:
                        text = fallback
                    with open(dest, "w", encoding="utf-8") as fh:
                        fh.write(text)
                except OSError as exc:
                    self.log(f"[로그] 저장 실패: {exc}", "error")
                    return
                self.log(f"[로그] {dest} 에 저장했습니다.", "system")

            threading.Thread(target=_worker, daemon=True).start()

        def on_open_log_dir(self):
            path = getattr(self.log_file, "path", None)
            log_dir = (os.path.dirname(path) if path
                       else os.path.join(app_dir(), LOG_DIR_NAME))
            try:
                os.makedirs(log_dir, exist_ok=True)
                os.startfile(log_dir)  # Windows
            except Exception:
                self.log(f"[로그] 로그 폴더: {log_dir}", "system")

        def on_clear_console(self):
            """콘솔 화면과 대기 중인 표시용 로그만 비운다.

            아직 화면에 못 그린 대기 줄(RingBuffer)도 함께 비워, 직후
            플러시에서 이전 줄이 다시 나타나지 않게 한다. 실제 저장
            파일(logs/console-*.log)과 서버 상태·다른 탭은 건드리지 않는다.
            """
            self.log_queue.clear()
            self._console_dropped_seen = self.log_queue.dropped
            self.console.configure(state="normal")
            self.console.delete("1.0", "end")
            self.console.configure(state="disabled")
            self._console_line_count = 0
            self._console_trim_pending = 0

        def _hist_move(self, delta):
            if not self.cmd_history:
                return "break"
            if self.cmd_hist_idx is None:
                self.cmd_hist_idx = len(self.cmd_history)
            self.cmd_hist_idx = max(
                0, min(len(self.cmd_history), self.cmd_hist_idx + delta))
            if self.cmd_hist_idx < len(self.cmd_history):
                self.cmd_var.set(self.cmd_history[self.cmd_hist_idx])
            else:
                self.cmd_var.set("")
            return "break"

        def on_send_command(self):
            cmd = self.cmd_var.get().strip()
            if not cmd:
                return
            self.cmd_history.append(cmd)
            self.cmd_hist_idx = None
            self.cmd_var.set("")
            self.send_command(cmd)

        def _admin_chat_hist_move(self, delta):
            if not self.admin_chat_history:
                return "break"
            if self.admin_chat_hist_idx is None:
                self.admin_chat_hist_idx = len(self.admin_chat_history)
            self.admin_chat_hist_idx = max(
                0, min(len(self.admin_chat_history),
                       self.admin_chat_hist_idx + delta))
            if self.admin_chat_hist_idx < len(self.admin_chat_history):
                self.admin_chat_var.set(
                    self.admin_chat_history[self.admin_chat_hist_idx])
            else:
                self.admin_chat_var.set("")
            return "break"

        def on_send_admin_chat(self):
            message = normalize_admin_chat_message(
                self.admin_chat_var.get())
            command = build_admin_chat_command(message)
            if not command:
                return
            # 서버가 꺼져 있으면 입력 내용을 지우지 않아 다시 보낼 수
            # 있게 한다. 성공(전송 큐 등록)했을 때만 탭에 남긴다.
            if not self.send_command(command):
                self.admin_chat_entry.focus_set()
                return
            if (not self.admin_chat_history
                    or self.admin_chat_history[-1] != message):
                self.admin_chat_history.append(message)
            self.admin_chat_hist_idx = None
            self.admin_chat_var.set("")
            self._add_log_entry(admin_chat_entry(message))
            self.admin_chat_entry.focus_set()

        def _write_stdin(self, cmd):
            """서버 stdin 쓰기는 전용 스레드(StdinCommandWriter)가 한다.

            서버가 시작 중이라 stdin을 안 읽으면 파이프가 차서
            UI 스레드의 write/flush가 블록될 수 있다. 여기서는 큐에
            넣기만 하고 바로 돌아간다.
            """
            writer = self.stdin_writer
            if writer is None:
                return False
            try:
                return writer.submit(cmd)
            except Exception:
                return False

        def send_command(self, cmd):
            if not self.proc or self.proc.poll() is not None:
                self.log(f"[명령 무시] 서버가 꺼져 있습니다: {cmd}", "warn")
                return False
            if self._write_stdin(cmd):
                self.log(f"> {cmd}", "system")
                return True
            self.log(f"[명령 실패] 입력 통로가 없습니다: {cmd}", "error")
            return False

        # ---------- 서버 제어 ----------

        def _set_state(self, state):
            self.state = state
            self._apply_state_visual(state)
            running = state in ("starting", "running", "stopping")
            self.start_btn.configure(
                state="disabled" if running else "normal")
            self.stop_btn.configure(
                state="normal" if state in ("starting", "running")
                else "disabled")
            self.restart_btn.configure(
                state="normal" if state == "running" else "disabled")
            self.kill_btn.configure(
                state="normal" if running else "disabled")

        def _own_server_pids(self):
            """앱이 직접 띄운 서버 프로세스 트리 PID (감지 제외용)."""
            pids = []
            proc = self.proc
            if proc is not None and proc.poll() is None:
                pids.append(proc.pid)
                if psutil:
                    try:
                        pids += [c.pid for c in psutil.Process(
                            proc.pid).children(recursive=True)]
                    except Exception:
                        pass
            return pids

        def _guard_orphans(self, action_label, proceed, prompt=True):
            """서버 폴더를 쓰는 고아 자바 프로세스가 있으면 처리 후 진행.

            스캔은 작업 스레드에서 하고, 확인창은 UI 스레드에서 띄운다.
            prompt=False(자동 재시작)면 묻지 않고 중단한다.
            """
            server_dir = (self.cfg.get("server_dir") or "").strip()
            own_running = bool(self.proc and self.proc.poll() is None)
            if not server_dir or not os.path.isdir(server_dir):
                proceed()
                return

            def _scan():
                orphans = find_orphan_server_processes(
                    server_dir, exclude_pids=self._own_server_pids())
                locked = (not own_running
                          and is_session_locked(server_dir))
                if not orphans and not locked:
                    self._ui_call(proceed)
                    return
                if not prompt:
                    pids = ", ".join(str(o["pid"]) for o in orphans)
                    self.log(
                        f"[서버] {action_label} 중단: 서버 폴더를 사용 중인 "
                        f"자바 프로세스가 있습니다 (PID {pids or '확인 불가'}). "
                        "이미 서버가 실행 중인 것 같아요. 작업 관리자에서 "
                        "종료한 뒤 다시 시도하세요.", "error")
                    return

                def _ask():
                    from tkinter import messagebox
                    if orphans:
                        pids = ", ".join(str(o["pid"]) for o in orphans)
                        msg = (f"이미 서버가 실행 중인 것 같아요 "
                               f"(자바 프로세스 PID {pids}).\n"
                               "이전에 프로그램이 강제 종료되면서 서버만 "
                               "남았을 수 있습니다.\n\n"
                               f"그 프로세스를 종료하고 {action_label}을(를) "
                               "계속할까요?\n"
                               "(아니오를 누르면 중단합니다. 월드 저장 없이 "
                               "종료되니, 접속 중인 플레이어가 있으면 "
                               "주의하세요)")
                        if not messagebox.askyesno("서버 중복 실행 감지",
                                                   msg):
                            self.log(f"[서버] {action_label} 취소: 기존 "
                                     "자바 프로세스가 남아 있습니다.",
                                     "warn")
                            return

                        def _kill_then():
                            killed = kill_processes(
                                [o["pid"] for o in orphans])
                            self.log(f"[서버] 기존 자바 프로세스 종료: "
                                     f"{killed}", "system")
                            time.sleep(1)   # 파일 잠금 해제 대기
                            self._ui_call(proceed)

                        threading.Thread(target=_kill_then,
                                         daemon=True).start()
                    else:
                        msg = ("월드 잠금(session.lock)이 걸려 있어 다른 "
                               "서버가 실행 중인 것 같습니다.\n"
                               f"그래도 {action_label}을(를) 계속할까요?")
                        if messagebox.askyesno("서버 중복 실행 감지", msg):
                            proceed()
                        else:
                            self.log(f"[서버] {action_label} 취소: 월드 "
                                     "잠금이 걸려 있습니다.", "warn")

                self._ui_call(_ask)

            threading.Thread(target=_scan, daemon=True).start()

        def on_start(self, auto=False):
            if not auto:
                # 수동 시작: 대기 중인 자동 복구 예약을 먼저 취소하고,
                # 고아 서버가 있으면 묻고 정리한 뒤 시작.
                if self.pending_restart_at is not None:
                    self.pending_restart_at = None
                    self.restart_reason = ""
                    self._hide_restart_banner()
                # 사용자가 직접 개입했으므로 크래시 재시작 이력도 초기화.
                self.crash_restart_history = []
                self.collect_settings()
                self._guard_orphans(
                    "서버 시작", lambda: self.on_start(auto=True))
                return
            if self._start_worker_running:
                return
            self.pending_restart_at = None
            self.restart_reason = ""
            self._hide_restart_banner()
            self._intentional_stop = False
            cfg = self.collect_settings()
            self._start_worker_running = True
            # 설정 저장·server.properties/FTB 파일 수정·프로세스 생성은
            # 디스크/네트워크가 느려도 UI가 멈추지 않게 작업 스레드에서 한다.
            threading.Thread(target=self._start_worker, args=(cfg,),
                             daemon=True).start()

        def _start_failed(self, msg):
            self._start_worker_running = False
            self.proc = None
            from tkinter import messagebox
            messagebox.showerror("서버 시작 실패", msg)

        def _finish_start(self, proc, cfg):
            """작업 스레드가 띄운 프로세스를 UI 상태에 연결한다(UI 스레드)."""
            self._start_worker_running = False
            self.proc = proc
            self.started_at = time.time()
            self.players.clear()
            self._join_times.clear()
            self._refresh_chat_player_list()
            self.tps = None
            self.tps_alert.reset()
            self._hide_restart_banner()
            self._clear_history()
            self._set_state("starting")
            # 이전 프로세스의 라이터가 남아 있으면 정리하고, 새 프로세스
            # 전용 단일 라이터 스레드를 만든다. 명령은 FIFO 순서 그대로
            # write/flush 된다.
            old_writer = self.stdin_writer
            if old_writer is not None:
                old_writer.close()
            self.stdin_writer = StdinCommandWriter(
                proc,
                on_error=lambda e: self.log(f"[명령 실패] {e}", "error"))
            threading.Thread(target=self._reader, daemon=True).start()

        def _start_worker(self, cfg):
            """서버 시작 준비(파일 I/O + 프로세스 생성) - 작업 스레드."""
            proc = None
            try:
                save_config(cfg)
                # server.properties 최적화 값 직접 수정. 바뀐 항목을
                # 전부 로그로 알린다. 실패해도 서버 시작은 막지 않는다.
                try:
                    applied = apply_server_properties_optimization(cfg)
                    if applied:
                        if applied["changes"]:
                            detail = ", ".join(
                                f"{key} {old if old is not None else '없음'}"
                                f" -> {new}"
                                for key, old, new in applied["changes"])
                        else:
                            detail = "변경 없음"
                        self.log(
                            "[최적화] server.properties " + detail
                            + (" (파일 새로 만듦)" if applied["created"]
                               else ""), "system")
                except Exception as e:
                    self.log(f"[최적화] server.properties 수정 실패: {e}",
                             "warn")
                # FTB 청크 월드 설정(serverconfig)이 팩 설정을 덮으므로
                # 시작 직전 팩 값(클레임 18/포스로드 6)으로 맞춘다.
                try:
                    ftb = apply_ftb_world_config_sync(cfg)
                    if ftb:
                        if ftb["changes"]:
                            detail = ", ".join(
                                f"{key} {old if old is not None else '없음'}"
                                f" -> {new}"
                                for key, old, new in ftb["changes"])
                        else:
                            detail = "변경 없음"
                        self.log("[최적화] FTB 청크 월드 설정 " + detail
                                 + (" (파일 새로 만듦)" if ftb["created"]
                                    else ""), "system")
                except Exception as e:
                    self.log(f"[최적화] FTB 청크 월드 설정 수정 실패: {e}",
                             "warn")
                try:
                    cmd, desc = build_launch_command(cfg)
                except ValueError as e:
                    msg = str(e)
                    self._ui_call(lambda m=msg: self._start_failed(m))
                    return
                self.log(f"[서버] 시작합니다 ({desc}): {cmd}", "system")
                # --windowed exe(콘솔 없음)에서 java/cmd를 띄우면 새
                # 검은 콘솔 창이 할당되므로 CREATE_NO_WINDOW로 막는다.
                # bat 방식도 cmd에 적용하면 자식 java까지 창이 안 뜬다.
                # stdin/stdout 파이프 동작에는 영향이 없다.
                creationflags = 0
                if sys.platform == "win32":
                    creationflags = getattr(
                        subprocess, "CREATE_NO_WINDOW", 0)
                # 바이너리로 받아 줄마다 UTF-8/CP949 폴백 디코딩한다.
                # text+utf-8 고정 디코딩은 CP949로 오는 한글을 깨뜨린다.
                # bufsize=-1(기본 버퍼링): bufsize=0(raw FileIO)이면
                # `for raw in proc.stdout`이 바이트마다 read(1) 시스템 콜을
                # 해 대량 로그에서 초당 2만 줄 수준으로 막히고 GIL을 오래
                # 잡아 UI까지 끌었다. 버퍼링하면 청크 단위로 읽어 100배
                # 이상 빠르다. stdin은 쓰기 후 flush()하므로 그대로 동작한다.
                try:
                    proc = subprocess.Popen(
                        cmd, cwd=cfg["server_dir"],
                        stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT, bufsize=-1,
                        env=utf8_java_env(extra_jvm_args=(
                            optimized_jvm_args(cfg, heap_gb_of(cfg)[1])
                            if "run.bat" in desc else None)),
                        shell=isinstance(cmd, str),
                        creationflags=creationflags)
                except Exception as e:
                    msg = f"프로세스 실행 실패: {e}"
                    self._ui_call(lambda m=msg: self._start_failed(m))
                    return
                self._ui_call(lambda p=proc: self._finish_start(p, cfg))
            except Exception as e:
                self.log(f"[서버 시작 실패] {e}", "error")
                msg = f"프로세스 실행 실패: {e}"
                self._ui_call(lambda m=msg: self._start_failed(m))

        def _reader(self):
            proc = self.proc
            try:
                for raw in proc.stdout:
                    line = decode_console_bytes(raw).rstrip("\r\n")
                    self._handle_server_line(line)
            except Exception:
                pass
            code = proc.wait()
            self.log(f"[서버] 프로세스 종료 (exit code {code})", "system")
            self._ui_call(lambda: self._on_process_exit(code))

        def _check_tps_alert(self, tps):
            """TPS 측정값 하나를 저하 알림 상태기계에 넣는다.

            리더 스레드에서 불리므로 벨소리만 UI 큐로 넘기고,
            로그/게임 공지는 스레드 안전한 통로만 쓴다.
            """
            if self.state != "running":
                return
            try:
                threshold = float(
                    self.cfg.get("tps_alert_threshold", 18.0) or 0)
            except (TypeError, ValueError):
                threshold = 18.0
            consecutive = _clamp_int(
                self.cfg.get("tps_alert_consecutive", 3), 3, 1, 20)
            cooldown_sec = _clamp_int(
                self.cfg.get("tps_alert_cooldown_min", 10), 10,
                0, 1440) * 60
            event = self.tps_alert.update(
                tps, time.time(), threshold, consecutive, cooldown_sec)
            if event == "alert":
                self.log(
                    f"[TPS 경고] TPS {tps:.1f} — 기준 {threshold:.1f} "
                    f"미만이 {consecutive}회 연속 측정됐습니다. "
                    "서버 부하를 확인하세요.", "error")
                if self.cfg.get("tps_alert_sound", True):
                    self._ui_call(lambda: self.root.bell())
                if self.cfg.get("tps_alert_ingame", False):
                    self.send_command(
                        f"say [공지] 서버 TPS가 {tps:.1f}로 떨어졌습니다.")
            elif event == "recovered":
                self.log(f"[TPS] TPS {tps:.1f} — 기준 {threshold:.1f} "
                         "이상으로 회복했습니다.", "system")
                if self.cfg.get("tps_alert_ingame", False):
                    self.send_command(
                        f"say [공지] 서버 TPS가 {tps:.1f}로 회복했습니다.")

        def _queue_log_entry(self, entry):
            """리더 스레드 -> UI: 채팅/명령어/접속내역 항목을 링버퍼에 쌓는다.

            항목마다 ui_queue에 클로저를 넣어 UI를 줄마다 깨우지 않고,
            _poll_queue에서 한 배치로 반영하게 한다.
            """
            self._pending_log_entries.put(entry)

        def _handle_server_line(self, line):
            # 파일 로그에는 숨김 줄(TPS 조회 응답)까지 전부 남긴다
            self.log_file.write(line)
            # TPS 자동 조회 응답은 콘솔을 오염시키지 않게 숨김
            # (neoforge tps는 차원별 줄 + 전체 줄이 함께 온다)
            if "TPS" in line or "Mean tick time" in line:
                if is_tps_line(line):
                    tps_info = parse_tps(line)
                    if tps_info:
                        if tps_info[0] is not None:
                            self.tps = tps_info[0]
                            self._check_tps_alert(tps_info[0])
                        if tps_info[1] is not None:
                            self.tick_ms = tps_info[1]
                    if time.time() < self.suppress_tps_until:
                        return
            presence = None
            if "joined the game" in line or "left the game" in line:
                presence = parse_presence_line(line)
            join = presence["name"] if presence and \
                presence["event"] == "join" else None
            leave = presence["name"] if presence and \
                presence["event"] == "leave" else None
            if join:
                self.players.add(join)
                self._join_times[join] = datetime.now()
            if leave:
                self.players.discard(leave)
                joined_at = self._join_times.pop(leave, None)
                if joined_at is not None:
                    presence["duration"] = format_duration(
                        (datetime.now() - joined_at).total_seconds())
            if presence:
                # 접속내역 탭 + 파일에 남긴다 (리더 스레드라 UI는 큐로)
                append_presence_history(presence)
                self._queue_log_entry(presence)
            lst = parse_list(line) if "players online" in line else None
            if lst:
                _cur, mx, names = lst
                self.max_players = mx
                if names or _cur == 0:
                    self.players = set(names)
            if join or leave or lst:
                # 리더 스레드라 UI 갱신은 ui_queue로 넘겨 즉시 반영
                # (1초 틱의 _refresh_monitor도 같은 갱신을 한다)
                self._ui_call(self._refresh_chat_player_list)
            if (self.state == "starting" and "Done (" in line
                    and RE_DONE.search(line)):
                self._ui_call(lambda: self._set_state("running"))
                self.log("[서버] 시작 완료!", "system")
            # 콘솔 색상 태그와 채팅/명령어 항목을 한 번에 판정한다
            tag, entry = analyze_console_line(line)
            self.log(line, tag, to_file=False)
            # 유저 채팅/명령어 탭에도 같은 줄을 따로 모은다.
            # 이 메서드는 리더 스레드라 UI 갱신은 큐로 넘긴다.
            if entry:
                self._queue_log_entry(entry)

        def _on_process_exit(self, code):
            writer = self.stdin_writer
            self.stdin_writer = None
            if writer is not None:
                writer.close()
            was_stopping = (self.state == "stopping"
                            or self._intentional_stop)
            self._intentional_stop = False
            self.proc = None
            self.started_at = None
            self.players.clear()
            self._join_times.clear()
            self._refresh_chat_player_list()
            self.tps = None
            self.tps_alert.reset()
            self._clear_history()
            self._set_state("stopped")
            if was_stopping:
                # [중지]/[강제 종료]/[재시작] 등 사용자가 직접 멈춘 경우
                # 절대 자동 복구하지 않는다.
                return
            if self.pending_restart_at is not None:
                return  # 재시작 예약이 처리 (수동 재시작 포함)
            if not self.cfg.get("auto_restart_crash", True):
                self.log(f"[서버] 비정상 종료(exit code {code}) — 자동 복구가 "
                         "꺼져 있어 다시 시작하지 않습니다.", "warn")
                return
            allowed, history = should_auto_restart(
                self.crash_restart_history, time.time())
            self.crash_restart_history = history
            if not allowed:
                self._hide_restart_banner()
                self.log(
                    f"[서버] {CRASH_RESTART_WINDOW_SEC // 60}분 안에 "
                    f"{CRASH_RESTART_LIMIT}번 자동 재시작했는데 계속 "
                    "종료되어 자동 재시작을 중단합니다. 콘솔의 에러를 "
                    "확인하고 고친 뒤 [서버 시작]을 눌러주세요."
                    + (f" 전체 로그: {self.log_file.path}"
                       if self.log_file.path else ""), "error")
                from tkinter import messagebox
                messagebox.showerror(
                    "자동 재시작 중단",
                    "서버가 반복해서 종료되어 자동 재시작을 "
                    "중단했습니다.\n콘솔 에러를 확인해주세요."
                    + (f"\n전체 로그 파일:\n{self.log_file.path}"
                       if self.log_file.path else ""))
                self._apply_state_visual("stopped")
                return
            self.crash_restart_history.append(time.time())
            try:
                delay = int(self.cfg.get("auto_restart_delay_sec", 10) or 10)
            except (TypeError, ValueError):
                delay = 10
            if delay < 1:
                delay = 1
            self.log(
                f"[서버] 비정상 종료 감지(exit code {code}). {delay}초 뒤 "
                "자동으로 다시 시작합니다. [예약 취소]로 멈출 수 있습니다. "
                f"(연속 {len(self.crash_restart_history)}"
                f"/{CRASH_RESTART_LIMIT}회)", "warn")
            self.pending_restart_at = time.time() + delay
            self.restart_reason = "크래시 자동 재시작"
            self._refresh_restart_countdown(time.time())

        # ---------- 진행률 ----------

        def shutdown(self):
            """창 종료 시 남은 콘솔 로그를 파일에 flush하고 닫는다."""
            try:
                self.log_file.close()
            except Exception:
                pass
            writer = self.stdin_writer
            self.stdin_writer = None
            if writer is not None:
                try:
                    writer.close()
                except Exception:
                    pass

        def _on_window_close(self):
            self.shutdown()
            try:
                self.root.destroy()
            except Exception:
                pass

        def on_stop(self):
            self.pending_restart_at = None
            self._intentional_stop = True
            if self.proc and self.proc.poll() is None:
                self._set_state("stopping")
                self.send_command("stop")
            else:
                self._set_state("stopped")

        def on_kill(self):
            from tkinter import messagebox
            if not messagebox.askyesno(
                    "강제 종료",
                    "서버를 강제 종료하면 월드 데이터가 손상될 수 있습니다.\n"
                    "정말 강제 종료할까요?"):
                return
            self.pending_restart_at = None
            proc = self.proc
            if proc and proc.poll() is None:
                # 종료 감지(_on_process_exit)가 크래시로 오인해
                # 자동 재시작하지 않도록, 죽이기 전에 의도적 종료로
                # 표시하고 상태도 종료 중으로 바꾼다.
                self._intentional_stop = True
                self._set_state("stopping")
                self.log("[서버] 강제 종료합니다. "
                         "자동 재시작하지 않습니다.", "warn")
                # 프로세스 트리 열거/종료는 UI 스레드에서 하지 않는다.
                # CREATE_NO_WINDOW와 무관하게 트리 종료는 그대로 동작한다.
                def _kill():
                    try:
                        if psutil:
                            parent = psutil.Process(proc.pid)
                            for child in parent.children(recursive=True):
                                try:
                                    child.kill()
                                except Exception:
                                    pass
                        proc.kill()
                    except Exception as e:
                        self.log(f"[강제 종료 실패] {e}", "error")

                threading.Thread(target=_kill, daemon=True).start()

        def on_restart(self):
            if self.state != "running":
                return
            self.log("[서버] 재시작합니다.", "system")
            self.pending_restart_at = time.time() + 3
            self.restart_reason = "수동 재시작"
            self._set_state("stopping")
            self.send_command("stop")

        # ---------- 백업 ----------

        def backup_dir(self):
            d = (self.cfg.get("backup_dir") or "").strip()
            if d:
                return d
            return os.path.join(self.cfg.get("server_dir", ""), "backups")

        def refresh_backup_list(self):
            d = self.backup_dir()

            def _scan():
                entries = []
                try:
                    if os.path.isdir(d):
                        files = sorted(
                            (f for f in os.listdir(d)
                             if f.endswith(".zip")),
                            reverse=True)
                        for f in files:
                            size = os.path.getsize(os.path.join(d, f))
                            entries.append(f"{f}  ({human_bytes(size)})")
                except Exception:
                    pass

                def _apply():
                    self.backup_list.delete(0, "end")
                    for entry in entries:
                        self.backup_list.insert("end", entry)

                self._ui_call(_apply)

            threading.Thread(target=_scan, daemon=True).start()

        def open_backup_dir(self):
            d = self.backup_dir()
            os.makedirs(d, exist_ok=True)
            try:
                os.startfile(d)  # Windows
            except Exception:
                self.log(f"[백업] 폴더: {d}", "system")

        def on_backup(self):
            if self.busy:
                self.log("[백업] 다른 작업이 진행 중입니다.", "warn")
                return
            self.collect_settings()
            # 작업 스레드가 busy를 켜기 전 틱이 한 번 더 들어와
            # 백업이 겹쳐 시작되지 않게 여기서 먼저 켠다.
            self.busy = True
            threading.Thread(target=self._backup_worker, daemon=True).start()

        def _backup_worker(self):
            self.busy = True
            try:
                running = self.proc and self.proc.poll() is None
                if running:
                    self.log("[백업] save-off → save-all flush 실행", "system")
                    self.send_command("save-off")
                    self.send_command("save-all flush")
                    time.sleep(3)
                self.log("[백업] 월드 압축 중...", "system")
                self._show_progress(True)
                dest = make_backup(
                    self.cfg["server_dir"],
                    (self.cfg.get("world_dirs") or "world").split(","),
                    self.backup_dir(),
                    progress_cb=lambda d, t: self._set_progress(d, t))
                removed = prune_backups(
                    self.backup_dir(), int(self.cfg.get("backup_keep", 10)))
                self.log(f"[백업] 완료: {os.path.basename(dest)}"
                         f" ({human_bytes(os.path.getsize(dest))})"
                         + (f", 오래된 백업 {len(removed)}개 삭제"
                            if removed else ""), "system")
                self.last_backup_at = time.time()
                self._ui_call(self.refresh_backup_list)
            except Exception as e:
                self.log(f"[백업 실패] {e}", "error")
            finally:
                if self.proc and self.proc.poll() is None:
                    self.send_command("save-on")
                self._show_progress(False)
                self.busy = False

        # ---------- 모드팩 동기화 ----------

        def on_sync(self):
            from tkinter import messagebox
            if self.busy:
                self.log("[동기화] 다른 작업이 진행 중입니다.", "warn")
                return
            if self.state in ("starting", "running"):
                if not messagebox.askyesno(
                        "모드팩 동기화",
                        "서버가 실행 중입니다. 동기화하면 mods가 교체되어\n"
                        "서버가 불안정해질 수 있습니다. 계속할까요?"):
                    return
            self.collect_settings()
            self._guard_orphans(
                "모드팩 동기화",
                lambda: threading.Thread(target=self._sync_worker,
                                         daemon=True).start())

        def _sync_worker(self):
            self.busy = True
            try:
                self._show_progress(True)
                result = sync_pack(
                    self.cfg,
                    log_cb=lambda m: self.log(m, "system"),
                    progress_cb=lambda d, t, _s: self._set_progress(d, t))
                self.cfg["last_pack_version"] = result["version"]
                save_config(self.cfg)
                lines = [f"모드팩 {result['version']} 동기화 완료",
                         f"파일 {result['copied']}개 적용"]
                if result["disabled"]:
                    lines.append("\n비활성화한 클라이언트 모드 "
                                 f"({len(result['disabled'])}개, "
                                 ".jar.disabled로 이름 변경):")
                    lines += [f"· {n} — {r}" for n, r in result["disabled"]]
                if result["ambiguous"]:
                    lines.append("\n판정이 애매해 그대로 둔 모드 "
                                 f"({len(result['ambiguous'])}개):")
                    lines += [f"· {n} — {r}" for n, r in result["ambiguous"]]
                    lines.append("필요하면 설정의 수동 제외 패턴에 추가하세요.")
                from tkinter import messagebox
                self._ui_call(lambda: messagebox.showinfo(
                    "모드팩 동기화 결과", "\n".join(lines)))
            except Exception as e:
                self.log(f"[동기화 실패] {e}", "error")
                from tkinter import messagebox
                self._ui_call(lambda: messagebox.showerror(
                    "모드팩 동기화 실패", str(e)))
            finally:
                self._show_progress(False)
                self.busy = False

        # ---------- KubeJS만 동기화 ----------

        def on_sync_kubejs(self):
            from tkinter import messagebox
            if self.busy:
                self.log("[KubeJS 동기화] 다른 작업이 진행 중입니다.",
                         "warn")
                return
            if self.state in ("starting", "running"):
                if not messagebox.askyesno(
                        "KubeJS만 동기화",
                        "서버가 실행 중입니다. kubejs 폴더만 교체합니다.\n"
                        "스크립트 반영은 재시작 후가 확실합니다. "
                        "계속할까요?"):
                    return
            self.collect_settings()
            self._guard_orphans(
                "KubeJS 동기화",
                lambda: threading.Thread(
                    target=self._sync_kubejs_worker, daemon=True).start())

        def _sync_kubejs_worker(self):
            self.busy = True
            try:
                self._show_progress(True)
                result = sync_kubejs(
                    self.cfg,
                    log_cb=lambda m: self.log(m, "system"),
                    progress_cb=lambda d, t, _s: self._set_progress(d, t))
                lines = [f"KubeJS 동기화 완료 (모드팩 {result['version']})",
                         f"파일 {result['copied']}개 적용",
                         "",
                         "mods/config는 건드리지 않았습니다.",
                         "스크립트 반영은 서버 재시작 후가 확실합니다.",
                         "(server_scripts는 /kubejs reload server로 "
                         "일부 반영될 수 있지만, startup_scripts와 "
                         "client_scripts는 재시작/클라이언트 업데이트가 "
                         "필요합니다.)"]
                from tkinter import messagebox
                self._ui_call(lambda: messagebox.showinfo(
                    "KubeJS 동기화 결과", "\n".join(lines)))
            except Exception as e:
                self.log(f"[KubeJS 동기화 실패] {e}", "error")
                from tkinter import messagebox
                self._ui_call(lambda: messagebox.showerror(
                    "KubeJS 동기화 실패", str(e)))
            finally:
                self._show_progress(False)
                self.busy = False

        # ---------- NeoForge 업데이트 ----------

        def on_neoforge_update(self):
            from tkinter import messagebox
            if self.busy:
                self.log("[NeoForge] 다른 작업이 진행 중입니다.", "warn")
                return
            if self.state in ("starting", "running", "stopping"):
                messagebox.showwarning(
                    "NeoForge 업데이트",
                    "서버가 실행 중입니다. NeoForge를 교체하려면\n"
                    "서버를 먼저 중지하세요.")
                return
            self.collect_settings()
            server_dir = (self.cfg.get("server_dir") or "").strip()
            if not server_dir or not os.path.isdir(server_dir):
                messagebox.showerror(
                    "NeoForge 업데이트",
                    "서버 폴더가 올바르지 않습니다. 설정에서 지정하세요.")
                return
            self._guard_orphans(
                "NeoForge 업데이트",
                lambda: threading.Thread(
                    target=self._neoforge_update_worker,
                    daemon=True).start())

        def _ask_on_ui(self, fn):
            """작업 스레드에서 messagebox를 띄우고 답을 기다린다."""
            answer = {}
            asked = threading.Event()

            def _ask():
                try:
                    answer["value"] = fn()
                finally:
                    asked.set()

            self._ui_call(_ask)
            asked.wait()
            return answer.get("value")

        def _neoforge_update_worker(self):
            from tkinter import messagebox
            self.busy = True
            try:
                server_dir = (self.cfg.get("server_dir") or "").strip()
                installed = detect_installed_neoforge(server_dir)
                self.log("[NeoForge] 버전 확인 중... "
                         f"(설치됨: {installed or '감지 안 됨'})",
                         "system")
                latest = pack_version = None
                try:
                    latest = fetch_latest_neoforge()
                except Exception as e:
                    self.log(f"[NeoForge] 최신 버전 조회 실패: {e}",
                             "warn")
                try:
                    info = fetch_pack_info()
                    pack_version = pack_neoforge_version(info["manifest"])
                except Exception as e:
                    self.log(f"[NeoForge] 모드팩 버전 조회 실패: {e}",
                             "warn")
                self.log(
                    f"[NeoForge] 설치됨 {installed or '-'} · "
                    f"모드팩 {pack_version or '-'} · "
                    f"최신 {latest or '-'} (Minecraft "
                    f"{NEOFORGE_MC_VERSION}용)", "system")
                if latest is None and pack_version is None:
                    raise RuntimeError(
                        "NeoForge 버전을 조회하지 못했습니다. "
                        "인터넷 연결을 확인하세요.")
                if installed and installed == latest and (
                        pack_version in (None, latest)):
                    self._ui_call(lambda: messagebox.showinfo(
                        "NeoForge 업데이트",
                        f"이미 최신 버전입니다 ({installed})."))
                    return
                # 목표 버전 결정: 팩 버전과 최신이 다르면 사용자가 고른다
                if pack_version and latest and pack_version != latest:
                    choice = self._ask_on_ui(lambda: messagebox.askyesnocancel(
                        "NeoForge 업데이트",
                        f"설치된 버전: {installed or '감지 안 됨'}\n"
                        f"모드팩이 쓰는 버전: {pack_version}\n"
                        f"최신 버전: {latest}\n\n"
                        "예 = 모드팩 버전으로 설치 (권장, 클라이언트와 일치)\n"
                        "아니오 = 최신 버전으로 설치\n"
                        "취소 = 중단\n\n"
                        "모드팩 버전과 다르게 설치하면 클라이언트와 "
                        "어긋나 접속이 안 될 수 있습니다."))
                    if choice is None:
                        return
                    target = pack_version if choice else latest
                else:
                    target = pack_version or latest
                    msg = (f"설치된 버전: {installed or '감지 안 됨'}\n"
                           f"설치할 버전: {target}")
                    if pack_version:
                        msg += f"\n모드팩이 쓰는 버전: {pack_version}"
                    if installed and neoforge_version_key(target) < \
                            neoforge_version_key(installed):
                        msg += ("\n\n현재보다 낮은 버전으로 내립니다. "
                                "모드가 요구하는 버전보다 낮으면 서버가 "
                                "안 켜질 수 있습니다.")
                    msg += ("\n\nrun.bat과 user_jvm_args.txt는 백업해 두고, "
                            "user_jvm_args.txt 설정은 그대로 유지합니다."
                            "\n계속할까요?")
                    if not self._ask_on_ui(
                            lambda: messagebox.askyesno(
                                "NeoForge 업데이트", msg)):
                        return
                if target == installed:
                    self._ui_call(lambda: messagebox.showinfo(
                        "NeoForge 업데이트",
                        f"이미 {installed} 버전입니다."))
                    return
                self._show_progress(True)
                result = update_neoforge(
                    self.cfg, target,
                    log_cb=lambda m: self.log(m, "system"),
                    progress_cb=lambda d, t: self._set_progress(d, t))
                self.log(f"[NeoForge] {result['version']} 설치 완료.",
                         "system")
                self._ui_call(self._refresh_neoforge_label)
                lines = [f"NeoForge {result['version']} 설치 완료",
                         "",
                         "서버를 시작해 정상 기동하는지 확인하세요."]
                if pack_version and result["version"] != pack_version:
                    lines += ["",
                              f"주의: 모드팩 버전({pack_version})과 "
                              "다릅니다. 클라이언트와 어긋나 접속이 "
                              "안 될 수 있습니다."]
                self._ui_call(lambda: messagebox.showinfo(
                    "NeoForge 업데이트", "\n".join(lines)))
            except Exception as e:
                self.log(f"[NeoForge 업데이트 실패] {e}", "error")
                self._ui_call(lambda: messagebox.showerror(
                    "NeoForge 업데이트 실패", str(e)))
            finally:
                self._show_progress(False)
                self.busy = False

        # ---------- 자가 업데이트 ----------

        def on_check_update(self):
            if self.busy:
                return
            self.busy = True
            threading.Thread(target=self._update_check_worker,
                             daemon=True).start()

        def _update_check_worker(self):
            try:
                self.log("[업데이트] 최신 릴리스 확인 중...", "system")
                info = check_self_update()
                tag, asset = info["tag"], info["asset"]
                if not info["available"]:
                    self.log(f"[업데이트] 현재 v{APP_VERSION}가 최신입니다 "
                             f"(릴리스 {tag}).", "system")
                    self._ui_call(lambda: self.update_note_var.set(
                        f"최신 버전 v{APP_VERSION} 사용 중"))
                    return
                self._ui_call(lambda t=tag: self.update_note_var.set(
                    f"새 버전 {t} 있음"))
                if not getattr(sys, "frozen", False):
                    self.log(f"[업데이트] 새 버전 {tag}가 있지만 개발 모드라 "
                             "자가 업데이트를 할 수 없습니다. 릴리스에서 "
                             f"{ZIP_ASSET_NAME}을 받아 압축을 풀어 실행하세요.",
                             "warn")
                    return
                from tkinter import messagebox
                if info["convert"]:
                    msg = (f"현재 v{APP_VERSION}가 최신이지만 구형(onefile) "
                           "배포본으로 실행 중입니다.\n"
                           "업데이트 후 'Failed to load Python DLL' 오류가 "
                           "나지 않는 폴더형(onedir) 배포본으로 전환할까요?\n"
                           "(설정 파일 config.json은 그대로 유지됩니다)")
                else:
                    msg = f"새 버전 {tag}가 있습니다. 지금 업데이트할까요?"
                if self.state in ("starting", "running"):
                    msg += ("\n\n서버가 실행 중입니다. 업데이트하면 이 프로그램이"
                            " 재시작되고 서버 콘솔 연결이 끊깁니다.\n"
                            "(서버 프로세스는 계속 실행되지만 제어가 안 됩니다)")
                # messagebox는 UI 스레드에서만 띄우고 답을 기다린다
                answer = {}
                asked = threading.Event()

                def _ask():
                    try:
                        answer["yes"] = messagebox.askyesno("업데이트", msg)
                    finally:
                        asked.set()

                self._ui_call(_ask)
                asked.wait()
                if not answer.get("yes"):
                    return
                self.busy = True
                self._show_progress(True)
                self.log(f"[업데이트] {tag} 다운로드 중...", "system")
                perform_self_update(
                    asset,
                    progress_cb=lambda d, t: self._set_progress(d, t))
                self.log("[업데이트] 교체 스크립트 실행. 프로그램을 종료합니다.",
                         "system")
                self._ui_call(
                    lambda: self.root.after(500, self.root.destroy))
            except Exception as e:
                self.log(f"[업데이트 실패] {e}", "error")
                self._ui_call(lambda: self.update_note_var.set(
                    "업데이트 확인 실패 (로그 참조)"))
            finally:
                self._show_progress(False)
                self.busy = False

        # ---------- 진행률 ----------

        def _show_progress(self, show):
            def _do():
                if show:
                    self.progress.pack(side="bottom", fill="x", padx=24,
                                       pady=(0, 8))
                    self.progress["value"] = 0
                else:
                    self.progress.pack_forget()
            self._ui_call(_do)

        # ---------- 주기 작업 ----------

        def _set_progress(self, done, total):
            if not total:
                return
            now = time.monotonic()
            if now - self._last_progress_at < 0.1 and done < total:
                return  # 청크마다 UI 이벤트를 쌓지 않게 스로틀
            self._last_progress_at = now
            pct = done * 100 / total
            self._ui_call(lambda: self.progress.configure(value=pct))

        # ---------- 주기 작업 ----------

        def _check_auto_backup(self, now):
            """지정 시각 백업과 간격 백업 중 먼저 온 것을 실행한다."""
            now_dt = datetime.fromtimestamp(now)
            times = parse_backup_times(
                self.cfg.get("auto_backup_times", ""))
            # 오래된 실행 기록 정리 (오늘/어제 것만 유지)
            keep_prefixes = {
                now_dt.strftime("%Y-%m-%d"),
                (now_dt - timedelta(days=1)).strftime("%Y-%m-%d")}
            self._backup_times_done = {
                k for k in self._backup_times_done
                if k[:10] in keep_prefixes}
            due = due_backup_times(times, now_dt,
                                   self._backup_times_done)
            if due:
                # 같은 시각을 두 번 하지 않게 먼저 기록한다.
                # 백업이 실패해도 그날 그 시각은 다시 시도하지 않는다
                # (실패 로그가 남고, 간격 백업/수동 백업으로 보완 가능).
                self._backup_times_done.update(due)
                if self._pending_backup_since is None:
                    self._pending_backup_since = now
                    if self.busy:
                        self.log(
                            "[백업] 예약 시각("
                            + ", ".join(k[11:] for k in due)
                            + ")이 됐지만 다른 작업 중이라 끝나면 "
                              "백업합니다.", "system")
            if self._pending_backup_since is not None:
                if now - self._pending_backup_since \
                        > BACKUP_PENDING_EXPIRE_SEC:
                    self._pending_backup_since = None
                    self.log("[백업] 미뤄진 예약 백업이 너무 오래 밀려 "
                             "건너뜁니다.", "warn")
                elif not self.busy:
                    self._pending_backup_since = None
                    self.log("[백업] 예약 백업 시작", "system")
                    self.on_backup()
                    return
                else:
                    return
            try:
                hours = float(self.cfg.get("auto_backup_hours", 0) or 0)
            except (TypeError, ValueError):
                hours = 0
            if hours and not self.busy \
                    and now - self.last_backup_at >= hours * 3600:
                self.log("[백업] 자동 백업 시작", "system")
                self.on_backup()

        def _refresh_backup_next(self):
            """백업 탭의 다음 자동 백업 안내 갱신."""
            if not hasattr(self, "backup_next_var"):
                return
            now = time.time()
            now_dt = datetime.fromtimestamp(now)
            candidates = []
            nxt = next_backup_datetime(
                parse_backup_times(self.cfg.get("auto_backup_times", "")),
                now_dt)
            if nxt is not None:
                candidates.append((nxt.timestamp(),
                                   nxt.strftime("%m-%d %H:%M")
                                   + " (지정 시각)"))
            try:
                hours = float(self.cfg.get("auto_backup_hours", 0) or 0)
            except (TypeError, ValueError):
                hours = 0
            if hours:
                at = self.last_backup_at + hours * 3600
                label = datetime.fromtimestamp(at).strftime(
                    "%m-%d %H:%M") + " (간격)"
                candidates.append((max(at, now), label))
            if self._pending_backup_since is not None:
                text = "다음 자동 백업: 진행 중인 작업이 끝나면 바로"
            elif candidates:
                text = "다음 자동 백업: " + min(candidates)[1]
            else:
                text = ("다음 자동 백업: 없음 "
                        "(시각을 적거나 설정 탭에서 간격을 정하세요)")
            if self.backup_next_var.get() != text:
                self.backup_next_var.set(text)

        def _tick(self):
            now = time.time()
            # 크래시 자동 복구 카운트다운 / 예약 재시작
            if self.pending_restart_at is not None:
                remaining = restart_countdown_seconds(
                    self.pending_restart_at, now)
                if (remaining is not None and remaining > 0
                        and self.proc is None):
                    if self._restart_banner_visible:
                        self._refresh_restart_countdown(now)
                    else:
                        self._set_status_pill(
                            f"RESTART · {remaining}초 후 재시작", WARN,
                            "#2A2113", "#6B4F20", WARN)
                if now >= self.pending_restart_at:
                    if not self.proc or self.proc.poll() is not None:
                        reason = self.restart_reason
                        self.pending_restart_at = None
                        self.restart_reason = ""
                        self._hide_restart_banner()
                        self.log(f"[서버] {reason} 실행", "system")
                        if reason == "크래시 자동 재시작":
                            self._guard_orphans(
                                "자동 재시작",
                                lambda: self.on_start(auto=True),
                                prompt=False)
                        else:
                            self.on_start(auto=True)
                    elif now > self.pending_restart_at + 60:
                        self.pending_restart_at = None
                        self.restart_reason = ""
                        self._hide_restart_banner()
                        self.log("[서버] 종료가 늦어 재시작 예약을 취소했습니다.",
                                 "warn")
                        self._apply_state_visual(self.state)
            # 10분 이상 정상 가동 시 연속 크래시 카운터 초기화
            if self.state == "running" and crash_history_should_reset(
                    self.started_at, now, self.crash_restart_history):
                cleared = len(self.crash_restart_history)
                self.crash_restart_history = []
                self.log(
                    f"[서버] {CRASH_HEALTHY_RESET_SEC // 60}분 이상 정상 "
                    "가동되어 크래시 자동 복구 연속 횟수를 초기화했습니다 "
                    f"(이전 {cleared}회).", "system")
            # TPS 조회
            poll = int(self.cfg.get("tps_poll_sec", 30) or 0)
            if poll and self.state == "running" \
                    and now - self.last_tps_poll >= poll:
                self.last_tps_poll = now
                self.suppress_tps_until = now + 5
                self._write_stdin(TPS_COMMAND)
            # 자동 백업 (지정 시각 + 간격)
            self._check_auto_backup(now)
            # 정기 재시작
            sched = (self.cfg.get("scheduled_restart_time") or "").strip()
            if sched and self.state == "running":
                m = re.match(r"(\d{1,2}):(\d{2})", sched)
                if m:
                    target = datetime.now().replace(
                        hour=int(m.group(1)), minute=int(m.group(2)),
                        second=0, microsecond=0)
                    delta = (target - datetime.now()).total_seconds()
                    today = datetime.now().date()
                    if 0 < delta <= 60 \
                            and self.last_sched_warn_date != today:
                        self.last_sched_warn_date = today
                        self.send_command(
                            "say [공지] 1분 뒤 서버 정기 재시작이 있습니다.")
                    elif -60 < delta <= 0:
                        self.log("[서버] 정기 재시작 실행", "system")
                        self.cfg["scheduled_restart_time"] = sched
                        self.on_restart()
            self._refresh_monitor(now)
            self.root.after(1000, self._tick)

        # ---------- 실시간 추이 (TPS · RAM · 접속자) ----------

        def _monitor_worker(self):
            proc_objs = {}
            while True:
                time.sleep(2)
                if not psutil:
                    continue
                cache = {}
                try:
                    vm = psutil.virtual_memory()
                    cache["sys_ram"] = (vm.used, vm.total, vm.percent)
                except Exception:
                    pass
                proc = self.proc
                if proc is not None and proc.poll() is None:
                    try:
                        parent = proc_objs.get(proc.pid)
                        if parent is None:
                            parent = psutil.Process(proc.pid)
                            proc_objs = {proc.pid: parent}
                        procs = [parent] + parent.children(recursive=True)
                        rss = 0
                        cpu = 0.0
                        for x in procs:
                            try:
                                if not x.is_running():
                                    continue
                                rss += x.memory_info().rss
                                # 같은 Process 객체 재사용이라 interval=None
                                # 이어도 직전 호출 이후 사용률이 나온다
                                cpu += x.cpu_percent(interval=None)
                            except Exception:
                                pass
                        cache["server_ram"] = rss
                        cache["server_cpu"] = cpu
                    except Exception:
                        pass
                self._monitor_cache = cache

        def _refresh_monitor(self, now):
            uptime = fmt_uptime(now - self.started_at) \
                if self.started_at else "-"
            tps_txt = f"{self.tps:.1f}" if self.tps is not None else "-"
            self.info_var.set(
                f"업타임 {uptime} · 플레이어 {len(self.players)}"
                f"{'/' + str(self.max_players) if self.max_players else ''}"
                f" · TPS {tps_txt}"
                + (" · ⚠ TPS 저하" if self.tps_alert.alerting else ""))
            nf = getattr(self, "_neoforge_version", None) or "-"
            sub = (f"{SERVER_HOST}  ·  Minecraft {NEOFORGE_MC_VERSION}  ·  "
                   f"NeoForge {nf}  ·  업타임 {uptime}")
            self._set_var(self.hero_sub_var, sub)
            self._refresh_backup_next()
            # 플레이어 목록(바뀐 경우에만 Listbox를 건드린다)
            names = sorted(self.players)
            if self._monitor_player_shown != names:
                self.player_list.delete(0, "end")
                for n in names:
                    self.player_list.insert("end", n)
                self._monitor_player_shown = list(names)
            # 유저 채팅 탭 오른쪽 접속 중 유저 리스트도 같은 값으로
            self._refresh_chat_player_list()
            # RAM/CPU는 작업 스레드가 수집한 캐시만 읽는다.
            # psutil children(recursive=True)는 전체 프로세스를 열거해
            # UI 스레드에서 매초 부르면 창이 버벅이거나 얼 수 있다.
            lines = [f"상태: {self.state}", f"업타임: {uptime}",
                     f"TPS: {tps_txt}"
                     + (f" (tick {self.tick_ms:.1f}ms)"
                        if self.tick_ms is not None else "")]
            cache = self._monitor_cache
            if cache.get("server_ram") is not None:
                lines.append(f"서버 RAM: {human_bytes(cache['server_ram'])}")
                lines.append(f"서버 CPU: {cache.get('server_cpu', 0):.0f}%")
            if cache.get("sys_ram"):
                used, total, pct = cache["sys_ram"]
                lines.append(f"시스템 RAM: {human_bytes(used)} / "
                             f"{human_bytes(total)} ({pct:.0f}%)")
            try:
                threshold = float(
                    self.cfg.get("tps_alert_threshold", 18.0) or 0)
            except (TypeError, ValueError):
                threshold = 18.0
            if threshold <= 0:
                lines.append("TPS 알림: 끔")
            elif self.tps_alert.alerting:
                lines.append(f"TPS 알림: ⚠ 저하 중 (기준 {threshold:.1f})")
            else:
                lines.append(f"TPS 알림: 정상 (기준 {threshold:.1f})")
            # 크래시 자동 복구 상태 표시
            if self.cfg.get("auto_restart_crash", True):
                try:
                    auto_delay = int(
                        self.cfg.get("auto_restart_delay_sec", 10) or 10)
                except (TypeError, ValueError):
                    auto_delay = 10
                recent = len([t for t in self.crash_restart_history
                              if now - t < CRASH_RESTART_WINDOW_SEC])
                tail = (f", 다음 크래시 {auto_delay}초 후"
                        f" · 최근 {recent}/{CRASH_RESTART_LIMIT}회")
                if self.pending_restart_at is not None:
                    rem = restart_countdown_seconds(
                        self.pending_restart_at, now) or 0
                    lines.append(f"자동 복구: ⏳ {rem}초 후 재시작 예약{tail}")
                else:
                    lines.append(f"자동 복구: 켜짐{tail}")
            else:
                lines.append("자동 복구: 꺼짐")
            if self.cfg.get("last_pack_version"):
                lines.append(f"모드팩 버전: {self.cfg['last_pack_version']}")
            self._set_var(self.monitor_var, "\n".join(lines))
            # CS-A 스탯 카드
            self._update_stat_cards(now, uptime, tps_txt, cache,
                                    threshold)
            # 히스토리 표본 (5초 간격) → 새 표본일 때만 스파크라인 다시 그림
            if self._record_history_sample(now):
                self._update_sparklines()

        def _btn(self, parent, text, command=None, style="Ghost.TButton",
                 icon=None, icon_color=None, icon_size=14, **kw):
            """ttk.Button + (가능하면) 아이콘 이미지(compound=left)."""
            btn = ttk.Button(parent, text=text, command=command,
                             style=style, **kw)
            if icon:
                photo = self._pil_assets.icon(
                    icon, icon_size, icon_color or DIM)
                if photo is not None:
                    try:
                        btn.configure(image=photo, compound="left")
                    except Exception:
                        pass
            return btn

        # ---------- 사이드바 네비게이션 ----------

        def _build_sidebar(self, parent):
            sb = tk.Frame(parent, bg=SIDEBAR, width=212)
            sb.pack(side="left", fill="y")
            sb.pack_propagate(False)
            self.sidebar = sb
            brand = tk.Frame(sb, bg=SIDEBAR)
            brand.pack(fill="x", padx=14, pady=(16, 0))
            logo = self._pil_assets.brand(32)
            if logo is not None:
                tk.Label(brand, image=logo, bg=SIDEBAR, bd=0).pack(
                    side="left")
            else:
                tk.Label(brand, text="RC", bg="#1F6B52", fg="#EAFFF3",
                         font=f_sans(10, True), padx=6, pady=5).pack(
                    side="left")
            bt = tk.Frame(brand, bg=SIDEBAR)
            bt.pack(side="left", padx=(10, 0))
            tk.Label(bt, text="Raks Create Server", bg=SIDEBAR, fg="#EEF4FA",
                     font=f_sans(10, True)).pack(anchor="w")
            tk.Label(bt, text=f"v{APP_VERSION} · {SERVER_HOST}", bg=SIDEBAR,
                     fg=DIM, font=f_mono(8)).pack(anchor="w")
            tk.Label(sb, text="메뉴", bg=SIDEBAR, fg=MUTED,
                     font=f_sans(8, True)).pack(anchor="w", padx=18,
                                                pady=(16, 6))
            nav = [
                ("console", "terminal", "콘솔"),
                ("chat", "message-square", "유저 채팅"),
                ("command", "square-terminal", "유저 명령어"),
                ("presence", "history", "접속내역"),
                ("monitor", "activity", "플레이어 · 모니터링"),
                ("backup", "archive", "백업"),
                ("settings", "settings", "설정"),
            ]
            for key, icon, label in nav:
                row = tk.Frame(sb, bg=SIDEBAR, height=36)
                row.pack(fill="x", padx=10, pady=2)
                row.pack_propagate(False)
                if hasattr(row, "rowconfigure"):
                    row.rowconfigure(0, weight=1)
                if hasattr(row, "columnconfigure"):
                    row.columnconfigure(0, weight=1)
                btn = self._btn(
                    row, label,
                    command=lambda k=key: self._select_page(k),
                    style="Nav.TButton", icon=icon,
                    icon_color="#74879D", icon_size=14)
                btn.grid(row=0, column=0, sticky="nsew")
                bar = tk.Frame(row, bg=ACCENT, width=3, height=18)
                badge = None
                if key in ("chat", "command", "presence"):
                    badge = tk.Label(row, text="", bg="#1A2838",
                                     fg="#9FB3C8", font=f_mono(8, True),
                                     padx=6, pady=0)
                    badge.grid(row=0, column=0, sticky="e", padx=(0, 10))
                self._nav_items[key] = {
                    "row": row, "btn": btn, "bar": bar, "badge": badge,
                    "icon": icon, "label": label, "badge_shown": True}
            # 하단(아래에서부터 쌓는다): 상태 메모 ← 업데이트 확인 ← 서버 주소 카드
            tk.Label(sb, textvariable=self.update_note_var, bg=SIDEBAR,
                     fg="#6E8298", font=f_sans(8), anchor="w").pack(
                side="bottom", fill="x", padx=18, pady=(0, 14))
            self.update_btn = self._btn(
                sb, "업데이트 확인", command=self.on_check_update,
                style="Ghost.TButton", icon="refresh-cw",
                icon_color="#8FA2B8", icon_size=13)
            self.update_btn.pack(side="bottom", fill="x", padx=14,
                                 pady=(0, 10))
            card = tk.Frame(sb, bg="#0F1620", highlightthickness=1,
                            highlightbackground="#1D2A39")
            card.pack(side="bottom", fill="x", padx=14, pady=(0, 4))
            tk.Label(card, text="서버 주소", bg="#0F1620", fg=MUTED,
                     font=f_sans(8, True)).pack(anchor="w", padx=12,
                                                pady=(9, 0))
            tk.Label(card, text=SERVER_HOST, bg="#0F1620", fg="#EAF2FA",
                     font=f_mono(10, True)).pack(anchor="w", padx=12)
            self.sidebar_ver_label = tk.Label(
                card,
                text=f"Minecraft {NEOFORGE_MC_VERSION} · NeoForge -",
                bg="#0F1620", fg=DIM, font=f_sans(7))
            self.sidebar_ver_label.pack(anchor="w", padx=12, pady=(0, 9))

        def _select_page(self, key, select=True):
            page = self._pages.get(key)
            if page is None:
                return
            if select:
                try:
                    if hasattr(self.notebook, "select"):
                        self.notebook.select(page)
                except Exception:
                    pass
            self._nav_active = key
            self._update_nav_active()
            if key == "settings" and not self._sp_loaded:
                self._load_settings_server_properties()
            if key == "monitor":
                self._update_sparklines()

        def _on_notebook_changed(self, _e=None):
            try:
                current = str(self.notebook.select())
            except Exception:
                return
            for key, page in self._pages.items():
                if str(page) == current and key != self._nav_active:
                    self._nav_active = key
                    self._update_nav_active()
                    if key == "settings" and not self._sp_loaded:
                        self._load_settings_server_properties()
                    break

        def _update_nav_active(self):
            active = self._nav_active
            for key, item in self._nav_items.items():
                on = (key == active)
                btn = item["btn"]
                try:
                    btn.configure(
                        style="NavActive.TButton" if on else "Nav.TButton")
                except Exception:
                    pass
                photo = self._pil_assets.icon(
                    item["icon"], 14, ACCENT if on else "#74879D")
                if photo is not None:
                    try:
                        btn.configure(image=photo, compound="left")
                    except Exception:
                        pass
                bar = item["bar"]
                try:
                    if on:
                        if hasattr(bar, "grid"):
                            bar.grid(row=0, column=0, sticky="w")
                    elif hasattr(bar, "grid_forget"):
                        bar.grid_forget()
                except Exception:
                    pass
                badge = item["badge"]
                if badge is not None:
                    try:
                        badge.configure(
                            bg="#1A3A31" if on else "#1A2838",
                            fg=ACCENT_SOFT if on else "#9FB3C8")
                    except Exception:
                        pass

        def _set_nav_badge(self, kind, total):
            item = self._nav_items.get(kind)
            if not item or item.get("badge") is None:
                return
            badge = item["badge"]
            try:
                if total:
                    badge.configure(text=str(total))
                    if not item.get("badge_shown"):
                        badge.grid(row=0, column=0, sticky="e",
                                   padx=(0, 10))
                        item["badge_shown"] = True
                else:
                    badge.configure(text="")
                    if item.get("badge_shown") and hasattr(badge,
                                                           "grid_remove"):
                        badge.grid_remove()
                        item["badge_shown"] = False
            except Exception:
                pass

        # ---------- 히어로(옵시디언 배너) ----------

        def _build_hero(self, parent):
            try:
                self.hero_sub_var.trace_add(
                    "write", lambda *a: self._update_hero_sub())
            except Exception:
                pass
            if self._canvas_cls is not None:
                self.hero_canvas = self._canvas_cls(
                    parent, height=158, bg=BG, highlightthickness=0, bd=0)
                self.hero_canvas.pack(fill="x")
                self.hero_canvas.bind("<Configure>",
                                      self._on_hero_configure)
                self._hero_draw_all()
                return
            self.hero_canvas = None
            hero = tk.Frame(parent, bg=BG, height=158)
            hero.pack(fill="x")
            self._hero_fallback_frame = hero
            self._hero_pill_label = tk.Label(
                hero, textvariable=self.status_var, bg="#11291F",
                fg=ACCENT_SOFT, font=f_sans(9, True), padx=10, pady=3)
            self._hero_pill_label.pack(anchor="w", padx=24, pady=(12, 0))
            tk.Label(hero, text="Raks Create Server", bg=BG, fg="#F4F8FC",
                     font=f_sans(19, True)).pack(anchor="w", padx=24,
                                                 pady=(4, 0))
            tk.Label(hero, textvariable=self.hero_sub_var, bg=BG,
                     fg="#93A5BA", font=f_sans(9)).pack(anchor="w", padx=24)

        def _on_hero_configure(self, event):
            w = int(getattr(event, "width", 0) or 0)
            if w < 40:
                return
            if (abs(w - self._hero_width) < 2
                    and self._hero_photo is not None):
                return
            if self._hero_resize_job is not None:
                try:
                    self.root.after_cancel(self._hero_resize_job)
                except Exception:
                    pass
            try:
                self._hero_resize_job = self.root.after(
                    120, self._hero_apply_resize)
            except Exception:
                self._hero_resize_job = None

        def _hero_apply_resize(self):
            self._hero_resize_job = None
            c = self.hero_canvas
            if c is None:
                return
            try:
                w = int(c.winfo_width() or 0)
            except Exception:
                w = 0
            if w < 40 or abs(w - self._hero_width) < 2:
                return
            self._hero_width = w
            self._hero_draw_all()

        def _hero_draw_all(self):
            c = self.hero_canvas
            if c is None:
                return
            try:
                w = int(c.winfo_width() or 0)
            except Exception:
                w = 0
            if w < 40:
                w = self._hero_width or 1068
            self._hero_width = w
            h = 158
            photo = self._pil_assets.hero_photo(w, h)
            c.delete("heroimg")
            if photo is not None:
                self._hero_photo = photo
                c.create_image(0, 0, anchor="nw", image=photo,
                               tags="heroimg")
            c.delete("herosta")
            c.create_text(24, 74, text="Raks Create Server", anchor="w",
                          fill="#F4F8FC", font=f_sans(20, True),
                          tags="herosta")
            c.create_text(24, 106, text=self.hero_sub_var.get(),
                          anchor="w", fill="#93A5BA", font=f_sans(9),
                          tags=("herosta", "herosub"))
            # 버전 pill (오른쪽 위)
            vtxt = f"v{APP_VERSION}"
            pw = 78
            x2 = w - 24
            x1 = x2 - pw
            _canvas_round_rect(c, x1, 20, x2, 48, 14, fill="#121C27",
                               outline="#2A3C50", width=1, tags="herosta")
            chk = self._pil_assets.icon("circle-check", 13, ACCENT)
            if chk is not None:
                self._hero_chk_photo = chk
                c.create_image(x1 + 10, 34, anchor="w", image=chk,
                               tags="herosta")
                tx = x1 + 28
            else:
                c.create_oval(x1 + 12, 29, x1 + 21, 38, outline=ACCENT,
                              width=1, tags="herosta")
                tx = x1 + 28
            c.create_text(tx, 34, text=vtxt, anchor="w", fill="#C6D3E1",
                          font=f_mono(9, True), tags="herosta")
            c.delete("heroglo")
            c.create_line(0, h - 1, w, h - 1, fill="#1F4C3C",
                          tags="heroglo")
            self._draw_status_pill()

        def _update_hero_sub(self):
            c = self.hero_canvas
            if c is None:
                return
            try:
                c.itemconfigure("herosub", text=self.hero_sub_var.get())
            except Exception:
                pass

        def _draw_status_pill(self):
            c = self.hero_canvas
            if c is None:
                return
            text = self.status_var.get()
            fg, bg, outline, dot = self._pill_style
            c.delete("pill")
            tw = len(text) * 9
            if tkfont is not None:
                try:
                    tw = tkfont.Font(font=f_sans(9, True)).measure(text)
                except Exception:
                    pass
            x1, y1 = 24, 20
            x2, y2 = x1 + 26 + tw + 12, y1 + 28
            _canvas_round_rect(c, x1, y1, x2, y2, 14, fill=bg,
                               outline=outline, width=1, tags="pill")
            c.create_oval(x1 + 11, y1 + 11, x1 + 19, y1 + 19, fill=dot,
                          outline="", tags="pill")
            c.create_oval(x1 + 8, y1 + 8, x1 + 22, y1 + 22,
                          outline=dot, width=1, tags="pill")
            c.create_text(x1 + 26, y1 + 14, text=text, anchor="w", fill=fg,
                          font=f_sans(9, True), tags="pill")

        def _set_status_pill(self, text, fg, bg, outline, dot):
            self.status_var.set(text)
            self._pill_style = (fg, bg, outline, dot)
            if self.hero_canvas is not None:
                self._draw_status_pill()
            elif self._hero_pill_label is not None:
                try:
                    self._hero_pill_label.configure(bg=bg, fg=fg)
                except Exception:
                    pass

        def _apply_state_visual(self, state):
            if (state == "stopped" and self.pending_restart_at is not None
                    and not self._restart_banner_visible):
                remaining = restart_countdown_seconds(
                    self.pending_restart_at, time.time()) or 0
                self._set_status_pill(f"RESTART · {remaining}초 후 재시작",
                                      WARN, "#2A2113", "#6B4F20", WARN)
                return
            spec = {
                "stopped": ("OFFLINE · 꺼짐", DIM, SURF2, BORDER2, MUTED),
                "starting": ("STARTING · 시작 중", WARN, "#2A2113",
                             "#6B4F20", WARN),
                "running": ("ONLINE · 실행 중", ACCENT_SOFT, "#11291F",
                            "#2C6C53", ACCENT),
                "stopping": ("STOPPING · 종료 중", WARN, "#2A2113",
                             "#6B4F20", WARN),
            }
            text, fg, bg, outline, dot = spec.get(state, spec["stopped"])
            self._set_status_pill(text, fg, bg, outline, dot)

        # ---------- 서버 제어 버튼 줄 ----------

        def _build_controls(self, parent):
            btns = tk.Frame(parent, bg=BG)
            btns.pack(fill="x", padx=(24, 22), pady=(8, 0))
            self.control_bar = btns
            self.start_btn = self._btn(
                btns, "▶ 서버 시작", command=self.on_start,
                style="Accent.TButton")
            self.start_btn.pack(side="left", padx=(0, 6))
            self.stop_btn = self._btn(
                btns, "■ 중지", command=self.on_stop,
                style="Primary.TButton", state="disabled")
            self.stop_btn.pack(side="left", padx=(0, 6))
            self.restart_btn = self._btn(
                btns, "↻ 재시작", command=self.on_restart,
                style="Ghost.TButton", state="disabled")
            self.restart_btn.pack(side="left", padx=(0, 6))
            self.kill_btn = self._btn(
                btns, "강제 종료", command=self.on_kill,
                style="Danger.TButton", state="disabled")
            self.kill_btn.pack(side="left", padx=(0, 6))
            # 오른쪽 그룹(왼쪽→오른쪽): 모드팩 동기화(+바로 아래 [지우기])
            #   → KubeJS만 동기화 → 지금 백업 → NeoForge 업데이트
            # (side="right" 는 먼저 pack 한 쪽이 오른쪽 끝으로 간다)
            self.neoforge_btn = self._btn(
                btns, "NeoForge 업데이트",
                command=self.on_neoforge_update, style="Teal.TButton",
                icon="hammer", icon_color="#84D9B6", icon_size=13)
            self.neoforge_btn.pack(side="right", padx=(5, 0))
            self.backup_btn = self._btn(
                btns, "지금 백업", command=self.on_backup,
                style="Teal.TButton", icon="archive",
                icon_color="#84D9B6", icon_size=13)
            self.backup_btn.pack(side="right", padx=(5, 0))
            self.kubejs_btn = self._btn(
                btns, "KubeJS만 동기화", command=self.on_sync_kubejs,
                style="Teal.TButton", icon="braces",
                icon_color="#84D9B6", icon_size=13)
            self.kubejs_btn.pack(side="right", padx=(5, 0))
            sync_col = tk.Frame(btns, bg=BG)
            sync_col.pack(side="right", padx=(5, 0))
            self.sync_btn = self._btn(
                sync_col, "모드팩 동기화", command=self.on_sync,
                style="Teal.TButton", icon="cloud-download",
                icon_color="#84D9B6", icon_size=13)
            self.sync_btn.pack(side="top", fill="x")
            self.clear_console_btn = self._btn(
                sync_col, "지우기", command=self.on_clear_console,
                style="Small.TButton")
            self.clear_console_btn.pack(side="top", anchor="e", pady=(2, 0))

        # ---------- 크래시 자동 복구 배너 ----------

        def _build_restart_banner(self, parent):
            self.restart_banner = tk.Frame(
                parent, bg="#2A2113", highlightthickness=1,
                highlightbackground="#6B4F20")
            tk.Label(self.restart_banner,
                     textvariable=self.restart_banner_var, bg="#2A2113",
                     fg="#F5C77E", font=f_sans(9, True), anchor="w",
                     justify="left").pack(side="left", padx=(12, 8),
                                          pady=6)
            self._restart_cancel_btn = self._btn(
                self.restart_banner, "예약 취소",
                command=self._cancel_pending_restart,
                style="Ghost.TButton")
            self._restart_cancel_btn.pack(side="right", padx=8, pady=4)

        def _show_restart_banner(self):
            if self._restart_banner_visible:
                return
            try:
                self.restart_banner.pack(fill="x", padx=(24, 22),
                                         pady=(8, 0),
                                         before=self._stats_frame)
                self._restart_banner_visible = True
            except Exception:
                pass

        def _hide_restart_banner(self):
            if not self._restart_banner_visible:
                return
            try:
                self.restart_banner.pack_forget()
            except Exception:
                pass
            self._restart_banner_visible = False

        def _refresh_restart_countdown(self, now):
            if self.pending_restart_at is None:
                return
            remaining = restart_countdown_seconds(
                self.pending_restart_at, now) or 0
            self.restart_banner_var.set(
                f"서버가 비정상 종료되었습니다. {remaining}초 후 자동으로 "
                "다시 시작합니다. (연속 "
                f"{len(self.crash_restart_history)}/{CRASH_RESTART_LIMIT}회)")
            self._show_restart_banner()
            self._set_status_pill(f"AUTO-RESTART · {remaining}초 후 재시작",
                                  WARN, "#2A2113", "#6B4F20", WARN)

        def _cancel_pending_restart(self):
            if self.pending_restart_at is None:
                return
            self.pending_restart_at = None
            self.restart_reason = ""
            self._hide_restart_banner()
            self.log("[서버] 자동 재시작 예약을 취소했습니다. "
                     "[▶ 서버 시작]으로 직접 시작할 수 있습니다.", "system")
            self._apply_state_visual(self.state)

        # ---------- 상단 스탯 카드 ----------

        def _build_stats(self, parent):
            row = tk.Frame(parent, bg=BG)
            row.pack(fill="x", padx=(24, 22), pady=(10, 10))
            self._stats_frame = row
            specs = [
                ("tps", "TPS", "gauge", ACCENT, "19.8", "/ 20.0",
                 "측정 대기"),
                ("players", "접속자", "users", SKY, "0", "/ 20명", "온라인"),
                ("uptime", "업타임", "clock", VIOLET, "-", "", "중지됨"),
                ("ram", "서버 RAM", "memory-stick", WARN, "-", "/ 16 GB",
                 "힙 사용률 -"),
                ("cpu", "서버 CPU", "cpu", BLUE, "-", "", "시스템 RAM -"),
            ]
            self._stat_vars = {}
            for i, (key, label, icon, col, val, unit, sub) in enumerate(specs):
                row.columnconfigure(i, weight=1, uniform="stat")
                card = tk.Frame(row, bg=SURF, highlightthickness=1,
                                highlightbackground=BORDER)
                card.grid(row=0, column=i, sticky="nsew",
                          padx=(0 if i == 0 else 5, 0 if i == 4 else 5))
                card.columnconfigure(0, weight=1)
                tk.Label(card, text=label, bg=SURF, fg=DIM,
                         font=f_sans(8, True)).grid(
                    row=0, column=0, sticky="w", padx=(12, 0), pady=(8, 0))
                ic = self._pil_assets.icon(icon, 15, col)
                if ic is not None:
                    tk.Label(card, image=ic, bg=SURF, bd=0).grid(
                        row=0, column=1, sticky="e", padx=(0, 12),
                        pady=(8, 0))
                vf = tk.Frame(card, bg=SURF)
                vf.grid(row=1, column=0, sticky="w", padx=(12, 0))
                val_var = tk.StringVar(value=val)
                unit_var = tk.StringVar(value=unit)
                sub_var = tk.StringVar(value=sub)
                big_face = f_mono if key in ("tps", "uptime") else f_sans
                tk.Label(vf, textvariable=val_var, bg=SURF, fg="#F3F8FD",
                         font=big_face(15, True)).pack(side="left")
                tk.Label(vf, textvariable=unit_var, bg=SURF, fg=MUTED,
                         font=f_sans(8, True)).pack(
                    side="left", anchor="s", padx=(5, 0), pady=(0, 3))
                if key in ("tps", "players", "ram") \
                        and self._canvas_cls is not None:
                    sw = 56 if key != "ram" else 46
                    sh = 18 if key != "ram" else 15
                    sc = self._canvas_cls(card, width=sw, height=sh,
                                          bg=SURF, highlightthickness=0,
                                          bd=0)
                    sc.grid(row=1, column=1, sticky="e", padx=(0, 12),
                            pady=(2, 0))
                    self._spark_canvases[key].append(sc)
                sub_lab = tk.Label(card, textvariable=sub_var, bg=SURF,
                                   fg=MUTED, font=f_sans(7), anchor="w")
                sub_lab.grid(row=2, column=0, columnspan=2, sticky="w",
                             padx=(12, 0), pady=(0, 6))
                self._stat_sub_labels[key] = sub_lab
                if key in ("ram", "cpu") and self._canvas_cls is not None:
                    bar = self._canvas_cls(card, width=10, height=4,
                                           bg=SURF, highlightthickness=0,
                                           bd=0)
                    bar.grid(row=3, column=0, columnspan=2, sticky="ew",
                             padx=(12, 12), pady=(0, 8))
                    self._stat_vars[key + "_bar"] = bar
                self._stat_vars[key] = val_var
                self._stat_vars[key + "_unit"] = unit_var
                self._stat_vars[key + "_sub"] = sub_var
            if hasattr(row, "rowconfigure"):
                row.rowconfigure(0, minsize=76)

        def _build_autoscroll_toggle(self, parent):
            box = tk.Frame(parent, bg="#101823", highlightthickness=1,
                           highlightbackground="#1F2E40")
            box.pack(side="right", padx=(0, 10))
            if self._canvas_cls is not None:
                self._toggle_canvas = self._canvas_cls(
                    box, width=30, height=14, bg="#101823",
                    highlightthickness=0, bd=0)
                self._toggle_canvas.pack(side="left", padx=(8, 5), pady=6)
                self._toggle_canvas.bind(
                    "<Button-1>", lambda e: self._toggle_autoscroll())
                tk.Label(box, text="자동 스크롤", bg="#101823",
                         fg="#AFC0D2", font=f_sans(8, True)).pack(
                    side="left", padx=(0, 8))
                try:
                    self.autoscroll.trace_add(
                        "write",
                        lambda *a: self._draw_autoscroll_toggle())
                except Exception:
                    pass
                self._draw_autoscroll_toggle()
            else:
                self._toggle_canvas = None
                ttk.Checkbutton(box, text="자동 스크롤",
                                variable=self.autoscroll,
                                style="Obsidian.TCheckbutton").pack(
                    side="left", padx=6, pady=2)

        def _toggle_autoscroll(self):
            try:
                self.autoscroll.set(not bool(self.autoscroll.get()))
            except Exception:
                pass

        def _draw_autoscroll_toggle(self):
            c = self._toggle_canvas
            if c is None:
                return
            try:
                on = bool(self.autoscroll.get())
                c.delete("all")
                _canvas_round_rect(c, 0, 0, 30, 14, 7,
                                   fill=ACCENT if on else "#1F2E40",
                                   outline="")
                cx = 22 if on else 8
                c.create_oval(cx - 5, 2, cx + 5, 12,
                              fill="#06251A" if on else "#8194A9",
                              outline="")
            except Exception:
                pass

        def _settings_entry_row(self, b, r, key, label, kind):
            tk.Label(b, text=label, bg=PANEL_BG, fg=TEXT2,
                     font=f_sans(8)).grid(row=r, column=0, sticky="w",
                                          pady=3, padx=(0, 10))
            var = tk.StringVar(value=str(self.cfg.get(key, "")))
            self.vars[key] = var
            ttk.Entry(b, textvariable=var, width=48,
                      style="Obsidian.TEntry").grid(
                row=r, column=1, sticky="ew", pady=3, padx=(0, 6))
            if kind in ("dir", "file"):
                self._btn(b, "찾기",
                          command=lambda k=key, kd=kind: self._browse(k, kd),
                          style="Panel.TButton").grid(row=r, column=2,
                                                      sticky="w")

        def _make_combo(self, parent, var, values, width=12):
            from tkinter import ttk
            Combo = getattr(ttk, "Combobox", None)
            if Combo is not None:
                try:
                    return Combo(parent, textvariable=var, values=values,
                                 width=width, state="readonly")
                except Exception:
                    pass
            return ttk.Entry(parent, textvariable=var, width=width,
                             style="Obsidian.TEntry")

        def _build_server_properties_card(self, b):
            import tkinter as tk
            from tkinter import ttk
            tk.Label(b, textvariable=self._sp_path_var, bg=PANEL_BG,
                     fg=MUTED, font=f_sans(7), anchor="w",
                     justify="left").grid(row=0, column=0, columnspan=4,
                                          sticky="w")
            self._sp_banner_label = tk.Label(
                b, textvariable=self._sp_banner_var, bg=PANEL_BG, fg=WARN,
                font=f_sans(8, True), anchor="w", justify="left",
                wraplength=780)
            self._sp_banner_label.grid(row=1, column=0, columnspan=4,
                                       sticky="w", pady=(2, 6))
            b.columnconfigure(1, weight=1)
            b.columnconfigure(3, weight=1)
            r = 2
            spec = SERVER_PROPERTY_SPEC_BY_KEY["motd"]
            tk.Label(b, text=spec["label"], bg=PANEL_BG, fg=TEXT2,
                     font=f_sans(8)).grid(row=r, column=0, sticky="w",
                                          pady=3)
            v = tk.StringVar(value=spec["default"])
            self._sp_vars["motd"] = v
            ttk.Entry(b, textvariable=v, style="Obsidian.TEntry").grid(
                row=r, column=1, columnspan=3, sticky="ew", pady=3,
                padx=(6, 0))
            r += 1
            others = [s for s in SERVER_PROPERTY_SPECS
                      if s["kind"] != "bool" and s["key"] != "motd"]
            half = (len(others) + 1) // 2
            for i in range(half):
                for pair in range(2):
                    idx = i + pair * half
                    if idx >= len(others):
                        continue
                    sp = others[idx]
                    lc, wc = (0, 1) if pair == 0 else (2, 3)
                    tk.Label(b, text=sp["label"], bg=PANEL_BG, fg=TEXT2,
                             font=f_sans(8)).grid(
                        row=r, column=lc, sticky="w", pady=3,
                        padx=(0 if lc == 0 else 14, 0))
                    var = tk.StringVar(value=sp["default"])
                    self._sp_vars[sp["key"]] = var
                    if sp["kind"] == "choice":
                        self._make_combo(b, var, sp["choices"], 12).grid(
                            row=r, column=wc, sticky="w", pady=3,
                            padx=(6, 0))
                    else:
                        ttk.Entry(b, textvariable=var, width=12,
                                  style="Obsidian.TEntry").grid(
                            row=r, column=wc, sticky="ew", pady=3,
                            padx=(6, 0))
                r += 1
            bools = [s for s in SERVER_PROPERTY_SPECS if s["kind"] == "bool"]
            br = r
            for i, sp in enumerate(bools):
                bv = tk.BooleanVar(value=(sp["default"] == "true"))
                self._sp_bool_vars[sp["key"]] = bv
                ttk.Checkbutton(b, text=sp["label"], variable=bv,
                                style="Panel.TCheckbutton").grid(
                    row=br + i // 2, column=(i % 2) * 2, columnspan=2,
                    sticky="w", pady=2)
            r = br + (len(bools) + 1) // 2
            btn_row = tk.Frame(b, bg=PANEL_BG)
            btn_row.grid(row=r, column=0, columnspan=4, sticky="w",
                         pady=(8, 0))
            self._btn(btn_row, "파일에서 새로 불러오기",
                      command=self._load_settings_server_properties,
                      style="Panel.TButton", icon="refresh-cw",
                      icon_color="#8FA2B8", icon_size=12).pack(side="left")
            self._btn(btn_row, "server.properties 저장",
                      command=self.on_save_server_properties,
                      style="PanelAccent.TButton").pack(side="left",
                                                        padx=8)
            self._sp_path_var.set(
                "서버 폴더를 지정하면 server.properties를 불러옵니다.")

        def _ram_max_bytes(self):
            try:
                gb = float(self.cfg.get("ram_max_gb", 0) or 0)
            except (TypeError, ValueError):
                gb = 0.0
            return gb * (1024 ** 3) if gb > 0 else None

        def _tps_threshold(self):
            try:
                t = float(self.cfg.get("tps_alert_threshold", 18.0) or 0)
            except (TypeError, ValueError):
                t = 18.0
            return t if t > 0 else None

        def _record_history_sample(self, now):
            """HISTORY_SAMPLE_INTERVAL_SEC 간격으로 표본을 링버퍼에 쌓는다."""
            if self.state != "running":
                return False
            if (self._hist_last_sample is not None
                    and now - self._hist_last_sample
                    < HISTORY_SAMPLE_INTERVAL_SEC):
                return False
            self._hist_last_sample = now
            if self.tps is not None:
                self._hist_tps.append(self.tps)
            cache = self._monitor_cache or {}
            if cache.get("server_ram") is not None:
                self._hist_ram.append(cache["server_ram"])
            self._hist_players.append(len(self.players))
            return True

        def _clear_history(self):
            self._hist_tps.clear()
            self._hist_ram.clear()
            self._hist_players.clear()
            self._hist_last_sample = None
            self._update_sparklines()

        def _draw_sparkline(self, canvas, values, color, threshold=None,
                            vmin=0.0, vmax=1.0):
            if canvas is None:
                return
            try:
                canvas.delete("all")
                w = int(canvas.winfo_width() or 0)
                h = int(canvas.winfo_height() or 0)
                if w < 4:
                    w = int(canvas.cget("width") or 0)
                if h < 4:
                    h = int(canvas.cget("height") or 0)
                if w < 4 or h < 4:
                    return
                canvas.create_line(1, h - 1, w - 1, h - 1, fill="#1B2836")
                if threshold is not None and vmin <= threshold <= vmax:
                    ty = value_to_y(threshold, h, vmin, vmax)
                    canvas.create_line(1, ty, w - 1, ty,
                                       fill="#6B4F20", dash=(2, 2))
                pts = sparkline_points(values, w, h, vmin, vmax)
                if len(pts) >= 2:
                    flat = []
                    for x, y in pts:
                        flat.extend([x, y])
                    canvas.create_line(*flat, fill=color, width=1.6)
                    x, y = pts[-1]
                    canvas.create_oval(x - 2, y - 2, x + 2, y + 2,
                                       fill=color, outline="")
                elif len(pts) == 1:
                    x, y = pts[0]
                    canvas.create_oval(x - 2, y - 2, x + 2, y + 2,
                                       fill=color, outline="")
            except Exception:
                pass

        def _update_sparklines(self):
            tps_vals = self._hist_tps.values()
            lo, hi, thr = tps_sparkline_axis(tps_vals, self._tps_threshold())
            for cv in self._spark_canvases.get("tps", []):
                self._draw_sparkline(cv, tps_vals, ACCENT, thr, lo, hi)
            for cv in self._spark_big_canvases.get("tps", []):
                self._draw_sparkline(cv, tps_vals, ACCENT, thr, lo, hi)
            ram_vals = self._hist_ram.values()
            lo, hi, warn = ram_sparkline_axis(ram_vals,
                                              self._ram_max_bytes())
            for cv in self._spark_canvases.get("ram", []):
                self._draw_sparkline(cv, ram_vals, WARN, warn, lo, hi)
            for cv in self._spark_big_canvases.get("ram", []):
                self._draw_sparkline(cv, ram_vals, WARN, warn, lo, hi)
            pl_vals = self._hist_players.values()
            mx = self.max_players or _clamp_int(
                self.cfg.get("max_players"), OPTIMAL_MAX_PLAYERS, 1, 100)
            lo, hi, cap = players_sparkline_axis(pl_vals, mx)
            for cv in self._spark_canvases.get("players", []):
                self._draw_sparkline(cv, pl_vals, SKY, cap, lo, hi)
            for cv in self._spark_big_canvases.get("players", []):
                self._draw_sparkline(cv, pl_vals, SKY, cap, lo, hi)
            # 모니터링 탭 큰 그래프 라벨
            labs = self._hist_labels
            if labs:
                last = f"{tps_vals[-1]:.1f}" if tps_vals else "-"
                self._set_var(labs.get("tps"),
                              f"TPS · 현재 {last} · 기준 "
                              f"{'-' if thr is None else f'{thr:.1f}'} · "
                              f"{len(tps_vals)}/{HISTORY_MAX_POINTS}")
                last = human_bytes(ram_vals[-1]) if ram_vals else "-"
                self._set_var(labs.get("ram"),
                              f"서버 RAM · 현재 {last} · 경고선 힙 90% · "
                              f"{len(ram_vals)}/{HISTORY_MAX_POINTS}")
                last = f"{int(pl_vals[-1])}" if pl_vals else "-"
                self._set_var(labs.get("players"),
                              f"접속자 · 현재 {last} · 정원 "
                              f"{mx if mx else '-'} · "
                              f"{len(pl_vals)}/{HISTORY_MAX_POINTS}")

        def _set_var(self, var, value):
            if var is None:
                return
            try:
                if var.get() != value:
                    var.set(value)
            except Exception:
                pass

        def _stat_set(self, key, value):
            self._set_var(self._stat_vars.get(key), str(value))

        def _stat_sub_color(self, key, color):
            if self._stat_sub_colors.get(key) == color:
                return
            self._stat_sub_colors[key] = color
            lab = self._stat_sub_labels.get(key)
            if lab is not None:
                try:
                    lab.configure(fg=color)
                except Exception:
                    pass

        def _draw_stat_bar(self, key, frac):
            bar = self._stat_vars.get(key + "_bar")
            if bar is None:
                return
            try:
                frac = max(0.0, min(1.0, float(frac)))
                w = int(bar.winfo_width() or 0)
                h = int(bar.winfo_height() or 0) or 4
                if w < 4:
                    return
                bar.delete("all")
                bar.create_rectangle(0, 0, w, h, fill="#1B2836",
                                     outline="")
                if frac > 0:
                    col = BLUE if key == "cpu" else WARN
                    if key == "ram" and frac >= 0.9:
                        col = ERR
                    bar.create_rectangle(0, 0, max(3, int(w * frac)), h,
                                         fill=col, outline="")
            except Exception:
                pass

        def _update_stat_cards(self, now, uptime, tps_txt, cache, threshold):
            # TPS
            self._stat_set("tps", tps_txt)
            if self.tps is not None:
                if self.tps_alert.alerting:
                    self._stat_set("tps_sub",
                                   f"⚠ 기준 {threshold:.1f} 미만")
                    self._stat_sub_color("tps_sub", WARN)
                else:
                    sub = (f"tick {self.tick_ms:.1f} ms"
                           if self.tick_ms is not None else "측정 중")
                    self._stat_set("tps_sub", sub)
                    self._stat_sub_color("tps_sub", MUTED)
            else:
                self._stat_set("tps_sub", "측정 대기")
                self._stat_sub_color("tps_sub", MUTED)
            # 접속자
            mx = self.max_players or _clamp_int(
                self.cfg.get("max_players"), OPTIMAL_MAX_PLAYERS, 1, 100)
            self._stat_set("players", len(self.players))
            self._stat_set("players_unit", f"/ {mx}명")
            online = self.state in ("starting", "running", "stopping")
            self._stat_set("players_sub", "온라인" if online else "서버 꺼짐")
            self._stat_sub_color("players_sub", ACCENT if online else MUTED)
            # 업타임
            self._stat_set("uptime", uptime)
            if self.started_at:
                self._stat_set(
                    "uptime_sub", "시작 " + datetime.fromtimestamp(
                        self.started_at).strftime("%H:%M:%S"))
            else:
                self._stat_set("uptime_sub", "중지됨")
            # 서버 RAM
            ram_bytes = cache.get("server_ram")
            rmax_b = self._ram_max_bytes()
            if ram_bytes is not None:
                self._stat_set("ram", human_bytes(ram_bytes))
                if rmax_b:
                    self._stat_set("ram_unit",
                                   f"/ {rmax_b / (1024 ** 3):.0f} GB")
                    frac = ram_bytes / rmax_b
                    self._stat_set("ram_sub", f"힙 사용률 {frac * 100:.0f}%")
                    self._stat_sub_color("ram_sub",
                                         WARN if frac >= 0.9 else MUTED)
                    self._draw_stat_bar("ram", frac)
                else:
                    self._stat_set("ram_unit", "")
                    self._stat_set("ram_sub", "최대 RAM 미설정")
                    self._draw_stat_bar("ram", 0)
            else:
                self._stat_set("ram", "-")
                self._stat_set("ram_sub", "대기 중")
                self._draw_stat_bar("ram", 0)
            # 서버 CPU
            if cache.get("server_cpu") is not None:
                cpu = cache.get("server_cpu", 0)
                self._stat_set("cpu", f"{cpu:.0f}%")
                self._draw_stat_bar("cpu", cpu / 100.0)
            else:
                self._stat_set("cpu", "-")
                self._draw_stat_bar("cpu", 0)
            if cache.get("sys_ram"):
                _used, _total, pct = cache["sys_ram"]
                self._stat_set("cpu_sub", f"시스템 RAM {pct:.0f}%")
            else:
                self._stat_set("cpu_sub", "시스템 RAM -")

        def on_open_crash_report(self):
            """최신 crash-reports/*.txt 를 작업 스레드에서 찾아 팝업으로 연다."""
            server_dir = (self.cfg.get("server_dir") or "").strip()
            if not server_dir or not os.path.isdir(server_dir):
                self.log("[크래시 리포트] 서버 폴더가 지정되지 않았습니다.",
                         "warn")
                messagebox.showinfo(
                    "크래시 리포트",
                    "서버 폴더가 지정되지 않았습니다.\n"
                    "설정 탭에서 서버 폴더를 먼저 지정하세요.")
                return

            def _worker():
                try:
                    item = find_latest_crash_report(server_dir)
                    if not item:
                        self._ui_call(
                            lambda d=server_dir: self._no_crash_report_notice(d))
                        return
                    data = read_crash_report(item["path"])
                except Exception as e:
                    msg = str(e)
                    self._ui_call(
                        lambda m=msg: self._crash_report_error(m))
                    return
                self._ui_call(lambda d=data: self._open_crash_report_window(d))

            threading.Thread(target=_worker, daemon=True).start()

        def _no_crash_report_notice(self, server_dir):
            d = crash_reports_dir(server_dir)
            self.log(f"[크래시 리포트] crash-reports 폴더에 리포트(*.txt)가 "
                     f"없습니다: {d}", "warn")
            messagebox.showinfo(
                "크래시 리포트",
                "crash-reports 폴더에 크래시 리포트(*.txt)가 없습니다.\n"
                + d)

        def _crash_report_error(self, msg):
            self.log(f"[크래시 리포트] 읽기 실패: {msg}", "error")
            messagebox.showerror("크래시 리포트", f"리포트를 읽지 못했습니다.\n{msg}")

        def _open_crash_report_window(self, data):
            if getattr(tk, "Toplevel", None) is None:
                # Tk Toplevel 이 없는 환경: 요약만 로그로 남긴다.
                summary = crash_report_summary(data.get("text", ""))
                self.log(f"[크래시 리포트] {data.get('name')} "
                         f"({human_bytes(data.get('size', 0))}) — "
                         + (summary or "원인 줄 없음"), "warn")
                return
            popup = self._crash_popup
            if popup is not None:
                try:
                    if not popup["win"].winfo_exists():
                        popup = None
                except Exception:
                    popup = None
            if popup is None:
                top = tk.Toplevel(self.root)
                top.title("크래시 리포트")
                top.geometry("920x660")
                top.minsize(680, 440)
                top.configure(bg=BG)
                try:
                    top.protocol("WM_DELETE_WINDOW",
                                 lambda: self._close_crash_popup())
                except Exception:
                    pass
                head = tk.Frame(top, bg=PANEL_BG, highlightthickness=1,
                                highlightbackground=BORDER)
                head.pack(fill="x", padx=12, pady=(12, 8))
                right = tk.Frame(head, bg=PANEL_BG)
                right.pack(side="right", padx=10, pady=8)
                self._btn(right, "원문 복사",
                          command=self._copy_crash_report_text,
                          style="PanelAccent.TButton", icon="copy",
                          icon_color="#041710", icon_size=12).pack(
                    side="left")
                self._btn(right, "파일 목록 선택",
                          command=self._choose_crash_report_file,
                          style="Panel.TButton", icon="history",
                          icon_color="#8FA2B8", icon_size=12).pack(
                    side="left", padx=6)
                self._btn(right, "폴더 열기",
                          command=self._open_crash_report_dir,
                          style="Panel.TButton", icon="folder-open",
                          icon_color="#8FA2B8", icon_size=12).pack(
                    side="left")
                left = tk.Frame(head, bg=PANEL_BG)
                left.pack(side="left", fill="x", expand=True, padx=10,
                          pady=8)
                ic = self._pil_assets.icon("triangle-alert", 18, ERR)
                if ic is not None:
                    tk.Label(left, image=ic, bg=PANEL_BG, bd=0).pack(
                        side="left", padx=(0, 8), anchor="n")
                info = tk.Frame(left, bg=PANEL_BG)
                info.pack(side="left", fill="x", expand=True)
                title_var = tk.StringVar(value="")
                meta_var = tk.StringVar(value="")
                summary_var = tk.StringVar(value="")
                tk.Label(info, textvariable=title_var, bg=PANEL_BG,
                         fg=TEXT, font=f_sans(10, True), anchor="w").pack(
                    anchor="w")
                tk.Label(info, textvariable=meta_var, bg=PANEL_BG,
                         fg=DIM, font=f_sans(8), anchor="w").pack(
                    anchor="w")
                tk.Label(info, textvariable=summary_var, bg=PANEL_BG,
                         fg=VIOLET, font=f_sans(8, True), anchor="w",
                         justify="left", wraplength=560).pack(anchor="w",
                                                              pady=(2, 0))
                wrap = tk.Frame(top, bg=LOG_BG, highlightthickness=1,
                                highlightbackground="#17222F")
                wrap.pack(fill="both", expand=True, padx=12)
                text = scrolledtext.ScrolledText(
                    wrap, bg=LOG_BG, fg=TEXT2, insertbackground=TEXT,
                    font=f_sans(9), wrap="word", state="disabled",
                    relief="flat", borderwidth=0, highlightthickness=0,
                    padx=10, pady=8)
                text.pack(fill="both", expand=True)
                vbar = getattr(text, "vbar", None)
                if vbar is not None:
                    try:
                        vbar.configure(bg=PANEL_BG, troughcolor=LOG_BG,
                                       activebackground=BORDER2,
                                       borderwidth=0, highlightthickness=0,
                                       width=10)
                    except Exception:
                        pass
                text.tag_configure("body", foreground=TEXT2)
                text.tag_configure("crash_head", foreground=ACCENT,
                                   font=f_sans(9, True))
                text.tag_configure("crash_desc", foreground=VIOLET,
                                   font=f_sans(9, True))
                text.tag_configure("crash_section", foreground=DIM,
                                   font=f_sans(9, True))
                text.tag_configure("crash_cause", foreground=WARN,
                                   font=f_sans(9, True))
                text.tag_configure("crash_error", foreground=ERR,
                                   font=f_sans(9, True))
                text.tag_configure("crash_at", foreground=SKY,
                                   font=f_sans(9))
                status_var = tk.StringVar(value="")
                tk.Label(top, textvariable=status_var, bg=BG, fg=DIM,
                         font=f_sans(8), anchor="w").pack(
                    fill="x", padx=14, pady=(6, 10))
                self._crash_popup = {
                    "win": top, "title_var": title_var,
                    "meta_var": meta_var, "summary_var": summary_var,
                    "text": text, "status_var": status_var,
                    "full_text": "", "path": "", "name": "",
                    "size": 0, "mtime": 0, "truncated": False}
            self._fill_crash_popup(data)

        def _fill_crash_popup(self, data):
            popup = self._crash_popup
            if popup is None:
                return
            popup["full_text"] = data.get("text", "") or ""
            popup["path"] = data.get("path", "") or ""
            popup["name"] = data.get("name", "") or ""
            popup["size"] = data.get("size", 0) or 0
            popup["mtime"] = data.get("mtime", 0) or 0
            popup["truncated"] = bool(data.get("truncated"))
            try:
                popup["win"].title("크래시 리포트 — " + popup["name"])
            except Exception:
                pass
            mt = (datetime.fromtimestamp(popup["mtime"]).strftime(
                "%Y-%m-%d %H:%M:%S") if popup["mtime"] else "-")
            try:
                popup["title_var"].set(popup["name"])
                popup["meta_var"].set(
                    f"수정 {mt} · {human_bytes(popup['size'])}"
                    + (" · 앞부분만 읽음" if popup["truncated"] else ""))
                summary = crash_report_summary(popup["full_text"])
                popup["summary_var"].set(
                    "원인: " + summary if summary
                    else "원인 핵심 줄을 찾지 못했습니다. 아래에서 직접 "
                         "확인하세요.")
            except Exception:
                pass
            lines, trunc_show = crash_report_display_lines(
                popup["full_text"])
            err_count = cause_count = 0
            text = popup["text"]
            try:
                text.configure(state="normal")
                text.delete("1.0", "end")
                buf = []
                cur_tag = None

                def _flush():
                    if buf:
                        text.insert("end", "\n".join(buf) + "\n",
                                    cur_tag or "body")
                        del buf[:]

                for ln in lines:
                    tag = classify_crash_line(ln) or "body"
                    if tag != cur_tag and buf:
                        _flush()
                    cur_tag = tag
                    buf.append(ln)
                    if tag == "crash_error":
                        err_count += 1
                    elif tag == "crash_cause":
                        cause_count += 1
                _flush()
                text.configure(state="disabled")
                text.see("1.0")
            except Exception:
                pass
            status = ("[원문 복사]는 원본 전체 · [파일 목록 선택]으로 다른 "
                      "리포트 보기")
            if trunc_show:
                status += f" · 화면에는 앞 {len(lines)}줄만 표시"
            if err_count or cause_count:
                status += f" · 강조: 예외/오류 {err_count}줄, Caused by {cause_count}줄"
            try:
                popup["status_var"].set(status)
            except Exception:
                pass

        def _close_crash_popup(self):
            popup = self._crash_popup
            self._crash_popup = None
            if popup is not None:
                try:
                    popup["win"].destroy()
                except Exception:
                    pass

        def _copy_crash_report_text(self):
            popup = self._crash_popup
            if popup is None:
                return
            text = popup.get("full_text") or ""
            if not text.strip():
                return
            try:
                self.root.clipboard_clear()
                self.root.clipboard_append(text)
                self.root.update_idletasks()
            except Exception:
                pass
            n = text.count("\n") + 1
            try:
                popup["status_var"].set(
                    f"원문 {n}줄 전체를 클립보드에 복사했습니다.")
            except Exception:
                pass
            self.log(f"[크래시 리포트] 원문 {n}줄을 클립보드에 복사했습니다.",
                     "system")

        def _choose_crash_report_file(self):
            server_dir = (self.cfg.get("server_dir") or "").strip()
            if not server_dir or not os.path.isdir(server_dir):
                return

            def _worker():
                try:
                    items = list_crash_reports(server_dir, limit=30)
                except Exception:
                    items = []
                self._ui_call(lambda it=items: self._show_crash_file_menu(it))

            threading.Thread(target=_worker, daemon=True).start()

        def _show_crash_file_menu(self, items):
            popup = self._crash_popup
            if not items:
                if popup is not None:
                    try:
                        popup["status_var"].set(
                            "crash-reports 폴더에 리포트(*.txt)가 없습니다.")
                    except Exception:
                        pass
                return
            Menu = getattr(tk, "Menu", None)
            if Menu is None:
                messagebox.showinfo(
                    "크래시 리포트 파일",
                    "\n".join(it["name"] for it in items))
                return
            parent = popup["win"] if popup is not None else self.root
            menu = Menu(parent, tearoff=0, bg="#111823", fg=TEXT,
                        activebackground="#1F4C3C", activeforeground="#EAF2FA")
            for it in items:
                mt = datetime.fromtimestamp(it["mtime"]).strftime(
                    "%m-%d %H:%M")
                label = (f"{it['name']}  ({mt}, "
                         f"{human_bytes(it['size'])})")
                menu.add_command(
                    label=label,
                    command=lambda p=it["path"]: self._load_crash_report_file(p))
            self._crash_file_menu = menu
            x, y = 240, 220
            if popup is not None:
                try:
                    x = int(popup["win"].winfo_rootx()) + 380
                    y = int(popup["win"].winfo_rooty()) + 96
                except Exception:
                    pass
            try:
                menu.tk_popup(x, y)
            finally:
                try:
                    menu.grab_release()
                except Exception:
                    pass

        def _load_crash_report_file(self, path):
            def _worker():
                try:
                    data = read_crash_report(path)
                except Exception as e:
                    msg = str(e)
                    self._ui_call(lambda m=msg: self._crash_report_error(m))
                    return
                self._ui_call(lambda d=data: self._fill_crash_popup(d))

            threading.Thread(target=_worker, daemon=True).start()

        def _open_crash_report_dir(self):
            popup = self._crash_popup
            if popup is None or not popup.get("path"):
                return
            d = os.path.dirname(popup["path"])
            try:
                if os.path.isdir(d):
                    os.startfile(d)   # Windows
                else:
                    raise OSError("폴더 없음")
            except Exception:
                self.log(f"[크래시 리포트] 폴더: {d}", "system")
                try:
                    popup["status_var"].set(f"폴더: {d}")
                except Exception:
                    pass

        # ---------- 접속 유저 원클릭 관리 ----------

        def _bind_player_list_menu(self, lst):
            try:
                lst.bind("<Button-3>",
                         lambda e, w=lst: self._on_player_list_right_click(e, w))
                lst.bind("<Double-Button-1>",
                         lambda e, w=lst: self._on_player_list_double_click(e, w))
            except Exception:
                pass

        def _player_name_at_event(self, event, lst, select=True):
            try:
                idx = lst.nearest(event.y)
                name = lst.get(idx)
            except Exception:
                return None
            if not name or name == "접속 중인 유저 없음":
                return None
            if sanitize_player_name(name) is None:
                return None
            if select:
                try:
                    lst.selection_clear(0, "end")
                    lst.selection_set(idx)
                    lst.activate(idx)
                except Exception:
                    pass
            return name

        def _on_player_list_right_click(self, event, lst):
            name = self._player_name_at_event(event, lst)
            if not name:
                return
            self._open_player_menu(name,
                                   getattr(event, "x_root", 0),
                                   getattr(event, "y_root", 0))

        def _on_player_list_double_click(self, event, lst):
            name = self._player_name_at_event(event, lst)
            if not name:
                return
            self._open_player_menu(name,
                                   getattr(event, "x_root", 0),
                                   getattr(event, "y_root", 0))

        def _build_player_menu(self, name):
            Menu = getattr(tk, "Menu", None)
            if Menu is None:
                return None
            menu = Menu(self.root, tearoff=0, bg="#111823", fg=TEXT,
                        activebackground="#1F4C3C",
                        activeforeground="#EAF2FA",
                        disabledforeground=MUTED, bd=0)
            menu.add_command(label=f"{name}  ·  유저 관리",
                             state="disabled")
            menu.add_separator()
            menu.add_command(
                label="OP 부여  (/op)",
                command=lambda n=name: self._run_player_action("op", n))
            menu.add_command(
                label="OP 해제  (/deop)",
                command=lambda n=name: self._run_player_action("deop", n))
            menu.add_separator()
            menu.add_command(
                label="킥  (/kick)", foreground="#FCA5A5",
                command=lambda n=name: self._run_player_action("kick", n))
            menu.add_command(
                label="밴  (/ban)", foreground="#FCA5A5",
                command=lambda n=name: self._run_player_action("ban", n))
            menu.add_separator()
            menu.add_command(
                label="관전 모드로 전환  (/gamemode spectator)",
                command=lambda n=name: self._run_player_action(
                    "spectator", n))
            menu.add_command(
                label="서바이벌 모드로 전환  (/gamemode survival)",
                command=lambda n=name: self._run_player_action(
                    "survival", n))
            menu.add_command(
                label="크리에이티브 모드로 전환  (/gamemode creative)",
                command=lambda n=name: self._run_player_action(
                    "creative", n))
            menu.add_separator()
            menu.add_command(
                label="닉네임 복사",
                command=lambda n=name: self._run_player_action("copy", n))
            return menu

        def _open_player_menu(self, name, x_root=0, y_root=0):
            menu = self._build_player_menu(name)
            if menu is None:
                return None
            self._player_menu = menu
            try:
                menu.tk_popup(int(x_root), int(y_root))
            finally:
                try:
                    menu.grab_release()
                except Exception:
                    pass
            return menu

        def _run_player_action(self, action, name, reason=None):
            clean = sanitize_player_name(name)
            if clean is None:
                self.log(f"[유저 관리] 잘못된 플레이어 이름: {name!r}", "warn")
                return False
            if action == "copy":
                try:
                    self.root.clipboard_clear()
                    self.root.clipboard_append(clean)
                    self.root.update_idletasks()
                except Exception:
                    pass
                self.log(f"[유저 관리] 닉네임 복사: {clean}", "system")
                return True
            if action in DANGEROUS_PLAYER_ACTIONS and reason is None:
                self._ask_player_danger_dialog(action, clean)
                return True
            return self._execute_player_action(action, clean, reason or "")

        def _execute_player_action(self, action, name, reason=""):
            cmd = player_action_command(action, name, reason)
            if not cmd:
                self.log(f"[유저 관리] 알 수 없는 동작: {action}", "warn")
                return False
            return bool(self.send_command(cmd))

        def _ask_player_danger_dialog(self, action, name):
            label = "킥" if action == "kick" else "밴"
            desc = ("서버에서 접속을 해제합니다." if action == "kick"
                    else "서버 접속을 차단합니다. (밴 목록에 남을 수 있음)")
            Toplevel = getattr(tk, "Toplevel", None)
            if Toplevel is None:
                if messagebox.askyesno(
                        label, f"{name} 님을 {label}할까요?\n{desc}"):
                    self._execute_player_action(action, name, "")
                return
            top = Toplevel(self.root)
            top.title(f"{label} — {name}")
            top.configure(bg=BG)
            top.geometry("440x220")
            top.minsize(380, 190)
            try:
                top.transient(self.root)
                top.grab_set()
            except Exception:
                pass
            body = tk.Frame(top, bg=PANEL_BG, highlightthickness=1,
                            highlightbackground=BORDER)
            body.pack(fill="both", expand=True, padx=12, pady=12)
            tk.Label(body, text=f"{name} 님을 {label}할까요?", bg=PANEL_BG,
                     fg=TEXT, font=f_sans(10, True)).pack(
                anchor="w", padx=14, pady=(12, 2))
            tk.Label(body, text=desc, bg=PANEL_BG, fg=DIM,
                     font=f_sans(8)).pack(anchor="w", padx=14)
            tk.Label(body, text="사유 (선택)", bg=PANEL_BG, fg=TEXT2,
                     font=f_sans(8)).pack(anchor="w", padx=14,
                                          pady=(10, 2))
            reason_var = tk.StringVar()
            entry = ttk.Entry(body, textvariable=reason_var,
                              style="Obsidian.TEntry")
            entry.pack(fill="x", padx=14)
            btns = tk.Frame(body, bg=PANEL_BG)
            btns.pack(fill="x", padx=14, pady=(12, 12))

            def _confirm(_e=None):
                text = reason_var.get()
                try:
                    top.destroy()
                except Exception:
                    pass
                self._execute_player_action(action, name, text)

            def _cancel(_e=None):
                try:
                    top.destroy()
                except Exception:
                    pass

            self._btn(btns, "취소", command=_cancel,
                      style="Panel.TButton").pack(side="right")
            self._btn(btns, f"{label} 실행", command=_confirm,
                      style="Danger.TButton").pack(side="right",
                                                   padx=(0, 8))
            try:
                entry.bind("<Return>", _confirm)
                top.bind("<Escape>", _cancel)
            except Exception:
                pass
            try:
                entry.focus_set()
            except Exception:
                pass

        # ---------- server.properties 핵심 설정 편집 ----------

        def _set_sp_banner(self, text, color=WARN):
            try:
                self._sp_banner_var.set(text)
                if self._sp_banner_label is not None:
                    self._sp_banner_label.configure(fg=color)
            except Exception:
                pass

        def _load_settings_server_properties(self):
            """server.properties 핵심 값을 작업 스레드에서 읽어 UI에 채운다."""
            server_dir = (self.cfg.get("server_dir") or "").strip()
            self._sp_loaded = True
            self._sp_loaded_dir = server_dir
            if not server_dir or not os.path.isdir(server_dir):
                self._sp_missing = True
                try:
                    self._sp_path_var.set(
                        "server.properties 경로: - "
                        "(서버 폴더를 먼저 지정하고 저장하세요)")
                except Exception:
                    pass
                self._set_sp_banner(
                    "서버 폴더를 먼저 지정하고 저장하세요.", WARN)
                return
            try:
                self._sp_path_var.set(
                    "server.properties 경로: "
                    + server_properties_path(server_dir))
            except Exception:
                pass
            if self._sp_loading:
                return
            self._sp_loading = True

            def _worker():
                try:
                    info = load_server_properties(server_dir)
                except Exception as e:
                    msg = f"server.properties 읽기 실패: {e}"
                    self._ui_call(lambda m=msg: self._sp_load_done(m))
                    return
                self._ui_call(lambda i=info: self._apply_server_properties_to_ui(i))

            threading.Thread(target=_worker, daemon=True).start()

        def _sp_load_done(self, err_msg):
            self._sp_loading = False
            self._set_sp_banner(err_msg, ERR)

        def _apply_server_properties_to_ui(self, info):
            self._sp_loading = False
            values = info.get("values") or {}
            exists = bool(info.get("exists"))
            self._sp_missing = not exists
            for sp in SERVER_PROPERTY_SPECS:
                key = sp["key"]
                raw = values.get(key)
                if sp["kind"] == "bool":
                    bv = self._sp_bool_vars.get(key)
                    if bv is not None:
                        if raw is not None:
                            bv.set(bool(_valid_bool(raw,
                                                    sp["default"] == "true")))
                        else:
                            bv.set(sp["default"] == "true")
                else:
                    var = self._sp_vars.get(key)
                    if var is not None:
                        var.set(raw if raw is not None else sp["default"])
            if exists:
                self._set_sp_banner(
                    "불러옴 · 바꾼 항목만 저장하고 나머지 줄·주석·순서는 "
                    "그대로 둡니다.", DIM)
            else:
                self._set_sp_banner(
                    "server.properties 파일이 없습니다. 저장하면 핵심 "
                    "항목만 담은 새 파일을 만듭니다.", WARN)

        def _collect_server_properties_inputs(self):
            raw = {}
            for sp in SERVER_PROPERTY_SPECS:
                key = sp["key"]
                if sp["kind"] == "bool":
                    bv = self._sp_bool_vars.get(key)
                    raw[key] = bool(bv.get()) if bv is not None else None
                else:
                    var = self._sp_vars.get(key)
                    raw[key] = var.get() if var is not None else ""
            return raw

        def on_save_server_properties(self):
            server_dir = (self.cfg.get("server_dir") or "").strip()
            if not server_dir or not os.path.isdir(server_dir):
                messagebox.showwarning(
                    "server.properties",
                    "서버 폴더가 올바르지 않습니다.\n설정 탭에서 서버 폴더를 "
                    "먼저 지정하고 저장하세요.")
                return
            raw = self._collect_server_properties_inputs()
            normalized, errors = normalize_server_properties_updates(raw)
            if errors:
                lines = []
                for key, msg in errors.items():
                    spec = SERVER_PROPERTY_SPEC_BY_KEY.get(key)
                    lines.append(f"· {spec['label'] if spec else key}: {msg}")
                messagebox.showerror(
                    "server.properties",
                    "입력값을 확인하세요:\n" + "\n".join(lines))
                return
            running = self.state in ("starting", "running", "stopping")
            self._set_sp_banner("저장 중...", DIM)

            def _worker():
                try:
                    result = save_server_properties(server_dir, normalized)
                except Exception as e:
                    msg = str(e)
                    self._ui_call(
                        lambda m=msg: self._sp_save_failed(m))
                    return
                self._ui_call(lambda r=result, n=dict(normalized),
                              rn=running: self._on_server_properties_saved(
                                  r, n, rn))

            threading.Thread(target=_worker, daemon=True).start()

        def _sp_save_failed(self, msg):
            self.log(f"[server.properties] 저장 실패: {msg}", "error")
            self._set_sp_banner(f"저장 실패: {msg}", ERR)
            messagebox.showerror("server.properties",
                                 f"저장하지 못했습니다.\n{msg}")

        def _on_server_properties_saved(self, result, normalized, running):
            changes = result.get("changes") or []
            if result.get("created"):
                self.log(
                    "[server.properties] 파일이 없어 핵심 항목만 담아 "
                    f"새로 만들었습니다: {result.get('path')}", "system")
            if result.get("changed"):
                detail = ", ".join(
                    f"{k}: {old if old is not None else '없음'} -> {new}"
                    for k, old, new in changes)
                self.log(f"[server.properties] {len(changes)}개 항목 저장 "
                         f"({detail})", "system")
            else:
                self.log("[server.properties] 변경된 항목이 없습니다.",
                         "system")
            # 설정 탭의 시야/시뮬레이션 거리·최대 인원도 함께 맞춰
            # 다음 서버 시작 때 최적화 적용이 방금 고친 값을 덮지 않게 한다.
            synced = []
            for prop_key, cfg_key in SERVER_PROPERTY_CFG_SYNC_KEYS.items():
                if prop_key not in normalized:
                    continue
                try:
                    val = int(normalized[prop_key])
                except (TypeError, ValueError):
                    continue
                if str(self.cfg.get(cfg_key)) != str(val):
                    self.cfg[cfg_key] = val
                    synced.append((cfg_key, val))
                    var = self.vars.get(cfg_key)
                    if var is not None:
                        try:
                            var.set(str(val))
                        except Exception:
                            pass
            if synced:
                try:
                    save_config(self.cfg)
                except Exception as e:
                    self.log(f"[server.properties] 설정 동기화 저장 실패: {e}",
                             "warn")
                self.log(
                    "[server.properties] 설정 탭의 "
                    + ", ".join(f"{k}={v}" for k, v in synced)
                    + " 값도 함께 맞췄습니다.", "system")
            if running:
                self._set_sp_banner(
                    "서버 실행 중 — 저장했습니다. 재시작 후 적용됩니다.",
                    WARN)
                self.log("[server.properties] 서버가 실행 중이라 재시작 후 "
                         "적용됩니다.", "warn")
            elif result.get("changed"):
                self._set_sp_banner(
                    "저장 완료 — 다음 서버 시작부터 적용됩니다.", ACCENT)
            else:
                self._set_sp_banner("변경된 항목이 없습니다.", DIM)

    cleanup_update_backup()
    root = tk.Tk()
    app = App(root)
    try:
        root.mainloop()
    finally:
        # 창을 닫을 때 마지막 버퍼까지 flush하고 파일 핸들을 닫는다.
        app.shutdown()


if __name__ == "__main__":
    run_gui()
