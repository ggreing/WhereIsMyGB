[English](README.md) | **한국어** | [日本語](README.ja.md)

# WhereIsMyGB

> **상태: v0.0.1 프리뷰 (서명 없음).** Windows에서 스캔, 규칙 판정, 실행 계획, 휴지통 전용
> 정리, 기록, `doctor`가 데스크톱 창과 명령줄 모두에서 동작한다. 프리뷰는 **서명되지 않은**
> Windows 설치 프로그램, 명령줄 zip, Python 패키지로 배포한다([설치](#설치), [FAQ](#faq) 참고).
> 서명된 빌드는 v0.1.0을 목표로 한다. `--execute`를 붙이기 전에 `clean` 미리보기를 꼭 확인할 것.

WhereIsMyGB는 Windows 우선 오픈소스 데스크톱 앱이자 CLI 도구다. 로컬 디스크를 스캔해서 "무엇이 큰가"를 넘어
"**이걸 지워도 되는가, 왜 그런가**"를 설명한다.

이름은 이 앱이 답하는 질문 그대로다: *내 GB는 어디 있지?* 명령은 `whereismygb`다.
이름을 정한 이유와 바뀐 것은 [ADR-0013](docs/adr/0013-rename-to-whereismygb.md)에 있다.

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
- **기본 상태에서는 아무것도 PC 밖으로 나가지 않는다.** 텔레메트리, 자동 업데이트, 원격 규칙이 없고
  AI도 꺼져 있다. AI를 켜면 내장 AI는 동의를 받은 뒤 huggingface.co에서 모델을 한 번 내려받고 그
  뒤로는 PC 안에서 동작한다. 사용자가 고른 클라우드 AI(BYOK)에는 가린 폴더 정보를 보내며, 첫 요청
  전에 보낼 내용을 그대로 보여 준다.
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

## 설치

요구 사항: Windows 10 22H2 이상, x64(정리는 Windows 전용, 스캔과 보고서는 Linux·macOS에서도
동작).

### Windows 앱 (권장)

1. [릴리스 페이지](https://github.com/ggreing/WhereIsMyGB/releases)에서
   `WhereIsMyGB-0.0.1-setup-x64.exe`를 내려받는다(*릴리스 후*).
2. 실행한다. **관리자 권한이 필요 없다.** 현재 사용자에게만
   `%LOCALAPPDATA%\Programs\WhereIsMyGB`로 설치하고 시작 메뉴에 WhereIsMyGB를 추가한다.
   바탕 화면 아이콘과 `whereismygb` 명령의 PATH 추가는 선택 사항이다(기본은 체크 해제).
3. 설치가 끝나면 WhereIsMyGB가 열린다. 폴더를 고르고, 스캔하고, 목록을 검토한 뒤 체크한
   항목을 휴지통으로 옮긴다.

프리뷰는 **코드 서명이 없다**. SmartScreen이 "Windows의 PC 보호"를 띄우면 아래처럼 파일을
검증한 뒤 **추가 정보** → **실행**을 누른다. 스마트 앱 컨트롤 강제 모드에서는 서명되지 않은
프로그램이 막힌다. [FAQ](#faq)를 참고한다.

**제거:** 설정 > 앱 > 설치된 앱 > WhereIsMyGB > 제거. 프로그램만 지운다. 스캔 데이터와
정리 기록(`%LOCALAPPDATA%\WhereIsMyGB`)은 남으므로 필요 없으면 그 폴더를 직접 지운다. 이미 휴지통에
있는 항목도 그대로 남는다. **업그레이드:** 새 버전 설치 프로그램을 실행하면 된다. 실행 중인
WhereIsMyGB는 먼저 닫는다.

### 명령줄과 Python 패키지 (고급)

설치 프로그램에는 명령줄 도구 `whereismygb.exe`도 들어 있다("whereismygb 명령을 PATH에 추가"를 체크하거나
설치 폴더에서 실행). 설치 프로그램 없이 쓰려면:

**Python 패키지** (Python 3.12 이상, *릴리스 후*):

```console
uv tool install whereismygb        # 명령줄만; 또는: pipx install whereismygb
whereismygb --version
pip install "whereismygb[gui]"     # 창(Qt/PySide6) 포함; whereismygb-gui로 실행
```

v0.0.x 프리뷰는 PyPI가 아니라 TestPyPI에 먼저 올린다. PyPI에 올라가기 전까지는 해당
[GitHub 릴리스](https://github.com/ggreing/WhereIsMyGB/releases)에 첨부된 wheel을 설치한다
(의존성은 그대로 PyPI에서 받는다):

```console
uv tool install https://github.com/ggreing/WhereIsMyGB/releases/download/v0.0.1/whereismygb-0.0.1-py3-none-any.whl
```

**명령줄 zip** (Python 불필요, *릴리스 후*): `whereismygb-0.0.1-win-x64.zip`을 내려받아 아래처럼
검증한 뒤, 원하는 폴더에 압축을 풀고 그 폴더의 터미널에서 `.\whereismygb.exe`를 실행한다.
`whereismygb.exe`는 `_internal` 폴더와 같은 위치에 둬야 한다. 이 zip에는 창과 Qt가 없다.

### 내려받은 파일 검증

모든 릴리스에는 `SHA256SUMS` 파일과 GitHub 빌드 출처 증명(이 저장소의 릴리스 워크플로가
빌드했다는 attestation)이 있다:

```console
# PowerShell: SHA256SUMS에서 해당 파일의 줄과 비교
Get-FileHash .\WhereIsMyGB-0.0.1-setup-x64.exe -Algorithm SHA256
# Linux / macOS / Git Bash
sha256sum -c SHA256SUMS --ignore-missing
# GitHub CLI: 서명과, 이 저장소에서 빌드됐는지 확인
gh attestation verify WhereIsMyGB-0.0.1-setup-x64.exe --repo ggreing/whereismygb
gh attestation verify whereismygb-0.0.1-win-x64.zip --repo ggreing/whereismygb
```

## 사용법

이 저장소의 사본에서 `uv run whereismygb`로 실행하는 예다(Python 3.12 이상과
[uv](https://docs.astral.sh/uv/) 필요). 패키지나 exe를 설치했다면 `uv run`을 빼면 된다.

```console
py -3.13 -m uv sync                 # .venv에 whereismygb 설치 (그 외 OS: uv sync)
uv run whereismygb scan                   # 기본은 사용자 프로필, 또는: uv run whereismygb scan D:\work
uv run whereismygb report                 # 공간을 차지하는 것, 규칙별 판정과 핸들 <스캔>:<번호>
uv run whereismygb report --plan          # 순위표 하나: 휴지통 그룹 + 직접 실행할 명령
uv run whereismygb clean                  # 미리보기만: 그룹 g1, g2, ..., 휴지통 한도, 제외 항목
uv run whereismygb clean --select 7f3a9c:42,7f3a9c:43 --execute   # 이 항목을 휴지통으로 이동
uv run whereismygb history                # 무엇을 옮겼는지, 휴지통 어디에 있는지
uv run whereismygb doctor                 # 읽기 전용 진단, 버그 보고용은 --export diag.zip
```

- `--execute` 없는 `clean`은 아무것도 옮기지 않는다. `--execute`는 선택(`1-5,8`, `g2`,
  `-g2.3`, `safe`, `none`, `?`)과 확인을 묻는다. `--yes`를 붙이면 묻지 않는 대신 `--select`
  핸들이 필요하다. REVIEW 항목은 핸들로만 고를 수 있다.
- `ollama rm`, `docker system prune` 같은 명령은 텍스트로만 보여 준다. whereismygb는 실행하지 않는다.
- 모든 명령에 `--plain`이 있다. `report`, `clean`, `history`, `doctor`는 `--lang en|ko`
  (또는 `WHEREISMYGB_LANG`)를, `scan`, `report`, `doctor`는 `--json`을 지원한다. `WHEREISMYGB_HOME`으로
  whereismygb 자신의 데이터(스캔 DB, 감사 기록)를 다른 로컬 폴더로 옮길 수 있다.

## FAQ

**SmartScreen이 "Windows의 PC 보호" 경고를 띄운다.** v0.0.x 설치 프로그램과 exe는 아직 코드
서명이 없어서 SmartScreen이 알아보지 못한다. 위처럼 내려받은 파일을 검증했다면 **추가 정보**를 누른 뒤
**실행**을 누르면 된다. 서명된 빌드는 v0.1.0을 목표로 한다.

**스마트 앱 컨트롤(Smart App Control)이 설치 프로그램이나 exe를 막는다.** 강제 모드에서는 서명되지 않은
프로그램을 막으며 예외로 허용할 방법이 없다. 대신 Python 패키지를 쓴다(`uv tool install
whereismygb` 또는 `pipx install whereismygb`, 프리뷰가 TestPyPI에만 있는 동안은 릴리스
wheel). 사용자의 Python에서 실행되며 기능은 같다.

**exe가 파일 하나가 아니라 폴더인 이유는?** 단일 파일 exe는 실행할 때마다 `%TEMP%`에 압축을
풀어서 느리고 백신 오탐이 잦다. onedir 구성은 빨리 시작하고, 포함한 모든 구성 요소의 라이선스
전문을 담고 있다([THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) 참고). 앱에서는 Qt
라이브러리(LGPL-3.0)도 교체할 수 있는 별도 파일로 남는다.

**데이터는 어디에 저장되나?** `%LOCALAPPDATA%\WhereIsMyGB`(스캔 데이터베이스, 모든 이동의 감사
기록)에 저장되며, 프로그램 폴더 `%LOCALAPPDATA%\Programs\WhereIsMyGB`와 따로 있다. 제거하면
프로그램 폴더만 지운다. `WHEREISMYGB_HOME`으로 데이터를 다른 로컬 폴더로 옮길 수 있다.

## 개발 빠른 시작

요구 사항: Python 3.12 이상, [uv](https://docs.astral.sh/uv/).

```console
py -3.13 -m uv sync          # Windows. 그 외: uv sync
uv run pytest
uv run whereismygb --version
uv run whereismygb doctor
```

린트, 타입 검사, 규칙 리뷰 정책은 [CONTRIBUTING.md](CONTRIBUTING.md)(영문)를 참고한다.

## 라이선스

[MIT](LICENSE) © 2026 ggreing
