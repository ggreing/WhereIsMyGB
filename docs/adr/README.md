# Architecture Decision Records

결정 기록 형식: 상태 / 맥락 / 결정 / 결과(트레이드오프). 상태는 `제안` → `승인` → (`대체됨`).
2026-11-01: 적대적 검토 결과를 반영해 0001, 0002, 0003, 0004, 0005, 0008을 개정했다(DESIGN 부록 B 참고).

| # | 제목 | 상태 |
|---|---|---|
| [0001](0001-rules-first-advisory-llm.md) | 규칙 우선 판정, LLM은 조언 전용 | 승인 (2026-11-01 사용자 결정) |
| [0002](0002-local-engine-bundled-llama-server.md) | 로컬 엔진: 직접 빌드한 llama-server 자식 프로세스 | 승인 (2026-11-01). ADR-0014가 보완(프리뷰는 업스트림 번들) |
| [0003](0003-default-local-model.md) | 기본 로컬 모델: Qwen3.5-2B, 저사양 0.8B | 승인 (2026-11-01, M0-S3 실측으로 최종 확정) |
| [0004](0004-recycle-only-fail-closed.md) | 휴지통 전용·Fail-Closed 실행기 (send2trash 미사용) | 승인 (2026-11-01, 네이티브 명령은 텍스트 안내 전용) |
| [0005](0005-sqlite-split-single-writer.md) | SQLite scan.db/state.db 분리, 단일 writer | 제안 |
| [0006](0006-byok-raw-httpx-masking.md) | BYOK는 httpx 직접 어댑터, 기본 마스킹 | 승인 (마스킹 기본: 사용자 결정). 어댑터 방식은 ADR-0014가 대체 |
| [0007](0007-no-elevation-telemetry-autoupdate.md) | 권한 상승·텔레메트리·자동 업데이트·원격 규칙 없음 | 제안 |
| [0008](0008-python-toolchain-packaging.md) | Python 3.12+, Typer/Rich, uv/hatchling, PyInstaller onedir | 승인 (Python + exe: 사용자 결정) |
| [0009](0009-sync-roots-not-descended-by-default.md) | sync root는 기본적으로 내려가지 않음 (`--include-sync-roots` opt-in) | 승인 (사용자 결정) |
| [0010](0010-gui-pyside6-installer.md) | 설치 프로그램과 데스크톱 GUI: Qt(PySide6-Essentials, 선택 extra `gui`), LGPL 동적 링크, Inno Setup 사용자별 설치 | 승인 (2026-11-08 사용자 결정: 설치 프로그램 + 설치 후 GUI, Qt(PySide6)) |
| [0011](0011-drive-scan-space-view-three-grades.md) | 드라이브 단위 스캔, 공간 보기, 세 단계 표시 등급(안전/확인 필요/위험), 게임 런처 규칙, 여러 스캔에 걸친 이동 | 제안 (2026-11-11) |
| [0012](0012-rename-to-wheredidmygbgo.md) | 이름을 WhereDidMyGBGo(명령 `wheremygb`)로 바꾸고 "도망가는 유령" 아이콘을 쓴다. 같은 AppId로 이전 설치를 깨끗하게 업그레이드 | 승인 (2026-11-12 사용자 결정). 이름은 ADR-0013이 대체 |
| [0013](0013-rename-to-whereismygb.md) | 이름을 WhereIsMyGB(명령 `whereismygb`)로 바꾼다. 설치 프로그램은 Storage Advisor와 WhereDidMyGBGo 설치를 모두 업그레이드 | 승인 (2026-11-20 사용자 결정) |
| [0014](0014-ai-labelling-implementation.md) | AI 세부 분류 구현: 프리뷰는 업스트림 llama.cpp b12360을 빌드 때 번들, Claude는 공식 `anthropic` SDK(선택 extra `cloud`), OpenAI 호환은 표준 라이브러리, 키는 Windows 자격 증명 관리자, AI 기본 꺼짐, 동의 후 모델 다운로드, 100 MB 기준 | 승인 (2026-11-20 사용자 결정). ADR-0002·0006 보완 |
| [0015](0015-silkscreen-redesign.md) | 창 디자인을 메인보드 실크스크린으로 바꾼다: 무광 기판, 선 테두리와 핀 1 표시, 금색은 누를 수 있는 것에만, 등급은 네모 LED + 낱말, Bahnschrift 라벨과 숫자, 짧고 건조한 창 문구 | 승인 (2026-11-22 사용자 결정) |
