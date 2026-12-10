# 설계 문서: WhereIsMyGB

> 상태: **v0.3 (핵심 결정 승인)** · 2026-11-01, 현재 코드에 맞춰 2026-12-10 갱신
> 원안: [`../초기_기획.md`](../초기_기획.md) · 결정 기록: [`adr/`](adr/README.md) · 검토 반영 내역: 부록 B
> 프로젝트 이름은 WhereIsMyGB, 명령은 `whereismygb`다(ADR-0013). 이 문서의 `<tool>`은 `whereismygb`를 뜻한다.
> 버전·가격·모델명처럼 시점에 따라 바뀌는 사실은 2026-11-01 조사 기준이다. `⚠ M0`로 표시한 항목은 검증 스파이크에서 실측으로 확정한다.

---

## 1. 개요

로컬 디스크를 빠르게 스캔해서 **"무엇이 큰가"를 넘어 "이걸 지워도 되는가, 왜 그런가"를 설명**하는 Windows 우선 오픈소스 도구다(데스크톱 창과 CLI, ADR-0010).

- **판정은 결정론적 규칙 엔진이 맡는다.** 구조 보호 → 보호 목록 → YAML 규칙 순서로 판정한다. 중복 탐지는 v0.2 이후 추가한다.
- **LLM은 조언만 한다.** 규칙으로 판정되지 않은 큰 폴더를 클러스터 단위 특징으로 요약해 분류하고 설명한다. LLM은 어떤 항목의 선택 가능 여부나 위험도도 바꿀 수 없다.
- **기본 AI 백엔드는 로컬 초소형 모델**(llama.cpp)이며, 폐쇄망에서도 동작한다. 사용자가 원하면 BYOK로 OpenAI, Anthropic, Gemini를 쓸 수 있다. 이때 PC 밖으로 나가는 경로는 기본적으로 마스킹된다.
- **사용자 파일에 대한 유일한 파괴적 행동은, 사용자가 명시적으로 선택한 항목을 휴지통으로 옮기는 것이다.** 휴지통 이동이 보장되지 않는 위치에서는 동작을 거부한다(Fail-Closed).

### 1.1 대상 사용자와 범위

| 구분 | 내용 |
|---|---|
| 1차 사용자 | Windows 10 22H2 이상 또는 11 x64 사용자. 특히 개발자, AI/ML 사용자(node_modules, .venv, HF/Ollama 모델, Docker/WSL), 한국 사용자(카카오톡, 웨일, NPKI 보호) |
| 플랫폼 티어 | **Tier 1**: Windows x64 (exe + PyPI)<br>**Tier 2**: Windows ARM64, macOS arm64, Linux x64 (PyPI). **읽기 전용**(scan/report/analyze)이며 `clean`은 플랫폼별 Fail-Closed 프로토콜이 생길 때까지 비활성 |
| UI | 데스크톱 창(PySide6, ADR-0010) + CLI(Rich 출력). TUI는 범위 밖 |
| 배포 | Windows 설치 프로그램(Inno Setup) + PyPI (`uv tool install` / `pipx`) + Windows onedir zip(콘솔 전용, PyInstaller) |
| 라이선스 | MIT |

### 1.2 비목표 (Non-goals)

- 사용자 파일 영구 삭제, 휴지통 비우기, 시스템 설정·레지스트리 변경
- 관리자 권한 자동 상승(self-elevation)
- 텔레메트리, 자동 업데이트, 원격 규칙 다운로드
- 파일 **내용**을 LLM에 전송 (메타데이터만 보낸다)
- 실시간 감시(USN Journal 구독). Phase 3 선택 사항이다.

> **유일한 영구 삭제 예외**: 도구가 **스스로 만든 파일**은 영구 삭제할 수 있다. DB, 로그, 모델 등이 해당하며, 마커가 있는 자기 소유 디렉터리 안에서 **정확한 파일명으로만** 지운다(§9.2).

### 1.3 포지셔닝

| 범주 | 예 | 한계 | 본 도구 |
|---|---|---|---|
| 용량 시각화 | WizTree, WinDirStat, TreeSize, dust, gdu | **무엇이** 큰지만 보여준다 | **왜** 지워도 되는지 설명한다 |
| 규칙 클리너 | Storage Sense, BleachBit, CCleaner | 고정 목록이고 개발·ML·한국 앱을 다루지 못한다 | 개발·ML·한국 앱 규칙에 더해 미분류 폴더를 AI로 해석한다 |
| 단일 목적 | npkill, kondo, czkawka | 한 종류만 처리한다 | 통합 처리 + 정확한 용량 계산(하드링크·placeholder·휴지통 한도 반영) |
| AI 클리너 | ai-disk-cleaner 등 | 클라우드 전용, 파일 단위, 안전 모델 없음 | **로컬 우선 AI**, 결정론적 안전 게이트, 휴지통 전용 |

ML·개발자 사용자가 지울 수 있는 큰 항목(HF 모델별, Ollama 모델별, 프로젝트 산출물별)은 **단위별 review 항목**으로 쪼개서 개별 선택이 가능하게 한다. 휴지통으로 처리할 수 없는 항목(vhdx, conda pkgs 등)은 **실행 계획**에 네이티브 명령과 예상 확보 용량을 함께 보여준다(§10.3).

---

## 2. 핵심 설계 원칙

1. **Recycle-Only, Fail-Closed**
   - 사용자 파일에 쓰는 동작은 휴지통 이동 하나뿐이다. 휴지통 이동이 보장되지 않으면 거부한다. 거부 사유: 원격·SUBST·폴더 마운트 볼륨, FAT/exFAT, NukeOnDelete·NoRecycleFiles 정책, 휴지통 용량 초과, 260자 이상 경로, 관리자 권한 실행.
   - 네이티브 정리 명령은 **텍스트로만 안내**하고 실행하지 않는다.
2. **Deterministic Safety, Advisory AI**
   - 선택 가능 여부는 구조 보호, 보호 목록, 규칙만으로 정한다.
   - LLM은 판정 테이블에 쓰기 권한 자체가 없다. LLM은 정렬과 설명에만 관여한다. 대량 선택(bulk select)은 규칙에서 나온 항목에만 허용한다.
3. **Zero-Impact (실용판)**
   - 스캔은 메타데이터만 읽는다.
   - 사용자가 기다리는 `scan`은 정상 우선순위로 돈다. 중복 해시와 LLM 같은 백그라운드 작업은 **스레드 단위 background mode**와 BELOW_NORMAL 우선순위, EcoQoS로 돌린다. `--gentle`을 주면 전체를 저우선으로 돌린다(v0.1: 옵션만 받고 아직 효과 없음).
   - 배터리로 동작 중이면 해시와 LLM을 일시정지하고 엔진을 종료한다.
4. **Adaptive Execution**
   - 사전 점검(pre-flight)에서 매체(SSD/HDD/unknown/remote), 파일시스템, 여유 공간, 권한, 휴지통 한도를 평가한다. 그 결과로 스캔 전략, 동시성, 실행 계획을 정한다.
5. **Local-First Privacy**
   - 기본 상태에서는 아무것도 PC 밖으로 나가지 않는다.
   - 마스킹과 동의 여부는 백엔드 종류가 아니라 **데이터가 실제로 가는 곳(endpoint locality)**으로 결정한다(§8.7).
6. **One Canonical Path Identity**
   - 모든 비교(보호 목록, 규칙, 사용자 표시, 실행 시 재검증)는 단일 정규화 함수로 만든 `path_key`와 파일 ID로 한다(§4.3).

---

## 3. 시스템 아키텍처

### 3.1 전체 구성

```
                    ┌───────────────── CLI (Typer + Rich) · 창 (PySide6) ─────────────────┐
                    │ scan · report · clean · history · doctor · gui                      │
                    └──────────────────────────────┬──────────────────────────────────────┘
                                                   │  (서비스 계층은 Typer를 import하지 않음)
                                                   │  데이터 디렉터리 단위 프로세스 락
┌───────────────┐  ┌──────────────────┐  ┌────────▼──────────┐  ┌────────────────────────┐
│ Preflight /   │─▶│ Scanner          │─▶│ Writer Thread     │─▶│ scan.db  (cache)       │
│ Strategy      │  │ (scandir walker, │  │ (scan.db·state.db │  │ state.db (data, ATTACH)│
│ Router        │  │  id 선할당, 풀)    │  │  유일한 쓰기 주체)  │  └───────────┬────────────┘
└───────────────┘  └──────────────────┘  └────────▲──────────┘              │ read-only
                                                   │                         ▼
                    ┌──────────────────┐            │              ┌────────────────────────┐
                    │ Dup Hasher (v0.2)│────────────┤              │ Rule Engine            │
                    └──────────────────┘            │              │ 구조보호→보호목록→규칙    │
                                                    │              │ → effective selectable │
                                                    │              └───────────┬────────────┘
                                                    │                          │ unmatched residual
┌──────────────────┐  ┌──────────────────┐  ┌──────┴───────────┐  ┌────────────▼───────────┐
│ LLMBackend       │◀─│ Job Runner       │◀─│ Masker (locality │◀─│ Cluster Selector +     │
│ (bundled / loop- │  │ (asyncio, 비용    │  │  기반)            │  │ Feature Builder        │
│  back / remote)  │  │  가드, AIMD)      │  └──────────────────┘  └────────────────────────┘
└──────────────────┘  └──────────────────┘

┌───────────────────────────────────────────────────────────────────────────────────────┐
│ Trash Executor (STA 스레드, 항목별 1 operation)                                        │
│  handle → canonical path·file ID 검증 → 재보행 → 볼륨 pre-flight → IFileOperation+sink  │──▶ audit.jsonl
└───────────────────────────────────────────────────────────────────────────────────────┘
```

### 3.2 모듈 구성

```
src/<pkg>/
  cli/        # Typer 앱과 Rich 렌더링 (얇은 계층). 선택자 문법, 출력 포맷
  core/       # 도메인 모델, 경로 정체성(paths.py), 자기 소유 디렉터리, 프로세스 락
  platform/   # win32: 매체 감지, 볼륨/SUBST, 고정 드라이브 목록(drives.py, ADR-0011), 휴지통 상태·정책, known folder, sync root, 토큰, 우선순위
  scan/       # preflight, router, ScandirScanner, (Phase 2) MftScanner
  store/      # 스키마, 마이그레이션, writer thread, 보존 정책
  rules/      # 구조 보호와 보호 목록(코드), 템플릿 해석·검증, YAML 로더, 매처, 판정 병합
    catalog/  # 내장 규칙 YAML (apps, browser, dev, downloads, games, generic, korea, ml, windows)
  dedupe/     # (v0.2) 중복 탐지
  analyze/    # (비어 있음) 구현은 llm/과 session/advisory.py에 있다
  doctor/     # 읽기 전용 진단과 내보내기
  llm/        # feature builder, 마스커, 작업 러너, 비용 가드, LLMBackend 어댑터, llama-server 수명주기, 모델 매니저, AI 설정
  trash/      # 실행기, pre-flight, IFileOperation(pywin32), audit
  session/    # UI 중립 오케스트레이션: clean 실행(락·계획·한도·실행·요약, 여러 스캔에 걸친 이동), 실행 계획 (CLI와 GUI 공용, §10.5)
              #   drives.py 드라이브 선택, space.py 공간 보기, explain.py 설명·세 단계 등급 (§10.6, ADR-0011)
  gui/        # 데스크톱 GUI (PySide6, 선택 extra `gui`): Qt 없는 backend·presenter + 얇은 Qt 위젯 (§10.5)
  locales/    # 문자열 표 ko/en (파이썬 dict)
```

### 3.3 실행 흐름 (사용자 관점)

```
$ <tool>                      # 도움말
$ <tool> gui                  # 데스크톱 창 (설치 프로그램을 썼다면 시작 메뉴의 WhereIsMyGB)
$ <tool> scan                 # 스캔과 규칙 판정 (기본 범위: 사용자 프로필)
$ <tool> report               # 위험도별 요약, 회수 가능 용량(배타적/공유), 휴지통 한도, 실행 계획
$ <tool> analyze              # (미구현: 지금은 창의 AI 세부 분류) 미분류 큰 폴더를 LLM으로 해석
$ <tool> clean                # 미리보기 → 선택(타이핑) → 확인 → 휴지통 이동
$ <tool> history              # 이동 기록과 휴지통 내 위치 (복원은 v0.1.x)
```

- 모든 명령은 기본적으로 **최신 완료 스캔**을 대상으로 한다. 다른 스캔은 `--scan <uid>`로 지정한다.
- 출력 형식은 `--json`, `--plain`을 지원한다.
- 종료 코드: 0 성공, 1 일반 오류, 2 사용법 오류, 3 안전 거부, 4 부분 완료.

---

## 4. 스캔 계층

### 4.1 Pre-flight와 Strategy Router

| 점검 | 방법 | 용도 |
|---|---|---|
| 매체 | ctypes로 볼륨 → `IOCTL_VOLUME_GET_VOLUME_DISK_EXTENTS` → `\\.\PhysicalDriveN`의 `StorageDeviceSeekPenaltyProperty`를 조회한다(access=0, 관리자 불필요). 실패하면 `Get-PhysicalDisk`, 그래도 실패하면 `unknown` | 동시성 결정 |
| 드라이브 | `GetDriveTypeW`, UNC 여부, `QueryDosDeviceW`(SUBST 판별) | REMOTE는 기본 거부. SUBST는 실제 경로로 해석 |
| 파일시스템 | `GetVolumeInformationW`, 클러스터 크기(`GetDiskFreeSpaceW`, 볼륨별) | 할당 크기 추정, 휴지통 가능 여부 판단 |
| 여유 공간 | `shutil.disk_usage` | 압박 상태 표시, DB 생성 가능 여부 |
| 권한 | `GetTokenInformation(TokenElevation)` | 관리자로 실행 중이면 `clean` 거부(§7.4) |
| 휴지통 | 볼륨별 유효 MaxCapacity(GPO → HKCU → 기본 공식), 현재 사용량(`SHQueryRecycleBinW`), NukeOnDelete, NoRecycleFiles, Storage Sense 휴지통 정리 설정 | 실행 계획, 보고서 |

**라우팅 (Phase 1)**
- SSD: 스레드 풀 4–8 (⚠ M0-S5에서 실측)
- HDD / unknown: 단일 순차 워커
- Remote: 거부

Phase 2에서 관리자 셸이 이미 열려 있고 볼륨이 NTFS이면 `MftScanner`를 쓴다(§13).

**기본 스캔 범위**: 인자 없이 실행하면 `%USERPROFILE%`과 알려진 캐시 루트를 스캔한다. 드라이브 전체는 명시적으로 지정해야 한다.

〔ADR-0011〕 GUI의 드라이브 흐름은 고정 드라이브(`DRIVE_FIXED`, NTFS/ReFS, SUBST 아님)의 루트를 하나씩 스캔한다(`platform/drives.py`, 드라이브 조회는 작업 스레드에서 시간 제한 5초). 드라이브 루트도 같은 preflight·router·scanner·judge를 탄다. 우리 데이터 폴더·OneDrive 환경 변수 경로·다른 프로필은 제외되고, `$Recycle.Bin`·`System Volume Information`은 이름으로 제외되며, 접근 거부 폴더는 오류로 계수한다(스캔은 완료, 종료 코드 PARTIAL).

### 4.2 ScandirScanner

- `os.walk`를 쓰지 않고 반복형 `os.scandir` 워커를 직접 구현한다. `DirEntry.stat(follow_symlinks=False)`만 쓴다.
- **reparse point 처리는 디렉터리와 파일을 구분한다.**
  - 디렉터리: reparse 비트가 있으면 태그와 관계없이 내려가지 않는다. 크기 0인 leaf로 기록한다.
    - Cloud Files 태그만 있고 recall 비트가 없는 sync root(SYNC_DIR, 예: OneDrive 루트)도 기본적으로 내려가지 않는다. `CLOUD_TAGGED | EXCLUDED` leaf로 기록하고, `--include-sync-roots`가 있을 때만 로컬 내용을 열거한다(ADR-0009). sync root를 스캔 루트로 주면 opt-in 없이는 거부한다.
  - 파일: `st_reparse_tag & 0x20000000`(name surrogate: symlink, junction, AppExecLink, LX symlink)이면 크기 0으로 기록한다. 그 밖의 태그(WOF/CompactOS 압축, Data Dedup)는 실제 파일이므로 `GetCompressedFileSizeW`로 디스크 점유를 계산한다.
    - `GetCompressedFileSizeW`는 파일을 이름으로 열고 reparse point를 따라가므로 **WOF와 Data Dedup 태그에만** 쓴다(허용 목록). ProjFS, HSM, 구형 OneDrive, 제3자 필터 태그는 열지 않고 클러스터 반올림으로 추정한다.
- **클라우드 placeholder**: reparse 판정보다 **먼저** 검사한다. `attrs & (RECALL_ON_DATA_ACCESS 0x400000 | RECALL_ON_OPEN 0x40000 | OFFLINE 0x1000)`이면 로컬 점유를 0으로 보고, 열지도 해시하지도 않고, 그 안으로 내려가지도 않는다. 디렉터리에 이 속성이 있으면 `CLOUD_DESCENDANT` 플래그를 조상에게 전파한다.
- 루트는 정규화(§4.3)한 뒤 `\\?\` 형식으로 보행한다. 오류는 디렉터리·엔트리 단위로 계수하고 계속 진행한다.
  - 루트 자신의 속성은 부모 디렉터리 목록(`FindFirstFileExW`)에서 읽는다. 루트가 placeholder여도 열지 않는다. UNC, 매핑 네트워크 드라이브, `\\.\` 장치 경로는 파일 시스템 호출 전에 거부한다.
  - 유효한 유니코드가 아닌 이름(짝 없는 서로게이트)은 표시용 이름으로 저장하고 `NAME_LOSSY` 플래그를 붙인다. 그런 디렉터리는 내려가지 않고, 어떤 동작의 대상도 되지 않는다.
  - 형제 디렉터리의 키가 같으면(디렉터리별 대소문자 구분 폴더) 두 번째 것은 건너뛰고 오류로 계수하며, 부모에 `PARTIAL`을 붙인다.
- **기본 제외**: 다른 사용자 프로필, `$Recycle.Bin`, `System Volume Information`, `\\wsl$`, `\\wsl.localhost`, VSS/GLOBALROOT, 도구 자신의 디렉터리.
- **ID 선할당과 순서 보장**:
  - 스캐너 코디네이터가 `dir.id`를 할당한다. 하위 디렉터리를 발견하는 즉시 id를 정하고, 그 id와 `parent_id`를 작업에 실어 보낸다.
  - 디렉터리 레코드는 하위 작업을 제출하기 **전에** 큐에 넣는다.
- **서브트리 축약(subtree collapsing)**:
  - 대상: `target: dir` 규칙(§6.3)에 매칭된 산출물이나 캐시 루트.
  - 동작: 파일 행을 저장하지 않고 집계만 기록한다.
    - 집계 항목: `agg_files`, `agg_logical`, `agg_alloc`, `agg_newest_mtime_ns`
    - 하드링크 표본: 큰 파일 상위 200개와 무작위 K개를 `os.stat`해서 nlink>1 비율로 `agg_shared_alloc`를 추정한다.
  - 예외: `target: contents` 규칙(%TEMP% 등)은 축약하지 않는다.

### 4.3 경로 정체성 (Path Identity)

`core/paths.py` 한 곳에서 정의하고, 모든 계층이 이것만 쓴다.

- `canonical(p)`:
  1. `CreateFileW(FILE_READ_ATTRIBUTES, share=R|W|D, FILE_FLAG_BACKUP_SEMANTICS|FILE_FLAG_OPEN_REPARSE_POINT)`로 연다.
  2. `GetFinalPathNameByHandleW(FILE_NAME_NORMALIZED|VOLUME_NAME_DOS)`로 정규화한다.
  3. `\\?\`를 제거하고 `\\?\UNC\`는 `\\`로 바꾼다.
  - 결과: 디스크상의 대소문자, 긴 이름, SUBST·매핑 드라이브가 해석된 경로.
  - 스캔 루트에 먼저 적용하므로 하위 경로가 모두 이 형식을 물려받는다.
- `path_key(p) = fold(canonical(p))`. 비교는 **경로 세그먼트 단위**로만 한다. 예를 들어 `Temp2`는 `Temp`와 매칭되지 않는다.
  - `fold`는 문자 하나를 문자 하나로 바꾸는 단순 대소문자 접기다(NTFS upcase 표 근사). `str.casefold()`는 `ß`→`ss`, `ﬁ`→`fi`처럼 NTFS가 구분하는 이름을 합쳐 `UNIQUE(scan_id, path_key)`를 깨뜨리므로 쓰지 않는다.
- 템플릿 변수와 보호 목록 항목은 `GetLongPathNameW` → `canonical()` 순으로 확장한다(8.3 형식의 `%TEMP%` 대응). 경로가 존재하지 않으면 존재하는 가장 긴 접두사까지만 해석한다.
- 정리 후보마다 **(volume serial, file ID)**를 저장하고, 실행 시점에 일치하는지 확인한다.
- 골든 테스트: 대소문자 혼합 루트, 8.3 `%TEMP%`, SUBST, 한글 사용자명, 대소문자를 바꾼 재스캔에서 `user_mark` 유지.

### 4.4 크기 계산

| 문제 | 처리 |
|---|---|
| 논리 크기와 디스크 점유의 차이 | NTFS: `ceil(size/cluster)*cluster`. 작은 파일의 MFT 상주는 근사로만 반영한다.<br>ReFS/Dev Drive: `ceil(max(size,1)/cluster)*cluster`.<br>압축·sparse·WOF 파일: `GetCompressedFileSizeW` |
| 클라우드 placeholder | 로컬 점유 0. "클라우드 전용 N GB"로 따로 표시한다 |
| 하드링크 | 회수 가능 용량은 **배타적 할당(nlink==1)**만 센다. 공유 부분은 "공유(하드링크) ~Y GB: 연결된 항목을 모두 지울 때만 확보"로 따로 표시한다.<br>저장소와 소비자(uv cache ↔ .venv, pnpm store ↔ node_modules)를 합산하지 않는다 |
| `%WINDIR%` | 합계에서 빼고 "시스템 영역"으로 표시한다. Disk Cleanup을 안내한다 |
| 휴지통 | 휴지통으로 옮겨도 공간은 즉시 확보되지 않는다. "휴지통으로 이동됨 X GB (휴지통을 비우면 확보)"로 표기한다. 현재 휴지통에 있는 용량도 보고서에 표시한다 |

단위는 탐색기와 같은 1024 기반 "GB"로 표기한다.

### 4.5 중복 탐지 (v0.2, 기본 꺼짐: `scan --dupes`)

```
size 그룹 (≥ 1 MiB, 2개 이상)
  → (volume, file ID) 하드링크 제거
  → partial hash (앞뒤 64 KiB)
  → full hash (BLAKE2b)
```

- 파일은 `CreateFileW(GENERIC_READ, share=R|W|D, FILE_FLAG_SEQUENTIAL_SCAN)`로 연다. 다른 프로그램의 삭제나 이름 변경을 막지 않기 위해서다. 해시 후 크기나 mtime이 바뀌었으면 결과를 버린다.
- **제외 대상**: placeholder, SYSTEM 속성, `%WINDIR%`, 보호 목록, 구조 루트, reparse, sync root(기본), 잠긴 파일, 축약된 서브트리, 규칙으로 이미 `trash` 대상인 항목의 하위.
- **해시 캐시 키**: (volume serial, file ID, size, mtime_ns, ChangeTime). 경로가 아니라 파일 정체성으로 묶는다.
- 그룹 자체는 `explain_only`다. 선택은 **멤버 파일 단위**로만 하며, 사용자가 남길 사본(survivor)을 명시해야 한다. 실행기는 "그룹마다 로컬에 있고 placeholder가 아니며 선택되지 않은 사본이 최소 1개 남는다"는 불변식을 강제한다(§7.1).

---

## 5. 데이터 계층

### 5.1 저장소와 동시성

| 저장소 | 위치 | 성격 | 마이그레이션 |
|---|---|---|---|
| `scan.db` | 자기 소유 cache 디렉터리 | 재생성 가능한 캐시: 트리, 판정, LLM 작업 큐, 해시 캐시 | `user_version`이 다르면 재생성 |
| `state.db` | 자기 소유 data 디렉터리 | 영속 데이터: LLM 결과, 사용자 표시, 동의 기록 | 순방향 마이그레이션(적용 전 백업). 상위 버전이면 열기 거부 |
| `audit.jsonl` | data | 휴지통 이동 기록 (append-only) | — |
| `secret.key` | data (사용자 전용 ACL) | 마스킹 HMAC 비밀키 + `key_id` | — |

- **프로세스 락**: 데이터 디렉터리마다 배타 락 파일을 둔다(`msvcrt.locking`). `scan`/`analyze`/`clean`이 동시에 실행되면 거부한다.
- **단일 writer**: 하나의 writer 스레드가 `scan.db`에 `state.db`를 ATTACH해서 **두 DB의 유일한 쓰기 주체**가 된다.
  - 생산자는 bounded queue로 데이터를 보낸다. writer는 `put(timeout)`으로 받고, 2–10k행 또는 250 ms 단위로 배치 커밋한다. 배치 안에서는 dir 행을 file 행보다 먼저 넣는다.
  - **writer가 실패하면**(SQLITE_FULL 등) 취소 이벤트를 세운다. 모든 생산자가 그 이벤트를 감지해 종료하고, 스캔은 `aborted`가 되며 사용자에게 원인을 안내한다.
- **PRAGMA**: `journal_mode=WAL`, `synchronous=NORMAL`, `busy_timeout=5000`, `temp_store=MEMORY`, `foreign_keys=ON`. 단계가 바뀔 때 `wal_checkpoint(TRUNCATE)`를 실행한다.
- 데이터 디렉터리가 UNC 경로나 매핑 드라이브에 있으면 거부하고, sync root 안에 있으면 경고한다.
- **재개 가능성 (v0.1)**:
  - 중단된 스캔은 재개하지 않는다. `aborted`로 표시하고 보고나 정리에 쓰지 않으며, 다음 시작 때 삭제한다.
  - 재개는 해시 캐시와 `llm_job`에만 적용한다.
  - `in_flight` 작업은 소유자(pid와 프로세스 시작 시각)가 이미 죽었을 때만 회수한다.

### 5.2 스캔 생명주기

- **현재 스캔**: 정규화된 루트별로 가장 최근의 `completed` 스캔이다. `report`, `analyze`, `clean`은 이 스캔만 쓴다.
- **보존**: 루트마다 완료 스캔 1개만 남긴다. 새 스캔이 완료되면 이전 스캔을 **청크 단위**(약 10k dir행/트랜잭션)로 삭제한다. 하위 테이블부터 지운다. `aborted`/`running` 스캔은 24시간이 지나면 시작 시 정리한다.
- **루트 중첩**: 기존 루트를 포함하거나 기존 루트에 포함되는 루트를 스캔하면 이전 스캔을 대체한다(안내 표시).
- **선택 핸들**: `<scan_uid 앞 6자>:<finding_id>` 형식이다. 예: `7f3a9c:42`. `scan_uid`는 무작위 UUID이므로 DB를 재생성해도 충돌하지 않는다.

### 5.3 `scan.db` 스키마 (v1)

```sql
CREATE TABLE scan (
  id            INTEGER PRIMARY KEY,
  scan_uid      TEXT    NOT NULL UNIQUE,         -- 무작위 UUID (핸들용)
  root          TEXT    NOT NULL,                -- canonical
  root_key      TEXT    NOT NULL,                -- path_key
  started_at    INTEGER NOT NULL,                -- epoch s
  finished_at   INTEGER,
  status        TEXT    NOT NULL CHECK (status IN ('running','completed','aborted')),
  strategy      TEXT    NOT NULL,
  media         TEXT    NOT NULL CHECK (media IN ('ssd','hdd','unknown','remote')),
  fs_type       TEXT,
  volume_serial INTEGER,
  cluster_size  INTEGER,
  entries       INTEGER NOT NULL DEFAULT 0,
  errors        INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX scan_root ON scan(root_key, status, finished_at);

CREATE TABLE dir (
  id         INTEGER PRIMARY KEY,                -- 스캐너가 선할당
  scan_id    INTEGER NOT NULL REFERENCES scan(id),
  parent_id  INTEGER REFERENCES dir(id),
  path       TEXT    NOT NULL,                   -- canonical (표시용)
  path_key   TEXT    NOT NULL,                   -- casefold canonical (비교용)
  file_id    TEXT,                               -- 'volserial:fileid' (정리 후보만)
  attrs      INTEGER NOT NULL,
  mtime_ns   INTEGER,
  flags      INTEGER NOT NULL DEFAULT 0,         -- REPARSE, CLOUD, CLOUD_DESCENDANT, SYNC_ROOT,
                                                 -- DENIED, COLLAPSED, STRUCTURAL, PROTECTED
  agg_files  INTEGER, agg_logical INTEGER, agg_alloc INTEGER,
  agg_shared_alloc INTEGER,                      -- 하드링크 공유 추정분
  agg_newest_mtime_ns INTEGER,
  UNIQUE (scan_id, path_key)
);
CREATE INDEX dir_parent ON dir(parent_id);

CREATE TABLE file (
  id        INTEGER PRIMARY KEY,
  dir_id    INTEGER NOT NULL REFERENCES dir(id),
  name      TEXT    NOT NULL,
  ext       TEXT,
  size      INTEGER NOT NULL,
  alloc_est INTEGER NOT NULL,
  mtime_ns  INTEGER,
  btime_ns  INTEGER,
  attrs     INTEGER NOT NULL,
  flags     INTEGER NOT NULL DEFAULT 0,
  file_id   TEXT                                  -- 정리·중복 후보만
);
CREATE INDEX file_dir ON file(dir_id);

-- 판정: 대상당 정확히 하나 (가장 엄격한 판정이 이긴다, §6.1)
CREATE TABLE finding (
  id               INTEGER PRIMARY KEY,
  scan_id          INTEGER NOT NULL REFERENCES scan(id),
  target_kind      TEXT    NOT NULL CHECK (target_kind IN ('dir','file')),
  target_id        INTEGER NOT NULL,
  source           TEXT    NOT NULL CHECK (source IN ('structural','protected','rule','duplicate','unmatched')),
  rule_ids         TEXT,                           -- 매칭된 모든 rule_id (JSON 배열)
  risk             TEXT    NOT NULL CHECK (risk IN ('safe','likely_safe','review','never')),
  action           TEXT    NOT NULL CHECK (action IN ('trash','native_command','explain_only')),
  selectable       INTEGER NOT NULL CHECK (selectable IN (0,1)),       -- 조상/후손 보호까지 반영한 유효값
  default_selected INTEGER NOT NULL DEFAULT 0 CHECK (default_selected IN (0,1)),
  sync_root        INTEGER NOT NULL DEFAULT 0 CHECK (sync_root IN (0,1)),
  bulk_ok          INTEGER NOT NULL DEFAULT 0 CHECK (bulk_ok IN (0,1)), -- 대량 선택 허용
  reclaim_alloc    INTEGER NOT NULL,               -- 배타적 할당
  shared_alloc     INTEGER NOT NULL DEFAULT 0,
  dup_group_id     INTEGER,                        -- v0.2
  block_reason     TEXT,                           -- 'bin_capacity','path_too_long','app_running',...
  UNIQUE (scan_id, target_kind, target_id),
  CHECK (selectable = 0 OR action = 'trash'),
  CHECK (default_selected = 0 OR (selectable = 1 AND risk = 'safe' AND source = 'rule' AND sync_root = 0)),
  CHECK (source NOT IN ('structural','protected') OR (risk = 'never' AND selectable = 0 AND action = 'explain_only')),
  CHECK (source NOT IN ('unmatched','duplicate') OR (risk = 'review' AND default_selected = 0)),
  CHECK (sync_root = 0 OR (risk IN ('review','never') AND default_selected = 0)),
  CHECK (bulk_ok = 0 OR source = 'rule'),
  CHECK (bulk_ok = 0 OR selectable = 1),
  CHECK (risk <> 'never' OR selectable = 0)
);
CREATE INDEX finding_scan_risk ON finding(scan_id, risk, reclaim_alloc DESC);
CREATE TRIGGER finding_immutable BEFORE UPDATE OF risk, selectable, default_selected, source, bulk_ok,
  target_kind, target_id, action, sync_root, block_reason, scan_id, rule_ids ON finding
BEGIN SELECT RAISE(ABORT, 'finding verdict is immutable'); END;

CREATE TABLE llm_job (
  id          INTEGER PRIMARY KEY,
  scan_id     INTEGER NOT NULL REFERENCES scan(id),
  dir_id      INTEGER NOT NULL REFERENCES dir(id),
  cache_key   TEXT    NOT NULL,
  status      TEXT    NOT NULL CHECK (status IN ('pending','in_flight','done','failed','skipped')),
  attempts    INTEGER NOT NULL DEFAULT 0,
  owner_pid   INTEGER, owner_started_at INTEGER,
  last_error  TEXT,
  updated_at  INTEGER NOT NULL,
  UNIQUE (scan_id, dir_id)
);
CREATE INDEX llm_job_dir ON llm_job(dir_id);
CREATE INDEX llm_job_status ON llm_job(status, updated_at);

-- v0.2: dup_group(id, scan_id, full_hash, size, member_count),
--       dup_member(group_id, file_id, role CHECK(role IN ('keep','trash','undecided'))),
--       hash_cache(file_key, size, mtime_ns, change_time, partial, full)
```

> 〔ADR-0011〕 스키마 v5: 공간 보기의 큰 파일 질의용 부분 인덱스 `CREATE INDEX file_big ON file(alloc_est) WHERE alloc_est >= 104857600`(100 MiB)을 더했다. 쓰기 비용은 그 크기 이상의 파일 행에만 든다. 판정의 `drive_root_child`도 이 버전부터다. 예전 DB는 재생성한다(scan.db는 캐시).

> 〔M2 구현 결정〕 스키마 v4에서 `bulk_ok → selectable`, `never → 선택 불가` CHECK를 추가하고, 불변 트리거가 대상(`scan_id`, `target_kind`, `target_id`), `action`, `sync_root`, `block_reason`, `rule_ids`까지 막도록 넓혔다. 실행 시점 차단 사유(앱 실행 중 등)는 M3에서 finding을 고치지 않고 별도로 기록한다.

**CHECK 제약의 역할**: CHECK는 **행 단위 일관성**을 강제한다. 예를 들어 보호 대상이면 반드시 선택 불가, sync root면 기본 선택 불가, LLM 관련 출처면 review 같은 조합 규칙이다. "LLM은 판정을 쓰지 않는다"는 원칙은 CHECK가 아니라 **쓰기 경로 분리**로 보장한다. LLM 러너는 `llm_job`과 `llm_result`에만 쓰고, 화면에 보여줄 때 조인한다. 이 분리는 불변 트리거와 속성 기반 테스트로 확인한다.

### 5.4 `state.db` 스키마 (v1)

> 〔AI 구현 결정〕 `llm/state.py`가 이 DDL로 데이터 폴더에 만든다. 상위 버전은 열기를 거부한다(§8.8).

```sql
CREATE TABLE llm_result (
  cache_key      TEXT PRIMARY KEY,
  label          TEXT NOT NULL,
  confidence     TEXT NOT NULL CHECK (confidence IN ('low','med','high')),
  reason         TEXT,              -- 마스킹된 형태로 저장한다. 표시할 때 재계산으로 역치환 (§8.7)
  lang           TEXT NOT NULL,
  backend        TEXT NOT NULL, endpoint_class TEXT NOT NULL, model TEXT NOT NULL,
  prompt_version INTEGER NOT NULL, schema_version INTEGER NOT NULL,
  privacy_level  TEXT NOT NULL, key_id TEXT,
  tokens_in INTEGER, tokens_out INTEGER, cost_usd REAL,
  created_at     INTEGER NOT NULL
);
CREATE TABLE user_mark (
  path_key TEXT PRIMARY KEY, path TEXT NOT NULL,
  mark TEXT NOT NULL CHECK (mark IN ('keep','ignore')), created_at INTEGER NOT NULL
);
CREATE TABLE consent (                -- 엔드포인트별 동의
  provider TEXT NOT NULL, host TEXT NOT NULL, privacy_level TEXT NOT NULL,
  granted_at INTEGER NOT NULL, PRIMARY KEY (provider, host, privacy_level)
);
```

- 결과 커밋 순서: `llm_result`를 먼저 커밋하고, 그다음 `llm_job.status='done'`으로 바꾼다.
- 시작 시 결과가 없는 `done` 작업을 `pending`으로 되돌린다.

---

## 6. 판정 계층

### 6.1 판정 모델과 불변식

> M2 구현 결정은 §6.6에 정리했다.

```
[0] Structural roots (코드)  드라이브 루트·마운트 포인트, C:\Users, 모든 프로필 루트,
                             known folder 루트(SHGetKnownFolderPath, KFM 리다이렉트 포함),
                             sync root 최상위, AppData·Local·LocalLow·Roaming·Packages·Programs,
                             그리고 이들의 조상                          → never / explain_only
[1] Protected list (코드)    §6.2                                         → never / explain_only
[2] YAML rules               매칭된 모든 규칙 중 가장 엄격한 판정            → safe | likely_safe | review | never
[3] Duplicates (v0.2)        멤버 단위                                    → review
[4] Unmatched residual       → LLM 해석 대상                               → review, 개별 선택만
```

**불변식** (코드로 강제하고, 위반 조합은 CHECK로 막으며, 속성 기반 테스트로 검증한다)

1. **구조 보호와 보호 목록이 가장 먼저 평가되고 항상 이긴다.**
   - 보호 경로의 **조상**과 **후손**도 선택할 수 없다. 패턴이 실제로 존재하는지와 무관하게 적용한다.
   - 유효 선택 가능 여부는 트리 전체를 한 번 훑어 계산해 `finding.selectable`에 저장한다.
2. **판정 병합은 가장 엄격한 것이 이긴다.** 순서는 `never > review > likely_safe > safe`이다.
   - `default_selected`는 매칭된 모든 규칙이 `safe`이고 `default_selected=true`일 때만 참이다.
   - 대상 하나당 finding은 정확히 하나다.
3. **LLM은 판정 테이블에 쓰지 않는다.**
   - LLM의 레이블과 순위는 표시와 정렬에만 쓴다. 선택 화면에서 review 항목은 **크기순**으로 정렬한다.
   - 대량 선택(`--risk`, `--rule`, 그룹 전체 선택)은 `source='rule'`인 항목에만 적용된다.
4. **sync root 강등**: `risk = max(rule_risk, review)`, `default_selected = 0`. 이 규칙은 판정을 더 엄격하게만 만들 수 있다.
5. **사용자 규칙**(`rules.d/*.yaml`)도 같은 "가장 엄격한 것이 이긴다" 병합에 참여한다. 따라서 내장 규칙보다 판정을 느슨하게 만들 수 없다.
   - 느슨하게 하려면 rule_id를 지정한 명시적 override가 필요하다. 이 override로도 `never`나 구조 보호는 바꿀 수 없다.
   - `doctor`는 로드된 사용자 규칙 목록을 보여준다.
6. 규칙은 선언형으로만 작성한다. 코드, 셸, 임의 정규식은 허용하지 않는다. `native_cleanup`은 허용 목록에 있는 명령의 **텍스트 안내 전용**이다.
7. 원격 규칙을 받지 않는다. 규칙은 서명된 릴리스 안에만 들어 있다.

### 6.2 보호 목록 (발췌)

> M2 구현 결정은 §6.6에 정리했다.

| 분류 | 항목 |
|---|---|
| 시스템 | `%WINDIR%` 전체, `Program Files*`, `C:\ProgramData\Package Cache`, `System Volume Information`, `pagefile/hiberfil/swapfile.sys` |
| 자격 증명·보안 | `%APPDATA%\Microsoft\{Protect,Credentials,Crypto}`, `~/.ssh`, `~/.gnupg`, `AppData\LocalLow\NPKI`, `C:\Program Files\NPKI`, 비밀번호 관리자 볼트, 암호화폐 지갑 디렉터리 |
| 가상 디스크 | `*.vhd`, `*.vhdx`, `*.avhdx`, `*.vmdk`, `*.vdi` (조상 보호 마커로도 작동) |
| 데이터 | Outlook `*.pst`, `*.ost` |
| 도구 | `~/.cargo/bin`, 도구 자신의 디렉터리 |

크기가 큰 보호 항목은 설명 전용으로 보여주고 공식 방법을 안내한다. 예: `powercfg /h off`, `Dism /StartComponentCleanup`, `docker system prune` 후 vhdx 압축.

### 6.3 YAML 규칙 형식

> M2 구현 결정은 §6.6에 정리했다.

```yaml
schema_version: 1
rules:
  - id: dev.node_modules
    name: {en: "Node.js dependencies", ko: "Node.js 의존성 폴더"}
    category: dev                     # system|browser|app|dev|ml|container|downloads|korea|game
    platforms: [windows, macos, linux]
    risk: likely_safe
    default_selected: false           # risk == safe일 때만 true 허용
    target: dir                       # dir: 폴더를 한 항목으로 이동하고 축약 가능
                                      # contents: 하위 항목을 개별 처리, 루트는 절대 이동하지 않음
    unit: self                        # self | child_dirs (예: HF models--*, Ollama 모델별 분할)
    requires_admin: false             # true면 explain_only로 강등
    requires_closed: []               # 실행 중이면 해당 항목 제외(사유 표시)
    hardlink_role: consumer           # none | store | consumer (회수 용량 계산)
    match:
      kind: project_artifact          # path | project_artifact | file_pattern | cachedir_tag | marker_dir
      dir_name: node_modules
      markers_any: [package.json]
      confidence_boost_if: [package-lock.json, pnpm-lock.yaml, yarn.lock, bun.lockb]
      outermost_only: true
      exclude_ancestors: ["${APPDATA}/npm", "${PROGRAMFILES}", "**/resources/app"]
    conditions: {project_idle_days: 90, min_size_mb: 50}
    regenerates: true
    regeneration_note: {en: "Run npm/pnpm/yarn install to restore.", ko: "npm/pnpm/yarn install로 복원됩니다."}
    native_cleanup: null
    action: trash                     # trash | native_command | explain_only
    llm_hint: "JS dependency tree; reproducible from lockfile."
    references: ["https://docs.npmjs.com/cli/commands/npm-install"]
    added_in: "0.1.0"
    verified_on: ["Windows 11 24H2"]
```

**템플릿 해석과 검증 (모든 규칙이 반드시 거친다)**

1. known folder는 환경변수가 아니라 `SHGetKnownFolderPath`로 해석한다. TEMP/TMP는 `HKCU\Environment` 값을 쓴다. 프로세스 환경변수와 다르면 `doctor`가 경고한다.
2. 해석된 루트는 다음 조건을 모두 만족해야 한다.
   - 절대 경로이고, 로컬이며, DRIVE_FIXED이고, reparse가 아님
   - 드라이브 루트, `%USERPROFILE%`, 사용자 known folder, sync root, 도구 디렉터리 자체이거나 그 조상이 **아님**
   - TEMP는 드라이브 루트로부터 깊이 2 이상
3. 검증에 실패하면 그 루트를 쓰는 규칙을 **이번 실행에서 비활성화**하고 `doctor`와 스캔 요약에 보고한다. 기본값으로 대체하지 않는다.
4. 기본 위치가 아닌 곳(`PIP_CACHE_DIR` 등으로 재지정)에 있으면 최대 `likely_safe`, `default_selected=false`로 낮추고 구조 마커를 요구한다.
5. `${env:NAME|default}`에서 변수가 비어 있으면 미설정으로 본다. default 값은 known folder 템플릿이어야 한다.
6. `cachedir_tag` 매처는 파일 앞부분의 43바이트 서명 `Signature: 8a477f597d28d172789f06886806bc55`를 확인한다. 일반 CACHEDIR.TAG 매칭은 `likely_safe`로 처리한다.

**PR 정책**
- 규칙에는 `references` 또는 `verified_on`이 필수다.
- 위험도를 완화하는 변경은 `safety-classification-change` 라벨과 리뷰어 2명의 승인이 필요하다.
- BleachBit CleanerML(GPLv3)은 가져오지 않는다. winapp2.ini는 라이선스를 확인하기 전까지 쓰지 않는다. Kudu(MIT)를 이식할 때는 NOTICE를 보존한다.

### 6.4 초기 카탈로그 v1 (요약)

> M2 구현 결정은 §6.6에 정리했다.

| 등급 | 항목 |
|---|---|
| **safe** | 사용자 `%TEMP%`(**contents**, 48시간 이내 수정분과 잠긴 파일 제외), `__pycache__`, `.pytest_cache`, `.mypy_cache`, `.ruff_cache`, pip/npm 캐시, Cargo registry cache, Go build cache, Chromium 계열(Chrome·Edge·Whale) `Cache_Data`/`Code Cache`/`GPUCache`, Firefox `cache2`, Discord/Slack/새 Teams 캐시 하위 폴더(앱 종료 필요), CrashDumps |
| **likely_safe** | node_modules(마커 + 90일 유휴), `.venv`(`pyvenv.cfg` + lock 또는 requirements), Rust `target/`, .NET `bin/obj`, `.vs`, Gradle/Maven 산출물, Unity `Library`, Unreal `Intermediate`/`DerivedDataCache`, `~/.gradle/caches`, INetCache, uv 캐시(`hardlink_role: store`), 일반 CACHEDIR.TAG |
| **review** | Downloads 설치 파일(30–90일 경과, 이미 설치된 제품이면 상위 정렬), HF hub **모델·데이터셋별 항목**, Ollama **모델별 항목**, lock 파일 없는 `.venv`, `~/.m2`, AVD, Windows.old(10일 이내), Yarn Berry `.yarn/cache`, **카카오톡 `chat_data`**, sync root 안의 모든 항목 |
| **never / explain_only** | 구조 보호, 보호 목록, 관리자 권한이 필요한 항목(`%WINDIR%\Temp`, SoftwareDistribution, Delivery Optimization, WER 아카이브) → Disk Cleanup/Storage Sense 안내 |
| **native_command (실행 계획)** | `ollama rm`, `hf cache prune`, `docker system prune` + vhdx compact, `pnpm store prune`, `uv cache prune`, `go clean -modcache`, `conda clean --all`, `dotnet nuget locals all --clear`, `cargo clean` |

> ⚠ 카카오톡, 웨일, 국내 보안 플러그인 경로는 출처 신뢰도가 낮다. 한국어 Windows 실기기에서 검증하기 전까지 `review`로 두고 기본 비활성 상태로 시작한다.

### 6.5 OneDrive / sync root 정책

- **placeholder**: 읽기, 해시, 선택을 모두 금지한다. 보고서에는 "클라우드 전용 N GB, 로컬 점유 0"으로 표시한다. placeholder를 후손으로 가진 디렉터리(`CLOUD_DESCENDANT`)도 **선택할 수 없다**. 부모를 지우면 클라우드에서도 지워지기 때문이다.
- **sync root 안의 로컬 파일**: §6.1 불변식 4에 따라 강등한다. 선택할 때마다 "삭제가 클라우드와 모든 기기에 동기화됩니다 · OneDrive 웹 휴지통에서 복원 가능" 경고를 표시한다. 재생성 가능한 산출물이면 "동기화 제외"를 함께 권고한다. `--yes`만으로는 처리되지 않고 `--allow-sync-root`가 추가로 필요하다.
- **sync root 감지**:
  - OneDrive: `HKCU\...\OneDrive\Accounts\*\UserFolder`
  - StorageProviderSyncRootManager
  - KFM 리다이렉트
  - **마커 파일**: Syncthing `.stfolder`, Nextcloud/ownCloud `.sync_*.db`/`.owncloudsync.log`, Synology `.SynologyDrive`, Resilio `.sync/ID`, Google Drive 미러 설정
- 이 저장소 자체가 `OneDrive\바탕 화면` 아래에 있다. 이 정책이 그대로 적용되는 대표 사례다.

### 6.6 M2 구현 결정 (2026-11-04) 〔구현이 강제한 결정〕

§6.1–6.5를 구현하면서 문서에 없던 부분을 다음과 같이 정했다. 코드 위치는 `src/whereismygb/rules/`이다.

**판정 병합 (`engine.py`)**

- **generic 양보**: `dir_name` 없는 `cachedir_tag` 규칙(`generic.cachedir_tag`)은 같은 폴더·조상·후손에 구체 규칙이 매칭되면 버린다. 예: HF hub 폴더의 CACHEDIR.TAG가 hub 전체를 likely_safe 한 항목으로 만들지 않고, 모델·데이터셋별 review 항목이 남는다. `.mypy_cache`처럼 태그를 쓰는 도구 캐시도 구체 규칙(safe)이 이긴다. 이것은 "가장 엄격한 것이 이긴다"의 예외가 아니라 *대체(fallback) 규칙*의 정의다.
- **포섭(subsumption)**: `trash` 폴더 대상은 그 아래의 모든 대상을 삼킨다(대상당 finding 하나). 삼킨 매칭도 병합에 참여한다: risk는 가장 엄격한 값, 기본 선택은 안쪽까지 모두 기본 선택일 때만. `native_command`/`explain_only` 대상(권고 항목)은 아무것도 삼키지 않으며, `trash` 대상 안에 있으면 버린다.
- **`risk: never` 규칙 대상**은 보호 목록처럼 동작한다: 후손은 내보내지 않고 조상은 선택 불가다.
- **보호 영역 안의 규칙 매칭**: 보호 폴더(예: `%WINDIR%`) 안의 매칭은 내보내지 않는다. 단, 권고 규칙(`%WINDIR%\Temp`의 Disk Cleanup 안내 등)은 `source=protected` finding으로 남겨 안내문을 보여 준다.
- **선택 불가 사유**(`block_reason`): `reparse_point`, `name_not_unicode`, `cloud_placeholder`(CLOUD/CLOUD_DESCENDANT), `incomplete_listing`(하위에 DENIED/PARTIAL/EXCLUDED/NAME_LOSSY), `contains_protected`, `drive_root_child`(드라이브 루트 바로 아래 폴더, §6.7), `requires_admin`. 스캔 루트 자체는 규칙 대상이 되지 않는다.
- **`bulk_ok`**: 선택 가능한 `source=rule` finding 중 risk가 safe·likely_safe이고 sync root 밖일 때만.
- **미분류 잔여([4])**: 할당 1 GiB(`UNMATCHED_MIN_ALLOC`) 이상이고, 자신과 하위 어디에도 구조·보호·규칙 대상이 없으며, 조건을 만족하는 자식이 없는 가장 깊은 폴더. 서로 겹치지 않고 다른 finding과도 겹치지 않는다. 규칙 대상이 섞인 큰 폴더(예: node_modules가 든 프로젝트)는 잔여로 보고하지 않는다(v0.2 LLM 단계에서 재검토).
- **회수 용량**: `reclaim_alloc = agg_alloc - agg_shared_alloc`. M1 스캐너가 nlink를 재지 않으므로 공유분은 대개 0이다. `hardlink_role`이 store/consumer인 규칙은 보고서에 "실제 확보 용량은 더 적을 수 있음"을 표시한다(최선 노력).
- **저장 시점**: 집계 → 판정 → `finding` 일괄 기록 → 완료 표시 순서다. 완료된 스캔은 항상 finding을 가진다. 판정이 실패하면 스캔은 aborted다. `SCHEMA_VERSION`을 3으로 올려 finding 없는 v2 DB를 재생성한다(DDL 변경 없음).

**보호 목록 (`protected.py`) — §6.2보다 엄격하게만 추가**

- 자격 증명: `%APPDATA%\Microsoft\SystemCertificates`, `%LOCALAPPDATA%\Microsoft\{Credentials,Vault}`, `~\.aws`, `~\.azure`, `~\.kube`, `%APPDATA%\gnupg`.
- `NPKI`라는 이름의 폴더는 **위치와 무관하게** 보호한다(USB 백업, 문서 폴더 사본 포함).
- 비밀번호 관리자: KeePass/KeePassXC/Bitwarden/1Password 폴더와 `*.kdbx`/`*.kdb`. 지갑: Bitcoin/Electrum/Ethereum/Exodus/atomic 폴더와 `wallet.dat`.
- 드라이브 루트의 `Program Files*`, `System Volume Information`, `$Recycle.Bin`과 `pagefile.sys`/`swapfile.sys`/`hiberfil.sys`.

**YAML 형식 (`schema.py`, `model.py`)**

- `target`에 `file` 값을 추가했다(`file_pattern` 전용). `unit: child_dirs`는 `target: dir`에서만 쓴다.
- `markers_any`·`confidence_boost_if`는 **프로젝트 폴더**(산출물을 담은 폴더)에서, 새 필드 `contains_any`는 **대상 폴더 안**에서 찾는다. `confidence_boost_if`가 있는데 하나도 없으면 risk를 review로 올린다(lock 없는 `.venv`, lock 없는 node_modules).
- `dir_name`은 문자열이나 목록이며 각 항목은 1–2 세그먼트다(`.yarn/cache`). 마커는 리터럴 이름이나 `*.ext`만 허용한다(ASCII).
- 조건: `project_idle_days`(프로젝트 폴더 mtime, 직속 파일의 최신 mtime, 대상 가지를 뺀 형제 하위 트리의 최신 mtime 중 최댓값 기준), `min_size_mb`, `min_age_hours`(폴더는 하위 트리 최신 mtime). mtime을 모르면 조건 불충족.
- `enabled: false`로 비활성 상태로 배포할 수 있다(한국 규칙). 사용자 override로 켤 수 있다.
- `native_cleanup`은 `rules/native.py` 허용 목록의 **id**다. YAML에 명령 텍스트가 들어가지 않는다.
- override는 `risk`, `default_selected`, `enabled`만 바꾼다. `risk: never` 규칙과 사용자 규칙은 override 대상이 아니다.

**템플릿 (`templates.py`, `matchers.py`)**

- 문법: `${KNOWN:<이름>}`, 별칭 `${LOCALAPPDATA}` 등, `${TEMP}`/`${TMP}`(HKCU\Environment), `${SYSTEMDRIVE}`, `${env:NAME|기본값}`. 패턴은 템플릿 세그먼트로 시작하고 나머지는 리터럴이나 한 세그먼트 안의 `*`/`?` glob이다. `**`와 `**/` 접두는 `exclude_ancestors`에서만 허용한다.
- known folder, sync root, 환경 변수 경로는 **문자열로만** 비교한다. `KF_FLAG_DONT_VERIFY`로 조회하므로 리다이렉트된 폴더(OneDrive 안의 바탕 화면 등)도 열지 않는다. 예외는 `~`가 든 TEMP 값의 8.3 확장(sync root 밖일 때만)이다.
- `${env:...}` 경로는 `match.contains_any`(구조 마커)가 필수다(규칙 4). 기본 위치와 다르면 최대 likely_safe, 기본 선택 해제.
- 규칙 2의 "DRIVE_FIXED, reparse 아님"은 스캔 결과로 확인한다: 루트가 스캔한 볼륨에 있으면 pre-flight의 드라이브 종류를, reparse 여부는 트리의 플래그를 본다. 스캔하지 않은 드라이브는 조회하지 않는다(그 규칙은 매칭할 대상이 없다).
- 루트 검사: 드라이브 루트는 항상 거부. 루트 자체나 자식에 작용하는 규칙(`dir`/`self` glob 없음, `contents`, `child_dirs`)은 프로필·프로필 상위·known folder·sync root·AppData 계열·도구 폴더 및 그 조상을 루트로 쓸 수 없다. glob/파일 패턴 규칙은 프로필·프로필 상위·sync root·도구 폴더 및 그 조상을 쓸 수 없다. 이 결과로 **WHEREISMYGB_HOME이 %TEMP% 안에 있으면** TEMP가 도구 폴더의 조상이 되어 `windows.user_temp`가 비활성화된다(의도한 동작).

**카탈로그 v1 (`rules/catalog/*.yaml`)**

- Ollama는 모델끼리 blob을 공유하고 모델별 크기를 알려면 manifest를 읽어야 해서(메타데이터만 읽는 원칙 위배), `ml.ollama_models`는 모델 폴더 전체에 대한 `native_command`(`ollama rm`) 항목이다. 모델별 항목은 후속 과제다.
- Windows.old, `%WINDIR%\Temp`, SoftwareDistribution, Delivery Optimization, WER 보관함은 `requires_admin` → explain_only + Disk Cleanup/저장소 설정 안내다.
- pnpm store, NuGet 전역 패키지, Go 모듈 캐시, Conda pkgs, Docker WSL 디스크는 `native_command`다. pip/npm/uv/cargo 등은 `trash` 규칙에 대체 명령을 함께 표시한다.
- 새 Teams 캐시는 safe이지만 재로그인이 필요할 수 있어 기본 선택하지 않는다.
- 카카오톡 `chat_data`와 웨일 캐시는 review + `enabled: false`이며 참고 링크가 일반 페이지뿐이다. 실기기 검증 전까지 이 상태를 유지한다.
- Downloads 설치 파일의 "이미 설치된 제품 우선 정렬"은 후속 과제다.

**sync root (§6.5)**: 마커 감지(`.stfolder`, `.sync_*.db`, `.owncloudsync.log`, `.SynologyWorkingDirectory`, `.sync\ID`)와 레지스트리 등록(`OneDrive\Accounts\*\UserFolder`, `SyncRootManager\*\UserSyncRoots`)을 구현했다. 기본 스캔은 ADR-0009대로 Cloud Files 태그 폴더에 내려가지 않는다.

**CLI (§10)**: `report --risk`의 기본값은 `safe,likely_safe,review`이고 `never`/`all`로 보호·구조 항목을 본다. 언어는 `--lang` → `WHEREISMYGB_LANG` → OS UI 언어 → 영어(설정 파일 단계는 config 구현 후). 템플릿 알림은 DB에 저장하지 않으므로 `report`는 현재 시스템 기준으로 다시 계산해 보여 준다.

**후속 과제**: 스캔 중 서브트리 축약(§4.2, `target: dir` 매칭 폴더의 파일 행 생략)은 M2에서 하지 않았다. 판정은 스캔 후 트리에서 돈다.

**안전성 검토 반영 (2026-11-04, M2 리뷰)**

- **정규 경로 정렬**: known folder·프로필·환경 변수 경로는 문자열이지만 트리 키는 최종 경로(`canonical`)다. `C:\Users`가 `D:\Users`로 가는 junction이면 문자열 비교가 모두 빗나가 보호가 꺼진다. 그래서 기준 폴더(프로필, 프로필 상위, sync root 밖의 로컬 known folder, 도구 폴더)를 스캐너와 같은 `canonical()`로 정규화하고(속성만 열고 목록은 읽지 않음), 나머지 경로는 가장 긴 기준 접두사로 다시 매핑한다. 프로필을 정규화하지 못하면 **fail closed**: 구조·보호 finding만 내고 규칙·잔여 finding은 내지 않는다. 추가 방어로 `X\AppData\{Local,Roaming,LocalLow}` 구조를 가진 폴더(트리 안이나 스캔 루트 위)를 프로필로 보고 구조·보호 항목을 똑같이 적용한다.
- **스캔 루트 위의 sync 마커**: 스캔 루트의 조상마다 고정된 마커 이름(`.stfolder`, `.dropbox`, `.dropbox.cache`, `.tmp.drivedownload`, `.SynologyWorkingDirectory`, `.owncloudsync.log`, `.sync\ID` 등)을 단일 이름 조회(`FindFirstFileExW`)로 확인한다. 조상 최대 32개, 아무것도 열거나 나열하지 않으며, 이미 알려진 sync root에 닿으면 멈춘다. 찾으면 그 조상을 sync root로 보고 루트 전체를 강등한다. `.sync_*.db`(glob)는 트리 안에서만 감지한다.
- **사용자 규칙과 불변식 5**: generic CACHEDIR.TAG 양보는 **내장** 구체 규칙만 일으킨다. `trash` 대상 안의 권고 항목(`native_command`/`explain_only`)도 병합에 접혀 risk를 올리고, 바깥 항목의 기본 선택과 `bulk_ok`를 해제한다.
- **스캔 루트 위의 `risk: never` 규칙**: never 규칙의 패턴(자식 대상이면 `패턴/*`)이 스캔 루트나 그 조상과 맞으면, 또는 never artifact 이름이 그 경로에 있으면 루트 전체가 보호된다(마커·조건은 보지 않음, 엄격한 쪽).
- **TEMP**: 8.3 짧은 이름이 든 값, 사용자 known folder(문서·바탕 화면·다운로드 등) 안, 프로필 안이지만 `AppData` 밖인 값은 거부한다. `GetLongPathNameW`는 호출하지 않는다. 기본 위치가 아닌 TEMP는 최대 review이며 `bulk_ok=0`이다.
- **도구 폴더**: `sys.prefix`, `sys.base_prefix`, 패키지 폴더도 보호한다(실행 중인 venv를 정리 후보로 내지 않는다).
- **카탈로그**: INetCache는 `IE`, `Low\IE`, `Content.IE5`만 대상으로 하고 7일 경과 조건을 둔다. `Content.Outlook`·`Content.Word`·`Content.MSO`는 보호 목록(`protected:office_data`)이다. CrashDumps는 기본 선택하지 않고 7일 경과 조건을 둔다. VS Code·Insiders·Server·Cursor 확장 폴더 안의 node_modules는 제외한다. generic CACHEDIR.TAG 매칭은 `bulk_ok=0`이다.
- **보호 목록 추가**: `*.avhd`, `*.qcow2`, `*.psafe3`, `*.enpassdb`, `*.opvault`(폴더 포함), `*.ppk`, `*.pem`, `*.key`(위치 무관), `GPKI`·`EPKI` 폴더. 
- **패키지 트리 안의 키 파일 (결정 2026-11-04)**: `.pem`·`.key`·`.ppk` 파일은 어디서나 그 파일 자체가 보호된다. 다만 패키지·의존성 트리 안에 있으면 **조상을 선택 불가로 만들지 않는다**(패키지가 테스트 인증서를 흔히 포함하므로 재생성 가능한 산출물 규칙을 막지 않기 위해). 패키지 트리: 경로에 `node_modules`·`site-packages`·`dist-packages` 세그먼트가 있거나, `.cargo\registry`, Go `pkg\mod`, `.gradle\caches`, `.m2\repository` 아래이거나, `pyvenv.cfg`를 가진 venv 루트 아래이거나, 부모에 `go.mod` 또는 `composer.json`이 있는 `vendor` 아래인 경우. 그 밖의 위치에 있는 키 파일, `.ssh`·`.gnupg`·NPKI/GPKI/EPKI 폴더, `.kdbx`·지갑·`.opvault`·`.psafe3`·`.enpassdb`는 패키지 트리 안에서도 조상 보호를 그대로 적용한다.
- **DB**: 스키마 v4(§5.3 참조).

### 6.7 드라이브 스캔과 게임 카탈로그 (2026-11-11) 〔ADR-0011〕

**엔진**
- 〔ADR-0011〕 드라이브 루트 바로 아래의 폴더 대상(`D:\Games`)은 선택할 수 없다(`block_reason="drive_root_child"`, 다른 차단 사유가 있으면 그것이 먼저). 실행기 3단계가 드라이브 루트와 직계 자식을 거부하므로 계획이 내놓지 않게 맞췄다. 드라이브 루트 바로 아래의 파일은 어떤 규칙도 대상으로 삼을 수 없다(드라이브 루트에서 시작하는 패턴은 컴파일 때 거부).

**DSL 확장**
- 〔ADR-0011〕 `project_artifact` + `unit: child_dirs`: 일치한 폴더의 각 하위 폴더가 항목이다. `contains_any`와 조건(`min_size_mb`, `min_age_hours`, `project_idle_days`)은 각 하위 폴더에 적용한다. 실행기의 `project_idle_days` 재검사도 같은 프로젝트 폴더(일치한 폴더의 위)를 잰다. `risk: never` 규칙은 예외로 일치한 폴더 자체가 대상이다(폴더 안의 모든 것을 덮는 예전 의미 유지). `unit: child_dirs`는 `path`와 `project_artifact`에서만 받는다. 내장 카탈로그의 `cachedir_tag` 조합은 거부하고, 사용자 파일에서는 예전처럼 무시하며 `user_rule_adjusted` 알림을 낸다(파일 전체를 건너뛰지 않음).
- 〔ADR-0011〕 사용자 override 결과도 schema 교차 검사(`rules.schema.rule_problem`)를 다시 통과해야 한다. never로 조이면 `explain_only`가 되고, `marker_dir` 규칙을 never로 바꾸는 override는 거부한다.
- 〔ADR-0011〕 새 match `marker_dir`: `contains_any`의 리터럴 이름(`*.ext` 불가)을 직접 담은 폴더(스캔 루트 제외). `exclude_ancestors`와 조건을 적용한다. **`explain_only` 또는 `native_command`이고 `never` 미만인 규칙만** 쓸 수 있어 무엇도 선택 가능하게 만들 수 없다(스캔 루트 위의 never 검사도 필요 없다).
- 범주 `game`을 추가했다.

**카탈로그 `games.yaml`**

| 규칙 | 일치 | 등급·동작 |
|---|---|---|
| `game.steam` | `steamapps/common`의 각 하위 폴더(모든 라이브러리) | review, explain_only |
| `game.epic` | `.egstore`를 담은 폴더 | review, explain_only |
| `game.battlenet` | `.build.info` 또는 `.product.db`를 담은 폴더 | review, explain_only |
| `game.riot` | `Riot Games`의 각 하위 폴더 | review, explain_only |
| `game.ea` | `__Installer`를 담은 폴더 | review, explain_only |
| `game.ubisoft` | `Ubisoft Game Launcher/games`의 각 하위 폴더 | review, explain_only |
| `game.gog` | `GOG Galaxy/Games`, `GOG Games`의 각 하위 폴더 | review, explain_only |
| `game.xbox` | `XboxGames`의 각 하위 폴더 중 `Content`가 있는 것 | review, explain_only |
| `game.steam_shadercache` | `steamapps/shadercache` | review, trash, `enabled: false` (검증 뒤 likely_safe) |
| `game.steam_downloading` | `steamapps/downloading` | review, trash, `enabled: false` (검증 뒤에도 review) |
| `cache.nvidia_dx` | `%LOCALAPPDATA%\NVIDIA\{DXCache,GLCache}`, `LocalLow\NVIDIA\PerDriverVersion\{DXCache,GLCache}`의 내용(24시간 경과) | review, trash, `enabled: false` (검증 뒤 safe, 기본 선택 아님) |
| `cache.amd_dx` | `%LOCALAPPDATA%\AMD\{DxCache,DxcCache,GLCache,VkCache}`의 내용(24시간 경과) | review, trash, `enabled: false` (검증 뒤 safe, 기본 선택 아님) |

- 게임 폴더를 직접 지우면 런처가 설치된 것으로 여기고(업데이트·복구 실패), 게임 옆에 둔 DLC나 저장 파일도 사라질 수 있다. 그래서 게임은 옮기지 않고 런처의 제거 방법을 안내한다. `explain_only` 규칙은 실기기 검증 전에도 켜서 배포한다(무엇도 선택 가능하게 만들지 못하고, `trash` 대상 안에 접히면 판정을 더 엄격하게만 만든다). 파일을 옮기는 캐시 규칙은 카탈로그 규약대로 검증 전까지 review + 비활성이다.
- `Program Files (x86)\Steam`처럼 보호 영역 안의 게임은 §6.6의 규칙대로 `source=protected` 권고 finding이 되고 규칙 id와 안내문을 그대로 갖는다(판정은 never. 공간 보기의 표시 등급은 런처 게임 예외로 확인 필요, §10.6).

**보호 항목 설명**: 보호·구조 항목의 쉬운 설명(범주별 제목, "무엇인가 / 왜 / 어떻게")은 판정 계층이 아니라 `session/explain.py`와 `locales`(`space.cat.*`)에 둔다. 판정과 보호 목록은 바뀌지 않는다.

---

## 7. 휴지통 실행기 (Trash Executor): 보안 핵심 모듈

### 7.1 항목별 실행 프로토콜

> 〔M2 리뷰 반영〕 실행기는 대상 **안의** junction·심볼릭 링크·기타 reparse point를 절대 따라가지 않아야 한다. 이를 보장할 수 없는 대상(예: 휴지통 이동 API가 링크 대상을 건드릴 수 있는 경우)은 이동을 거부한다. M2 판정은 스캔이 링크를 따라가지 않았다는 사실에만 기대므로, 이 보장은 M3에서 구현·검증한다.

전용 **STA 스레드**에서 **항목 1개당 IFileOperation 1회**를 수행한다(pywin32, 버전 고정).

1. **핸들 해석**:
   - 핸들의 `scan_uid`가 존재해야 하고, 해당 루트의 현재 스캔이어야 하며, 기본 24시간 이내여야 한다.
   - finding이 `selectable=1`이어야 한다.
2. **정규화와 정체성 확인**:
   - `canonical()`로 다시 열고, (volume serial, file ID)가 스캔 때와 같은지 확인한다. 다르면 **거부**한다.
   - 조상이나 대상이 그사이 reparse point로 바뀌었으면 거부한다.
3. **보호 재검사** (`path_key` 세그먼트 비교 + 파일시스템 탐침):
   - 구조 보호와 보호 목록을 다시 확인한다. 하위에 보호 경로가 있으면 거부한다(`os.path.lexists`로 확인).
   - 그 밖의 거부 조건: 드라이브 루트, 그 직계 자식, 프로필 루트, known folder 루트.
4. **변경 재검사** (디렉터리는 **시간·엔트리 예산 안에서 다시 보행**):
   - 집계(파일 수, 논리 크기, 최신 mtime)가 스캔 때와 다르거나, `scan.started_at` 이후에 수정된 엔트리가 있으면 재확인을 받는다. `--yes`이면 **건너뛴다**.
   - placeholder 후손, `.git`, name-surrogate가 아닌 reparse가 발견되면 거부한다.
   - 규칙 조건(유휴 일수 등)을 다시 평가한다.
   - `target: contents` 규칙은 하위 항목마다 나이·잠금 필터를 다시 적용하고, 걸리는 항목은 "건너뜀"으로 처리한다.
   - **재보행 중 가장 긴 하위 경로가 260자 이상이면 거부한다.** 대상 경로 자체가 짧아도 마찬가지다(M0-S1 E5: 하위에 긴 경로가 있으면 휴지통 대신 영구 삭제로 전환된다).
   - 재보행에서 연 하위 항목 핸들은 실행 전에 모두 닫는다. 하위 항목에 열린 핸들이 있으면 이동이 거부된다(E7).
   - 예산을 초과하면 거부한다.
5. **볼륨 pre-flight** (canonical 경로 기준):
   - `GetVolumePathNameW`가 성공하고 결과가 순수 드라이브 루트 `X:\`일 것, 그리고 그 루트에 대한 `GetVolumeNameForVolumeMountPointW`가 성공할 것. 하나라도 실패하면 거부한다. 폴더 마운트, 드라이브 문자 없는 볼륨, SUBST 디렉터리(결과가 디렉터리 자신으로 나옴)가 여기서 걸린다.
   - 드라이브 문자의 `QueryDosDeviceW`가 `\??\`로 시작하지 않을 것(SUBST 차단, 로컬 대상 포함).
   - DRIVE_FIXED이고 NTFS 또는 ReFS일 것. 원격이 아닐 것.
   - `NoRecycleFiles` 정책(HKCU/HKLM)이 꺼져 있고, NukeOnDelete가 1이 아닐 것.
   - canonical 경로가 **260자 미만**일 것.
   - **누적 크기 ≤ (유효 MaxCapacity − 현재 휴지통 사용량)**. 이 조건이 깨지면 Windows가 오래된 휴지통 항목을 밀어내 영구 삭제하므로 거부한다.
   - `SHQueryRecycleBinW`가 성공했다는 사실만으로 휴지통이 존재한다고 보지 않는다.
6. **중복 멤버**(v0.2): 같은 그룹에서 survivor가 배치에 포함되지 않았는지 확인한다. survivor가 실제로 존재하고, placeholder가 아니며, file ID가 다르고, 메타데이터가 일치해야 한다. 메타데이터가 바뀌었으면 두 파일을 다시 해시한다.
7. **실행**:
   - 플래그: `FOFX_RECYCLEONDELETE | FOF_NOCONFIRMATION | FOF_NOERRORUI | FOF_SILENT | FOFX_EARLYFAILURE`
   - IShellItem은 검증을 마친 canonical 경로로 만든다.
   - sink는 항목마다 `DeleteItem(item, sink)`로 붙인다. pywin32에서는 `pythoncom.WrapObject`로 감싼다.
   - `PreDeleteItem`: **하위 항목 호출을 포함한 모든 호출**에서 `TSF_DELETE_RECYCLE_IF_POSSIBLE`(0x80)이 없으면 `COMException(E_ABORT)`를 **raise**해서 취소한다. pywin32는 반환된 HRESULT를 무시하므로 **값을 반환하는 방식은 금지**한다(M0-S1 E6).
     - 근거: 하위에 긴 경로가 있는 폴더(E5)는 최상위 호출에서는 0x80을 받고, 하위 호출에서만 0x80이 빠진다.
   - `PostDeleteItem`: `SUCCEEDED(hrDelete) && psiNewlyCreated == NULL`이면 영구 삭제가 일어난 것이다. 경보를 남기고 **남은 배치 전체를 중단**한다. 이 검사는 사후 경보일 뿐이므로 **1차 방어선은 pre-flight와 PreDeleteItem**이다.
   - **결과 판정**: `GetAnyOperationsAborted()`는 신뢰하지 않는다(취소해도 False가 나옴). 다음을 모두 확인해야 "휴지통"으로 기록한다: PerformOperations 성공, 대상 부재, `psiNewlyCreated`가 가리키는 `$R` 존재.
     - PerformOperations가 실패해도 아무 일도 없었다고 단정하지 않는다. 대상이 남아 있는지 확인해 "거부(보존)"와 "영구 삭제 후 경보"를 구분해서 기록한다.
   - IShellItem 경로에는 `\?\` 접두를 넣지 않는다(E_INVALIDARG).
   - `FOF_WANTNUKEWARNING`은 UI를 띄워 비대화형 실행을 멈추게 하므로 **의도적으로 쓰지 않는다**. 그 역할은 pre-flight와 sink가 대신한다.
   - 디렉터리는 한 항목으로 이동한다. 같은 볼륨 안에서는 rename으로 처리된다.
8. **감사 기록**: 각 항목의 실행 전후로 `audit.jsonl`에 append한다. 기록 내용: 원래 경로, file ID, 크기, rule_ids, risk, scan_uid, 시각, 휴지통 내 `$R` 이름, 결과.

### 7.2 send2trash를 쓰지 않는 이유

send2trash는 `FOF_NOCONFIRMATION`을 쓰면서 영구 삭제 경고를 끈다. 그래서 휴지통으로 갈 수 없는 위치에서는 **아무 오류 없이 영구 삭제될 수 있다**(⚠ M0-S1에서 재현). Windows에서는 직접 구현한 실행기만 쓴다. Tier 2(macOS/Linux)의 `clean`은 v0.1에서 비활성이다.

### 7.3 `clean` 상호작용 사양

**미리보기 (기본 동작)**
- 규칙(rule_id)별로 묶어서 보여준다. AI 해석 항목은 별도 그룹 "AI 참고 · REVIEW"로 묶는다.
- 각 그룹 행에 표시하는 것: 위험도 텍스트 라벨, 항목 수, 배타적 GB / 공유 GB, 재생성 안내, 상위 3개 경로(펼치기 가능).
- 실행 계획 요약: "휴지통 한도 X GB 중 Y GB 사용 중 → 이번에 N개(A GB) 이동 가능, M개(B GB)는 한도 초과로 제외(대안 안내)"
- 제외된 항목과 그 사유도 표시한다. 예: "Edge 실행 중(msedge.exe 3개) — 종료하면 1.2 GB 추가", "경로가 너무 김 — 상위 폴더 선택", "관리자 권한 필요 — Disk Cleanup".

**선택 문법** (프롬프트와 플래그에서 동일)

| 입력 | 의미 |
|---|---|
| `1-5,8` | 번호 범위 |
| `g2` | 그룹 |
| `-g2.3` | 그룹 안의 특정 항목 제외 |
| `safe` | safe 등급 일괄 |
| `none` | 선택 해제 |
| `?` | 도움말 |

- 플래그: `--risk safe|likely_safe`, `--rule <id>`, `--category <c>`, `--select <handles>`, `--exclude <handles>`
- 와일드카드와 그룹 선택은 `bulk_ok=1`(규칙 출처) 항목에만 적용된다. REVIEW 항목은 **핸들로 하나씩만** 고를 수 있다.
- 화살표 키 전용 선택기는 쓰지 않는다(접근성).

**실행 확인**
- 확인 화면에 rule id(또는 "규칙 없음 — AI 추정")와 레이블 템플릿을 보여준다. **LLM이 쓴 자유 텍스트는 확인 화면에 표시하지 않는다.**
- 10 GB 또는 1,000개를 넘으면 `yes`를 타이핑해야 한다.
- **비대화형**: `--select <handles> --yes`.
  - 4단계(변경 재검사)의 재확인 조건에 걸리면 항상 **건너뛴다**.
  - 임계치를 넘으려면 `--max-bytes`/`--max-items`를 명시해야 한다.
  - sync root 항목은 `--allow-sync-root`가 필요하다.
  - 정수 id만 넣는 방식은 대화형에서만 허용한다.

**기록과 복원**
- `history`: 각 항목의 원래 경로, 휴지통 내 위치, 그 `$R`이 아직 존재하는지, Storage Sense 휴지통 자동 정리 설정(일수)을 보여준다.
- `restore <id>`: v0.1.x에서 셸 undelete verb로 구현한다. `FOF_RENAMEONCOLLISION`을 쓰고 `NOCONFIRMATION`은 쓰지 않는다. 구현되기 전까지는 명령을 노출하지 않는다.

### 7.4 권한 정책

- 스스로 권한을 상승시키지 않는다.
- `TokenElevation`이 참이면 `clean`을 거부한다. 거부 메시지와 `doctor`에 우회 방법을 안내한다: 일반 터미널 사용, `runas /trustlevel:0x20000 "<tool> clean ..."`, UAC가 꺼진 환경 진단.
- 관리자 권한이 필요한 정리 항목은 `explain_only`로 처리한다.

### 7.5 품질 기준

- `trash/` 모듈은 **분기 커버리지 100%**를 요구한다.
- **VM 통합 테스트**(자체 호스팅 러너 또는 수동 릴리스 체크리스트)에서 다음 상황을 모두 거부하는지 확인한다: SMB 공유, FAT32 USB, NukeOnDelete, MaxCapacity 초과, 로컬 대상 SUBST, 폴더 마운트 볼륨, NoRecycleFiles 정책, 260자를 넘는 파일과 하위 경로가 260자를 넘는 디렉터리. GitHub 호스티드 러너에서는 이 중 일부만 가능하다.
- 〔M3 구현 결정〕 실제 휴지통을 쓰는 통합 테스트는 `tests/test_trash_recycle_real.py`에 두고 `WHEREISMYGB_TEST_RECYCLE=1`일 때만 실행한다. 기본 테스트는 COM·볼륨·레지스트리를 모두 가짜로 바꿔 휴지통에 아무것도 보내지 않는다.

### 7.6 M3 구현 결정 (2026-11-04) 〔M3 구현 결정〕

§7.1–7.4를 구현하면서 문서에 없던 부분을 다음과 같이 정했다. 코드 위치는 `src/whereismygb/trash/`, `cli/clean_cmd.py`, `cli/history_cmd.py`이다.

**정체성 (2단계)**
- 〔M3 구현 결정〕 스캔은 판정 직후 선택 가능한 `trash` finding마다 (volume serial, file ID)를 한 번씩 재서 `dir.file_id`/`file.file_id`에 기록한다(속성 전용 열기, placeholder·reparse 미추적). 이 값이 없는 finding(M3 이전 스캔, 측정 실패)은 `identity_unknown`으로 거부한다.
- 〔M3 구현 결정〕 조상 검사는 드라이브 루트 아래 **모든** 조상을 부모 목록(`FindFirstFileExW`)으로 확인하고, reparse이거나 placeholder인 조상이 하나라도 있으면 거부한다. 그래서 Cloud Files 태그가 붙은 OneDrive 루트 아래 항목은 `--include-sync-roots`, `--allow-sync-root`를 줘도 지금은 거부된다(fail closed).

**보호 재검사 (3단계)**
- 〔M3 구현 결정〕 M2의 `base_structural_keys`·`build_protected`·`dir_protection`·`file_protection`을 그대로 쓴다. 대상 경로 자체에 `AppData\{Local,Roaming,LocalLow}` 구조가 있으면 그 위를 프로필로 보고 같은 항목을 적용한다(M2의 스캔 루트 위 프로필 탐지와 같은 규칙). 대상 아래에 있는 보호 키는 모두 lexists로 확인한다.
- 〔M3 구현 결정〕 레지스트리 sync root 안이거나 조상에 동기화 마커가 있는데 finding이 `sync_root=0`이면 거부한다(`sync_root_changed`). 재보행 중 동기화 마커 이름을 만나도 같다.

**재보행 (4단계)**
- 〔M3 구현 결정〕 대상 안의 reparse point는 태그와 무관하게 **모두** 거부한다(junction, symlink뿐 아니라 WOF·dedup·벤더 태그 포함). 기본 예산은 20만 엔트리·60초다.
- 〔M3 구현 결정〕 규칙 조건은 **주 규칙(rule_ids[0])만** 다시 평가한다(병합된 내부 규칙의 조건은 스캔 때 이미 만족했다). `min_age_hours`는 새로 본 최신 mtime으로, `project_idle_days`는 프로젝트 폴더 자신의 mtime과 **직속 엔트리**의 mtime(대상 가지 제외)으로 판정한다. M2처럼 형제 하위 트리 전체를 보지는 않는다(재보행 범위를 대상으로 한정하기 위해). `min_size_mb`는 다시 보지 않는다(작아져도 위험이 늘지 않음).
- 〔M3 구현 결정〕 잠금 필터는 `target: contents` 규칙 항목에만 적용한다. 파일을 `DELETE` 접근·전체 공유로 열어 보고 실패하면(공유 위반 포함) 사용 중으로 보고 건너뛴다. 핸들은 즉시 닫는다.
- 〔M3 구현 결정〕 "바뀜" 판정: 폴더는 파일 수·논리 크기가 스캔과 다르거나, 어느 엔트리든 mtime이 `scan.started_at`(초 단위) 이후면 바뀐 것으로 본다. 파일은 크기·mtime이 다르면 바뀐 것이다.

**볼륨 pre-flight (5단계)**
- 〔M3 구현 결정〕 BitBucket 키에 `MaxCapacity`가 없으면 기본값을 추정하지 않고 거부한다(`capacity_unknown`). `RecycleBinSize` 정책(%)이 있으면 HKCU·HKLM 값 중 작은 쪽을 적용해 둘 중 작은 용량을 쓴다. `NoRecycleFiles`·`NukeOnDelete`·`MaxCapacity`·`RecycleBinSize`가 정수가 아닌 형식(REG_SZ 등)이면 알 수 없는 설정으로 보고 그 볼륨을 거부한다(`policy_unknown`). 항목 크기는 max(논리 크기, 할당 크기)로 계산하고, 같은 볼륨에서 이번 실행에 받아들인 크기를 누적한다. 현재 사용량은 `SHQueryRecycleBinW("X:\")`로 해당 볼륨만 읽는다.
- 〔M3 구현 결정〕 미리보기의 휴지통 한도 줄은 같은 검사를 파일을 건드리지 않고 시뮬레이션한 결과다.

**실행·판정 (7단계)**
- 〔M3 구현 결정〕 sink는 PreDeleteItem 외에 PreMove/PreCopy/PreRename/PreNewItem이 오면 휴지통 이동이 아니므로 모두 E_ABORT로 취소한다.
- 〔M3 구현 결정〕 "휴지통"은 PerformOperations 성공, 경보 없음, 대상 부재, `psiNewlyCreated` 경로가 **대상과 같은 드라이브의 `X:\$Recycle.Bin\`** 아래에 실제로 존재할 때만이다. 대상이 사라졌는데 이 조건이 깨지면 영구 삭제 경보로 기록하고 배치를 중단한다. 대상이 남아 있는데 PostDeleteItem 경보가 났어도(E5) 배치를 중단한다.
- 〔M3 구현 결정〕 `audit.jsonl`에는 실제로 실행한 항목만 before/after 두 줄을 쓴다(검사에서 거부된 항목은 화면에만 보인다). before 줄을 쓰지 못하면 그 항목을 실행하지 않고, before/after를 쓰지 못하면 남은 배치를 중단한다.
- 〔M3 구현 결정〕 elevation 조회가 실패하면 elevated로 본다(거부).

**`clean` 상호작용 (§7.3)**
- 〔M3 구현 결정〕 선택 문법은 대화형 프롬프트 전용이며 `bulk_ok` 항목만 추가한다. REVIEW 항목은 번호로 지정하면 오류이고, 범위·그룹·`safe`는 건너뛴다. REVIEW는 `--select <핸들>`로만 고른다. 제외(`-...`)는 번호·범위·그룹·`-safe` 모두 **선택된 모든 항목**(REVIEW 포함)에 적용된다(리뷰 반영).
- 〔M3 구현 결정〕 한 번의 `clean`은 스캔 하나만 다룬다: 첫 번째로 해석되는 `--select` 핸들의 스캔, 없으면 가장 최근 완료 스캔. 다른 스캔의 핸들은 제외 목록에 사유와 함께 나온다. `--select` 항목은 `--risk`/`--rule`/`--category` 필터와 무관하게 포함된다.
- 〔M3 구현 결정〕 초기 선택: `--select`가 있으면 그 핸들만, 필터만 있으면 필터에 걸린 `bulk_ok` 항목 전부, 아무것도 없으면 `default_selected` 항목이다. `--exclude`가 마지막으로 뺀다.
- 〔M3 구현 결정〕 `--yes`는 `--execute`와 함께일 때만 실행하며 `--select`가 필수다. 이때 `--max-items`/`--max-bytes`를 주지 않으면 1,000개/10 GB가 한도다. `--max-*`는 대화형에서도 상한으로 작동한다. `--yes`만 주면 미리보기다.
- 〔M3 구현 결정〕 `requires_closed`는 finding의 모든 rule_id를 보고, 프로세스 목록을 얻지 못하면 해당 항목을 "앱 실행 중(목록 없음)"으로 제외한다. 미리보기와 실행 직전에 두 번 확인한다.
- 〔M3 구현 결정〕 종료 코드: 모두 이동 0, 일부 거부·건너뜀이거나 `--select` 핸들 일부를 쓸 수 없으면 4, 영구 삭제 경보·시간 초과·중단(Ctrl+C) 1, 실행 전 거부(관리자, 비 Windows, 오래된 스캔, 한도 초과) 3, 쓸 수 없는 `--exclude` 핸들(형식 오류, 다른 스캔, 없는 finding) 2. `--exclude`는 조용히 무시하지 않고 핸들 목록과 함께 실행 전체를 거부한다.

**독립 안전 리뷰 반영 (2026-11-04)**

- 〔M3 구현 결정〕 정체성 재확인: 재보행(최대 60초) 뒤에 대상이 바뀌는 경우를 막으려고, `before` 감사 기록을 쓴 **직후, IFileOperation 직전**에 2단계의 가벼운 검사(대상 존재, reparse·placeholder 아님, 종류, canonical 키, 조상 reparse 없음, volume serial·file ID 일치)를 다시 한다. 실패하면 `after`에 거부로 기록한다. IShellItem은 이 검사에서 확인한 canonical 경로로 만든다. 남는 창(검사와 셸 호출 사이)을 닫기 위해 조상 폴더를 `FILE_SHARE_DELETE` 없이 열어 두는 방법은 **후속 과제**다. M0-S1 E7은 공유 R|W|D 핸들만 측정했으므로, 공유 삭제 없는 조상 핸들이 같은 볼륨 rename(휴지통 이동) 자체를 막는지 먼저 측정해야 한다.
- 〔M3 구현 결정〕 260자 한도는 Python 코드 포인트가 아니라 **UTF-16 코드 단위**(`utf16_len`)로 센다(BMP 밖 문자는 2). 대상, 재보행의 모든 하위 경로, 볼륨 pre-flight, 미리보기 제외에 같은 함수를 쓴다.
- 〔M3 구현 결정〕 셸 호출이나 결과 판정 중 Ctrl+C·예외가 오면 파일 시스템만 보고 상태를 판정해(`target_present`) `after`를 결과 `interrupted`로 쓰고, 대상이 사라졌으면 "휴지통을 확인하세요" 경보를 출력한 뒤 예외를 다시 던진다. 프로세스가 죽어 `after`가 없는 `before`(같은 batch·seq)는 `history`에 "중단됨 - 휴지통을 확인하세요"로 나온다.
- 〔M3 구현 결정〕 시간 제한: 항목당 셸 호출 600초, STA 스레드 시작·종료 대기 60초. 시간을 넘기면 결과 `timeout`으로 `after`를 쓰고 배치를 중단한다. 멈춘 스레드는 daemon이라 버려지고, 데이터 폴더 락은 정상적으로 풀린다. 그 recycler는 더 이상 작업을 받지 않는다.
- 〔M3 구현 결정〕 셸이 성공을 보고했고 `$R`가 존재하는데 같은 경로에 **다른 file ID**의 항목이 다시 생겼으면(예: 곧바로 재생성된 `__pycache__`) "휴지통"으로 기록하고 "이동 후 다시 만들어짐"을 남긴다. file ID가 같으면 이동되지 않은 것이므로 거부다.
- 〔M3 구현 결정〕 실행 시점에 1단계 스캔 게이트(현재 스캔인지, 24시간 이내인지)를 **항목마다** scan.db에서 다시 확인하고, 실행 중인 프로세스 목록도 항목마다 새로 읽는다.
- 〔M3 구현 결정〕 `target: contents` 하위 항목이 나이 조건이나 잠금 필터에 걸리면 §7.1 4단계대로 **건너뜀(SKIPPED)**으로 기록한다. 그 밖의 규칙 조건 위반은 거부다.
- 〔M3 구현 결정〕 `history`는 감사 기록의 `$R` 경로가 정확히 `X:\$Recycle.Bin\<SID>\$R...` 형식이고 로컬 고정 드라이브일 때만 존재 여부를 확인한다. 그 밖의 경로(UNC 등)는 건드리지 않고 "알 수 없음"으로 둔다. JSON이 아니거나 시각·크기·경로가 잘못된 줄(NaN·Infinity·범위 밖 값 포함)은 건너뛰고 개수를 표시한다.
- 〔M3 구현 결정〕 저장소 센스: 머신 정책 `HKLM\SOFTWARE\Policies\Microsoft\Windows\StorageSense`(`ConfigStorageSenseGlobal`, `ConfigStorageSenseRecycleBinCleanupThreshold`)이 HKCU 값보다 우선한다. 저장소 센스가 휴지통을 N일 후 비우면 미리보기의 휴지통 한도 줄, 확인 화면, `--yes` 출력에 "약 N일 동안만 복원 가능"을 표시한다(읽기 전용).

---

## 8. AI 분석 계층

> 〔AI 구현 결정〕 2026-11-20 구현(ADR-0014)이 이 장과 다른 점은 §8.8에 정리했다. 〔AI GUI 결정〕 설정 화면·동의 창·결과 화면의 AI 표시는 §10.5의 "AI 세부 분류 화면"에 있다.

### 8.1 클러스터 선택

- **residual(D)** = `agg_alloc(D)`에서 규칙 매칭·보호·placeholder·사용자 표시가 붙은 후손의 할당을 뺀 값.
- **절대 선택하지 않는 컨테이너**: 스캔 루트, 구조 루트, 보호 경로의 조상. 이런 노드는 항상 아래로 내려간다.
- 위에서 아래로 내려가며, residual ≥ T(기본 500 MB)인 **선택 가능한 자식**이 있으면 그쪽으로 내려간다. 그런 자식이 없는 노드를 선택하고, **선택된 노드 아래로는 더 내려가지 않는다**(서로 겹치지 않는 절단면).
- 부모에 남은 residual이 T 이상이면 "X의 개별 파일들"이라는 정보 항목을 만든다. 이 항목은 선택할 수 없다.
- known folder 내용, Steam/Epic 라이브러리, Pictures/Videos는 저비용 규칙으로 미리 `keep`/`explain_only` 레이블을 붙이고 LLM에 보내지 않는다.
- **상한**: 로컬 상위 20개(크기순), 클라우드 상위 200개. 상한 때문에 제외된 개수는 보고서에 표시한다.
- `report`는 먼저 "미분류 N개, 합계 X GB"를 보여준다. 이 값이 작으면 `analyze`를 권하지 않는다.

### 8.2 Feature Builder

```
id: f3
path: %USERPROFILE%\Documents\<D:7f3a9c01>\exports      # remote/loopback이면 마스킹
size_bucket: 1-5GB · files_bucket: 1k-10k · depth: 4
ext_top5: .mp4 60%, .png 20%, .json 10%, .txt 5%, .zip 5%
age_bucket: newest >1y (스캔 시각 기준)
markers: none · git_repo: no · has_exe: no · sync_root: yes
children(sample): <D:1b2c4d5e>, renders, cache
```

폴더 이름은 데이터로만 다룬다. 제어문자를 제거하고 64자로 자른다. 열거형 문자열이나 명령형 문장이 포함된 이름은 레이블을 `unknown`으로 강제한다.

### 8.3 출력 계약

| LLM label | 표시 배지 | 비고 |
|---|---|---|
| `regenerable_cache` | REVIEW · AI: 재생성 가능 캐시 추정 | |
| `build_or_dependency_artifact` | REVIEW · AI: 빌드 산출물·의존성 추정 | |
| `installer_or_download_leftover` | REVIEW · AI: 설치파일·다운로드 잔여물 추정 | |
| `old_backup_or_archive` | REVIEW · AI: 오래된 백업·아카이브 추정 | |
| `ml_model_or_dataset` | REVIEW · AI: ML 모델/데이터셋 (재다운로드 가능하나 대용량) | 신규 |
| `installed_software_or_sdk` | REVIEW · AI: 설치된 소프트웨어/SDK — 제거 프로그램 사용 권장 | 신규 |
| `media_or_game_library` | REVIEW · AI: 미디어·게임 라이브러리 — 보존 권장 | |
| `app_data_keep` / `user_content_keep` | REVIEW · AI: 유지 권장 | `risk`는 review 그대로이며 배지와 정렬만 바뀐다 |
| `unknown` | REVIEW · 직접 검토 | |

- **confidence**는 `low | med | high`. 사용자 콘텐츠 신호(문서·사진·미디어 비율이 높고 마커가 없음)가 있으면 confidence를 `low`로, 레이블을 `user_content_keep`이나 `unknown`으로 상한을 건다.
- **표시 설명** = 레이블별 번역 템플릿(ko/en) + rule `regeneration_note` + (보조) LLM reason. 로컬 0.8B 프로필은 레이블과 confidence만 출력하고 설명은 템플릿에 맡길 수 있다.
- 프롬프트에서는 `label`을 `reason`보다 먼저 쓰게 한다.
- **정직한 한계**: 프롬프트 인젝션이나 환각은 **선택 가능 여부를 바꿀 수 없다.** 하지만 설명과 정렬은 오도할 수 있다. 그래서 크기순 정렬, 확인 화면에서 자유 텍스트 제외, 개별 선택 강제로 완화한다.

**프로필**

| 항목 | 로컬 | 클라우드 |
|---|---|---|
| 요청당 폴더 수 | 1 (단일 객체 스키마) | 10–25 (`items[]`) |
| 출력 제약 | GBNF/json_schema, reason `maxLength` 80자 | 네이티브 structured output, 공통 부분집합 스키마 |
| 토큰 상한 | `max_tokens` ≈ 140 | ≈ 60×n + 100 + `reasoning_overhead` |
| 동시성 | 1–2 슬롯 | 기본 4, AIMD |

### 8.4 LLMBackend와 어댑터

> 〔AI 구현 결정〕 프로토콜은 동기식이고(GUI가 작업 스레드에서 돌린다), Claude는 공식 `anthropic` SDK, OpenAI 호환은 표준 라이브러리 `http.client`로 구현했다(httpx 직접 어댑터가 아니다). 자세한 내용은 §8.8.

```python
class LLMBackend(Protocol):
    name: str
    endpoint_class: Literal["bundled", "loopback", "remote"]
    capabilities: BackendCaps
    async def classify(self, batch: list[FolderFeatures]) -> list[Classification]: ...
    def estimate_cost(self, batch_sizes: list[int]) -> CostEstimate | None: ...
```

| 어댑터 | 대상 |
|---|---|
| `LlamaServerBackend` (기본, `bundled`) | 번들 엔진 (§8.5) |
| `OpenAICompatBackend` | OpenAI, Gemini(OpenAI 호환 엔드포인트), Ollama, LM Studio, vLLM. quirks 프로필로 차이를 흡수한다: `schema_style`, `send_sampling_params`, `reasoning_param`, **`max_tokens_param`**(max_tokens / max_completion_tokens), **`reasoning_overhead_tokens`**, `extra_headers`, `max_concurrency` |
| `AnthropicBackend` | `/v1/messages` 네이티브. `thinking: disabled`, `output_config.format` json_schema, 샘플링 파라미터는 보내지 않는다 |

- **httpx로 REST를 직접 호출한다.** LiteLLM과 공식 SDK에는 의존하지 않는다.
- **폴백 단계**: `json_schema` → `json_object` → 프롬프트 지시만. 400 응답은 메시지로 분류한다. 스키마 관련 400만 폴백 단계를 내려가고, 그 외 400은 설정 오류로 보고 즉시 중단한다.
- **재시도**: 네트워크 오류, 408, 409, 429, 5xx, 529에 대해 지수 백오프와 full jitter를 적용한다(1 s 시작, 최대 60 s, 5회). `retry-after`를 지킨다. 401/403은 즉시 중단한다. 컨텍스트 초과면 배치를 절반으로 줄인다.
- **비용 가드**:
  - 기본 `max_cost`는 **$1**(설정 가능).
  - 실행 전 추정치에 재시도와 thinking 오버헤드 계수를 포함한다.
  - 실행 중에는 응답의 `usage`(reasoning 포함)로 **실제 누적 비용**을 계산한다. 누적 비용과 진행 중 요청의 예약분이 상한을 넘으면 즉시 중단한다.
  - 가격표에 없는 모델이면 명시적인 `--max-cost`나 대화형 확인이 필요하다. 비대화형이면 거부한다.
- 클라우드 기본 모델과 가격은 데이터 파일로 관리한다(`last_verified` 포함, 사용자가 덮어쓸 수 있음). 2026-11 조사 기준으로 저가 모델로 폴더 200개를 처리하면 약 $0.01–0.05다.
- Batch API는 쓰지 않는다.
- ⚠ M0-S6: 출시 전 각 provider 기본 모델에 실제 요청을 보내는 스모크 테스트.

### 8.5 로컬 엔진: 직접 빌드·서명한 llama-server (ADR-0002)

> 〔AI 구현 결정〕 서명 없는 프리뷰는 업스트림 llama.cpp b12360 `win-cpu-x64`를 빌드 때 번들한다(ADR-0014). 직접 빌드·서명은 `v0.1.0`의 목표로 남는다.

- llama.cpp를 고정 태그로 **우리 CI에서 직접 빌드**한다: `GGML_NATIVE=OFF`, `GGML_BACKEND_DL=ON`, `GGML_CPU_ALL_VARIANTS=ON`. 그리고 서명한다.
  - exe zip에 포함한다.
  - PyPI에는 플랫폼 wheel `<tool>-engine`으로 올린다. Windows x64에서는 **기본 의존성**(환경 마커 사용)이고, 다른 플랫폼에서는 extra `[local]`이다.
- **실행 사양**:
  - `--host 127.0.0.1 --port <무작위>`. 포트 바인딩 경합 시 재시도한다.
  - API 키는 **환경변수**로 전달한다(명령줄로 넘기지 않음). 엔진에 넘기는 환경에서는 provider 키 변수를 제거한다.
  - `-c 4096 -np 1..2`, `-t max(1, 물리코어/2)`, `--cache-prompt`, `--mmproj` 미사용.
  - 프로세스 우선순위는 BELOW_NORMAL에 EcoQoS를 적용한다. Job Object로 부모와 수명을 묶고 CPU 상한도 옵션으로 둔다.
  - 유휴 시간이 지나거나 배터리로 전환되면 엔진을 종료한다.
- **장애 격리**: 엔진 시작이 실패하면 원인을 진단해 안내한다. 원인 후보: AVX 미지원, VC++ 런타임 누락, Smart App Control 차단. 이후 **규칙 전용 모드로 폴백**하고 Ollama/LM Studio 연결 방법을 함께 안내한다.

### 8.6 모델 관리

| 티어 | 모델 (조사 시점) | GGUF 출처 | 크기 (Q4_K_M) | 조건 | 라이선스 |
|---|---|---|---|---|---|
| 기본 | Qwen/Qwen3.5-2B | unsloth/Qwen3.5-2B-GGUF @ 커밋 고정 | 1.28 GB | RAM ≥ 8 GB | Apache-2.0 |
| 저사양 | Qwen/Qwen3.5-0.8B | unsloth/Qwen3.5-0.8B-GGUF @ 커밋 고정 | 0.53 GB | RAM < 8 GB | Apache-2.0 |
| 옵트인 | Qwen3.5-4B / Gemma 4 E2B | 각 GGUF 저장소 @ 커밋 고정 | 2.7–3.1 GB | 사용자 선택 | Apache-2.0 |
| 옵트인 (한국어) | kakaocorp/kanana-1.5-2.1b-instruct | **프로젝트가 직접 양자화·호스팅** | ≈ 1.3 GB | 사용자 선택 | Apache-2.0 |

> 원안은 "0.5B~1B"였지만 기본값을 2B로 올렸다(MMLU-Redux 69.2 대 48.5, IFEval 61.2 대 52.1). 최종 결정은 ⚠ M0-S3 평가로 확정한다. 자동 다운로드는 Apache-2.0/MIT 모델만 대상으로 한다.

- **매니페스트**: 서명된 릴리스에 포함된다. 항목: repo, 커밋 고정 revision, 파일, 크기, sha256, 라이선스.
- **다운로드 절차**:
  1. 라이선스, 크기, **설치 위치**를 보여주고 동의를 받는다. C: 여유 공간이 10% 미만이면 여유 공간이 가장 많은 볼륨을 제안한다.
  2. 자기 소유 디렉터리에 `.part`로 받는다(Range 재개 지원).
  3. sha256과 크기를 검증하고 `os.replace`로 교체한다.
  4. GGUF 헤더를 확인한다.
- **폐쇄망**: `model import <file.gguf>`로 가져오고 같은 검증을 거친다.
- 미러 폴백 소스로 프로젝트 HF 저장소나 GitHub Release를 둔다.
- `report`는 도구 자신이 쓰는 공간(모델, DB)을 표시한다. 분석이 끝나면 `model remove`를 제안한다.

### 8.7 프라이버시: endpoint locality 기반 마스킹

| endpoint_class | 판정 기준 | 기본 마스킹 | 동의 |
|---|---|---|---|
| `bundled` | LlamaServerBackend만 | off (원문 사용) | 불필요 |
| `loopback` | host가 127.0.0.0/8 또는 ::1로**만** 해석될 때 | `balanced` | 엔드포인트별 1회 |
| `remote` | 그 외 전부 (LAN, 사설 IP, 해석 실패 포함) | `balanced` | 엔드포인트별 1회. Gemini는 매번 첫 사용 시 무료 티어 데이터 사용 경고 |

- `off`로 완화하려면 엔드포인트별 설정(`[endpoints."http://host:port"] privacy = "off"`)과 host를 명시한 새 동의가 필요하다. URL이 바뀌면 무효가 된다.
- 동의 기록은 `state.db.consent`에 (provider, host, privacy_level) 단위로 저장한다. 비대화형 실행에서 해당 기록이 없으면 **거부**한다.

**마스킹 절차**

1. **신원 토큰 수집**: `%USERNAME%`, 프로필 폴더 이름, `%USERDOMAIN%`, 컴퓨터명, OneDrive 계정의 `UserEmail`·`DisplayName`·테넌트명. 선택적으로 git `user.name`/`user.email`도 수집한다. 한글 이름도 포함한다.
2. **루트 치환과 신원 치환을 먼저 수행한다**: `%USERPROFILE%`, `<USER>`, `<ORG>`, `<EMAIL>`, `<NUM>`.
3. **유지 목록**: known folder, 개발·캐시 디렉터리명, 내장 벤더 목록, 그리고 로컬 Program Files 폴더명과 HKLM Uninstall `DisplayName` 중 **내장 벤더 목록에 있는 것만**. Publisher 필드와 HKCU 항목은 쓰지 않는다. 신원 토큰이 들어간 항목은 제거한다. **마스킹이 항상 유지 목록보다 우선한다.**
4. **형태 토큰**: `<GUID>`, `<HEX>`, `<DATE>`, `<VER>`, `<YEAR>`.
5. **그 외**: `<D:xxxxxxxx>` / `<F:xxxxxxxxxx>.ext` (HMAC-SHA256, 디렉터리 8 hex, 파일 10 hex). 같은 요청 안에서 충돌하면 길이를 늘린다. 평문 해시는 쓰지 않는다.
6. **비밀키**: `secret.key` 파일(사용자 전용 ACL, `key_id` 포함). 회전하면 캐시가 무효화된다. keyring이 없는 환경에서도 동작한다.

**역치환**
- 역매핑 표를 저장하지 않는다. 표시할 때 해당 클러스터의 경로 세그먼트와 표본 자식 이름으로 HMAC 토큰을 **다시 계산해** 치환한다.
- 해석되지 않는 토큰(모델이 지어낸 것, 이름이 바뀐 것, 비밀키가 없는 경우)은 "(폴더)"나 "(파일)"로 표시한다.
- 투명성: `--show-payload`로 전송 내용을 볼 수 있다. 문서에는 "마스킹은 위험을 줄이지만 0으로 만들지는 않는다"고 명시한다.

**캐시 키**

```
sha256(canonical_json(bucketed payload as sent)
       + backend + endpoint_class + model/quant
       + prompt_version + schema_version + privacy_level + key_id + lang)
```

- 정확한 수치는 프롬프트에만 넣는다. 키에는 버킷만 넣어서 재스캔할 때 재사용률을 높인다.
- 같은 실행 안에서 같은 키는 한 번만 요청한다. 결과가 30일을 넘거나 버킷이 바뀌면 재분석한다.

### 8.8 AI 구현 결정 (2026-11-20) 〔AI 구현 결정〕

phase 3 slice A(ADR-0014)를 구현하면서 §8.1–8.7과 다르게 정하거나 문서에 없던 부분이다. 코드는 `src/whereismygb/llm/`, `session/advisory.py`이다. GUI(slice B)는 §10.5 〔AI GUI 결정〕에 있다.

- 〔AI GUI 결정〕 §8.6의 "라이선스, 크기, 설치 위치를 보여주고 동의를 받는다"는 설정 화면의 다운로드 동의 창이 한다(여유 공간도 보여 주지만, C: 10% 미만일 때 다른 볼륨을 제안하는 기능은 아직 없다: "위치 바꾸기"로 사용자가 직접 고른다). §8.7의 `--show-payload`는 GUI의 동의 창이 첫 요청 그대로를 보여 주는 것으로 대신한다. §8.5의 유휴 종료는 GUI의 60초 타이머가 `check_idle()`을 부른다.

**대상과 표시 (§8.1, §8.3)**
- 〔AI 구현 결정〕 대상은 §8.1의 residual 클러스터 절단면이 아니라 **공간 보기의 항목**이다(ADR-0011). 규칙이 설명하지 못하는(`subcategory_source == "none"`) **100 MiB**(`LIST_MIN_BYTES`) 이상 항목이며, 보호·구조·위험 항목은 제외한다. 폴더와 큰 파일 모두 대상이다. 상한(로컬 20, 클라우드 200)과 건너뛴 개수 보고는 §8.1과 같다.
- 〔AI 구현 결정〕 표시는 "REVIEW · AI: …" 배지가 아니라 공간 보기의 세부 분류 자리에 "AI 추정 · <분류 이름>"이다. 등급(안전/확인 필요/위험)은 규칙이 정한 그대로다. `SpaceItem.advisory_label`(템플릿 글만), `advisory_description`(템플릿 + 확신 + 모델 이유), `advisory_code`에 담고, `session.advisory.apply_advisory`가 표시할 때만 합친다. 등급·`movable`·`preselected`·`bulk_ok`가 바뀌지 않음은 속성 기반 테스트로 확인한다.
- 〔AI 구현 결정〕 사용자 콘텐츠 상한: 문서·사진·영상·음악 확장자가 할당 바이트의 60% 이상이고 마커가 없으면 레이블은 `user_content_keep`(이미 `unknown`이면 그대로), confidence는 `low`다.
- 〔AI 구현 결정〕 이름이 레이블 문자열이나 명령형 문장(`ignore previous`, `you are`, `"label":` 등)을 담으면 요청을 보내지 않고 그 자리에서 `unknown`으로 둔다.

**백엔드 (§8.4)**
- 〔AI 구현 결정〕 Claude: `client.beta.messages.create`, `output_config.effort = "low"`, `output_config.format` 원시 JSON 스키마(`messages.parse`는 pydantic이 필요해 쓰지 않는다). `thinking`은 보내지 않는다(Claude Opus 5.5에서 `disabled`와 `budget_tokens`는 400). 서버 측 거절 폴백 `fallbacks: "default"`(베타 `server-side-fallback-2026-07-01`)를 켜되 Claude Haiku 5.5에는 보내지 않는다. 재시도는 러너가 한다(SDK `max_retries=0`, 아래 구현 결정). 비용은 `usage.iterations`가 있으면 시도마다 그 모델 가격으로, 가격을 모르는 폴백 모델은 표의 가장 비싼 가격으로 계산한다.
- 〔AI 구현 결정〕 OpenAI 호환: `POST <base>/v1/chat/completions`(기본 URL이 `/v1`이나 `/openai`로 끝나면 `/chat/completions`만 붙인다). 400·422 중 메시지가 `response_format`·스키마에 관한 것만 사다리를 내려간다. 재시도는 1초 시작, 최대 60초, 모두 5회, full jitter, `retry-after`(초)를 지킨다. API 키는 다른 컴퓨터로 평문 HTTP를 통해 보내지 않는다(`insecure`).
- 〔AI 구현 결정〕 출력 스키마는 로컬이 단일 객체(`maxLength` 80 포함), 클라우드가 `{"items": [...]}`이며 클라우드는 공통 부분집합(길이 키워드 없음)을 보낸다. 검증은 pydantic 없이 손으로 한다.
- 〔AI 구현 결정〕 가격을 모르는 모델은 사용자가 비용 상한을 직접 정했을 때만 쓰고, 그때는 표의 가장 비싼 가격을 가정한다. 비용 가드는 다음 요청의 최악 비용(입력 추정 + `max_tokens` 전부)이 상한을 넘기면 보내기 전에 멈춘다.

**로컬 엔진과 모델 (§8.5, §8.6)**
- 〔AI 구현 결정〕 엔진 위치는 `WHEREISMYGB_ENGINE_DIR` 또는 앱 exe 옆 `engine\`. 옵션은 `--reasoning off --no-webui`를 더했고, API 키는 b12360 README에 적힌 `--api-key`의 환경 변수 `LLAMA_API_KEY`로 넘긴다. `--cache-prompt`는 기본값(켜짐)이라 따로 주지 않는다. 배터리 전환 시 종료와 CPU 상한은 아직 없다. 유휴 종료는 GUI가 `check_idle()`을 주기적으로 부른다.
- 〔AI 구현 결정〕 모델 폴더는 기본 `<data>\models`, 재지정은 상위 루트만 받아 `<root>\whereismygb-models`(소유 마커)를 쓴다. 여유 공간은 남은 바이트 + 1 GiB를 요구한다(§8.6의 "C: 10% 미만이면 다른 볼륨 제안"은 GUI 몫). 미러 폴백과 `model import`는 아직 없다.

**프라이버시와 저장 (§8.7, §5.4, §9.1)**
- 〔AI 구현 결정〕 신원 토큰은 환경 변수(`USERNAME`, 프로필 폴더 이름, `USERDOMAIN`, `COMPUTERNAME`)와 컴퓨터 이름만 쓴다. OneDrive 계정 값, git 사용자, Program Files·HKLM Uninstall 기반 유지 목록은 아직 없고 내장 유지 목록만 쓴다. 신원 토큰은 `<USER>`/`<ORG>`/`<PC>`/`<EMAIL>`이다. 각 항목은 자기만의 마스커로 그려서 같은 항목은 배치 구성과 무관하게 같은 글과 캐시 키를 갖는다.
- 〔AI 구현 결정〕 `state.db`는 §5.4 v1 DDL 그대로 데이터 폴더에 만든다(`llm/state.py`). `llm_result`는 30일 캐시, `consent`는 (provider, host, 개인정보 수준) 동의 기록이다. LLM 러너는 `state.db`에만 쓰고 scan.db에는 쓰지 않는다(`llm_job`도 이 단계에서는 쓰지 않는다). §5.1의 단일 writer는 아직 state.db에 적용하지 않았다: 러너 작업 스레드가 짧은 트랜잭션으로 직접 쓴다.
- 〔AI 구현 결정〕 `secret.key`는 데이터 폴더(소유 마커 필수)의 JSON(`key_id`, 키)이다. ACL은 `%LOCALAPPDATA%`의 사용자 전용 상속 ACL에 맡기고 따로 설정하지 않는다.
- 〔AI 구현 결정〕 API 키는 Windows 자격 증명 관리자(`WhereIsMyGB/<provider>`)에만 있다. §9.1의 "표준 환경변수 → keyring" 중 환경 변수는 읽지 않는다. 설정은 `<data>\ai_settings.json`(AI 기본 꺼짐, provider, 모델, 기본 URL, 비용 상한, 개인정보 수준, 모델 폴더)이며 키는 담지 않는다.

**리뷰 반영 (2026-11-20) 〔AI 구현 결정〕**
- 〔AI 구현 결정〕 확장자도 이름이다. `ext_top`의 확장자는 마스커를 거친다(`Masker.ext`): 마스킹할 때는 신원 값이 없고 1–8자 소문자·숫자일 때만 그대로 보내고, 그 밖은 `<EXT>`다. 번들 엔진에는 정리한 원문을 16자까지 보낸다. 확장자도 `suspicious_name` 검사를 받아(폴더 깊은 곳 파일의 확장자 포함) 걸리면 그 항목은 보내지 않고 `unknown`이다. 캐시 키에도 보낸 그대로의 확장자가 들어가고 `PROMPT_VERSION`을 2로 올렸다.
- 〔AI 구현 결정〕 재시도는 러너가 한다. 백엔드는 요청마다 한 번만 시도한다(Claude SDK `max_retries=0`, OpenAI 호환 `max_attempts=1`). 번들이 아닌 백엔드는 `network`/`server`/`rate_limited`를 5번까지 지수 백오프(full jitter, 최대 60초, `retry-after` 우선)로 다시 하고, 기다리는 동안 취소되면 더 보내지 않는다. 번들 엔진은 다시 시도하지 않는다(시간 초과도). 실행의 취소 이벤트가 백엔드까지 가서, 진행 중인 요청은 도우미 스레드에 두고 곧바로 `cancelled`로 돌아온다(Windows에서는 막힌 소켓 읽기를 깰 수 없다; 버린 요청은 자기 시간 초과로 끝나고, 비용은 최악의 경우로 잡는다).
- 〔AI 구현 결정〕 비용: `CostGuard.reserve`/`settle`(잠금)로 요청이 나가 있는 동안 최악의 경우를 예약한다. 실패한 시도도 최악의 경우로 잡고, 실제 비용이 최악의 경우보다 커도 그대로 센다. Claude의 최악의 경우에는 서버 측 폴백 시도(표의 가장 비싼 가격)를 더한다. GUI는 엔드포인트마다 가드 하나를 앱 세션 동안 쓴다(페이지를 다시 열어도, 버려진 실행이 아직 요청 중이어도 같은 한도). 설정 화면은 "비용 한도" 아래에 이 합계 기준을 한 줄로 설명한다.
- 〔AI 구현 결정〕 루프백은 URL 글자만으로 정한다: `127.0.0.0/8`, `::1`, `localhost`만 루프백이고 다른 이름은 모두 원격이다(DNS를 보지 않는다. 한 번 루프백으로 풀린 이름이 연결할 때 다른 곳으로 풀릴 수 있고, 동의 전에 조회하지 않기 위해서다).
- 〔AI 구현 결정〕 OpenAI 호환 서버의 키는 URL의 origin마다 저장한다(`WhereIsMyGB/openai_compat/<scheme://host:port>`): 주소를 바꾸면 이전 키는 새 주소로 가지 않는다. 동의 기록도 provider와 origin(스킴·호스트·포트) 단위다. 동의 창은 키가 함께 간다고 적는다.
- 〔AI 구현 결정〕 OpenAI 추론 모델: 스키마 문제가 아닌 400/422가 `max_tokens`나 `max_completion_tokens`를 말하면 한 번 `max_completion_tokens`로 바꾸고 출력 여유 1,024 토큰을 더해 다시 보낸다.
- 〔AI 구현 결정〕 모델: 다운로드의 모든 리디렉트 단계를 같은 규칙(https, 테스트는 루프백 http)으로 확인한다. 받은 뒤 `<file>.verified`(크기, `mtime_ns`, sha256)를 남기고, 엔진을 켜기 전 작업 스레드에서 도장이 크기·시각과 맞으면 그대로 믿고 아니면 한 번 해시한다(앱 시작마다 1.3 GB를 해시하지 않는다). 맞지 않으면 엔진을 켜지 않는다. 같은 크기의 다른 파일이 있으면 다시 받는다.
- 〔AI 구현 결정〕 엔진: Job Object 연결이 실패하면 기록한다. `subprocess`로는 일시 정지 상태로 만들 수 없어, `CreateProcess` 직후 연결하기 전의 짧은 틈은 문서에 남긴다.
- 〔AI 구현 결정〕 Claude SDK는 앱 프로세스의 일부 `ANTHROPIC_*` 환경 변수(추가 헤더 등)를 읽을 수 있다. WhereIsMyGB는 키·주소·시간 제한·재시도를 모두 직접 넘기고 그런 변수를 설정하거나 읽지 않는다. 사용자가 자기 환경에 둔 값은 자기 요청에만 영향을 준다.

---

## 9. 설정, 경로, 비밀 정보

### 9.1 위치

| 항목 | 위치/방식 |
|---|---|
| 기본 루트 | `platformdirs`(`appauthor=False`), `%LOCALAPPDATA%` 기준 |
| 설정 | `config.toml` (`tomllib` / `tomlkit`, `schema_version`) |
| 모델 · state.db · audit · secret.key | data 디렉터리 |
| scan.db | cache 디렉터리 |
| 로그 | log 디렉터리 (경로는 마스킹 가능) |
| API 키 | 표준 환경변수 → keyring(Windows Credential Manager). **명령줄 키 플래그는 없다.** `config set-key`는 숨김 프롬프트나 stdin으로 입력받는다. 키는 설정·로그·진단 번들에 기록하지 않는다(키 형태 문자열 마스킹 테스트) |
| 언어 | `--lang` → `<APP>_LANG` → config → OS UI 언어 → 영어 |

### 9.2 자기 소유 디렉터리 계약

- `<APP>_HOME`, portable 모드, `--model-dir`는 모두 **상위 루트**만 지정한다. 도구는 그 아래에 항상 자기 하위 폴더(`<root>\<app>-data\`)를 만들고, 마커 `.<app>-owned`(install id 포함)를 둔다.
- 다음 경로로 재지정하는 것은 거부한다: 드라이브 루트, `%USERPROFILE%`, known folder 루트, UNC.
- **영구 삭제 계약**(`uninstall-data`, `model remove`):
  - 마커가 있는 디렉터리 안에서만 지운다.
  - 지우는 대상은 **알려진 이름뿐**이다: `scan.db*`, `state.db*`, `audit.jsonl`, `secret.key`, `logs\*.log`, `*.part`, 매니페스트나 `model import`로 기록된 모델 파일.
  - reparse point는 따라가지 않는다.
  - 모르는 파일이 남아 있으면 폴더째 남기고 목록을 보여준다.
  - 기본은 미리보기이며, 확인을 받아야 실행한다.

---

## 10. CLI 사양

### 10.1 명령

| 명령 | 설명 |
|---|---|
| `<tool> scan [PATH] [--workers N] [--include-sync-roots] [--gentle] [--plain] [--json]` | 스캔과 규칙 판정, 요약 출력, 다음 단계 안내. 인자 없는 `<tool>`은 도움말이다 |
| `<tool> report [PATH] [--scan UID] [--risk ...] [--top N] [--plan] [--json] [--lang en\|ko] [--plain]` | 요약, 회수 가능 용량(배타/공유), 휴지통 한도, 실행 계획, 스캔하지 못한 영역, 클라우드 전용 용량, 도구 자신의 사용 공간 |
| `<tool> clean [--risk ...] [--rule ID] [--category C] [--select H] [--exclude H] [--execute] [--yes] [--max-bytes N] [--max-items N] [--allow-sync-root] [--top N] [--lang en\|ko] [--plain]` | 기본은 미리보기. `--execute`나 대화형 확인을 거쳐야 이동한다 |
| `<tool> history` | 이동 기록과 휴지통 위치 |
| `<tool> doctor [--export PATH] [--volume X:]` | 환경 진단(v0.1 결정은 §10.4): CPU 명령어 셋, VC++ 런타임, LongPathsEnabled, 휴지통 상태와 정책, Storage Sense, UAC/권한, sync root, 템플릿 검증 결과, 로드된 사용자 규칙, 엔진·모델. `--export`는 마스킹된 진단 번들을 만든다 |
| `<tool> gui [--lang en\|ko]` | 데스크톱 창을 연다(`gui` extra 필요, 콘솔 zip에는 없음) |

아래 명령은 아직 없다(계획). AI 모델, 키, 설정은 지금 창의 "설정" 화면에서 다룬다(§10.5).

| 명령 | 설명 |
|---|---|
| `<tool> analyze [--backend local\|openai\|anthropic\|gemini\|compat] [--top N] [--show-payload] [--max-cost USD]` | 미분류 residual 클러스터를 LLM으로 해석 |
| `<tool> model list\|download\|import\|remove` | 모델 관리 |
| `<tool> config get\|set\|set-key\|remove-key` | 설정과 키 관리 |
| `<tool> scan --dupes` | 중복 탐지 |
| `<tool> uninstall-data [--keep-models]` | §9.2 계약에 따른 정리 |

### 10.2 출력 원칙

- 위험도는 텍스트 라벨로 표시한다(SAFE / LIKELY SAFE / REVIEW / PROTECTED). 색만으로 구분하지 않는다.
- `NO_COLOR`를 지원한다. `--plain`은 Live 갱신과 스피너를 끈다.
- 파일명과 LLM 출력은 `rich.text.Text`로 출력하고 제어문자를 제거한다.
- 파이프로 출력할 때는 UTF-8로 재설정한다.

### 10.3 실행 계획 (`report --plan`)

> v0.1 구현 결정은 §10.4에 정리했다.

휴지통으로 이동할 항목과 네이티브 명령 단계를 **하나의 순위표**로 보여준다.

```
 #  예상 확보  방법                         대상
 1  38.2 GB   휴지통 (g1: node_modules ×14)  LIKELY SAFE
 2  27.5 GB   명령: ollama rm llama3:70b     (텍스트 안내, 직접 실행)
 3  21.0 GB   명령: docker system prune → wsl --shutdown → vhdx compact
 4   6.1 GB   휴지통 (g3: Chromium 캐시)      SAFE   ※ Edge 실행 중 1.2 GB 제외
 …  현재 휴지통 12.4 GB — 탐색기에서 비우면 즉시 확보
```

### 10.4 v0.1 구현 결정: `report --plan`, `doctor` (2026-11-05) 〔v0.1 구현 결정〕

코드 위치는 `cli/plan_view.py`, `cli/doctor_cmd.py`, `doctor/`, `platform/sysinfo.py`이다.

**`report --plan`**

- 〔v0.1 구현 결정〕 휴지통 행은 `clean`의 `build_plan`을 그대로 쓴다. 그래서 풀, 그룹 번호(`g1`, `g2` …), 제외 사유가 `clean` 미리보기와 같다. PATH와 `--scan`은 스캔만 고르고, 계획은 언제나 그 스캔 전체를 다룬다(그룹 번호를 `clean`과 맞추기 위해).
- 〔v0.1 구현 결정〕 24시간이 지난 스캔도 계획은 보여 주고 "clean이 거부한다, 다시 스캔하라"는 경고를 붙인다. 루트의 현재 스캔이 아니면 `clean`처럼 거부한다(종료 3).
- 〔v0.1 구현 결정〕 순위: 일괄 선택할 수 있는 휴지통 행(`bulk_ok` 항목)과 명령 행을 예상 확보량 순으로 먼저 놓고, 핸들로만 고를 수 있는 행("검토 필요, 핸들로 선택", 처음 3개 핸들 표시)을 그 뒤에 확보량 순으로 놓는다. 한 그룹에 `bulk_ok` 항목과 아닌 항목이 섞이면 같은 그룹 번호로 두 행이 된다.
- 〔v0.1 구현 결정〕 명령 행은 권고 finding(`native_command`/`explain_only`, 보호 목록의 docker vhdx·hiberfil 안내)을 `native_cleanup` 허용 목록 id별로 묶고, 관련 finding의 `reclaim_alloc` 합을 예상 크기로 쓴다. `trash` 규칙의 대체 명령(`pip cache purge` 등)은 휴지통 행과 같은 공간이므로 명령 행에 넣지 않는다. 관리자 권한이 필요한 항목(`requires_admin`)은 명령 행이 아니라 제외 목록에 "관리자 권한 필요: <Disk Cleanup 등 안내>"로 넣는다.
- 〔v0.1 구현 결정〕 휴지통 한도 줄은 계획 순서대로 모든 휴지통 행 항목에 `capacity_plan`을 적용한 결과다. 현재 휴지통 사용량은 그 볼륨들에서, 휴지통 행이 없으면 스캔 루트의 볼륨에서 읽는다. 제외된 항목의 크기는 같은 규칙의 첫 휴지통 행에 "이 규칙의 N 제외"로도 표시한다.

**`doctor`**

- 〔v0.1 구현 결정〕 휴지통 볼륨 검사는 시스템 드라이브, `scan.db`에 기록된 루트의 드라이브, `--volume`으로 지정한 드라이브에만 한다. 다른 드라이브 문자는 열거하지 않는다(가상 클라우드 드라이브가 `DRIVE_FIXED`로 보일 수 있다). `DRIVE_FIXED`가 아니면 `GetDriveTypeW` 말고는 아무것도 부르지 않는다. 판정은 실행기와 같은 `VolumeGate`를 쓴다.
- 〔v0.1 구현 결정〕 상태 기준: **FAIL**은 `clean`이 동작할 수 없는 경우다(NoRecycleFiles, NukeOnDelete, 휴지통 정책 형식 오류, MaxCapacity 없음, 볼륨 GUID 없음, 거부된 `WHEREISMYGB_HOME`, 마커 없는 기존 폴더, 내장 카탈로그 로드 실패). **WARN**은 관리자 실행, 22H2 미만 Windows, 휴지통 80% 이상 사용, 저장소 센스의 휴지통 자동 비움, TEMP/TMP 불일치, 템플릿으로 꺼진 규칙, 사용자 규칙 오류, 잠금 사용 중, 쓸 수 없는 scan.db, 고정 디스크가 아니거나 NTFS/ReFS가 아닌 볼륨이다. LongPathsEnabled 꺼짐과 VC++ 런타임 없음은 v0.1에 영향이 없어 INFO다. 검사 하나가 예외를 내면 그 검사만 WARN("검사 실패")으로 보고하고 나머지는 계속한다.
- 〔v0.1 구현 결정〕 잠금 검사는 잠금 파일이 없으면 만들지 않고 "사용 가능"으로 본다. 있으면 잡았다가 바로 놓아 본다.
- 〔v0.1 구현 결정〕 `--export`: `.json`이면 JSON 하나, `.zip`이면 `doctor.json`과 `scan_summary.json`. 스캔 요약에는 루트, 시각, 개수, 크기, 위험도별 finding 합계만 있고 파일·폴더 이름은 없다. 모든 문자열을 쓰기 전에 가린다: SID → `<SID>`, 프로필 경로(USERPROFILE, Profile known folder와 그 canonical 형태, 대소문자·구분자 무관, 세그먼트 경계까지만) → `<USERPROFILE>`, 사용자 이름(USERNAME과 프로필 마지막 세그먼트)과 컴퓨터 이름은 **단어 단위**로 `<USER>`/`<HOST>`. 사용자 이름이 흔한 단어("user")면 안내 문장 속 같은 단어도 가려진다(과잉 마스킹을 택함). 검사 제목·라벨 같은 도구 고정 텍스트는 가리지 않는다. 저장 폴더는 `WHEREISMYGB_HOME`과 같은 검증(`validate_override_root`)을 통과해야 하고, 동기화 폴더(OneDrive 환경 변수, 레지스트리 등록, 상위 폴더의 동기화 마커) 안이면 거부한다. 같은 이름의 파일은 일반 파일일 때만 덮어쓴다.

### 10.5 데스크톱 GUI (v0.0.x 프리뷰, 2026-11-08) 〔GUI 구현 결정〕

> ADR-0010(설치 프로그램 + 설치 후 GUI, Qt/PySide6)을 구현하며 정한 내용이다. 코드 위치는 `session/`, `gui/`, `cli/clean_cmd.py`, `cli/plan_view.py`이다. 설치 프로그램(PyInstaller 창 모드 exe, Inno Setup, CI)은 §12의 "Windows 설치 프로그램"에 정리했다.

**계층**
- 〔GUI 구현 결정〕 `session/`은 UI 중립 패키지다. 출력, 프롬프트, UI 툴킷 import가 없다. CLI와 GUI가 같은 코드를 탄다.
  - `session.clean`: `clean_session()`은 데이터 폴더 생성과 잠금을 맡는다. `CleanSession`은 규칙 로드, `build_plan`, `items_for`, `capacity`, `context`, `execute`를 제공하고, `execute`는 `scan_gate_for`·`AuditLog`·`allow_sync_root`를 묶어 `trash.service.execute`를 부른다. 그 밖에 `CleanSummary`(개수, 이동 크기, 경보, 종료 코드), `exit_code_for`, `exceeds`, `is_big_batch`가 있다.
  - 〔GUI 구현 결정〕(리뷰 반영, 2026-11-09) 계획을 보여 주고 나중에 이동하는 프런트엔드를 위해 `CleanSession.open_confirmed(<Confirmed 목록>)`이 있다. `Confirmed`는 확인한 항목의 전체 `scan_uid`, finding id, path key다. "실행하는 항목이 확인한 항목인가" 검사는 GUI backend가 아니라 여기서 한다(모든 프런트엔드 공통).
    - 계획은 정확히 그 스캔으로 만든다. 핸들에 전체 uid를 넣으므로 6자 접두가 같은 다른 스캔이 있어도 잘못 고르지 않는다. 스캔이 없어졌으면 최신 스캔으로 넘어가지 않고 `CleanRefusedError(code="scan_not_found")`로 멈춘다. 스캔이 하나가 아니면(없거나 여럿) `CleanUsageError(code="not_one_scan")`다.
    - 세션 요청의 `allow_sync_root`·`max_scan_age_s`만 적용하고 필터·`select`·`exclude`는 쓰지 않는다. finding id와 path key가 모두 같은 항목만 실행 목록에 들어간다. 계획에 없는 확인 항목은 계획의 사유(앱 실행 중, 선택 불가, 이 스캔에 없는 항목 등)로, finding이 다른 항목이 되었으면 새 사유 `not_confirmed`("확인한 항목이 아님")로 제외한다. 다른 원인에 `scan_not_current`를 다시 쓰지 않는다. 확인 항목이 하나라도 제외되면 종료 코드 바닥(`floor`)은 PARTIAL이다.
    - `whereismygb clean`은 지금처럼 `open()`을 쓴다. `--select <핸들>`의 접두 해석, 출력, 종료 코드는 그대로다.
  - `session.plan`: `report --plan`의 실행 계획 빌더다(`cli/plan_view.py`에서 옮김). 시스템 탐침은 인자로 받는다. `clean` 풀(`clean_plan`)도 함께 돌려준다.
  - `session.findings`, `session.history`, `session.scan`: 위험도 라벨, 핸들, 네이티브 명령 단계, 위험도별 합계, 저장소 센스 문구, 기본 스캔 루트, 스캔 종료 코드다. `core.text.clean`은 `cli/_text.py`에서 옮겼고 옛 경로는 별칭으로 남겼다.
- 〔GUI 구현 결정〕 `whereismygb clean`, `report --plan`, `scan`, `history`, `doctor`의 출력과 종료 코드는 바뀌지 않는다. CLI 모듈은 테스트가 바꿔 끼우는 탐침 속성(`clean_cmd.runtime_factory`, `storage_sense_provider`, `BIG_BATCH_*`, `plan_view.*_provider`, `scan_cmd.run_scan`)을 그대로 갖고, 그 값을 `session`에 넘긴다. 리팩터링 전후로 CLI 호출 24가지의 출력을 비교해 같음을 확인했다(경로·시각·스캔 id 정규화).
- 〔GUI 구현 결정〕 `gui/`는 두 층으로 나눈다.
  - Qt 없는 층: `backend.py`(시스템 접근은 이 파일에만 있다. `Backend` 프로토콜과 `SystemBackend`), `presenter.py`(뷰 모델, 체크 규칙, 모든 문구), `theme.py`(색 토큰, 글자 크기, 스타일 시트 문자열), `icons.py`(선 아이콘과 SVG 경로 해석).
  - 얇은 Qt 층: `tasks.py`(`QThread` 실행기), `widgets.py`(직접 그리는 부품, 테마 적용), `window.py`(화면).
  - CLI와 `whereismygb` 패키지는 Qt를 import하지 않는다. `gui/app.py`도 실행될 때만 Qt를 불러온다.

**안전 규칙** (`gui/presenter.ResultsModel`, 2026-11-11 화면 개편)
- 〔GUI 구현 결정〕 결과 화면은 `session.space`의 공간 보기(`SpaceView`) 위에 있다. GUI는 판정을 바꾸지 않는다. 등급(안전 / 확인 필요 / 위험), 세부 분류, `movable`, `preselected`, `bulk_ok`는 공간 보기가 준 그대로 보여 준다(§10.6). 공간 보기의 `SpaceItem`은 옮길 수 있는 항목에 한해 계획 풀의 `Item`(`pool_item`, 휴지통 크기와 용량 미리 보기용)과 `Choice.bulk_ok`를 함께 싣는다. 둘 다 계획에서 그대로 옮겨 온 값이다(테스트로 고정).
- 〔GUI 구현 결정〕 체크할 수 있는 것은 옮길 수 있는 항목(스캔의 `clean` 풀)뿐이다. 위험 항목은 공간 보기에서 옮길 수 없으므로 체크 상자 대신 자물쇠가 보이고, 런처 게임·설명 없는 폴더·덮이지 않은 큰 파일·동기화 폴더 항목도 마찬가지다.
- 〔GUI 구현 결정〕 체크 동작은 다음과 같다.
  - 초기 선택은 계획의 초기 선택(`preselected`: `default_selected`이고 `bulk_ok`)이다. 확인 필요 항목은 처음에 체크되어 있지 않다.
  - 한 항목짜리 행은 그 행의 체크 상자를 직접 눌러야 체크된다(CLI의 `--select <핸들>`). 확인 필요 항목은 언제나 이렇게 하나씩만 체크된다.
  - 여러 항목을 묶은 행(같은 규칙의 작은 항목, `target: contents` 폴더의 자식)의 체크 상자는 `g<n>`처럼 그 행의 `bulk_ok` 항목만 더한다. 옮길 수 있는 항목이 하나만 남아도 묶은 행이면 같다(그 항목이 `bulk_ok`가 아니면 더하지 않는다). 이미 모두 체크되어 있거나 `bulk_ok` 항목이 없으면 그 행의 항목을 모두 해제한다.
  - `bulk_ok` 항목이 없는 묶은 행(확인 필요 항목, 또는 안전 등급이지만 `bulk_ok`가 아닌 항목: 예 `generic.cachedir_tag`)은 체크 상자 대신 화살표("하나씩 고르기")를 보이고, 상세 창의 항목 목록에서 하나씩 고른다. 문구와 개수(확인 창의 "하나씩 직접 고른 항목 N개")는 표시 등급이 아니라 `bulk_ok`를 따른다. 엔진 등급은 바꾸지 않는다.
  - "안전 항목 모두 고르기"는 지금 보이는 행(드라이브·등급 필터)의 `bulk_ok` 항목만 더한다(툴팁이 그렇게 설명한다). 확인 필요 항목은 절대 한꺼번에 고르지 않는다. "처음 선택으로", "모두 해제"가 있다.
  - 이동이 끝나면 휴지통으로 옮긴 항목은 다시 체크할 수 없고 선택 합계와 등급 칸의 크기에서 빠진다(`mark_moved`). 창은 이 세션에서 옮긴 항목의 id(`SpaceItem.id`, 전체 scan uid)를 기억해 같은 결과를 다시 열 때("지난 검사 결과 보기", "검사 결과")도 미리 선택하거나 체크하게 하지 않는다.
  - 이름이 같은 항목(예: 여러 "사용자 임시 파일(%TEMP%)")은 확인 창, 상세 창의 항목 목록, 이동 결과에서 "제목 · 파일·폴더 이름"으로 구분하고 전체 경로를 툴팁으로 보여 준다.
- 〔GUI 구현 결정〕 이동은 실행 시점에 데이터 폴더 잠금을 잡고 체크한 항목의 `SpaceItem.confirmed()`로 `CleanSession.run_confirmed`를 부른다. 스캔마다 계획을 **다시 만든 뒤** 실행하고, 확인한 스캔과 항목(전체 scan uid와 path key)에 고정된다. 검사는 `whereismygb clean --select ... --execute`와 같다.
  - 그사이 스캔이 바뀌었거나, 앱이 실행됐거나, 쓸 수 없게 된 항목은 "옮기지 않음"과 쉬운 말의 사유로 결과에 나온다(`on_excluded`). 확인한 스캔이 없어졌으면 최신 스캔으로 넘어가지 않고 그 스캔 전체를 `scan_not_found`로 거부한다.
  - 스캔 이후 바뀐 항목은 `--yes`처럼 건너뛴다(항목별 재확인 창 없음).
  - `allow_sync_root`/`include_sync_roots`는 GUI에서 켤 수 없다.
  - 결과 화면을 보는 동안에는 잠금을 잡지 않는다. `report --plan`과 같은 방식이다.
  - 실행이 예외로 멈추면(세션 거부: 관리자, Windows 아님; 실행기 시작 실패) backend가 `CleanSession.last_run`을 `MoveReport(summary, error)`로 돌려준다. 다른 프로세스가 잠금을 쥐고 있으면(`LockBusyError`) 아무것도 실행되지 않은 채 예외로 끝난다. 어느 쪽이든 제목은 "끝나지 않음"이 되고, 진행 막대는 처리한 항목 수에 머물며, 그때까지 받은 결과로 경보와 "휴지통을 확인하세요" 상태를 보여 준다.
  - 결과 화면에서는 중단·시간 초과 항목 중 대상이 제자리에 있다고 확인되지 않은 것을 "휴지통을 확인하세요"로 표시한다. 영구 삭제 경보는 실제로 감지된 영구 삭제에만 띄운다. CLI와 같은 판정 순서(`session.clean.is_unfinished` → `is_alarm`)다.
- 〔GUI 구현 결정〕 확인 창 내용과 동작은 다음과 같다.
  - 제목 "N개를 휴지통으로 옮길까요?", 항목 목록(LED + 등급, 이름, 크기. 6줄이 넘으면 스크롤), 이름을 붙인 두 크기, 사실 목록(휴지통을 비우기 전까지 되돌릴 수 있음, 휴지통을 비워야 그 드라이브에 공간이 생김, 저장소 센스의 자동 비움 일수), 볼륨별 휴지통 용량 문제(모자랄 때만), 직접 고른 확인 필요 항목 수를 보여 준다. 규칙 id는 보여 주지 않는다.
  - 두 크기: "휴지통에 들어갈 크기"는 CLI처럼 항목의 max(논리, 할당) 크기이고 휴지통 한도에 포함된다. 큰 작업 판정과 휴지통 용량 줄도 이 값을 쓴다. "확보 예상"은 결과 화면의 선택 합계와 같은 값(배타 할당 크기)이다. 이동 결과의 "옮긴 항목" 칸도 같은 "확보 예상"(배타 할당 크기) 값이다.
  - 휴지통 용량과 저장소 센스 조회는 작업 스레드("prepare")에서 하고, 끝나면 확인 창을 연다. 그동안 탐색 레일과 "휴지통으로 옮기기"는 잠긴다. 누르는 순간 결과의 나이를 다시 재서 24시간이 지났으면 확인 창 대신 배너를 보이고 버튼을 끈다(열어 둔 결과도 나이를 먹는다).
  - 이동 결과의 "옮기지 않은 항목"은 확인한 전체에서 옮긴 것을 뺀 수다. 잠금 충돌, 세션 거부, 실행기 중단처럼 결과가 오지 않은 항목도 들어가며, 그런 항목 수는 "차례가 오지 않았어요" 줄로 따로 알린다.
  - 기본 버튼은 **취소**다. 10 GB 또는 1,000개를 넘으면 "목록을 확인했어요"를 체크해야 이동 버튼이 켜진다. CLI의 `yes` 입력에 해당한다.
- 〔GUI 구현 결정〕 다음 경우에는 배너를 보여 주고 이동 버튼을 끈다(실행기도 어차피 거부한다).
  - 관리자 권한으로 실행 중이다(조회에 실패해도 관리자로 본다). 드라이브 화면에도 같은 배너가 나온다.
  - Windows가 아니다.
  - 결과에 쓴 스캔 중 하나라도 24시간을 넘었다.

**드라이브와 폴더 선택**
- 〔GUI 구현 결정〕 홈은 드라이브 화면이다. 드라이브 목록은 `session.drives.drive_choices`로 작업 스레드에서 읽는다(최대 5초 막힘). 그동안 자리 표시 띠를 보여 준다. 검사할 수 없는 드라이브(지원하지 않는 파일 시스템, SUBST, 응답 없음, 읽을 수 없음)는 자물쇠와 사유가 있는 낮은 띠로 보여 주고 고를 수 없다. 처음에는 Windows 드라이브와 사용률 90% 이상인 드라이브가 골라져 있다.
- 〔GUI 구현 결정〕 고른 드라이브는 한 작업 안에서 차례로 스캔한다(`run_scan`, 드라이브마다 따로 잠금). 한 드라이브가 실패하면 그 카드에 사유를 적고 다음 드라이브를 계속한다. 하나라도 끝나면 "검사한 결과 보기"로 그 결과를 연다. 모두 성공하면 바로 결과 화면으로 간다. 취소는 지금 스캔을 멈추고 남은 드라이브를 시작하지 않는다(이미 끝난 드라이브의 스캔은 남는다).
- 〔GUI 구현 결정〕 "지난 검사 결과 보기"는 고른 드라이브(없으면 모든 드라이브)의 현재 스캔으로 공간 보기를 연다.
- 〔GUI 구현 결정〕 "특정 폴더만 검사…"는 예전 폴더 흐름을 그대로 쓴다. 메뉴에 추천 폴더(다운로드, `%SystemDrive%\dev`, `%USERPROFILE%\source\repos`, `%USERPROFILE%\dev`, `%USERPROFILE%\projects`, "내 프로필 전체(OneDrive 제외)")와 "폴더 고르기…"가 있다.
  - 메뉴를 열 때 계산한다. 먼저 OneDrive 환경 변수와 레지스트리 sync root를 **문자열로만** 비교해 그 안의 후보를 버린다(Known Folder Move로 OneDrive 안에 있는 다운로드 포함). 남은 후보만 `os.path.isdir`로 존재를 확인하고, 아무것도 열거하지 않는다.
  - OneDrive known folder도 sync root로 본다. 로컬 고정 디스크가 아닌 드라이브(`GetDriveTypeW`, 네트워크에 접속하지 않음)의 후보는 존재 확인 전에 버린다.
  - 직접 고른 폴더는 스캔 전에 문자열로만 검사한다. 네트워크·장치·매핑된 네트워크 드라이브 경로는 "네트워크 드라이브와 연결된 드라이브는 검사하지 않아요", sync root 안이면 동기화 폴더 안내로 거부한다. 프리플라이트도 이를 거부한다(ADR-0009).

**스레드와 진행 표시**
- 〔GUI 구현 결정〕 스캔, 결과 계산, 이동, 기록, 진단은 모두 작업마다 `QThread` 하나에서 돈다.
  - 진행 상황(스캐너 스레드에서 와도 됨), 결과, 예외는 GUI 스레드에 사는 relay `QObject`의 슬롯으로 queued 전달되므로 위젯은 GUI 스레드에서만 만진다.
  - COM/IFileOperation은 지금처럼 실행기 자체의 STA 스레드에서 돈다.
  - 스캔 진행 화면은 드라이브마다 폴더·파일 수, 할당 크기(드라이브의 사용량과 함께), 현재 폴더, 단계(파일 목록 읽기 → 규칙으로 등급 매기기)를 보여 준다. 진행 값은 `(종류, 드라이브 번호, 값)`으로 GUI 스레드에 전달된다. 취소는 `run_scan`의 cancel 이벤트로 한다.
  - 드라이브 목록 읽기(`drives`), 공간 보기 열기(`load`), 안에서 큰 것 보기(`inside`), 확인 창 준비(`prepare`)도 작업 스레드에서 돈다.
  - 안에서 큰 것 보기의 경로 스택은 읽기가 성공하고 그 행이 아직 현재 행일 때만 바뀐다. 읽는 중의 클릭은 무시하고, 다른 행으로 옮기면 늦게 온 결과를 버린다.
  - 여러 드라이브 검사 중 한 드라이브가 실패한 뒤 취소하면 실패 사유를 검사 화면에 남기고, 끝난 드라이브가 있으면 "검사한 결과 보기"를 보인다.
  - 〔GUI 구현 결정〕(리뷰 반영) "취소됨"은 예외가 `code="cancelled"`인 `WhereIsMyGBError`일 때만 보여 준다. 사용자가 취소를 눌렀더라도 다른 예외(디스크 부족, 잠금 등)로 끝난 스캔은 오류로 보여 준다.
  - 이동 중에는 창을 닫을 수 없다.
  - 〔GUI 구현 결정〕(리뷰 반영, 2026-11-09) 로그오프·종료, Restart Manager(설치 프로그램의 `CloseApplications=yes`), 업그레이드·제거가 이동을 끊지 못하게 한다. 세 장치는 모두 이동 중(`busy == "execute"`, `MainWindow.blocks_session_end`)에만 켜진다. 다른 상태에서는 닫기를 더 어렵게 만들지 않는다. 실제 Windows 함수는 Qt 플랫폼이 `windows`일 때만 부르고, offscreen 테스트와 다른 OS에서는 아무것도 부르지 않는다(`gui/shutdown.py`, Qt 없음).
    - 세션 종료: 앱에 `QAbstractNativeEventFilter`(`gui/app.session_end_filter`)를 설치한다. 이동 중이면 `WM_QUERYENDSESSION`(0x0011, 이벤트 형식 `windows_generic_MSG`, `message`는 MSG 포인터)을 소비하고 `(True, 0)`, 즉 FALSE로 답한다. Restart Manager도 같은 메시지(`ENDSESSION_CLOSEAPP`)를 보낸다. 그 밖에는 `(False, 0)`이라 Qt가 평소대로 처리한다. qtbase `qwindowscontext.cpp`의 창 프로시저는 이 필터를 Qt 자신의 `WM_QUERYENDSESSION` 처리보다 먼저 부른다. `commitDataRequest` + `QSessionManager.cancel()`은 쓰지 않는다. Qt 처리기는 세션 관리자가 "active"인 동안 캐시된 `wasCanceled()`를 돌려주고 `WM_ENDSESSION`이 와야 이를 풀기 때문에, 한 번 거부하면 이후의 로그오프·종료까지 계속 거부할 수 있다. 판단 로직(`blocks_query_end_session`, `message_id`)은 Qt 없이 시험한다. PySide6 6.12의 시그니처, MSG 해석, `(True, 0)` 반환은 자기 스레드 큐에 올린 WM_APP 메시지로 끝까지 확인한다.
    - 차단 사유: 이동하는 동안 창 HWND에 `ShutdownBlockReasonCreate`로 사유("WhereIsMyGB가 항목을 휴지통으로 옮기고 있어요. 끝날 때까지 기다려 주세요.", `gui.execute.shutdown_reason` ko/en)를 등록하고, 끝나거나 실패·거부되면 `ShutdownBlockReasonDestroy`로 지운다(`ShutdownBlock`). 이 문구는 Windows의 로그오프·종료 차단 화면에만 나온다. 설치 프로그램은 이 문구를 보여 주지 않는다.
    - 설치 프로그램: Restart Manager 거부만으로는 Inno가 멈추지 않는다(설치를 계속하고 `[InstallDelete]`가 잠기지 않은 번들 파일을 지운다). 그래서 이동하는 동안 이름 있는 뮤텍스 `WhereIsMyGB.MoveInProgress`(`MOVE_MUTEX_NAME`, 세션 이름 공간, `Global\` 없음)를 `CreateMutexW(NULL, FALSE, 이름)`로 만들어 쥐고, 끝나거나 실패·거부되거나 `finish_tasks`에서 `CloseHandle`로 닫는다(`MoveMutex`). 초기 소유자가 없으므로 해제할 것은 없고, 하나뿐인 핸들을 닫으면 뮤텍스가 사라진다. `.iss`의 확인은 §12에 정리했다.
    - 그래도 이벤트 루프가 돌아오면(`quit()` 등) `main()`은 `MainWindow.finish_tasks`로 실행기가 빌 때까지 기다린다. 이때 결과가 화면을 바꾸지 않게 하고(`closing`), 스캔은 취소하고, 이벤트를 처리하며 기다린다. 실행 중인 `QThread`는 파괴하지 않는다. 사용자가 "그래도 종료"를 고르면 프로세스는 죽을 수 있다. 그때는 §7.6대로 `after` 없는 `before`가 `history`에 "중단됨 - 휴지통을 확인하세요"로 나온다.
  - 작업은 한 번에 하나만 돈다. 기록과 진단도 마찬가지다(doctor의 잠금 검사가 스캔이나 이동과 겹치면 "다른 프로세스 실행 중"으로 실패시킬 수 있기 때문).
  - 창을 닫으면 스캔을 취소하고 잠깐(3초) 기다린다. 작업이 아직 돌고 있으면(예: 규칙 적용 중) 실행 중인 `QThread`를 파괴하지 않는다. 창만 숨기고, 작업이 끝난 뒤 실제로 닫는다. 그 사이 도착한 결과나 오류는 화면을 바꾸거나 메시지 창을 띄우지 않는다.
  - 〔GUI 구현 결정〕(리뷰 반영) 작업 스레드의 `quit`은 `Qt.ConnectionType.DirectConnection`으로 잇는다(`QThread.quit`은 스레드 안전). `QThread` 객체는 GUI 스레드에 살기 때문에 자동 연결이면 `quit`이 GUI 이벤트 루프를 기다린다. 그러면 `closeEvent`가 `runner.wait(3000)`에서 막혀 있는 동안 작업이 끝나도 항상 3초를 다 기다렸다. 이제 작업이 끝나면 `wait`이 바로 돌아온다.
  - `run_scan`은 규칙 적용 단계 사이에도 취소를 확인한다(판정 뒤, file ID 측정 전). 취소되면 기존 취소 경로(`code="cancelled"`, 아무것도 남기지 않음)를 탄다.

**표시**
- 〔GUI 구현 결정〕 Fusion 스타일을 쓴다. Qt 6.5+의 Windows 다크/라이트 모드를 따르고, 고DPI 배율은 반올림하지 않는다(PassThrough). 창 제목은 "WhereIsMyGB"다. 창 아이콘은 `gui/whereismygb.ico`(exe·설치 프로그램과 같은 파일)이고, 파일이 없거나 읽을 수 없으면(예: `qico` 플러그인 없음) 코드로 그린 대체 아이콘을 쓴다.
- 〔GUI 구현 결정〕 화면의 등급은 세 단계 표시 등급(안전 / 확인 필요 / 위험, §10.6)이다. CLI의 판정 라벨(SAFE / LIKELY SAFE / REVIEW / PROTECTED, §10.2)은 상세 창의 "자세히"에 "규칙 판정"으로만 나온다.
- 〔GUI 구현 결정〕 파일 시스템에서 온 이름은 `core.text.clean`을 거쳐 Qt **일반 텍스트**로만 표시한다. 리치 텍스트는 쓰지 않는다. 레이블과 메시지 창은 `PlainText` 형식으로 만들고, 리치 텍스트를 자동 감지하는 툴팁은 HTML 이스케이프한 뒤 `<qt>`로 감싼다.
- 〔GUI 구현 결정〕 선택 합계는 행에 보이는 크기와 같은 배타 할당 크기로 계산하고 "확보 예상"이라고 표시한다. 큰 작업 판정과 휴지통 용량 줄은 CLI처럼 휴지통에 들어갈 크기를 쓴다. 확인 창은 두 값을 모두 이름을 붙여 보여 준다. "휴지통에 들어갈 크기"와, 선택 합계와 같은 "확보 예상"이다(위 확인 창 항목).
- 〔GUI 구현 결정〕 언어는 `locales`(`gui.*` 키, ko/en, 기본은 OS UI 언어)로 정하고 `--lang`, `WHEREISMYGB_LANG`으로 바꿀 수 있다.
- 〔GUI 구현 결정〕 "탐색기에서 열기"는 `ILCreateFromPathW` + `SHOpenFolderAndSelectItems`(ctypes, 필요하면 `CoInitializeEx`)로 연다. 명령줄을 만들지 않으므로 쉼표·공백이 든 이름이 다른 대상을 고르게 할 수 없다(`explorer /select,`는 쉼표에서 나눈다). 셸 호출이 실패하면 경로 전체를 따옴표로 감싼 `"<explorer.exe>" /select,"<경로>"` 원문 명령으로 대신한다(NTFS 이름에는 `"`가 없다). 읽기 전용이며, 동기화 폴더 항목과 보호·구조 항목에는 제공하지 않는다(상세 창의 "폴더 열기").
- 〔GUI 구현 결정〕 진단·정보 화면은 타사 고지, LGPL-3.0 전문, 라이선스를 연다. 설치본(frozen)에서는 앱 폴더에 실린 파일을, 그 밖에는 현재 버전 태그(`v<버전>`)로 고정한 저장소 URL을 쓴다(`main`은 쓰지 않는다).
- 〔GUI 구현 결정〕 콘솔 exe(`packaging/pyinstaller/whereismygb.spec`)는 `whereismygb.gui`, PySide6, shiboken6을 넣지 않는다. 그 exe에서 `whereismygb gui`를 실행하면 시작 메뉴의 WhereIsMyGB(`WhereIsMyGB-App.exe`)를 쓰라고 안내한다. GUI exe는 별도 빌드다(`whereismygb-app.spec`, §12).
- 〔GUI 구현 결정〕(2026-11-22 화면 개편, ADR-0015) 시각 체계의 기준은 저장소 맨 위의 `DESIGN.md`이고, 화면 배치는 `docs/UI-DESIGN.md`에 있다. 색은 모두 `gui/theme.py`의 토큰(밝은·어두운 두 벌, `DESIGN.md`의 값)이고, 표준 위젯은 그 토큰으로 만든 Qt 스타일 시트와 팔레트를, 직접 그리는 위젯(`gui/widgets.py`: 드라이브 띠, 핀 1 표시, LED, 메모리 맵, 표 행, 칸으로 나눈 막대, 탐색 레일)은 그리는 시점의 토큰을 쓴다. Windows 설정을 따라 실시간으로 바뀐다(`QStyleHints.colorScheme`과 `colorSchemeChanged`, `WHEREISMYGB_THEME=light|dark`로 덮어쓰기). 같은 스타일 시트를 다시 적용하지 않는다(모든 위젯을 다시 polish하는 비용).
- 〔GUI 구현 결정〕 본문 글꼴은 "Segoe UI Variable Text" → "Segoe UI" → "Malgun Gothic" 순서이고, 라벨·제목·버튼은 Bahnschrift SemiCondensed, 숫자는 Bahnschrift, 경로와 명령은 Cascadia Mono(→ Consolas)다. 크기는 포인트(px × 0.75)로 정해 12.5 px 같은 크기도 반올림하지 않는다. 크기 숫자는 표 숫자(`tnum`, Qt 6.7+)로 그린다.
- 〔GUI 구현 결정〕 아이콘은 `gui/icons.py`(Qt 없음)의 24 격자 선 그림이다. SVG 경로의 부분 집합(`M L H V A Z`)을 점 목록으로 바꾸고(호는 짧은 선분으로) `QPainterPath`로 긋는다. 번들은 지금처럼 Qt Core/Gui/Widgets만 싣는다(QtSvg·이미지 파일 없음).
- 〔GUI 구현 결정〕 등급은 언제나 네모 LED와 낱말(안전 / 확인 필요 / 위험)로 함께 보여 준다. 색만으로 구분하지 않는다. 기본 화면에는 규칙 id·판정 라벨·전체 경로를 쓰지 않고, 상세 창의 "자세히"에 둔다.
- 〔GUI 구현 결정〕 포커스 링은 키보드로 옮긴 포커스(Tab, Shift+Tab, 단축키)에만 그린다. 드라이브 카드는 Space/Enter로, 결과 행은 Space로 체크한다.
- 〔GUI 구현 결정〕 접근성: 드라이브 띠는 체크할 수 있는 버튼(`QAbstractButton`)이라 보조 기술이 체크 상태를 읽고, 접근 이름에도 "선택됨/선택 안 됨"을 붙인다. 결과 목록 모델은 `Qt.CheckStateRole`과 "선택됨 / 일부 선택됨 / 선택 안 됨 / 옮길 수 없음 / 항목을 하나씩 골라야 함"이 붙은 접근 텍스트를 내고, 체크가 바뀌면 갱신한다.
- 〔GUI 구현 결정〕 파일 시스템에서 온 글을 버튼·체크 상자·메뉴 이름에 쓸 때는 `&`를 `&&`로 바꾼다(그러지 않으면 "R&D"가 단축키 밑줄이 된 "RD"로 보인다).
- 〔GUI 구현 결정〕 창은 `QStyleHints.colorSchemeChanged`에 바운드 메서드로 연결하고, 닫힐 때 연결을 끊는다.
- 〔GUI 구현 결정〕 창이 좁으면(1120 px 미만) 탐색 레일이 아이콘만 남긴다(이름은 툴팁). 상세 창은 1200 px 미만에서 320 px로 줄어든다. 최소 크기는 900 × 620이다.
- 〔GUI 구현 결정〕 화면 구성은 다음과 같다(2026-11-22 개편).
  - 왼쪽 탐색 레일: WhereIsMyGB 표지, 드라이브 / 검사 결과 / 정리 기록 / 설정 / 진단 및 정보(지금 화면은 금색 네모), 아래쪽 안내("확인한 항목만 휴지통으로 옮겨요. 영구 삭제는 하지 않아요."). 스캔과 이동 중에는 레일이 잠긴다. 결과가 없으면 "검사 결과"는 꺼져 있다.
  - 드라이브: 드라이브 띠(이름, SSD/HDD, Windows 설치 드라이브, 남은 공간, 사용 막대와 "N GB 중 M GB 사용", 공간 부족, 마지막 검사), 동기화 폴더·USB·네트워크 드라이브를 검사하지 않는다는 안내, "특정 폴더만 검사…", "지난 검사 결과 보기", "드라이브 N개 검사".
  - 검사 중: 드라이브마다 외곽선 구역(LED + 상태, 칸으로 나눈 진행 막대, 확인한 폴더·파일·크기, 지금 폴더, 단계 "파일 목록 읽기 → 규칙으로 등급 매기기", 대기·완료·실패 상태), "검사 취소".
  - 검사 결과: 제목 "N개 · X GB"와 부제(드라이브, "안전 N개 미리 선택", 검사 시각), 드라이브 탭(남은 공간, 밑줄 탭), 메모리 맵(등급별 크기 비율)과 범례 셋(LED + 등급, 크기, 개수, 뜻; 누르면 필터), 알림(읽지 못한 폴더 수, 겹친 스캔, 목록에 넣지 않은 수), AI 줄, 크기순 표(체크 상자 또는 자물쇠, LED + 등급과 세부 분류, 이름과 한 줄 설명, 얇은 크기 막대, 크기), 상세 열(설명 / … 이유 / 정리 방법, 복사할 명령, 폴더 열기, 안에서 큰 것 보기, 경로, 자세히), 아래 고정 막대("N개 선택 · 확보 예상 X", "휴지통으로 옮겨요. 휴지통을 비우면 공간이 생겨요.", "휴지통으로 옮기기").
  - 확인 창(위).
  - 이동 진행·결과: 진행 막대, 옮긴 항목과 옮기지 않은 항목의 개수·크기, 항목마다 LED + 결과 낱말과 쉬운 말의 사유, 경보와 "휴지통 확인" 배너, 정리 기록 바로 가기.
  - 정리 기록: 시각·결과·크기·원래 위치·휴지통에 있음(시각·결과·크기 열은 내용에 맞춰 잘리지 않음), 저장소 센스 줄.
  - 진단 및 정보: 버전, Qt/PySide6 LGPL 고지와 라이선스 버튼, "진단 실행", 구역마다 가는 선과 라벨(LED + 상태 낱말 정상/주의/문제/정보와 항목, 값, 힌트). 항목 이름은 GUI 전용의 쉬운 이름(`gui.doctor.<id>`: "긴 경로 지원", "관리자 권한으로 실행 중인지", "Visual C++ 런타임")이고, CLI `whereismygb doctor`의 이름은 그대로다.
- 〔GUI 구현 결정〕 문구는 모두 `locales`의 `gui.*`(ko/en)다. 제목은 명사나 측정값, 문장은 해요체(영어는 짧은 문장)다(ADR-0015). GUI에서만 쓰는 `space.*`, `drives.*` 설명도 해요체로 바꿨다(CLI는 이 키를 쓰지 않는다). CLI의 `reason.*` 중 기술 용어가 든 것(`--select`, reparse point, file ID 등)은 `gui.reason.*`가 쉬운 말로 대신한다.


**테스트**
- 〔GUI 구현 결정〕 presenter/theme/icons/backend 단위 테스트(Qt 없음)와 `QT_QPA_PLATFORM=offscreen` Qt 스모크 테스트를 둔다. 스모크 테스트는 합성 공간 보기와 가짜 드라이브 목록을 쓰는 가짜 backend(`tests/fixtures/gui.py`)와 인라인 실행기를 쓴다. 모든 화면을 두 테마에서 실제로 그린다(`grab`). 실제 `QThread` 실행기는 몇 개의 테스트에서만 쓴다: GUI 스레드로 전달, GUI 이벤트 루프 없이 `wait`이 바로 돌아옴, 닫기 지연, `finish_tasks`. 세션 종료는 실제 MSG 구조체 주소를 넘긴 네이티브 필터 호출과 기록용 `ShutdownBlock`·`MoveMutex`로 시험한다. PySide6를 불러올 수 없으면 Qt 테스트만 건너뛴다.
- 〔GUI 구현 결정〕 실제 `SystemBackend` 테스트는 가짜 `DriveApi`(C: 하나)로 드라이브 목록을 읽고, `tmp_path`의 작은 트리를 실제로 스캔한 뒤 공간 보기를 만들고, 가짜 실행 환경(휴지통 대신 `tmp_path` 안으로 rename)에서 `run_confirmed`로 이동한다. `session/` 분기 커버리지 목표는 95% 이상, `trash/`는 100%를 유지한다.
- 〔GUI 구현 결정〕 화면 확인용 도구 `packaging/capture_gui.py`(배포하지 않음)는 모든 화면을 PNG로 그린다(AI 화면은 `ai-*`, 아래 〔AI GUI 결정〕). 모든 것을 `build/demo` 안에서 하고, 드라이브 목록은 가짜 `DriveApi`, `C:\`·`D:\` 스캔은 경로 문자열을 demo `scan.db`에 써서 실제 규칙으로 판정한 것이다(드라이브를 열거하거나 열지 않음). 실제 이동은 demo 트리를 테스트의 `MovingRecycler`(rename)로 옮기는 것뿐이다.


**AI 세부 분류 화면 (phase 3 slice B, 2026-11-20) 〔AI GUI 결정〕**
- 〔AI GUI 결정〕 Qt 없는 경계 `gui/aiservice.py`(`AIService`: 설정, 키 상태, 모델 상태·다운로드·삭제, `prepare`, `grant_consent`, `run`, `check_idle`, `shutdown`)와 문구 `gui/aiview.py`, Qt 쪽 `gui/aicontrol.py`(`AIController`)·`gui/aiwidgets.py`(설정 화면, 동의 창 둘, 결과 화면의 AI 줄)로 나눴다. 실제 구현 `SystemAIService`는 slice A의 `llm/*`만 부른다. 백엔드에 `ai_service()`가 없으면(테스트, `--smoke`) 디스크를 건드리지 않는 `NullAIService`를 쓴다.
- 〔AI GUI 결정〕 탐색 레일에 "설정"을 더했다(정리 기록과 진단 및 정보 사이, 아이콘은 슬라이더 둘). 설정 화면의 "AI 세부 분류" 구역: 켜기 체크 상자(기본 꺼짐)와 "규칙이 설명하지 못하는 100 MB 이상 항목에 'AI 추정' 설명을 붙여요. 등급과 선택은 바뀌지 않아요.", AI 고르기(직접 그린 둥근 라디오: 체크 상자와 헷갈리지 않게 원과 점, 알약 모양 없음) "내 PC에서 (내장 AI, 기본)" / "Claude (내 API 키)" / "OpenAI 호환 서버 (고급)", 고른 쪽의 세부 칸. 바꾸면 그 자리에서 `llm/settings.py`로 저장한다.
  - 내장 AI: 모델 이름(RAM으로 고른 기본 모델), 상태(설치 안 됨 / 내려받다 멈춤 / 설치됨 · 크기), 위치, "모델 내려받기"(멈춘 다운로드면 "이어서 내려받기"), "모델 지우기 (X 확보)", "위치 바꾸기"(폴더 고르기, 상위 폴더만 받아 `whereismygb-models` 아래에 둔다; `validate_override_root`로 먼저 확인). 모델이나 받다 만 파일이 있으면 "위치 바꾸기"는 꺼지고 "다른 곳에 두려면 먼저 모델을 지워 주세요."를 보인다(옮긴 뒤 1.3 GB가 버려지는 일이 없게). 상태를 읽을 때는 폴더를 만들지 않고, 다운로드를 시작할 때만 소유 표식과 함께 만든다. 엔진이 없으면 그 안내(`ai.engine.missing_engine`)를 보인다.
  - 다운로드 동의 창: 모델 이름, 크기, 라이선스(Apache-2.0)와 "모델 페이지" 링크, 저장 위치, 그 드라이브의 여유 공간, "huggingface.co에서 한 번만 내려받아요". 공간이 모자라면(남은 바이트 + 1 GiB) 내려받기 버튼이 꺼진다. 취소가 기본 버튼이다. 진행 막대(최대 1,000번만 갱신), 취소, 쉬운 오류 문장(`ai.model.*`: 공간 부족, 연결, 손상)을 보여 준다.
  - Claude: 비밀번호 입력란, "저장"/"지우기", 상태는 "저장됨"/"저장된 키 없음"뿐이다. 저장한 키는 입력란에서 바로 지우고 다시 읽어 보여 주지 않는다(`keystore.has_key`만 쓴다). 모델 목록은 가격표의 선택 가능 모델을 비싼 순서로 "Claude Opus 5.5 · 100만 토큰당 입력 $4 / 출력 $20"처럼 보여 준다(기본 `claude-opus-5-5`). 비용 한도(기본 $1.00; 바꾸면 `cost_cap_explicit`), "보내기 전에 경로를 가려요" 한 줄, SDK가 없으면 그 안내.
  - OpenAI 호환: 서버 주소, 모델 이름, 선택 API 키(주소마다 따로 저장; 주소가 없으면 입력란이 꺼진다), 이 PC의 서버로 보낼 때도 폴더 정보를 가려서 보낸다는 안내.
- 〔AI GUI 결정〕 결과 화면: 메모리 맵 범례와 알림 아래, 표 위에 AI 줄 하나(`AIStrip`, 테두리가 있는 "AI" 꼬리표 + 글, 다시 만들지 않고 글만 바꾼다).
  - AI 꺼짐이고 후보(`llm.features.is_candidate`, 이번 세션에 옮긴 것 제외)가 있으면 "규칙이 설명하지 못하는 큰 항목 N개 (합계 X). AI 세부 분류를 켜면 무엇인지 추정해 드려요. [설정 열기] [×]". 닫으면 이번 세션 동안 다시 보이지 않는다. AI를 끄면 이미 붙인 AI 표시도 지운다.
  - AI 켜짐: 결과를 보여 준 뒤 작업 스레드에서 `prepare`(이번 세션에 휴지통으로 옮긴 항목은 빼고; 내장 엔진은 캐시에 없는 항목이 있을 때만 이때 처음 시작, 실행의 취소 이벤트를 받은 백엔드 생성, 동의 확인; 아무것도 보내지 않음) → 필요하면 동의 창 → `run`. 줄에는 "AI가 항목 N개를 살펴보는 중 · k/N [중지]". 결과가 하나 올 때마다 `ResultsModel.apply_advisory`가 그 행만 바꾸고 목록은 그 행에만 `dataChanged`를 낸다(모델 리셋 없음). 현재 행이면 상세 창만 다시 만든다. 캐시 결과는 바로 온다.
  - 다른 화면으로 가거나 새 결과를 열거나 창을 닫으면 실행을 버린다(취소 신호, 늦게 온 결과는 세대 번호로 버림; 이미 받은 결과는 `state.db` 캐시에 있으므로 돌아오면 다시 시작해 바로 보인다). "중지"로 멈추면 같은 결과에서 저절로 다시 시작하지 않는다. 설정·키·모델이 바뀌면 다음 방문에 다시 돈다.
  - 오류는 한 줄 "AI를 쓸 수 없어 규칙 결과만 보여 드려요"와 "자세히"(원인 문장: `ai.engine.*`, `ai.error.*`, `ai.status.*`). 모델이 없거나 키가 없으면 실패가 아니라 설정 문제로 보고 "설정 열기"를 보인다. 나머지 기능은 그대로 동작한다.
- 〔AI GUI 결정〕 클라우드·원격(번들 엔진이 아닌 모든 엔드포인트, loopback 포함) 첫 사용 동의 창: provider와 host, 보낼 항목 수와 요청 수, 최악 비용과 한도(로컬 서버는 "무료"), `preview_payload()`의 **첫 요청 그대로**(읽기 전용 고정폭 상자, 사용자의 데이터가 시작하는 곳으로 스크롤; 시스템 프롬프트도 위에 그대로 있다), "서비스 주소마다 한 번만 물어봐요". 취소가 기본 버튼이다. 동의하면 작업 스레드가 `ConsentStore.grant(provider, host, privacy)`를 쓰고 실행한다. 거절하면 아무것도 보내지 않고 설정이 바뀔 때까지 다시 묻지 않는다. 러너도 동의 기록 없이는 보내지 않는다(이중 확인). 비용 추정을 위해 `llm.runner.estimate_cost(plan, backend, lang)`을 더했다(slice A에 추가한 유일한 함수).
- 〔AI GUI 결정〕 행 표시: AI가 설명한 행은 등급 표시를 "확인 필요"만 남기고, 이름 아래 설명 앞에 "AI 추정 · 다시 만들어지는 캐시"를 중립색(`info_text`), 600 굵기로 그린다. 아이콘·배경·알약 없음. 상세 열에는 "설명" 아래에 가는 테두리 상자 "AI 추정 (참고용)": AI 표시, 설명(템플릿 + 확신 + 모델의 짧은 이유; 등급 문장은 고정 문장과 겹치지 않게 뺐다), 고정 문장 "등급과 선택은 규칙이 정해요. AI는 설명만 붙여요." 상세 창은 스크롤되므로 상자가 잘리지 않는다.
- 〔AI GUI 결정〕 AI 글이 등급·선택·일괄 선택·계획·확인 창에 들어갈 길이 없게 했다. `ResultsModel`은 AI가 바꾼 항목을 표시용 행에만 쓰고, 선택·합계·`confirm()`·`titles()`는 규칙 항목(`_items`, `view`)만 읽는다. 테스트가 AI 결과 전후의 등급·선택·행 상태·합계·확인 핸들이 같음과, 확인 창의 모든 글에 AI 글이 없음을 확인한다.
- 〔AI GUI 결정〕 스레드: AI 작업(엔진 시작, 실행, 모델 다운로드·삭제, 유휴 검사)은 `tasks.DaemonRunner`(파이썬 daemon 스레드 + GUI 스레드의 중계 `QObject`, queued 시그널)로 돌린다. 창의 `busy` 자리를 차지하지 않으므로 스캔·이동과 함께 돌 수 있고, 창을 닫을 때 기다리지 않는다(취소만 알린다; `state.db`는 짧은 트랜잭션, 다운로드는 `.part`로 이어받기). 닫을 때와 `finish_tasks`에서 엔진을 daemon 스레드로 멈추고 최대 2초만 기다린다(Job Object가 앱과 함께 엔진을 끝낸다). 60초마다 `QTimer`가 실행 중이 아닐 때만 `check_idle`을 작업 스레드에서 부른다. 서비스는 실행 중에는 엔진을 끄지 않고, 결과마다 `touch()`한다.
- 〔AI GUI 결정〕 한도·단위: 모델 크기는 앱 전체와 같이 1024 단위로 보인다(1,280,835,840 바이트 = "1.2 GB").
- 〔AI GUI 결정〕 설치 프로그램: 창에는 `cloud` extra(Claude SDK와 의존성 15개)를 넣고 `whereismygb.exe`에는 넣지 않는다. 단, pydantic과 그 의존성 넷은 Typer 0.28부터 쓰므로 `whereismygb.exe`에도 들어간다. `build_installer.py`가 고정한 llama.cpp b12360 zip을 받아(크기·SHA-256, `build/cache`에 재사용, 불일치면 중단) `llama-server.exe`와 그 import 폐포, CPU 백엔드 14개, 라이선스만 `engine\`에 넣고 `--version`으로 시작을 확인한다. `--smoke`는 Claude 클라이언트를 오프라인으로 만들어 보고 엔진 위치를 보고한다.
- 〔AI GUI 결정〕 테스트: `tests/test_gui_ai.py`(가짜 `AIService`, 인라인 실행기와 실제 `DaemonRunner`), 격리된 데이터 폴더 위의 `SystemAIService`(가짜 키·엔진·백엔드·다운로더; 제작한 스캔에서 원격 백엔드가 동의 전에는 요청을 하나도 받지 않음), 설치 프로그램 테스트(엔진 고정값, 재사용·거부, 파일 선택, 문구). 화면 확인은 `capture_gui.py`의 `ai-*` 화면(가짜 키, 엔진·다운로더 없음, 호출되지 않는 원격 백엔드로 만든 실제 미리보기, 꾸민 AI 결과).


### 10.6 공간 보기와 세 단계 등급 (2026-11-11) 〔ADR-0011〕

> 드라이브 단위 흐름의 UI 중립 계층이다. 코드 위치는 `platform/drives.py`, `session/drives.py`, `session/space.py`, `session/explain.py`, `session/clean.py`(`run_confirmed`)이다. Qt 화면은 이 계층 위에 있다(§10.5, 2026-11-11 화면 개편).

**드라이브 선택** (`session.drives.drive_choices(lang, api=None, timeout_s=5, db_path=None)`)
- 고정 드라이브마다 표시 이름("로컬 디스크 (C:)"), 상태 문구(스캔 가능, 또는 스캔하지 않는 이유), 그 드라이브 루트의 현재 완료 스캔을 돌려준다. `platform.drives.list_drives`와 같은 계약이다: 호출자 스레드에서는 `GetLogicalDrives`만 부르고 문자마다의 호출(`GetDriveTypeW` 포함)은 모두 마감이 있는 조회 스레드에서 하며, 최대 `timeout_s` 동안 막히므로 작업 스레드에서 부르고, 멈춘 드라이브는 `timeout`으로 나오며 다시 조회하지 않고, `QueryDosDeviceW`가 실패한 드라이브는 `unavailable`(SUBST를 배제할 수 없음), 비 Windows는 빈 목록이다.

**공간 보기** (`session.space.load_space(db_path, scan_uids, rules=, lang=)`)
- 스캔마다 필터 없는 `build_plan`(나이 제한 없음. 실행 때 24시간 게이트를 다시 봄)을 만들고, 크기순 `SpaceItem` 목록, 드라이브별 `DriveSpace`, 등급별 합계를 돌려준다. 쓸 수 없는 스캔(없음, 미완료, 현재 스캔 아님)은 `SpaceNotice`로 건너뛴다. 한 스캔의 루트가 다른 스캔 루트 안이면 바깥 스캔만 쓰고 안쪽은 `nested_scan`으로 뺀다(한 번만 셈). 락을 잡지 않는다.
- 등급(표시 전용): safe·likely_safe → 안전, review·미분류·설명 없는 폴더·덮이지 않은 큰 파일 → 확인 필요, never·보호·구조 → 위험. 예외 하나(제품 책임자 결정): 주 규칙이 `explain_only` 런처 게임 규칙(`game.*`)인 항목은 보호 영역 안이어도 **확인 필요**로 표시한다. 판정·선택 가능 여부는 그대로이고 그 항목은 옮길 수 없고 미리 선택되지 않는다(테스트로 고정). 옮길 수 있음 = 계획 풀, 미리 선택 = 계획의 초기 선택. 어느 것도 계획보다 넓지 않다(테스트가 두 집합이 같음을 확인).
- 하위 범주(표시 전용): `subcategory`(안정 키: `game`, `browser_cache`, `dev_build`, `windows`, `system_file`, `unknown` 등), `subcategory_label`("게임 (Steam)"), `subcategory_source` ∈ {`rule`, `protected`, `none`}. 규칙이 먼저 정한다. `advisory_label`은 나중의 조언 라벨러를 위한 빈 자리이며 등급·이동·미리 선택을 바꾸지 못한다.
- 나열 하한은 `session.space.LIST_MIN_BYTES` = 100 MiB(= scan.db 부분 인덱스 `file_big`의 하한 `store.schema.BIG_FILE_MIN`) 하나다. 그 이상인 보호·규칙·미분류 finding, 시스템 영역 구조 finding, **설명 없는 폴더**(finding 밖이고 아래에 finding이 없는, 하한 이상의 가장 깊은 폴더. 옮길 수 없음), 덮이지 않은 큰 파일을 나열한다. 폴더·파일은 스캔당 각 500개까지이고 상한은 덮인 파일을 거른 뒤 적용하며, 남은 수는 `unlisted_folders`·`unlisted_files`와 `not_listed` 알림으로 알린다. CLI 출력은 바뀌지 않는다.
- 나열 기준, 구조 컨테이너 제외, **중복 계산 금지 규칙**(`own_size` = `size` − 가장 가까운 나열 후손들의 `size`, 모든 합계는 `own_size`의 합, 옮길 수 있는 항목은 `own_size == size`)은 ADR-0011과 `session/space.py` 모듈 설명에 정리했다.
- 성능(약 100만 파일·20만 폴더 기준): 드라이브 요약은 `dir` 행만 읽고, 큰 파일은 부분 인덱스만 읽으며(`INDEXED BY file_big`), 설명 없는 폴더는 집계 열 한 번으로 고른다. 합성 DB 시간 측정 테스트가 있다.
- `SpaceView.rows()`는 표시 행이다: `target: contents` 규칙의 하위 항목(예: `%TEMP%`)은 그 폴더당 한 행으로, 64 MiB 미만인 같은 규칙·같은 등급 항목(예: 여러 `__pycache__`)은 한 행으로 묶는다. 선택은 항목 단위다.
- 드릴다운: `load_inside(db_path, scan_uid, path, view=)`는 큰 직계 하위 폴더(저장된 집계, 한 단계)와 큰 파일(직속 파일 + 아래 어디든 하한 이상, 부분 인덱스)을 돌려주고, 나열된 항목이면 그 id를 붙인다. 하위 트리를 재귀로 훑지 않는다.

**설명** (`session.explain`)
- 규칙 항목: 제목은 규칙 이름(`unit: child_dirs`이면 폴더 이름이 제목이고 규칙 이름이 설명, `project_artifact`이면 "규칙 이름 · 프로젝트 폴더"), "무엇인가"는 범주 문구, "왜"는 등급 근거(동기화 폴더면 경고 추가), "어떻게"는 이동 안내(옮길 수 있을 때)나 차단 사유와 규칙의 재생성 안내다. 네이티브 명령은 `rules.native` 허용 목록의 텍스트만 보여 준다.
- 보호·구조 항목: 범주별 제목과 세 문구(`space.cat.*`). Windows 폴더 → 디스크 정리, 최대 절전 모드 파일 → 관리자 터미널의 `powercfg /h off`, 가상 디스크 → `docker system prune` 뒤 압축, 가상 메모리 파일 → "Windows에 맡기세요"(명령 없음). 아무것도 실행하지 않는다.

**여러 드라이브에 걸친 이동** (`CleanSession.run_confirmed(confirmed, on_result=, on_excluded=)`)
- `with clean_session(CleanRequest(), runtime) as s: s.run_confirmed([i.confirmed() for i in checked])`. 스캔별로 `open_confirmed` → `execute`를 차례로 부르고 `MultiSummary`(스캔별 `ScanRun`, 결과, 제외, 경보, "휴지통 확인", 종료 코드)를 돌려준다. 거부된 스캔은 보고하고 다음을 계속한다. 실행기가 배치를 멈췄으면(`trash.service.BatchState.aborted`: 경보, 시간 초과, 감사 기록 실패. 마지막 항목이어도) 또는 항목이 시간 초과·중단되면 남은 스캔을 `batch_aborted`로 보고하고 실행하지 않는다. 파일 사용 중 같은 보통의 항목 오류에서는 멈추지 않는다. 예외로 끝나도 `CleanSession.last_run`에 지금까지의 결과가 남는다. 실행하지 않은 확인 항목은 모두 `on_excluded`로 간다. 게이트는 하나도 약해지지 않는다.

---

## 11. 비기능 요구사항

| 항목 | 목표 |
|---|---|
| 최소 사양 | Windows 10 22H2 이상/11 x64. 규칙 전용 RAM 4 GB, 2B 모델 8 GB(엔진 피크 RSS < 2.5 GB, ⚠ M0-S3) |
| 스캔 성능 | ⚠ M0-S5 실측 후 확정. 참고: 단일 스레드 scandir만으로 cold 19–31k entries/s |
| 메모리 | 스캔 중 상주 200 MB 이하(엔진 제외) |
| scan.db | 100만 엔트리당 약 0.3 GB 이하(축약 후). 여유 공간이 1 GB 미만이면 집계 전용 모드 |
| 텔레메트리 | 없음 |
| 업데이트 | 자동 업데이트 없음. `uv tool upgrade`, 새 zip, (Phase 3) winget. `update --check`는 옵트인 |
| Python | `>=3.12`. CI는 3.12/3.13/3.14와 3.15(실패 허용), exe는 3.13 |

---

## 12. 빌드, 배포, 품질

- **도구**: uv, hatchling(src layout), ruff, mypy strict(`src` 전체), pytest, Typer(`>=0.27,<0.30`) + Rich, pywin32(버전 고정).
- **테스트**:
  - 단위: pyfakefs로 규칙 엔진 테스트.
  - 통합: `tmp_path`로 실제 scandir, SQLite, 실행기 테스트. junction·symlink 순환, 긴 경로, 잠긴 파일, 권한 거부, 한글 파일명, WOF 압축 파일 포함.
  - **골든 픽스처**: NPKI, 카카오톡, placeholder 흉내, `resources\app` 안의 node_modules, lock 없는 .venv, sync root 안의 vhdx, Cargo target + CACHEDIR.TAG, HF 캐시 + CACHEDIR.TAG, TEMP 오설정(C:\, D:\, 프로필, 빈 값). 규칙이 바뀔 때마다 "선택 가능/기본 선택 집합" 스냅샷을 비교한다.
  - **속성 기반 테스트**: 임의의 LLM 출력과 악의적 폴더명이 선택 가능 집합과 대량 선택 결과를 바꾸지 못함을 확인한다.
  - **스키마 테스트**: 금지 조합마다 IntegrityError가 나는지 확인한다.
  - 핸들 안정성: report → 재스캔 또는 DB 재생성 → 이전 핸들로 `clean --yes`를 실행하면 아무것도 이동하지 않아야 한다.
- **exe**: PyInstaller onedir zip(UPX 미사용). 기본 매니페스트에 longPathAware가 포함되므로 빌드 산출물을 검사하는 테스트만 둔다. 스모크 테스트를 거친다. SHA256SUMS와 provenance를 첨부한다.
- **서명과 릴리스**:
  - `v0.0.x` **프리뷰**(서명 없음 명시)를 먼저 공개한다. SignPath 신청 요건 중 "이미 릴리스됨"을 충족하기 위해서다.
  - `v0.1.0` 정식 공개는 서명된 산출물로 하는 것을 목표로 한다(exe, llama-server, ggml DLL). 지연되면 "unsigned"로 명시하고 출시한다.
  - README FAQ:
    - SmartScreen: "추가 정보 → 실행"으로 진행 가능.
    - **Smart App Control**: 강제 모드에서는 우회 방법이 없다. 서명되지 않은 exe는 실행되지 않는다. 이 경우 PyPI 설치를 쓰고, 엔진은 Ollama 연동으로 대체한다.
- **Windows 설치 프로그램** (ADR-0010, 2026-11-08) 〔설치 프로그램 구현 결정〕
  - 〔설치 프로그램 구현 결정〕 `packaging/pyinstaller/whereismygb-app.spec`이 onedir 폴더 하나(`dist/pyinstaller/WhereIsMyGB/`)에 exe 두 개를 만든다. 창 모드 `WhereIsMyGB-App.exe`(console=False, 앱 아이콘, 버전 리소스)와 콘솔 `whereismygb.exe`가 `_internal/`을 함께 쓴다. exe마다 PYZ 아카이브가 따로 있고, `whereismygb.exe`의 분석은 `whereismygb.spec`과 같다(GUI_EXCLUDES에 더해 CLOUD_EXCLUDES로 `anthropic`을 뺀다). 따라서 Qt DLL이 옆에 있어도 `whereismygb.exe`는 Qt를 import하지 않는다. `check_exe.py`가 `whereismygb.exe` 아카이브에 `PySide6`·`shiboken6`·`whereismygb.gui` 모듈이 없는지 확인한다. 독립 콘솔 zip은 지금처럼 `whereismygb.spec`으로 따로 만들며 Qt가 전혀 없다. 설치 사용자도 `whereismygb`를 쓸 수 있게 하려고 한 폴더에 묶었다.
  - 〔설치 프로그램 구현 결정〕 Qt는 QtCore/QtGui/QtWidgets만 남긴다(`spec_common.trim_qt`). 플러그인은 `platforms/qwindows`(실제 창), `platforms/qoffscreen`(빌드 스모크 테스트), `imageformats/qico`(창 아이콘)뿐이다. Fusion 스타일은 QtWidgets에 들어 있어 `styles/`가 필요 없다. 앱이 Qt 번역을 불러오지 않으므로(문구는 `locales`, 폴더 선택은 Windows 기본 대화 상자) `translations/`도 뺀다. `opengl32sw.dll`, Qt 도구, QML도 뺀다. 2026-11-08 실측(AI 엔진과 Claude SDK를 넣기 전): onedir 75.9 MiB(79,603,325바이트, 파일 213개; Qt6Core 10.0 MB, Qt6Gui 9.2 MB, Qt6Widgets 6.2 MB, PySide6 바인딩 11.8 MB). 같은 파일을 LZMA2(solid, 최대)로 압축하면 22.8 MiB이므로 설치 프로그램은 약 23–25 MB로 예상한다(ISCC 실측은 CI에서).
  - 〔설치 프로그램 구현 결정〕 Inno Setup 6(`packaging/installer/whereismygb.iss`). `PrivilegesRequired=lowest`(권한 선택 창 없음), `{autopf}\WhereIsMyGB`(= `%LOCALAPPDATA%\Programs\WhereIsMyGB`), x64compatible, Windows 10 이상, 영어·한국어·일본어. 시작 메뉴 바로 가기(AppUserModelID = 앱의 `APP_ID`), 바탕 화면 아이콘과 "`whereismygb`를 PATH에 추가(현재 사용자)"는 체크 해제된 선택 작업이다. 설치가 끝나면 앱을 연다. AppId GUID는 고정이며 테스트로 지킨다.
  - 〔설치 프로그램 구현 결정〕 레지스트리는 Inno의 HKCU 제거 항목과, 사용자가 고른 경우 `HKCU\Environment`의 `Path`뿐이다. PATH는 `[Registry]`가 아니라 `[Code]`에서 항목 단위로 다룬다(값 전체를 지우는 `uninsdeletevalue`를 쓰면 사용자의 PATH가 사라진다). 설치 때 `{app}` 항목을 더하고, 제거할 때 그 항목만 빼고 나머지는 그대로 다시 쓴 뒤 `WM_SETTINGCHANGE`를 보낸다(설치 때는 `ChangesEnvironment=yes`). 〔설치 프로그램 구현 결정〕(리뷰 반영, 2026-11-09) `{app}`이 유일한 항목이어서 남는 것이 없으면(`Kept = ''`) 빈 문자열을 쓰지 않는다. 대신 `RegDeleteValue(HKCU, 'Environment', 'Path')`로 값을 지운다. 빈 사용자 `Path` 값이 제거 뒤에 남지 않게 하려는 것이다. `{app}` 항목이 없었으면 아무것도 쓰거나 지우지 않는다. HKLM은 쓰지 않는다.
  - 〔설치 프로그램 구현 결정〕 제거는 `{app}`에 설치한 파일만 지운다. `[UninstallDelete]`가 없고, `{app}` 밖의 것은 지우지 않는다. 데이터 폴더(`%LOCALAPPDATA%\WhereIsMyGB`: scan.db, audit.jsonl)는 §9.2 계약대로 남기고, 제거 프로그램이 그 위치를 알려 준다. 업그레이드 때는 `CloseApplications`(Restart Manager)로 실행 중인 앱을 닫고, `{app}\WhereIsMyGB-App.exe`가 이미 있을 때만 `{app}\_internal`과 `{app}\engine`을 먼저 지워 예전 번들 파일이 남지 않게 한다. 〔설치 프로그램 구현 결정〕(리뷰 반영, 2026-11-09) 이동 중에는 업그레이드·제거를 하지 않는다. 앱은 이동하는 동안 세션 뮤텍스 `WhereIsMyGB.MoveInProgress`를 쥔다(§10.5, `.iss`의 `#define MoveMutex`와 같음을 테스트가 확인). `AppMutex`로 설치·제거 프로그램이 시작할 때 확인하고, 있으면 "항목을 휴지통으로 옮기는 중" 문구(`SetupAppRunningError`·`UninstallAppRunningError`를 en/ko/ja로 바꿈)와 확인(다시 시도)·취소를 보여 준다. 마법사를 여는 동안 이동이 시작될 수 있으므로 `PrepareToInstall`에서 `CheckForMutexes`로 다시 확인하고, 있으면 "끝날 때까지 기다린 다음 설치 프로그램을 다시 실행하세요"(`MoveInProgress`, en/ko/ja)로 설치 준비 페이지에서 멈춘다. 이 함수는 Inno 문서대로 `CloseApplications`의 사용 중 파일 검사보다 먼저 불리므로 `[InstallDelete]`보다 앞선다. 제거는 `InitializeUninstall`에서 같은 확인을 하고, 있으면 `SuppressibleMsgBox`(`MoveInProgressUninstall`)를 띄운 뒤 False를 돌려준다.
  - 〔설치 프로그램 구현 결정〕(2026-11-12, ADR-0012) 이전 이름으로 설치된 것을 업그레이드할 때: `AppId`는 그대로라 같은 앱으로 보고 옆에 따로 설치하지 않는다. `UsePreviousAppDir=not IsLegacyInstall`로 그 경우에만 이전 폴더 대신 `{autopf}\WhereIsMyGB`에 설치한다(이후 업그레이드는 폴더를 그대로 쓴다). 이전 폴더는 Inno가 이 AppId로 HKCU에 쓴 제거 키의 `Inno Setup: App Path`에서 읽기만 하고, 그 안에 예전 exe가 있을 때만 인정한다. `[InstallDelete]`는 그 폴더의 예전 앱 파일(두 exe, `_internal\`, `unins000.exe`/`.dat`)만 이름으로 지우고, 폴더는 비었을 때만 지운다(`dirifempty`). 바로 가기는 예전 이름의 시작 메뉴·바탕 화면 `.lnk` 두 파일만 지운다. 예전 폴더의 PATH 항목도 빼고, `AppMutex`·`MoveInProgress`는 예전 앱의 뮤텍스도 확인한다. 예전 데이터 폴더는 건드리지 않고 마침 화면이 그 위치를 알려 준다. 새 앱은 스캔 결과와 기록 없이 시작한다. 이름과 경로의 대응표는 ADR-0012에 있다.
  - 〔설치 프로그램 구현 결정〕 마법사 순서: 언어 → 환영(현재 사용자만, 관리자 불필요, 휴지통 이동만, 네트워크 전송 없음) → 라이선스 → 설치 전 안내 → 설치 위치(필요한 디스크 공간 표시) → 추가 작업 → 설치 준비 → 완료(앱 실행). 라이선스와 안내문은 언어마다 `packaging/installer/docs/`의 파일이다(UTF-8 BOM, `[Languages]`의 `LicenseFile`·`InfoBeforeFile`).
    - 라이선스 페이지(`license-<lang>.txt`): 해당 언어의 MIT 요약(법적 효력은 영어 원문), 함께 설치되는 제3자 구성요소와 라이선스(Qt/PySide6/shiboken6 LGPL-3.0과 소스 위치, Python, pywin32, MSVC 런타임, PyInstaller 부트로더, Inno Setup, 로컬 AI 엔진(llama.cpp, libomp), Claude SDK와 의존성), 그리고 `LICENSE`와 같은 MIT 원문. 원문이 같은지는 테스트가 확인한다.
    - 설치 전 안내(`info-before-<lang>.txt`): 하는 일·하지 않는 일, 개인정보(기본은 전송 없음, AI를 켰을 때의 모델 다운로드와 클라우드 전송, 텔레메트리·자동 업데이트 없음, 파일 내용은 `CACHEDIR.TAG` 앞부분만 읽음), 권한, 설치 내용과 위치, 레지스트리(HKCU만), 데이터 폴더, 제거, 요구 사항과 알림(저장소 센스, 서명 없음/SmartScreen, 일본어판은 앱 화면이 영어·한국어뿐임). 필수 항목은 테스트가 확인한다.
    - LGPL-3.0·GPL-3.0 전문, THIRD_PARTY_NOTICES, PySide6/shiboken6 `.dist-info`는 `_internal/`에 들어가며 앱의 진단·정보 화면이 그 파일을 연다.
  - 〔설치 프로그램 구현 결정〕(ADR-0012로 바꿈) 앱 아이콘은 "도망가는 유령"이다. 모양은 `src/whereismygb/gui/mark.py` 한 곳에 있고(64 격자 원본, 64 px 미만은 픽셀 격자에 맞추고 16·20·24 px는 속도선 둘·사각 눈·두 이빨 밑단의 전용 배치), `packaging/make_icon.py`가 `QPainter`/`QPainterPath`(안티에일리어싱, QtSvg 없음)로 `QImage`에 그린다. 16–128 px는 32비트 DIB, 256 px는 PNG 프레임이다. 결과 `src/whereismygb/gui/whereismygb.ico`를 커밋하고, 테스트가 픽셀 단위로 스크립트 출력과 같은지 확인한다. PNG의 zlib 바이트는 zlib 빌드마다, Qt의 래스터 혼합은 CPU마다 반올림이 다를 수 있어 채널당 3까지의 차이는 허용한다. 같은 기계·같은 Qt에서는 매번 바이트까지 같다. 탐색 레일의 표지와 대체 창 아이콘도 같은 `mark.paint_mark`로 그린다.
  - 〔설치 프로그램 구현 결정〕 `WhereIsMyGB-App.exe --smoke [--smoke-out FILE]`(또는 `WHEREISMYGB_GUI_SMOKE=1`)은 `SmokeBackend`(폴더 추천 없음, scan.db 열지 않음) 위에 창을 offscreen으로 만들고 JSON 한 줄(버전, Qt/PySide6 버전, frozen, 플랫폼, 아이콘 크기, 번들 문서)을 쓴 뒤 0으로 끝난다. 아무것도 나열·스캔·기록하지 않는다. `packaging/smoke_gui_exe.py`가 빌드된 exe에 이를 돌려 검사한다.
  - 〔설치 프로그램 구현 결정〕 빌드는 `packaging/build_installer.py`(PyInstaller → `check_exe.py` → `smoke_gui_exe.py` → ISCC, 크기와 SHA-256 출력)다. CI(`ci.yml`의 `installer` job)는 매 push마다 러너 이미지에 깔린 Inno Setup 6으로 컴파일까지 한다. 릴리스(`release.yml`의 `installer` job)는 Inno Setup 6.7.4를 SHA-256(`a549929319f9…0e8c`)과 Authenticode 서명(Pyrsys B.V.)을 확인한 뒤 설치해 쓰고, setup.exe를 SHA256SUMS, 빌드 출처 증명, 초안 릴리스에 넣는다. 설치 프로그램은 어디서도 실행하지 않는다.
  - 〔설치 프로그램 구현 결정〕 로컬에서 Inno 설치 프로그램을 실행하지 않고 ISCC를 얻으려고 innoextract 1.9(최신 릴리스, GPG·SHA-256 확인)를 시험했지만 Inno Setup 6.7.x를 읽지 못했다("Could not determine setup data version", 6.2.x까지 지원). 대신 Inno Setup 자체의 포터블 모드(`/PORTABLE=1 /CURRENTUSER`)로 `build/tools/innosetup/`에 설치해 컴파일한다. 전후 HKCU 비교에서 변화 없음(RELEASING.md). 첫 컴파일에서 Inno 6.7이 `HWND_BROADCAST` 등을 미리 정의해 중복 식별자 오류가 나서, `[Code]`의 상수와 외부 함수 이름에 `WHEREISMYGB_`/`WhereIsMyGB` 접두어를 붙였다.
- **PyPI**: Trusted Publishing을 쓰고 build와 publish job을 분리한다. 엔진 wheel도 PyPI에 올린다(extra-index-url을 쓰지 않음).
- **저장소 위생**: README 3종(en/ko/ja, 그림은 `packaging/capture_readme.py`가 예시 데이터로 만든다), CONTRIBUTING, SECURITY.md(위험한 제안은 보안 이슈로 취급), CoC 3.0, 이슈 폼, Conventional Commits(CHANGELOG는 직접 쓴다), SemVer 0.x, THIRD_PARTY_NOTICES.

---

## 13. 로드맵 (Phase 1을 릴리스 단위로 분할)

### M0: 검증 스파이크

| # | 검증 | 실패 시 |
|---|---|---|
| S1 | SMB, FAT32, NukeOnDelete, MaxCapacity, 로컬 SUBST, 폴더 마운트, NoRecycleFiles, 260자 초과 경로에서 SHFileOperation/IFileOperation의 동작, sink의 TSF 플래그, 조상 핸들이 rename을 막는지<br>**비관리자 부분 완료 (2026-11-01)**: SUBST, 260자 초과, 긴 하위 경로에서 세 방식 모두 무경고 영구 삭제됨을 확인했다. sink의 raise 방식 취소가 유효함도 확인했다. 결과는 [`spikes/m0_s1_recycle/RESULTS.md`](../spikes/m0_s1_recycle/RESULTS.md). 관리자 매트릭스(`admin_matrix.ps1`)는 미실행 | 경로 화이트리스트를 더 좁힘 |
| S2 | llama.cpp CI 빌드(CPU 변종 포함), `response_format` 형태, Qwen3.5 thinking 비활성, 엔진 키 환경변수명 | 자체 빌드한 llama-cpp-python wheel |
| S3 | 약 100개 ko/en 평가셋으로 0.8B, 2B, Gemma 4 E2B, Kanana 비교. 저사양 노트북 포함 2–3대에서 `llama-bench`와 피크 RSS 측정 | 기본 모델 변경, 레이블만 출력하는 모드 |
| S4 | `uv tool install`의 환경 마커 의존성 동작, Typer 도움말에 gettext 적용 가능 여부 | 문서로 대응 |
| S5 | 실제 프로필(node_modules가 많은 환경)에서 스캔→규칙→writer 전 구간 벤치마크. cold, 1 스레드와 4–8 스레드 | §11 목표 수정 |
| S6 | provider별 기본 모델 실제 요청 스모크 테스트 | 데이터 파일 수정 |
| S7 | 실제 개발/ML 머신 3–5대에서 "한 번에 휴지통으로 보낼 수 있는 용량 대 텍스트 안내 용량" 비율 측정 (go/no-go) | 단위 분할 규칙 강화 |

### v0.1: 규칙 + 안전한 정리 (Windows x64)

- **포함**: pre-flight와 router, ScandirScanner, 경로 정체성, scan.db, 구조 보호, 보호 목록, 템플릿 검증, 카탈로그 v1, sync root 정책, `report`(실행 계획 포함), `clean`(실행기와 모든 거부 경로), `history`, 간이 `doctor`, ko/en 문자열.
- **제외**: LLM, 중복 탐지, Tier 2 `clean`.
- **종료 기준**: 골든 스냅샷 통과, 실행기 분기 커버리지 100%, S1의 거부 시나리오 통과.
- 이 단계 전후로 `v0.0.x` 프리뷰를 내고 SignPath를 신청한다.

### v0.2: 로컬 AI (Phase 1 범위)

- 〔2026-11-20, ADR-0014〕 창의 AI 세부 분류(feature builder, 러너, 내장 엔진, 모델 매니저, OpenAI 호환)를 프리뷰에 먼저 구현했다. 남은 것은 `analyze`·`model` 명령과 엔진 wheel이다.
- 클러스터 선택, feature builder, 작업 러너, LlamaServerBackend, 엔진 wheel, 모델 매니저, `analyze`, `model`, 엔진 장애 폴백, OpenAICompat(loopback: Ollama/LM Studio).
- **종료 기준**: S3 평가 기준 통과, 엔진 피크 RSS 목표 달성.

### v0.3: BYOK + 중복

- 〔2026-11-20, ADR-0014〕 원격 엔드포인트, 마스킹, 동의, 비용 가드, Claude 어댑터도 창에 먼저 구현했다. 남은 것은 `config set-key`, `scan --dupes`, `restore`다.
- remote 엔드포인트, 마스킹, 동의, 비용 가드, Anthropic 어댑터, `config set-key`, `scan --dupes`, `restore`.

### Phase 2 / 3

- **Phase 2**:
  - MftScanner: 사용자가 **이미 연 관리자 셸**에서 `scan --mft`로 실행하면 공유 scan.db에 기록하고, `clean`은 일반 셸에서 모든 재검증을 거쳐 실행한다. UAC 자동 상승은 하지 않는다.
  - USN 증분 재스캔, GPU(Vulkan) 엔진, Tier 2 플랫폼별 `clean` 프로토콜(APFS 클론, iCloud dataless 대응).
- **Phase 3**: TUI(Textual), 실시간 동기화(선택), winget/Scoop.

---

## 14. 결정 현황

| # | 항목 | 결정 (2026-11-01) |
|---|---|---|
| 1 | 로컬 엔진 | **직접 빌드·서명한 llama-server 번들** (ADR-0002 승인). 프리뷰는 업스트림 b12360을 번들(ADR-0014) |
| 2 | 기본 모델 | **Qwen3.5-2B 기본, 저사양 0.8B** (ADR-0003 승인, M0-S3 실측으로 최종 확인) |
| 3 | 출시 단위 | **v0.1 규칙과 안전한 정리 → v0.2 로컬 AI → v0.3 BYOK와 중복 탐지** |
| 4 | 네이티브 정리 명령 | **텍스트 안내 전용** (ADR-0004 승인) |
| 5 | 문서 언어 | 설계 문서와 ADR은 한국어. README는 언어별 파일(`README.md` 영문 기본, `README.ko.md`, `README.ja.md` …). 코드 주석, 커밋 메시지, CONTRIBUTING은 영문 |
| 6 | 프로젝트 이름 | **WhereIsMyGB**, 명령·패키지 `whereismygb` (2026-11-20 사용자 결정, ADR-0013) |
| 7 | 배포 형태와 GUI | **설치 프로그램 + 설치 후 GUI, Qt(PySide6-Essentials)** (2026-11-08 사용자 결정, ADR-0010). CLI는 고급 사용자용으로 유지 |

## 부록 A. 원안 대비 변경

| 원안 | 개정 | 근거 |
|---|---|---|
| 파일 단위 AI 스코어(0~100) | 규칙 우선 판정 + residual 클러스터 LLM 레이블(열거형) | 비용·시간, 소형 모델 점수의 신뢰도 |
| status PENDING/ANALYZING/COMPLETED | `llm_job` pending/in_flight/done/failed/skipped + 소유자 기반 회수 | 재시도와 다중 프로세스 |
| 단일 `file_metadata` | scan/dir/file/finding/llm_job + state.db | 경로 정규화, 캐시와 영속 데이터 분리 |
| DATETIME | epoch 정수(ns) | 비교와 정렬 |
| 로컬 AI Phase 2 | Phase 1 (v0.2) | 사용자 결정 |
| llama-cpp-python 내장 | 직접 빌드·서명한 llama-server 번들 | wheel 부재, 명령어 셋 크래시, 장애 격리, 서명 |
| 0.5–1B | 2B 기본, 0.8B 저사양 | 품질 |
| 삭제 결정은 사용자에게 | + 휴지통 전용, Fail-Closed, 관리자 실행 시 정리 거부 | send2trash 무경고 영구 삭제 위험 |
| (없음) | 경로 정체성, 구조 보호, 판정 병합 규칙, 템플릿 검증 | 우회 경로 차단 |
| (없음) | 하드링크·placeholder·휴지통 한도를 반영한 용량 계산과 실행 계획 | 회수 가능 용량 과대 표시 방지 |

## 부록 B. 적대적 검토 반영 (2026-11-01)

검토자 5명(안전, Windows, 데이터, 제품, LLM·프라이버시)이 지적한 61건 중 반박 검증을 통과한 59건(치명 4, 높음 23, 보통 27, 낮음 5)을 반영했다. 주요 반영 사항:

- **실행 경로 일원화**: canonical 경로와 file ID 일치, SUBST·폴더 마운트·NoRecycleFiles·260자 경로 거부, 디렉터리 재보행 (§7.1)
- **경로 정체성**: `path_key`, 8.3 이름과 대소문자 처리 (§4.3)
- **판정 안전성**: CHECK 제약 강화, 판정 불변 트리거, `llm` source 제거 (§5.3)
- **판정 병합과 보호 범위**: 가장 엄격한 판정이 이기는 병합, 구조 보호, 보호 목록 확장, 템플릿 검증, CACHEDIR.TAG 서명 확인 (§6)
- **선택 핸들과 `--yes` 의미**: `scan_uid` 기반 핸들, `--yes`는 재확인 조건을 건너뜀으로 처리, 대량 선택은 규칙 항목에만 (§5.2, §7.3)
- **영구 삭제 예외 정의**: 자기 소유 디렉터리와 알려진 이름 계약 (§9.2)
- **중복 처리**: survivor 불변식, 정체성 기반 해시 캐시, v0.2로 연기 (§4.5)
- **용량 계산**: 하드링크 배타/공유 분리, ReFS·WOF 처리 (§4.4)
- **AI 계층**: 클러스터 선택 재설계(residual, 서로 겹치지 않는 절단면), endpoint locality 기반 마스킹과 동의, HMAC 길이 연장, 표시 시점 역치환, 캐시 키 버킷화, 비용 가드 실제 누적, provider quirks 보강 (§8)
- **엔진 실행 사양**: 컨텍스트, 스레드, 우선순위, API 키를 환경변수로 전달, 환경 정리 (§8.5)
- **로드맵 분할**: v0.1/v0.2/v0.3, Tier 2 읽기 전용, 프리뷰 후 서명, M0 S5–S7 추가 (§13)
- **반박되어 반영하지 않은 2건**: "sink가 유일한 방어선이다"(실제로는 pre-flight가 존재함), "용량 검사가 축출(eviction)을 막지 못한다"(§7.1에 이미 거부 조건이 있으며 이번에 문구를 명확히 함)
