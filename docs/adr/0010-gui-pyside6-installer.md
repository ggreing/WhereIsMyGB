# ADR-0010: 설치 프로그램과 데스크톱 GUI (Qt / PySide6)

- 상태: **승인** (2026-11-08 사용자 결정: 설치 프로그램 + 설치 후 GUI, Qt(PySide6))
- 관련: DESIGN §3.2, §10.5, §12, ADR-0004, ADR-0007, ADR-0008, ADR-0009

## 맥락

- 이 도구는 오픈소스이고, 대상에는 개발자가 아닌 사용자도 있다. 지금은 터미널에서 `stadv scan` → `stadv report` → `stadv clean`을 차례로 입력하고, 선택 문법(`g2`, `-g2.3`)이나 `--select <핸들>`도 익혀야 한다. 사용성 장벽이 크다.
- v0.0.1 프리뷰 exe는 콘솔 프로그램이다. 탐색기에서 더블클릭하면 콘솔 창이 잠깐 떠서 도움말만 출력하고 곧바로 닫힌다. 사용자는 "아무 일도 일어나지 않았다"고 받아들인다.
- GUI도 CLI와 **같은 안전 불변식**을 지켜야 한다. 판정은 규칙이 하고, 일괄 선택은 `bulk_ok`(SAFE / LIKELY SAFE) 항목만 대상이다. REVIEW 항목은 하나씩 명시적으로 고른다. 이동은 휴지통으로만 한다. 실행 직전의 게이트(현재 스캔·24시간, 정체성 재확인, 실행 중인 앱, sync root, 휴지통 용량, 관리자 권한 거부, audit 기록)도 모두 같아야 한다(ADR-0004, ADR-0009).
- 후보는 Qt(PySide6), Tkinter, 웹뷰(pywebview, Tauri, Electron), WinUI였다. 사용자가 Qt(PySide6)를 골랐다. 근거는 다음과 같다.
  - 체크박스 트리, 고DPI, Windows 다크 모드(Qt 6.5+ Fusion) 같은 위젯이 성숙했다.
  - 엔진과 같은 Python 코드베이스 하나로 유지할 수 있다.
  - `QT_QPA_PLATFORM=offscreen`으로 CI에서 화면 없이 테스트할 수 있다.
  - LGPL-3.0이라 동적 링크로 배포할 수 있다.

## 결정

**GUI 툴킷**
- Qt for Python 공식 바인딩인 **PySide6**를 쓴다. 그중 **PySide6-Essentials**만 쓴다. Addons(WebEngine, 3D, Multimedia 등)는 쓰지 않으므로 크기와 라이선스 표면이 줄어든다.

**패키징**
- 선택 extra `gui = ["PySide6-Essentials==6.12.0"]`로 둔다. 설치 프로그램이 이 Qt 빌드를 그대로 싣기 때문에 버전은 정확히 고정한다.
- `pip install storage-advisor`는 지금처럼 CLI 전용이다. CLI는 Qt를 import하지 않으며, 테스트로 이를 고정한다.
- 개발 환경은 dev 그룹이 `storage-advisor[gui]`를 포함한다. 따라서 `uv sync`만 해도 PySide6가 설치되어 mypy가 `gui/`를 검사하고 Qt 스모크 테스트가 돈다. Qt 라이브러리를 불러올 수 없는 환경(예: libEGL이 없는 Linux)에서는 그 테스트만 건너뛴다.
- 진입점은 `stadv-gui`(`[project.gui-scripts]`, `storage_advisor.gui.app:main`), `stadv gui`, `python -m storage_advisor.gui`다.

**구조** (DESIGN §10.5)
- `cli/clean_cmd.py`의 오케스트레이션을 UI 중립 패키지 `session/`으로 옮긴다. CLI와 GUI는 같은 경로로 `trash.service`를 호출하고, 게이트를 GUI에서 다시 구현하지 않는다.
- GUI는 Qt 없는 계층(`gui/backend.py`, `gui/presenter.py`: 무엇을 체크할 수 있는지에 관한 모든 규칙)과 얇은 Qt 위젯(`gui/window.py`, `gui/tasks.py`)으로 나눈다.

**안전**
- GUI의 이동은 `stadv clean --select <체크한 핸들> --execute`와 같다. 스캔 이후 바뀐 항목은 `--yes`처럼 **건너뛴다**(항목별 재확인 창은 없다).
- `--include-sync-roots`, `--allow-sync-root`에 해당하는 기능은 GUI에 없다.
- 관리자 권한으로 실행 중이면 배너를 보여 주고 이동 버튼을 끈다. 실행기도 어차피 거부한다.
- 확인 창의 기본 버튼은 **취소**다. 10 GB 또는 1,000개를 넘으면 확인란을 한 번 더 체크해야 한다.
- 네이티브 명령은 복사할 수 있는 텍스트로만 보여 준다.

**LGPL-3.0 준수** (Qt 6, PySide6, shiboken6)
- **동적 링크만** 쓰고 Qt와 PySide6는 수정하지 않는다.
- 배포는 PyInstaller **onedir**로만 한다. 그러면 Qt DLL(`Qt6Core.dll` 등)과 PySide6/shiboken6 모듈이 설치 폴더에 별도 파일로 남아 사용자가 교체할 수 있다. onefile 배포와 정적 링크는 하지 않는다.
- 설치본에는 다음을 넣는다.
  - LGPL-3.0 전문과, LGPL이 참조하는 GPL-3.0 전문(`packaging/licenses/LGPL-3.0.txt`, `GPL-3.0.txt`). PySide6 wheel의 `licenses/`에는 상용 라이선스 파일만 들어 있으므로 우리가 직접 싣는다.
  - `THIRD_PARTY_NOTICES.md`의 고지와 정확한 버전, Qt·PySide6 소스를 받는 곳.
- About 화면에도 같은 고지를 보여 준다. Storage Advisor 자체는 MIT이며 역설계를 금지하는 조항이 없다.

**설치 프로그램** (2026-11-08 구현, DESIGN §12 "Windows 설치 프로그램")
- **Inno Setup**으로 사용자별 설치를 한다. `PrivilegesRequired=lowest`이고 설치 위치는 `%LOCALAPPDATA%\Programs\Storage Advisor`다.
  - 관리자 권한을 요구하지 않고 HKLM에도 쓰지 않는다(ADR-0007). 쓰는 것은 HKCU의 제거 항목과 시작 메뉴 바로 가기뿐이다.
  - 제거할 때는 프로그램 폴더만 지운다. 데이터 폴더는 §9.2 계약대로 남긴다.
- 실행 파일은 두 개다. 하나는 콘솔 없는 창 모드 `StorageAdvisor.exe`(진입 함수 `storage_advisor.gui.app:main`), 다른 하나는 지금의 콘솔 `stadv.exe`다. 둘은 한 onedir 폴더에서 `_internal/`을 함께 쓰고, `stadv.exe`의 모듈 아카이브에는 Qt가 없다(빌드 검사로 확인). 독립 콘솔 zip은 Qt 없이 따로 빌드한다.
- 빌드할 때 쓰지 않는 Qt 구성 요소(Designer, QML/Quick, 개발 도구, `opengl32sw.dll`, 불필요한 플러그인과 번역)는 뺀다.
- 서명 일정은 ADR-0008을 따른다. 서명 전에는 SmartScreen 경고가 뜬다.

## 결과

- (+) 더블클릭으로 시작해 터미널 없이 폴더 선택 → 스캔 → 검토 → 확인 → 휴지통 이동까지 할 수 있다. 게이트와 판정은 CLI와 똑같은 코드를 탄다.
- (+) presenter를 Qt와 분리했으므로, 체크 가능 여부·기본 선택·그룹 선택 규칙을 화면 없이 단위 테스트할 수 있다.
- (−) **크기**: PySide6-Essentials 6.12.0 win_amd64 wheel이 약 82 MB이고 shiboken6이 약 1.3 MB다. venv에 풀면 약 214 MB다. QtCore/QtGui/QtWidgets와 플러그인 세 개만 남기면 설치 폴더(onedir, `stadv.exe` 포함)는 실측 75.9 MiB다(콘솔 zip의 폴더는 약 29 MB). 설치 프로그램은 같은 파일의 LZMA2 압축 크기로 보아 약 23–25 MB다(ISCC 실측은 CI). CLI만 쓰는 pip 사용자는 영향을 받지 않는다.
- (−) Qt 보안 공지를 따라가야 한다. 버전을 정확히 고정했으므로 업그레이드는 수동이다.
- (−) LGPL 의무가 생긴다. 고지를 유지하고 교체 가능성을 지켜야 하므로 onefile로 배포할 수 없다.
- (−) GUI는 바뀐 항목을 하나씩 다시 확인하지 않고 건너뛴다. 다시 스캔하면 포함된다. 진행 중인 이동은 취소할 수 없다(항목 사이 취소는 후속 과제).
- 후속 과제: 복원(restore) GUI(DESIGN §7.3의 `restore`와 함께), 항목 사이 이동 취소, 설치 프로그램 코드 서명(ADR-0008 일정).
