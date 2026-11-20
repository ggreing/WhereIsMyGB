# ADR-0012: 이름을 WhereDidMyGBGo로 바꾸고 "도망가는 유령" 아이콘을 쓴다

- 상태: **승인** (2026-11-12 사용자 결정: 이름 WhereDidMyGBGo, 바꾸는 범위는 "전부", 아이콘은 후보 A "도망가는 유령"). 이름은 **ADR-0013이 대체**한다(WhereIsMyGB, 2026-11-20). 아이콘과 업그레이드 방식은 유효하다
- 관련: ADR-0007, ADR-0008, ADR-0010, DESIGN §9, §10.5, §12, `PRODUCT.md`, `docs/UI-DESIGN.md`

## 맥락

- 지금까지의 이름 "Storage Advisor"(명령 `stadv`)는 기능을 설명하지만 밋밋하고 기억에 남지 않는다. 주 사용자는 C 드라이브가 꽉 찬 게이머와 개발자다(`PRODUCT.md`).
- 사용자는 "IWannaPlayGame"처럼 장난스러운 문장형 이름을 원했다. 고른 이름 **WhereDidMyGBGo**("내 GB는 어디로 갔을까?")는 이 앱이 답하는 핵심 질문 그 자체다. 드라이브 스캔과 공간 보기(ADR-0011)가 바로 그 질문에 답한다.
- 프로젝트는 아직 정식 공개 전이라 이름·패키지·명령·환경 변수의 하위 호환을 지킬 필요가 없다. 예외는 하나다. 0.0.1 프리뷰 설치 프로그램으로 "Storage Advisor"를 설치한 사용자가 새 설치 프로그램을 실행하면 옆에 하나 더 설치되지 않고 깨끗하게 업그레이드되어야 한다.
- 예전 아이콘(파란 타일 위 디스크와 체크 배지)과 탐색 레일의 휴지통 표지는 새 이름과 맞지 않는다.

## 결정

**이름: 전부 바꾼다.** 예전 이름은 이 ADR의 대응표, 예전 ADR 본문(역사 기록이라 그대로 둔다), CHANGELOG의 지난 항목, 그리고 업그레이드에 꼭 필요한 설치 스크립트의 `Legacy*` 정의와 그 테스트에만 남는다. `spikes/`(M0 실험 기록과 측정 결과)도 역사 기록이라 그대로 둔다.

| 무엇 | 예전 | 새 이름 |
|---|---|---|
| 제품 표시 이름 (창 제목, 탐색 레일, 설치 프로그램, 문서, `--smoke` JSON의 `window_title`, 진단·정보 화면, 종료 차단 사유, 메시지 상자) | Storage Advisor | WhereDidMyGBGo |
| Python import 패키지 | `storage_advisor` (`src/storage_advisor`) | `wheremygb` (`src/wheremygb`, `git mv`) |
| 배포 이름 (pyproject `name`, PyPI) | `storage-advisor` | `wheremygb` |
| 콘솔 명령 (`[project.scripts]`) | `stadv` | `wheremygb` |
| GUI 명령 (`[project.gui-scripts]`) | `stadv-gui` | `wheremygb-gui` |
| 환경 변수 | `STADV_HOME`, `STADV_LANG`, `STADV_THEME`, `STADV_GUI_SMOKE`, `STADV_TEST_RECYCLE`, `STADV_TEST_SUBST` | `WHEREMYGB_HOME`, `WHEREMYGB_LANG`, `WHEREMYGB_THEME`, `WHEREMYGB_GUI_SMOKE`, `WHEREMYGB_TEST_RECYCLE`, `WHEREMYGB_TEST_SUBST` |
| 사용자별 데이터 폴더 (`core.appdirs.APP_NAME`, platformdirs) | `%LOCALAPPDATA%\stadv` (`...\Cache`, `...\Logs`) | `%LOCALAPPDATA%\WhereDidMyGBGo` |
| `WHEREMYGB_HOME` 아래 하위 폴더 / 소유 마커 / 마커의 `app` | `stadv-data` / `.stadv-owned` / `"stadv"` | `wheremygb-data` / `.wheremygb-owned` / `"WhereDidMyGBGo"` |
| 잠금 파일 | `stadv.lock` | `wheremygb.lock` |
| 진단 번들 형식 | `stadv-diagnostics` | `wheremygb-diagnostics` |
| 이동 중 뮤텍스 (`gui.shutdown.MOVE_MUTEX_NAME`, `.iss`의 `MoveMutex`) | `StorageAdvisor.MoveInProgress` | `WhereDidMyGBGo.MoveInProgress` |
| AppUserModelID (`gui.app.APP_ID`, 바로 가기) | `ggreing.StorageAdvisor` | `ggreing.WhereDidMyGBGo` |
| 오류 기반 클래스 | `StadvError` | `WhereMyGBError` |
| 창 exe / 콘솔 exe | `StorageAdvisor.exe` / `stadv.exe` | `WhereDidMyGBGo.exe` / `wheremygb.exe` |
| 설치 번들 폴더 | `dist/pyinstaller/StorageAdvisor/` | `dist/pyinstaller/WhereDidMyGBGo/` |
| 설치 프로그램 | `StorageAdvisor-<ver>-setup-x64.exe` | `WhereDidMyGBGo-<ver>-setup-x64.exe` |
| 콘솔 zip | `stadv-<ver>-win-x64.zip` | `wheremygb-<ver>-win-x64.zip` |
| 설치 폴더 | `%LOCALAPPDATA%\Programs\Storage Advisor` | `%LOCALAPPDATA%\Programs\WhereDidMyGBGo` |
| 시작 메뉴·바탕 화면 바로 가기 | `Storage Advisor.lnk` | `WhereDidMyGBGo.lnk` |
| Inno Setup 스크립트 | `packaging/installer/storage-advisor.iss` | `packaging/installer/wheredidmygbgo.iss` |
| PyInstaller spec (설치 번들 / 콘솔 zip) | `storage-advisor.spec` / `stadv.spec`, `stadv_entry.py` | `wheredidmygbgo.spec` / `wheremygb.spec`, `wheremygb_entry.py` |
| 아이콘 파일 | `src/storage_advisor/gui/storage-advisor.ico` | `src/wheremygb/gui/wheremygb.ico` |
| 아이콘 생성기 | `packaging/icon/make_icon.py` (순수 Python SDF) | `packaging/make_icon.py` (`QPainter`/`QPainterPath`) |
| 저장소 URL (pyproject, 설치 프로그램, 정보 화면) | `github.com/ggreing/storage-advisor` | `github.com/ggreing/WhereDidMyGBGo` (GitHub 저장소 이름도 바꿔야 한다) |
| Inno `[Code]` 상수·함수 접두사 | `STADV_*`, `StadvSendMessageTimeout` | `WMG_*`, `WmgSendMessageTimeout` |

- **Inno `AppId`는 바꾸지 않는다** (`{C133E468-B666-45E8-B5C7-4E703DD73951}`). 이것이 설치를 식별하므로, 같으면 새 설치 프로그램은 예전 설치를 같은 앱의 이전 버전으로 본다(설정 > 앱에 항목 하나, 제거 키 재사용).
- **데이터는 옮기지 않는다.** 새 앱은 `%LOCALAPPDATA%\WhereDidMyGBGo`에서 스캔 결과와 정리 기록 없이 시작한다. 예전 `%LOCALAPPDATA%\stadv`는 지우지도 읽지도 않는다(DESIGN §9.2: 데이터 폴더는 사용자가 지운다). CHANGELOG와 설치 마침 화면이 이를 알린다.

**설치 프로그램 업그레이드** (`wheredidmygbgo.iss`의 머리 주석이 자세한 근거다. Inno Setup 6.7 도움말의 `UsePreviousAppDir`, `DisableDirPage`, `[InstallDelete]`, `CloseApplications`, `AppMutex`, "Installation Order"를 읽고 정했다.)
- `UsePreviousAppDir=not IsLegacyInstall`. 기본값 yes면 예전 폴더 `...\Storage Advisor`에 새 앱이 설치된다. 예전 이름 설치일 때만 끄므로 `{app}`은 `DefaultDirName`(`{autopf}\WhereDidMyGBGo`)이 되고, 이후 WhereDidMyGBGo끼리의 업그레이드는 (사용자가 바꾼 폴더도) 그대로 쓴다. `DisableDirPage=auto`라 업그레이드 때 폴더 화면은 나오지 않는다.
- 예전 폴더는 Inno가 이 AppId로 HKCU에 쓴 제거 키(`...\Uninstall\{AppId}_is1`)의 `Inno Setup: App Path`에서 **읽기만** 한다. 그 폴더에 예전 `StorageAdvisor.exe`가 있을 때만 예전 설치로 인정하고, 시작할 때 한 번 읽어 둔다(설치 끝에 Inno가 그 값을 새 폴더로 바꾸므로).
- `[InstallDelete]`(설치의 첫 단계, Restart Manager가 예전 앱을 닫은 뒤)는 예전 폴더가 새 `{app}`과 다를 때 그 안의 **예전 앱 파일만 이름으로** 지운다: `StorageAdvisor.exe`, `stadv.exe`, `_internal\`, `unins000.exe`, `unins000.dat`. 폴더 자체는 비었을 때만 지운다(`dirifempty`). 바로 가기는 `{autoprograms}\Storage Advisor.lnk`, `{autodesktop}\Storage Advisor.lnk` 두 파일만 지운다. 와일드카드를 쓰지 않고, 그 밖의 것은 지우지 않는다. 예전 폴더가 없으면 `{code:LegacyAppDir}`는 Setup 자신의 `{tmp}` 안의 없는 경로를 가리키고, `Check`도 그 항목을 건너뛴다.
- 새 제거 프로그램과 기록(`unins000.*`)은 새 `{app}`에 생기고 제거 키가 그것을 가리킨다. 그래서 제거하면 새 파일과 바로 가기가 지워지고, 예전 제거 프로그램은 남지 않는다.
- 예전 폴더의 PATH 항목(`addtopath` 작업)은 설치 뒤에 그 항목만 뺀다. 작업 선택은 `UsePreviousTasks`로 이어진다.
- `AppMutex`와 `MoveInProgress`는 새 뮤텍스와 함께 예전 앱의 `StorageAdvisor.MoveInProgress`도 확인한다. 예전 앱이 휴지통으로 옮기는 중이면 업그레이드를 시작하지 않는다.
- 마침 화면은 예전 이름 설치를 업그레이드했을 때만 "이름이 바뀌었다, 새 앱은 스캔·기록 없이 시작한다, 예전 데이터는 `%LOCALAPPDATA%\stadv`에 남아 있다"(en/ko/ja)를 덧붙인다.
- 설치 프로그램은 컴파일만 검증한다(ISCC). 이 저장소의 작업에서는 설치·제거를 실행하지 않는다.

**아이콘: "도망가는 유령" (후보 A)**
- 파란 둥근 사각형(`#0B5CD5`) 위의 흰 유령(물결 밑단, 어두운 눈 `#0B2E66` 둘), 왼쪽에 하늘색 속도선(`#9CC2FF`) 셋: 유령처럼 사라진 GB가 날아가는 모습. 승인된 원본은 64 × 64 격자 SVG다(`gui/mark.py` 문서 문자열).
- 모양은 `src/wheremygb/gui/mark.py` 한 곳에 있다. `geometry(size)`는 64 px 이상에서 원본을 그대로 늘리고, 64 px 미만은 가장자리를 픽셀 격자에 맞춘다(속도선 2 px 이상, 눈 2 px 이상, 48 px 미만은 사각 눈, 40 px 미만은 깊은 두 이빨 밑단). 16·20·24 px는 전용 배치(속도선 둘, 각진 끝, 사각 눈, 넓힌 유령)를 쓴다. `paint_mark`가 `QPainterPath`로 그린다(QtSvg 없음).
- `packaging/make_icon.py`가 그것을 `QImage`에 그려 16, 20, 24, 32, 40, 48, 64, 128, 256 px `.ico`를 만든다(256은 PNG 프레임). `--preview DIR`은 확인용 PNG(작은 크기는 16배 확대)를 쓴다. `--check`는 디코딩한 픽셀을 비교하고 채널당 3까지 차이를 허용한다(Qt 래스터 혼합의 CPU별 반올림).
- 같은 그림이 exe 아이콘(PyInstaller), 설치 프로그램(`SetupIconFile`; 제거 항목은 exe 아이콘), 창 아이콘, 대체 창 아이콘, 탐색 레일의 표지(32 px, 두 테마 모두 같은 브랜드 색)에 쓰인다. 탐색 레일의 휴지통 선 아이콘 `brand`는 없앴다. 앱과 README가 PNG를 쓰지 않으므로 별도의 256 px PNG 파일은 두지 않는다.

## 결과

- 좋은 점: 이름이 제품의 질문을 그대로 말하고, 명령 `wheremygb`는 짧게 칠 수 있다. 0.0.1 프리뷰 사용자는 설치 프로그램을 다시 실행하면 새 이름의 폴더와 바로 가기 하나만 남는다. 아이콘의 모양이 한 곳에 있어 exe·창·레일이 어긋나지 않는다.
- 나쁜 점: 예전 스캔 결과와 정리 기록은 이어지지 않는다(예전 폴더는 사용자가 지운다). 예전 설치를 사용자 지정 폴더에 했다면 업그레이드 뒤에는 기본 폴더로 옮겨진다. 예전 환경 변수(`STADV_HOME` 등)는 더 이상 읽지 않는다. PyPI의 `storage-advisor` 이름은 쓰지 않고 `wheremygb`로 새로 올린다. GitHub 저장소 이름도 바꿔야 링크가 맞는다(GitHub는 예전 주소를 새 주소로 넘겨 준다).
- 남는 위험: `[InstallDelete]`가 예전 제거 프로그램을 지운 뒤 설치가 실패하면, 새 제거 프로그램이 아직 없으므로 설정 > 앱의 제거가 동작하지 않는다. 설치 프로그램을 다시 실행하면 해결된다. 업그레이드 경로는 컴파일과 정적 테스트(`tests/test_installer.py`)로만 확인했고, 실제 업그레이드는 릴리스 전에 깨끗한 VM에서 확인해야 한다(docs/RELEASING.md).
