# ADR-0008: Python 3.12+, Typer/Rich, uv/hatchling, PyInstaller onedir

- 상태: 승인 (Python + PyPI + exe, CLI + Rich: 2026-11-01 사용자 결정), 세부 도구는 제안
- 관련: DESIGN §12

## 맥락 (2026-11-01 기준)

- Python 3.10은 2026-10에 지원이 종료됐다. 3.12부터 `DirEntry.is_junction()`을 쓸 수 있다. platformdirs 최신 버전은 3.11 이상을 요구한다.
- Typer 0.27은 Click을 벤더링했다. 0.x 버전이라 마이너 버전 업에도 깨질 수 있다.
- PyInstaller onefile은 실행할 때마다 %TEMP%에 압축을 풀어서 느리고 백신 오탐이 잦다.
- 개인 개발자가 한국에서 Azure Artifact Signing을 쓸 수 없다. 남은 선택지는 SignPath Foundation(첫 릴리스 이후 신청 가능)이다.

## 결정

- **Python**: `requires-python >=3.12`. CI는 3.12/3.13/3.14(3.15는 실패 허용), exe는 3.13으로 빌드한다.
- **CLI**: Typer `>=0.27,<0.28` + Rich. 서비스 계층은 Typer를 import하지 않고, `--help` 출력은 스냅샷 테스트로 고정한다.
- **프로젝트 도구**: uv(env, lock, build, publish), hatchling(src layout, gettext `.mo` 빌드 훅), ruff, mypy strict(core), pytest.
- **exe**: PyInstaller **onedir zip**(UPX 미사용), 커밋된 `.spec` 파일로 빌드한다. 기본 매니페스트에 longPathAware가 이미 들어 있으므로 빌드 산출물을 검사하는 테스트만 둔다. 직접 빌드한 llama-server를 포함한다.
- **배포**: PyPI Trusted Publishing(엔진 wheel 포함, extra-index-url 사용 안 함), SHA256SUMS, provenance attestation.
- **서명 일정**: `v0.0.x` 프리뷰(서명 없음 명시) → SignPath 신청 → `v0.1.0`은 서명된 산출물을 목표로 한다. README에 SmartScreen과 Smart App Control 안내를 둔다.

## 결과

- (+) 의존성이 가볍고 빌드를 재현할 수 있다. 개발자 경험도 좋다.
- (−) 서명을 받기 전에는 SmartScreen 경고가 뜬다. README FAQ로 대응한다.
- (−) Typer의 마이너 업그레이드마다 회귀를 확인해야 한다.
