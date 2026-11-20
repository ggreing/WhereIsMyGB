# ADR-0013: 이름을 WhereIsMyGB로 바꾼다

- 상태: **승인** (2026-11-20 사용자 결정: 이름 WhereIsMyGB, 명령·패키지 `whereismygb`)
- 대체: ADR-0012의 이름 결정(아이콘 "도망가는 유령"과 업그레이드 방식은 그대로 유지)
- 관련: ADR-0010, ADR-0012, DESIGN §9, §10.5, §12, `PRODUCT.md`

## 맥락

- ADR-0012에서 정한 WhereDidMyGBGo는 길고 철자가 헷갈린다(Did, Go). 사용자는 더 짧은 **WhereIsMyGB**("내 GB는 어디 있지?")를 골랐다. 앱이 답하는 질문은 같다.
- 프로젝트는 아직 정식 공개 전이다. 이름, 패키지, 명령, 환경 변수의 하위 호환은 지킬 필요가 없다.
- 다만 WhereDidMyGBGo 설치 프로그램(0.0.1, 2026-11-12 빌드)으로 설치한 PC가 있을 수 있다. 새 설치 프로그램은 Storage Advisor 설치처럼 이것도 깨끗하게 업그레이드해야 한다.
- PyPI에서 `whereismygb`는 비어 있다(2026-11-20 확인).

## 결정

**이름: 전부 바꾼다.** 바꾸는 방식과 범위는 ADR-0012와 같다. 예전 이름은 이 ADR과 ADR-0012의 대응표, CHANGELOG, 그리고 업그레이드에 필요한 설치 스크립트의 `Legacy*` 정의와 그 테스트에만 남는다.

| 무엇 | 예전 (ADR-0012) | 새 이름 |
|---|---|---|
| 제품 표시 이름 | WhereDidMyGBGo | WhereIsMyGB |
| Python import 패키지 / 배포 이름 | `wheremygb` | `whereismygb` (`src/whereismygb`, `git mv`) |
| 콘솔 명령 / GUI 명령 | `wheremygb` / `wheremygb-gui` | `whereismygb` / `whereismygb-gui` |
| 환경 변수 | `WHEREMYGB_*` | `WHEREISMYGB_*` |
| 사용자별 데이터 폴더 | `%LOCALAPPDATA%\WhereDidMyGBGo` | `%LOCALAPPDATA%\WhereIsMyGB` |
| 하위 폴더 / 소유 마커 / 잠금 파일 / 진단 번들 형식 | `wheremygb-data` / `.wheremygb-owned` / `wheremygb.lock` / `wheremygb-diagnostics` | `whereismygb-data` / `.whereismygb-owned` / `whereismygb.lock` / `whereismygb-diagnostics` |
| 이동 중 뮤텍스 | `WhereDidMyGBGo.MoveInProgress` | `WhereIsMyGB.MoveInProgress` |
| AppUserModelID | `ggreing.WhereDidMyGBGo` | `ggreing.WhereIsMyGB` |
| 오류 기반 클래스 | `WhereMyGBError` | `WhereIsMyGBError` |
| 창 exe / 콘솔 exe | `WhereDidMyGBGo.exe` / `wheremygb.exe` | `WhereIsMyGB-App.exe` / `whereismygb.exe` |
| 설치 프로그램 / 콘솔 zip | `WhereDidMyGBGo-<ver>-setup-x64.exe` / `wheremygb-<ver>-win-x64.zip` | `WhereIsMyGB-<ver>-setup-x64.exe` / `whereismygb-<ver>-win-x64.zip` |
| 설치 폴더 / 바로 가기 | `%LOCALAPPDATA%\Programs\WhereDidMyGBGo` / `WhereDidMyGBGo.lnk` | `%LOCALAPPDATA%\Programs\WhereIsMyGB` / `WhereIsMyGB.lnk` |
| Inno Setup 스크립트 | `packaging/installer/wheredidmygbgo.iss` | `packaging/installer/whereismygb.iss` |
| PyInstaller spec (설치 번들 / 콘솔 zip) | `wheredidmygbgo.spec` / `wheremygb.spec`, `wheremygb_entry.py` | `whereismygb-app.spec` / `whereismygb.spec`, `whereismygb_entry.py` |
| 아이콘 파일 | `src/wheremygb/gui/wheremygb.ico` | `src/whereismygb/gui/whereismygb.ico` (그림은 같다) |
| 저장소 URL | `github.com/ggreing/WhereDidMyGBGo` | `github.com/ggreing/WhereIsMyGB` (GitHub 저장소 이름도 바꿔야 한다) |

- 창 exe는 `WhereIsMyGB.exe`가 아니라 **`WhereIsMyGB-App.exe`**다. Windows 파일 이름은 대소문자를 구분하지 않으므로, `WhereIsMyGB.exe`는 같은 폴더의 콘솔 exe `whereismygb.exe`와 같은 파일이 된다(첫 빌드에서 콘솔 exe가 창 exe를 덮어써 `check_exe.py`가 잡았다). 사용자가 고른 명령 이름 `whereismygb`를 지키려고 창 exe 쪽 이름을 바꿨다. 시작 메뉴와 바탕 화면 바로 가기 이름은 그대로 "WhereIsMyGB"이고, exe의 제품 이름과 설명도 WhereIsMyGB다. 두 exe 이름이 대소문자 무시로 다른지는 테스트가 확인한다.
- 설치 번들 spec은 `whereismygb-app.spec`이다. 콘솔 zip spec `whereismygb.spec`과 이름이 겹치지 않게 하려는 것이다. Windows 파일 시스템은 대소문자를 구분하지 않으므로 `WhereIsMyGB.spec`은 쓸 수 없다.
- **Inno `AppId`는 바꾸지 않는다.** 데이터는 옮기지 않는다(ADR-0012와 같다). 예전 `%LOCALAPPDATA%\WhereDidMyGBGo`는 지우지도 읽지도 않는다.

**설치 프로그램 업그레이드: 예전 이름 둘**
- ADR-0012의 방식을 예전 이름 두 개로 넓힌다. 설치 스크립트는 `Legacy1*`(Storage Advisor)과 `Legacy2*`(WhereDidMyGBGo)를 정의한다.
- 제거 키의 `Inno Setup: App Path` 폴더에 `WhereDidMyGBGo.exe`나 `StorageAdvisor.exe`가 있으면 예전 설치로 인정한다. 어느 exe가 있느냐로 예전 이름과 데이터 폴더 이름을 정한다.
- `[InstallDelete]`는 그 폴더에서 두 예전 이름의 exe(`StorageAdvisor.exe`, `stadv.exe`, `WhereDidMyGBGo.exe`, `wheremygb.exe`), `_internal\`, `unins000.*`만 이름으로 지운다. 폴더는 비었을 때만 지운다. 바로 가기는 두 예전 이름의 `.lnk` 네 파일만 지운다.
- `AppMutex`와 `MoveInProgress`는 새 뮤텍스와 두 예전 뮤텍스를 모두 확인한다.
- 마침 화면 안내는 실제 예전 이름(`%2`)과 그 데이터 폴더(`%1`)를 보여 준다.

## 결과

- (+) 이름이 짧고 읽기 쉽다. 명령 `whereismygb`가 앱 이름과 그대로 맞는다.
- (+) Storage Advisor와 WhereDidMyGBGo 설치 모두 같은 앱으로 업그레이드되며, 옆에 하나 더 설치되지 않는다.
- (−) WhereDidMyGBGo로 쌓은 스캔 결과와 정리 기록은 새 앱으로 넘어오지 않는다. 공개 전이라 받아들인다.
- (−) 이름을 두 번 바꿨으므로 같은 일이 생기지 않게, 공개(GitHub·PyPI) 전에 이름을 확정한다.
