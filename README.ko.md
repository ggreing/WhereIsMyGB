[English](README.md) | **한국어** | [日本語](README.ja.md)

# WhereIsMyGB

**Windows 드라이브를 무엇이 채우고 있는지, 지워도 되는지, 왜 그런지 알려 주는 앱입니다.**
무료 오픈소스 데스크톱 앱이자 명령줄 도구입니다. 직접 고른 항목을 휴지통으로 옮기기만 하고,
영구 삭제는 하지 않습니다.

<img src="docs/images/demo-ko.gif" width="820" alt="드라이브 두 개를 골라 검사하고, 등급별 결과를 보고, 항목 하나를 확인한 뒤 9개를 휴지통으로 옮기는 과정">

*실제 앱 화면이며, 드라이브와 파일은 예시로 만든 것입니다.*

> **상태: v0.0.1 프리뷰, 아직 정식 배포 전입니다.** 아래 기능은 모두 Windows에서 동작합니다.
> 릴리스 페이지에는 아직 설치 파일이 없으니 [지금 써 보기](#지금-써-보기)를 참고하세요.

## 사용 방법

### 1. 드라이브 고르기

검사할 드라이브에 체크하고 **검사** 버튼을 누릅니다. 폴더 하나만 보려면 **특정 폴더만 검사**를
누릅니다. 이름과 크기만 읽고 파일 내용은 열지 않습니다. USB·네트워크 드라이브와, exFAT처럼
휴지통을 믿을 수 없는 드라이브는 검사하지 않습니다.

<img src="docs/images/drives-ko.png" width="820" alt="C:와 D:에 체크한 드라이브 화면">

### 2. 등급별로 결과 보기

위쪽 막대는 차지한 공간을 세 등급으로 나눠 보여 줍니다. 등급을 누르면 그 등급만 볼 수 있습니다.

| 등급 | 뜻 | 고를 수 있나요? |
|---|---|---|
| 🟩 **안전** | 필요하면 다시 생기거나 다시 받을 수 있는 것: 캐시, 임시 파일, 빌드 결과물 | 예. 확실한 항목은 미리 체크돼 있습니다 |
| 🟨 **확인 필요** | 아직 쓸 수도 있는 것: 게임, AI 모델, 오래된 설치 파일, 정체를 모르는 큰 폴더 | 하나씩만. 자물쇠가 있는 항목은 이 앱에서 옮기지 않으며, 상세 설명에 다른 방법이 나옵니다 |
| 🟥 **위험** | Windows나 앱이 쓰는 파일, 인증서와 키 | 아니요. 항상 잠겨 있습니다 |

<img src="docs/images/results-ko.png" width="820" alt="등급별로 나뉜 막대와 큰 순서로 정렬된 항목 목록이 있는 결과 화면">

### 3. 항목을 눌러 자세히 보기

오른쪽에 무엇인지, 왜 그 등급인지, 어떻게 정리하는지 나옵니다. Steam, Docker, Ollama, Hugging
Face처럼 다른 프로그램으로 지워야 하는 항목은 방법이나 복사할 명령을 보여 줍니다. 이 명령은
직접 실행하셔야 하며, WhereIsMyGB가 대신 실행하지 않습니다. **안에서 큰 것 보기**를 누르면 폴더
안에서 큰 항목을 볼 수 있습니다.

<img src="docs/images/detail-ko.png" width="820" alt="내려받은 AI 모델을 고르자 오른쪽에 설명과 정리 방법이 나온 화면">

### 4. 확인하고 휴지통으로 옮기기

**휴지통으로 옮기기**를 누르고 목록을 한 번 더 확인합니다. 옮기기 직전에 항목마다 다시 검사하며,
확실하지 않거나 그사이 바뀐 항목은 그대로 둡니다.

<img src="docs/images/confirm-ko.png" width="820" alt="옮길 항목 목록과 확보 예상 용량이 나온 확인 창">

### 5. 되돌리거나 휴지통 비우기

마음이 바뀌면 Windows 휴지통에서 복원하면 됩니다. 무엇을 옮겼는지는 **정리 기록**에 남습니다.
**공간은 휴지통을 비워야 생깁니다.** 휴지통 비우기는 WhereIsMyGB가 대신 하지 않습니다.

<img src="docs/images/moved-ko.png" width="820" alt="9개를 모두 옮긴 결과 화면">

## 선택 기능: 모르는 항목을 AI가 추정

기본으로 꺼져 있습니다. **설정**에서 켜면 규칙이 설명하지 못하는 100 MB 이상 항목에 "AI 추정"
설명이 붙습니다. AI는 설명만 합니다. 등급을 바꾸거나 항목을 고르거나 옮길 수 없습니다.

| 어디서 동작하나 | PC 밖으로 나가는 것 |
|---|---|
| **내 PC에서** (내장 AI, 기본) | 파일 정보는 나가지 않습니다. 동의하면 huggingface.co에서 모델을 한 번 내려받습니다 |
| **Claude** (내 API 키) | 가린 폴더 정보. 처음 보내기 전에 보낼 내용을 그대로 보여 줍니다 |
| **OpenAI 호환 서버** | 위와 같은 내용이 입력한 서버로 갑니다. 내 PC에서 돌리는 서버라면 나가지 않습니다 |

<img src="docs/images/settings-ko.png" width="640" alt="AI 세부 분류가 꺼져 있고 내장 AI가 선택된 설정 화면">

## 알아보는 항목

- **게임:** Steam, Epic Games, Battle.net, Riot, EA, Ubisoft, GOG, Xbox 게임과 올바른 제거 방법
- **개발 파일:** `node_modules`, `.venv`, 빌드 결과물, 패키지 캐시
- **AI 모델:** Hugging Face, Ollama 모델(모델별)
- **컨테이너와 가상 머신:** Docker, WSL 디스크
- **Windows와 앱:** 임시 파일, 브라우저·앱 캐시, `Windows.old`, 오래된 설치 파일
- **공동인증서(NPKI, GPKI, EPKI):** 항상 보호

등급은 정해진 [규칙](src/whereismygb/rules/catalog)이 매기고, 여러 규칙이 겹치면 가장 엄격한 쪽을
따릅니다. 크기는 하드링크, 클라우드에만 있는 파일, 휴지통 한도를 반영해 계산합니다.

## 안전 약속

- **휴지통 전용.** 사용자 파일에 대한 유일한 파괴적 행동은 *사용자가 명시적으로 선택한* 항목을
  휴지통으로 옮기는 것입니다. 휴지통 이동이 보장되지 않는 위치(네트워크 드라이브, FAT/exFAT,
  `NukeOnDelete`, 용량 초과, 긴 경로, 관리자 권한 실행)에서는 거부합니다. 휴지통을 비우거나
  영구 삭제하지 않습니다.
- **기본 상태에서는 아무것도 PC 밖으로 나가지 않습니다.** 텔레메트리, 자동 업데이트, 원격 규칙이 없고
  AI도 꺼져 있습니다. AI를 켜면 내장 AI는 동의를 받은 뒤 huggingface.co에서 모델을 한 번 내려받고 그
  뒤로는 PC 안에서 동작합니다. 사용자가 고른 클라우드 AI(BYOK)에는 가린 폴더 정보를 보내며, 첫 요청
  전에 보낼 내용을 그대로 보여 줍니다.
- **권한을 스스로 올리지 않습니다.** 관리자 권한을 요구하지 않으며, 관리자 권한으로 실행되면
  정리를 거부합니다.
- **확실하지 않으면 옮기지 않습니다(fail closed).** 각 항목은 옮기기 직전에 다시 확인합니다(같은 file ID, 안에
  링크 없음, 보호 항목 아님, 스캔 후 변경 없음, 휴지통 용량 충분). 확인할 수 없는 것이 하나라도
  있으면 거부하고 그대로 둡니다.
- **동기화 폴더는 기본으로 건너뜁니다.** OneDrive 등 클라우드 동기화 루트는 `--include-sync-roots`
  없이는 스캔하지 않으며, 그 안의 항목은 `--allow-sync-root`도 필요합니다. 그곳의 삭제는 모든 기기에
  반영되기 때문입니다.
- **저장소 센스 주의.** 저장소 센스가 N일 후 휴지통을 비우도록 설정돼 있으면 휴지통으로 옮긴
  항목은 약 N일 동안만 복원할 수 있습니다. `report --plan`, `clean`, `history`, `doctor`가 이를
  알려 줍니다.

## 설치

요구 사항: Windows 10 22H2 이상, x64(정리는 Windows 전용, 스캔과 보고서는 Linux·macOS에서도
동작).

### 지금 써 보기

첫 릴리스 전까지는 이 저장소를 내려받아 실행합니다(Python 3.12 이상과
[uv](https://docs.astral.sh/uv/) 필요).

```console
git clone https://github.com/ggreing/WhereIsMyGB.git
cd WhereIsMyGB
uv sync                        # 또는: py -3.13 -m uv sync
uv run whereismygb-gui         # 앱 창
uv run whereismygb --help      # 명령줄
```

내장 AI 엔진은 설치 프로그램에만 들어 있습니다. `main`에 올릴 때마다 서명 없는 테스트용 설치
파일도 만들어집니다. [Actions](https://github.com/ggreing/WhereIsMyGB/actions/workflows/ci.yml)에서
최근 실행을 열고 `installer-ci`를 받으면 됩니다(GitHub 로그인 필요, 7일간 보관).

### Windows 앱 (권장)

1. [릴리스 페이지](https://github.com/ggreing/WhereIsMyGB/releases)에서
   `WhereIsMyGB-0.0.1-setup-x64.exe`를 내려받습니다(*릴리스 후*).
2. 실행합니다. **관리자 권한이 필요 없습니다.** 현재 사용자에게만
   `%LOCALAPPDATA%\Programs\WhereIsMyGB`로 설치하고 시작 메뉴에 WhereIsMyGB를 추가합니다.
   바탕 화면 아이콘과 `whereismygb` 명령의 PATH 추가는 선택 사항입니다(기본은 체크 해제).
3. 설치가 끝나면 WhereIsMyGB가 열립니다. 드라이브를 고르고 [사용 방법](#사용-방법)을 따라 합니다.

프리뷰는 **코드 서명이 없습니다**. SmartScreen이 "Windows의 PC 보호"를 띄우면 아래처럼 파일을
검증한 뒤 **추가 정보** → **실행**을 누릅니다. 스마트 앱 컨트롤 강제 모드에서는 서명되지 않은
프로그램이 막힙니다. [FAQ](#faq)를 참고하세요.

**제거:** 설정 > 앱 > 설치된 앱 > WhereIsMyGB > 제거. 프로그램만 지웁니다. 스캔 데이터와
정리 기록(`%LOCALAPPDATA%\WhereIsMyGB`)은 남으므로 필요 없으면 그 폴더를 직접 지우세요. 이미 휴지통에
있는 항목도 그대로 남습니다. **업그레이드:** 새 버전 설치 프로그램을 실행하면 됩니다. 실행 중인
WhereIsMyGB는 먼저 닫습니다.

### 명령줄과 Python 패키지 (고급)

설치 프로그램에는 명령줄 도구 `whereismygb.exe`도 들어 있습니다("whereismygb 명령을 PATH에 추가"를 체크하거나
설치 폴더에서 실행). 설치 프로그램 없이 쓰려면:

**Python 패키지** (Python 3.12 이상, *릴리스 후*):

```console
uv tool install whereismygb        # 명령줄만; 또는: pipx install whereismygb
whereismygb --version
pip install "whereismygb[gui]"     # 창(Qt/PySide6) 포함; whereismygb-gui로 실행
```

v0.0.x 프리뷰는 PyPI가 아니라 TestPyPI에 먼저 올립니다. PyPI에 올라가기 전까지는 해당
[GitHub 릴리스](https://github.com/ggreing/WhereIsMyGB/releases)에 첨부된 wheel을 설치합니다
(의존성은 그대로 PyPI에서 받습니다):

```console
uv tool install https://github.com/ggreing/WhereIsMyGB/releases/download/v0.0.1/whereismygb-0.0.1-py3-none-any.whl
```

**명령줄 zip** (Python 불필요, *릴리스 후*): `whereismygb-0.0.1-win-x64.zip`을 내려받아 아래처럼
검증한 뒤, 원하는 폴더에 압축을 풀고 그 폴더의 터미널에서 `.\whereismygb.exe`를 실행합니다.
`whereismygb.exe`는 `_internal` 폴더와 같은 위치에 둬야 합니다. 이 zip에는 창과 Qt가 없습니다.

### 내려받은 파일 검증

모든 릴리스에는 `SHA256SUMS` 파일과 GitHub 빌드 출처 증명(이 저장소의 릴리스 워크플로가
빌드했다는 attestation)이 있습니다:

```console
# PowerShell: SHA256SUMS에서 해당 파일의 줄과 비교
Get-FileHash .\WhereIsMyGB-0.0.1-setup-x64.exe -Algorithm SHA256
# Linux / macOS / Git Bash
sha256sum -c SHA256SUMS --ignore-missing
# GitHub CLI: 서명과, 이 저장소에서 빌드됐는지 확인
gh attestation verify WhereIsMyGB-0.0.1-setup-x64.exe --repo ggreing/WhereIsMyGB
gh attestation verify whereismygb-0.0.1-win-x64.zip --repo ggreing/WhereIsMyGB
```

## 명령줄 사용법

이 저장소의 사본에서 `uv run whereismygb`로 실행하는 예입니다(Python 3.12 이상과
[uv](https://docs.astral.sh/uv/) 필요). 패키지나 exe를 설치했다면 `uv run`을 빼면 됩니다.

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

- `--execute` 없는 `clean`은 아무것도 옮기지 않습니다. `--execute`는 선택(`1-5,8`, `g2`,
  `-g2.3`, `safe`, `none`, `?`)과 확인을 묻습니다. `--yes`를 붙이면 묻지 않는 대신 `--select`
  핸들이 필요합니다. REVIEW 항목은 핸들로만 고를 수 있습니다.
- `ollama rm`, `docker system prune` 같은 명령은 텍스트로만 보여 줍니다. whereismygb는 실행하지 않습니다.
- 모든 명령에 `--plain`이 있습니다. `report`, `clean`, `history`, `doctor`는 `--lang en|ko`
  (또는 `WHEREISMYGB_LANG`)를, `scan`, `report`, `doctor`는 `--json`을 지원합니다. `WHEREISMYGB_HOME`으로
  whereismygb 자신의 데이터(스캔 DB, 감사 기록)를 다른 로컬 폴더로 옮길 수 있습니다.

## FAQ

**SmartScreen이 "Windows의 PC 보호" 경고를 띄웁니다.** v0.0.x 설치 프로그램과 exe는 아직 코드
서명이 없어서 SmartScreen이 알아보지 못합니다. 위처럼 내려받은 파일을 검증했다면 **추가 정보**를 누른 뒤
**실행**을 누르면 됩니다. 서명된 빌드는 v0.1.0을 목표로 합니다.

**스마트 앱 컨트롤(Smart App Control)이 설치 프로그램이나 exe를 막습니다.** 강제 모드에서는 서명되지 않은
프로그램을 막으며 예외로 허용할 방법이 없습니다. 대신 Python 패키지를 쓰세요(`uv tool install
whereismygb` 또는 `pipx install whereismygb`, 프리뷰가 TestPyPI에만 있는 동안은 릴리스
wheel). 사용자의 Python에서 실행되며 기능은 같습니다.

**exe가 파일 하나가 아니라 폴더인 이유는 무엇인가요?** 단일 파일 exe는 실행할 때마다 `%TEMP%`에 압축을
풀어서 느리고 백신 오탐이 잦습니다. onedir 구성은 빨리 시작하고, 포함한 모든 구성 요소의 라이선스
전문을 담고 있습니다([THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) 참고). 앱에서는 Qt
라이브러리(LGPL-3.0)도 교체할 수 있는 별도 파일로 남습니다.

**데이터는 어디에 저장되나요?** `%LOCALAPPDATA%\WhereIsMyGB`(스캔 데이터베이스, 모든 이동의 감사
기록)에 저장되며, 프로그램 폴더 `%LOCALAPPDATA%\Programs\WhereIsMyGB`와 따로 있습니다. 제거하면
프로그램 폴더만 지웁니다. `WHEREISMYGB_HOME`으로 데이터를 다른 로컬 폴더로 옮길 수 있습니다.

## 설계 문서

- [설계 문서](docs/DESIGN.md)
- [아키텍처 결정 기록(ADR)](docs/adr/README.md)

## 개발 빠른 시작

요구 사항: Python 3.12 이상, [uv](https://docs.astral.sh/uv/).

```console
py -3.13 -m uv sync          # Windows. 그 외: uv sync
uv run pytest
uv run whereismygb --version
uv run whereismygb doctor
```

린트, 타입 검사, 규칙 리뷰 정책은 [CONTRIBUTING.md](CONTRIBUTING.md)(영문)를 참고하세요.

## 라이선스

[MIT](LICENSE) © 2026 ggreing
