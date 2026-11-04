[English](README.md) | **한국어** | [日本語](README.ja.md)

# Storage Advisor (가칭)

> **상태: 프리릴리스 (v0.1 개발 중).** Windows에서 스캔, 규칙 판정, 실행 계획, 휴지통 전용
> 정리, 기록, `doctor`가 동작한다. 아직 PyPI 패키지나 서명된 실행 파일은 없다. 아래처럼
> 소스에서 설치하고, `--execute`를 붙이기 전에 `clean` 미리보기를 꼭 확인할 것.

Storage Advisor는 Windows 우선 오픈소스 CLI 도구다. 로컬 디스크를 스캔해서 "무엇이 큰가"를 넘어
"**이걸 지워도 되는가, 왜 그런가**"를 설명한다.

## 앞으로 할 일

- **판정은 결정론적 규칙이 맡는다.** 구조 보호, 보호 목록(시스템 파일, 자격 증명, 공동인증서,
  가상 디스크, 메일 저장소), 선언형 YAML 규칙으로 각 항목을 `safe`, `likely safe`, `review`,
  `protected`로 분류한다. 항상 가장 엄격한 판정이 이긴다.
- **AI는 조언만 한다.** 로컬 초소형 모델(llama.cpp)이 규칙으로 분류되지 않은 큰 폴더를 요약하고
  정체를 설명한다. 정렬과 설명만 할 수 있고, 어떤 항목도 선택 가능하게 만들거나 위험도를 바꿀 수 없다.
- **개발·ML 잔여물을 안다.** `node_modules`, `.venv`, 빌드 산출물, 패키지 캐시, Hugging Face·Ollama
  모델(모델별), Docker/WSL 디스크, 국내 앱(카카오톡, 웨일, NPKI 보호).
- **정확한 용량.** 하드링크, 클라우드 placeholder, 휴지통 한도를 반영해 실제로 확보되는 용량을 계산한다.
- **실행 계획.** 휴지통으로 처리할 수 없는 항목(`docker system prune`, `ollama rm` 등)은 사용자가
  직접 실행할 명령을 텍스트로 안내한다.

## 안전 약속

- **휴지통 전용.** 사용자 파일에 대한 유일한 파괴적 행동은 *사용자가 명시적으로 선택한* 항목을
  휴지통으로 옮기는 것이다. 휴지통 이동이 보장되지 않는 위치(네트워크 드라이브, FAT/exFAT,
  `NukeOnDelete`, 용량 초과, 긴 경로, 관리자 권한 실행)에서는 거부한다. 휴지통을 비우거나
  영구 삭제하지 않는다.
- **기본 상태에서는 아무것도 PC 밖으로 나가지 않는다.** 텔레메트리, 자동 업데이트, 원격 규칙이 없다.
  기본 AI는 로컬에서 동작한다. 클라우드 AI(BYOK)는 옵트인이며, 전송 전에 경로를 마스킹한다.
- **권한을 스스로 올리지 않는다.** 관리자 권한을 요구하지 않으며, 관리자 권한으로 실행되면
  정리를 거부한다.
- **실패하면 닫힌다(fail closed).** 각 항목은 옮기기 직전에 다시 확인한다(같은 file ID, 안에
  링크 없음, 보호 항목 아님, 스캔 후 변경 없음, 휴지통 용량 충분). 확인할 수 없는 것이 하나라도
  있으면 거부하고 그대로 둔다.
- **동기화 폴더는 기본으로 건너뛴다.** OneDrive 등 클라우드 동기화 루트는 `--include-sync-roots`
  없이는 스캔하지 않으며, 그 안의 항목은 `--allow-sync-root`도 필요하다. 그곳의 삭제는 모든 기기에
  반영되기 때문이다.
- **저장소 센스 주의.** 저장소 센스가 N일 후 휴지통을 비우도록 설정돼 있으면 휴지통으로 옮긴
  항목은 약 N일 동안만 복원할 수 있다. `report --plan`, `clean`, `history`, `doctor`가 이를
  알려 준다.

## 설계

- [설계 문서](docs/DESIGN.md)
- [아키텍처 결정 기록(ADR)](docs/adr/README.md)

## 사용법 (프리릴리스, 소스 설치)

요구 사항: Windows 10 22H2 이상(정리는 Windows 전용, 스캔과 보고서는 Linux·macOS에서도 동작),
Python 3.12 이상, [uv](https://docs.astral.sh/uv/). 아직 PyPI 릴리스는 없다. 이 저장소의
사본에서:

```console
py -3.13 -m uv sync                 # .venv에 stadv 설치 (그 외 OS: uv sync)
uv run stadv scan                   # 기본은 사용자 프로필, 또는: uv run stadv scan D:\work
uv run stadv report                 # 공간을 차지하는 것, 규칙별 판정과 핸들 <스캔>:<번호>
uv run stadv report --plan          # 순위표 하나: 휴지통 그룹 + 직접 실행할 명령
uv run stadv clean                  # 미리보기만: 그룹 g1, g2, ..., 휴지통 한도, 제외 항목
uv run stadv clean --select 7f3a9c:42,7f3a9c:43 --execute   # 이 항목을 휴지통으로 이동
uv run stadv history                # 무엇을 옮겼는지, 휴지통 어디에 있는지
uv run stadv doctor                 # 읽기 전용 진단, 버그 보고용은 --export diag.zip
```

- `--execute` 없는 `clean`은 아무것도 옮기지 않는다. `--execute`는 선택(`1-5,8`, `g2`,
  `-g2.3`, `safe`, `none`, `?`)과 확인을 묻는다. `--yes`를 붙이면 묻지 않는 대신 `--select`
  핸들이 필요하다. REVIEW 항목은 핸들로만 고를 수 있다.
- `ollama rm`, `docker system prune` 같은 명령은 텍스트로만 보여 준다. stadv는 실행하지 않는다.
- 모든 명령에 `--plain`이 있다. `report`, `clean`, `history`, `doctor`는 `--lang en|ko`
  (또는 `STADV_LANG`)를, `scan`, `report`, `doctor`는 `--json`을 지원한다. `STADV_HOME`으로
  stadv 자신의 데이터(스캔 DB, 감사 기록)를 다른 로컬 폴더로 옮길 수 있다.

## 개발 빠른 시작

요구 사항: Python 3.12 이상, [uv](https://docs.astral.sh/uv/).

```console
py -3.13 -m uv sync          # Windows. 그 외: uv sync
uv run pytest
uv run stadv --version
uv run stadv doctor
```

린트, 타입 검사, 규칙 리뷰 정책은 [CONTRIBUTING.md](CONTRIBUTING.md)(영문)를 참고한다.

## 라이선스

[MIT](LICENSE) © 2026 ggreing
