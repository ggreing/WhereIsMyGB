# ADR-0009: sync root(클라우드 동기화 폴더)는 기본적으로 내려가지 않는다

- 상태: **승인** (2026-11-04 사용자 결정: 기본 제외 유지, `--include-sync-roots` opt-in. 접근 거부 폴더가 있으면 exit 4 유지)
- 관련: DESIGN §4.2, §6.5, ADR-0004

## 맥락

DESIGN 두 절이 서로 다르게 읽힌다.

- §4.2: "디렉터리: reparse 비트가 있으면 태그와 관계없이 내려가지 않는다."
- §6.5: sync root 안의 로컬 파일도 평가 대상으로 보고 강등(review)한다.

OneDrive 루트(`%USERPROFILE%\OneDrive`)는 reparse 비트와 Cloud Files 태그(attrs `0x431`, tag `0x9000701A`)를 갖지만 recall 비트는 없다. M1 구현은 이것을 SYNC_DIR로 분류하고 §6.5 쪽으로 해석해 내려갔다. 그래서 인자 없는 `stadv scan`(기본 루트 `%USERPROFILE%`)이 OneDrive 트리 전체를 Cloud Files 미니필터를 거쳐 열거했다. 이 PC에서 반복된 BugCheck 0x139의 유력한 원인이 바로 이 필터다. 검토에서 이 동작이 승인되지 않은 해석이라는 지적이 나왔다.

## 결정

사용자가 sync root 하강을 승인할 때까지 다음을 기본으로 한다.

- **SYNC_DIR(Cloud Files 태그, recall 비트 없음)은 leaf로 기록한다.** 플래그는 `CLOUD_TAGGED | EXCLUDED`이고 `excluded_dirs`로 계수한다. 그 안은 열거하지 않는다. placeholder(CLOUD_DIR)는 예전처럼 절대 내려가지 않는다.
- **환경 변수의 sync root도 제외한다.** `%OneDrive%`, `%OneDriveConsumer%`, `%OneDriveCommercial%` 값을 **문자열로만** 정규화해서 제외 키에 넣는다. 폴더를 열거나 probe하지 않는다.
- **sync root를 스캔 루트로 주면 거부한다.** 루트 자체가 SYNC_DIR이거나 위 환경 변수 경로의 안쪽이면 `ScanRefusedError(code="sync_root")`(exit 3)를 낸다.
- **명시적 opt-in**: `stadv scan --include-sync-roots`가 있을 때만 `ScanPlan.descend_sync_dirs`가 켜진다. 이때 위 거부와 환경 변수 제외를 끄고, SYNC_DIR 안의 로컬 내용을 열거한다. 이 경우에도 placeholder는 열지 않고, SYNC_FILE은 클러스터 반올림으로만 크기를 잡는다.

## 결과

- 기본 프로필 스캔은 OneDrive 아래를 건드리지 않는다. 보고서에는 OneDrive 폴더가 "not scanned / excluded"로 나온다.
- §6.5의 "sync root 안 로컬 파일 평가"는 opt-in 경로에서만 가능하다. 규칙 엔진(M2)이 들어올 때 이 기본값을 다시 결정한다.
- 트레이드오프: 기본 보고서는 OneDrive 안에 로컬로 내려받은 대용량 파일을 보여 주지 못한다. 안전(미니필터 부하 회피)을 우선했다.
