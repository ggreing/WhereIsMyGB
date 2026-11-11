# ADR-0011: 드라이브 단위 스캔, 공간 보기, 세 단계 표시 등급

- 상태: **제안** (2026-11-11. 제품 책임자가 확정한 새 핵심 흐름(`PRODUCT.md`)을 엔진·세션 계층에 반영한 결정. GUI 화면은 별도 작업)
- 관련: DESIGN §3.2, §4.1, §6.6, §6.7, §10.6, ADR-0001, ADR-0004, ADR-0009, ADR-0010

## 맥락

- 제품 책임자가 지금의 GUI(폴더 하나를 골라 "정리할 수 있는 것"만 보여 주는 화면)를 거절했다. 확정한 흐름은 다음과 같다(`PRODUCT.md`).
  - 사용자가 로컬 드라이브(C:, D:, …)를 하나 이상 고른다.
  - 앱이 드라이브 전체를 스캔한다.
  - 공간을 많이 쓰는 폴더와 파일을 크기순으로 보여 주고, 각각 무엇인지 쉬운 말로 설명하며, **안전 / 확인 필요 / 위험** 세 등급을 붙인다.
- 주 사용자는 C 드라이브가 꽉 찬 게이머와 개발자다. 실제로 큰 것은 런처가 설치한 게임, 셰이더 캐시, `pagefile.sys`·`hiberfil.sys`, `Windows`, Docker 가상 디스크, `node_modules` 같은 것이다. 지금 카탈로그는 게임을 전혀 설명하지 못하고, 보호 항목은 "보호됨"이라는 말만 보여 준다.
- 지금까지 드라이브 전체 스캔은 "명시적으로 지정해야 한다"(§4.1)로만 적혀 있었고, 시험한 적이 없다. 실행기는 드라이브 루트와 그 **직계 자식**을 거부하는데(§7.1 3단계), 엔진은 `D:\Games` 같은 최상위 폴더를 미분류 잔여(review, 선택 가능)로 내놓을 수 있었다. 계획에 올라가지만 실행하면 반드시 거부되는 항목이다.
- 판정·선택 가능 여부·`bulk_ok`의 단일 출처는 여전히 엔진(구조 보호 → 보호 목록 → YAML 규칙)이어야 한다(ADR-0001). 세 등급은 이를 바꾸지 않는 **표시**여야 한다.

## 결정

**드라이브 목록** (`platform/drives.py`, `session/drives.py`)
- `GetLogicalDrives` + `GetDriveTypeW`로 `DRIVE_FIXED` 문자만 고른다(두 호출 모두 볼륨을 읽지 않고, 매핑된 네트워크 드라이브는 서버에 접속하지 않고 `DRIVE_REMOTE`를 돌려준다).
- 호출자 스레드에서는 `GetLogicalDrives`만 부른다. 문자마다의 호출(`GetDriveTypeW` 포함, `DRIVE_FIXED`만 남김), `GetVolumeInformationW`(레이블, 파일 시스템), `GetDiskFreeSpaceExW`(전체·여유), SUBST 여부(`QueryDosDeviceW`), 매체(SSD/HDD, `platform.media`)는 모두 시간 제한 안의 조회 스레드에서 한다. `%SystemDrive%`와 비교해 시스템 드라이브를 표시한다.
- NTFS·ReFS가 아니면(FAT32, exFAT, 클라우드 클라이언트의 가상 드라이브 등) 숨기지 않고 `unsupported_fs` 사유와 함께 "스캔하지 않음"으로 보여 준다. SUBST 별칭은 `subst`, 조회 실패(잠긴 BitLocker 등)는 `unavailable`이다. `QueryDosDeviceW`가 실패해 SUBST인지 알 수 없을 때도 `unavailable`이다(fail closed). 조회가 끝나지 않은 문자는 종류를 몰라도 `timeout`으로 보고한다.
- **스레드·시간 제한 계약**: `list_drives(timeout_s=5)`는 드라이브마다 daemon 스레드 하나에서 조회를 동시에 돌리고 공통 마감까지만 기다린다. 끝나지 않은 드라이브는 `timeout`으로 보고하고 그 스레드는 버린다. 그 조회가 아직 멈춰 있으면 다음 호출은 같은 드라이브를 다시 조회하지 않고 곧바로 `timeout`을 돌려준다. 호출자는 이 함수를 작업 스레드(GUI는 `QThread`)에서 부른다. 비 Windows는 빈 목록이다.
- 시스템 호출은 모두 `DriveApi`로 주입한다. 실제 API(`system_api`)의 각 필드는 호출될 때 모듈의 `_sys_*` 함수를 찾는다. `conftest`는 그 함수들과 `_win32.GetLogicalDrives`를 실패하게 바꾸므로, 어떤 import 경로로도 테스트가 이 PC의 드라이브를 열거하거나 조회할 수 없다.

**드라이브 루트 스캔**
- 드라이브 루트(`C:\`, `D:\`)는 지금의 preflight·router·scanner·judge 경로를 그대로 탄다. 바뀌는 것은 다음 하나다.
  - **엔진**: 드라이브 루트 바로 아래의 폴더 대상(`D:\Games`, `C:\Movies`)은 선택할 수 없다(`block_reason="drive_root_child"`). 실행기가 어차피 거부하므로 계획이 내놓지 않게 맞췄다. 다른 사유(보호 항목 포함 등)가 있으면 그 사유가 먼저다. 판정을 더 엄격하게만 만든다.
- 확인한 기존 동작(테스트로 고정): 우리 데이터 폴더(`%LOCALAPPDATA%\stadv`)는 router가 제외하고 judge가 `protected:tool`로 보호한다. OneDrive 환경 변수 경로는 제외하며 sync root는 내려가지 않는다(ADR-0009). 다른 사용자 프로필은 제외한다. `$Recycle.Bin`·`System Volume Information`은 이름으로 제외한다. 접근 거부 폴더는 `DENIED` 오류로 계수하고 스캔은 완료된다(종료 코드 PARTIAL, ADR-0009). 그 조상은 `incomplete_listing`으로 선택 불가다.

**공간 보기** (`session/space.py`, `session/explain.py`, Qt 없음)
- 완료된 스캔 여러 개(드라이브마다 하나)에서 크기순 항목 목록을 만든다. 항목마다 안정 id(`<scan_uid>:<finding id>`, 파일은 `<scan_uid>:file:<path key>`), 드라이브, 쉬운 제목과 한 줄 설명, "무엇인가 / 왜 이 등급인가 / 어떻게 정리하나" 문구(ko/en, `locales`와 규칙 데이터), 텍스트 전용 안내 명령, 등급, 옮길 수 있는지, 미리 선택되는지, 크기, 경로, 규칙 id가 있다.
- **세 등급은 표시 전용이다.** safe·likely_safe → 안전, review(규칙·미분류)와 어떤 finding도 설명하지 않는 큰 폴더·파일 → 확인 필요, never·보호·구조 → 위험.
- **게임 표시 예외**(제품 책임자 결정, 2026-11-11): 주 규칙이 `explain_only` 런처 게임 규칙(`game.steam` 등)인 항목은 설치 위치와 무관하게 **확인 필요**로 표시한다. `C:\Program Files (x86)\Steam`처럼 엔진 판정이 보호/never인 곳도 포함한다. 표시 매핑만 바뀐다: 엔진 판정·선택 가능 여부는 그대로이고, 그 항목은 옮길 수 없고(풀에 없음, 코드로도 한 번 더 막음) 미리 선택되지 않는다. `game.*` 일치가 없는 보호 항목은 위험 그대로다. 중첩 규칙도 그대로라 `Program Files (x86)` 항목의 `own_size`에서 게임 크기를 뺀다.
- **하위 범주**: 모든 항목에 등급 안의 하위 범주가 붙는다. 안정 키(`game`, `game_cache`, `browser_cache`, `app_cache`, `dev_build`, `dev_cache`, `ml_model`, `container`, `downloads`, `windows_cache`, `windows`, `program_files`, `program_data`, `system_file`, `user_data`, `unknown`)와 ko/en 라벨(게임은 런처 포함: "확인 필요 · 게임 (Steam)")이다. 규칙이 먼저 정하고(규칙의 `category`, 개발 규칙은 `project_artifact`면 빌드 결과물, 그 밖에는 캐시), 없으면 보호·구조 범주, 그것도 없으면 `unknown`이다. 출처는 `subcategory_source` ∈ {`rule`, `protected`, `none`}로 남긴다. 나중의 조언 라벨러를 위한 자리 `advisory_label`이 있지만 이번 단계에서는 아무것도 채우지 않는다(LLM·네트워크 코드 없음). 그 라벨은 표시 전용이며 등급·옮길 수 있음·미리 선택을 바꿀 수 없다.
- **옮길 수 있음 = 그 스캔의 `stadv clean` 풀**(필터 없는 `build_plan`)에 있음, **미리 선택 = 계획의 초기 선택**(`default_selected`이고 `bulk_ok`). 공간 보기는 이 두 집합을 그대로 쓰고, 어떤 항목도 계획보다 넓게 선택 가능하게 만들지 않는다. 이동은 `SpaceItem.confirmed()` → `session.clean`으로만 간다.
- **나열 하한은 상수 하나**(`session.space.LIST_MIN_BYTES` = 100 MiB = 100 × 1024² 바이트, 화면 단위와 같은 1024 기반)다. 제품 책임자가 정한 "설명할 가치가 있는 크기"이며, 다음 단계의 조언 라벨러가 `unknown` 항목에 같은 값을 쓴다. `scan.db`의 부분 인덱스 `file_big`(`alloc_est >= 104857600`)도 같은 값이다(`BIG_FILE_MIN`).
- 나열 기준: 풀에 있거나 엔진이 선택 가능으로 판정한 finding은 크기와 무관하게 모두. 그 밖의 규칙·미분류·보호 finding과 시스템 영역 구조 finding(`Windows`, `Program Files*`, `ProgramData`)은 하한 이상만. 구조 **컨테이너**(드라이브 루트, `Users`, 프로필, `AppData`, 문서·다운로드 같은 known folder, sync root 최상위)는 항목이 아니며 그 안의 것을 나열한다.
- **설명 없는 폴더**: finding이 아니고, rule·미분류·보호 폴더 finding이나 `Windows`·`Program Files` 안에 있지 않으며, 아래에 finding이 하나도 없는 하한 이상 폴더 중 가장 깊은 것(아래에 그런 폴더가 없는 것)을 넣는다. 엔진의 1 GiB 미분류 잔여와 같은 절단을 하한에서 한 것이다. 표시 전용: 확인 필요, `unknown`, 옮길 수 없고 미리 선택되지 않는다(엔진이 만든 미분류 finding만 옮길 수 있다). 스캔당 최대 500개(`MAX_FOLDERS`).
- **덮이지 않은 큰 파일**: 하한 이상이고 어떤 finding도 덮지 않는 파일, 스캔당 최대 500개(`MAX_FILES`). 상한은 덮인 파일을 걸러 낸 **뒤에** 적용한다(덮인 큰 파일이 앞자리를 차지해 나머지를 밀어내지 않음).
- 상한은 조용히 자르지 않는다: 드라이브마다 `unlisted_folders`·`unlisted_files`를 세고 `not_listed` 알림("N개 더 있음")을 낸다. CLI의 기본값과 출력은 바뀌지 않는다(엔진 판정·하한을 건드리지 않음).
- 겹치는 스캔: 공간 보기에 넘긴 스캔 중 하나의 루트가 다른 스캔 루트 안에 있으면(드라이브 스캔과 그 안의 폴더 스캔) 바깥 스캔만 쓰고 안쪽 스캔은 `nested_scan` 알림으로 뺀다. 합계는 한 번만 센다(보통은 보존 규칙이 겹치는 스캔을 지우므로 방어 장치다).
- **중복 계산 금지 규칙**: 항목의 `size`는 배타 할당 크기다(finding의 `reclaim_alloc`. 옮길 수 있는 항목은 옮겼을 때 확보되는 양과 정확히 같다). 항목은 겹칠 수 있다(`Windows` 안의 업데이트 캐시, Docker 폴더 안의 vhdx). 각 항목의 `own_size` = `size` − (가장 가까운 **나열된 후손**들의 `size` 합)이고, 모든 합계(등급별, 드라이브별)는 `own_size`를 더한다. 따라서 모든 바이트는 그것을 담은 가장 안쪽 나열 항목에서 한 번만 센다. 옮길 수 있는 항목은 다른 나열 항목을 담지 않으므로(`trash` 대상은 아래를 모두 삼킨다) `own_size == size`다. 드라이브의 "기타" = 스캔 크기 − Σ `own_size`.
- 보호·구조 항목은 범주(Windows 시스템 폴더, 설치된 프로그램, ProgramData, 설치 프로그램 캐시, 가상 메모리 파일, 최대 절전 모드 파일, 가상 디스크, Outlook 데이터, 자격 증명, 지갑, Office 임시 파일, 도구, 시스템 영역)별 설명을 붙인다. Windows가 안전한 기본 방법을 제공하면 글로만 안내한다(디스크 정리, 설정 > 저장소, 관리자 터미널의 `powercfg /h off`). 아무것도 실행하지 않는다.
- 드릴다운: `inside()`는 폴더의 큰 직계 하위 폴더(저장된 집계, 한 단계)와 큰 파일(그 폴더의 직속 파일 + 아래 어디든 하한 이상인 파일, 부분 인덱스)을 돌려준다. 하위 트리를 재귀로 훑지 않으므로 `C:\Windows`를 눌러도 빠르다.
- 성능(약 100만 파일·20만 폴더): 드라이브 요약은 `dir` 행만 읽고(`scan_totals`의 파일 전체 훑기를 쓰지 않음), 큰 파일 질의는 부분 인덱스 `file_big`만 읽으며(`INDEXED BY`), 설명 없는 폴더는 집계 열로 한 번에 고른다. 스키마 v5에서 인덱스를 더했다(scan.db는 재생성 캐시라 예전 DB는 다시 만든다).

**규칙 카탈로그** (`rules/catalog/games.yaml`, DESIGN §6.7)
- 런처 게임: Steam(`**/steamapps/common/*`, 모든 라이브러리), Epic(`.egstore` 표지), Battle.net(`.build.info`·`.product.db`), Riot(`Riot Games/*`), EA 앱(`__Installer`), Ubisoft Connect(`Ubisoft Game Launcher/games/*`), GOG(`GOG Galaxy/Games/*`, `GOG Games/*`), Xbox 앱(`XboxGames/*`에 `Content`가 있는 것). 모두 `review` + `explain_only`이고, 런처에서 제거하는 방법을 안내한다.
- 이를 위해 DSL을 두 군데 넓혔다(테스트 포함).
  - `project_artifact`에서 `unit: child_dirs`: 일치한 폴더의 각 하위 폴더가 항목이다(게임 하나). `contains_any`와 조건은 각 하위 폴더에 적용한다. 지금까지 schema는 받아들이고 매처는 무시하던 조합이다. `risk: never`인 규칙은 예외로 일치한 폴더 자체가 대상이다(폴더 바로 아래 파일까지 덮던 예전 의미를 유지). 내장 카탈로그에서는 `cachedir_tag`와 `child_dirs` 조합을 거부하고, 사용자 파일에서는 예전처럼 무시하고(태그 폴더가 한 항목) 규칙별 알림(`user_rule_adjusted`)만 낸다. 파일 전체를 건너뛰지 않으므로 그 파일의 never 규칙이 사라지지 않는다.
  - 새 match `marker_dir`: 표지 이름(리터럴만)을 직접 담은 폴더. **`explain_only`/`native_command`이고 `never` 미만인 규칙에서만** 쓸 수 있다. 무엇도 선택 가능하게 만들 수 없다. 사용자 override도 schema 교차 검사를 다시 통과해야 한다(`marker_dir` 규칙을 never로 바꾸는 override는 거부, never로 조이는 override는 `explain_only`가 된다). `_never_covers_root`는 방어 장치로 표지를 담은 스캔 루트를 덮는다.
- 게임 규칙은 실기기 검증 전이지만 켜서 배포한다. `explain_only` 규칙은 무엇도 선택 가능하게 만들지 못하고, 잘못 맞아도 설명이 하나 늘 뿐이다(`trash` 대상 안에 접히면 그 판정을 더 엄격하게만 만든다).
- 캐시 규칙(Steam `shadercache`·`downloading`, NVIDIA `DXCache`/`GLCache`, AMD `DxCache` 등)은 파일을 옮기므로 카탈로그 규약대로 `review` + `enabled: false`로 배포한다. 실기기 검증 뒤의 목표 등급은 YAML 주석에 적었다: NVIDIA·AMD 셰이더 캐시는 safe·기본 선택 아님(내용 단위, 24시간 창), Steam `shadercache`는 likely_safe(폴더 단위), Steam `downloading`은 검증 뒤에도 review(폴더 단위).

**여러 드라이브에 걸친 이동** (`session.clean.CleanSession.run_confirmed`)
- 확인한 항목을 `scan_uid`별로(처음 나온 순서) 묶고, 묶음마다 기존 `open_confirmed` → `execute`를 차례로 부른다. 데이터 폴더 락은 한 번만 잡는다. 모든 게이트(스캔 게이트, 정체성, 보호, 재보행, 실행 중인 앱, sync root, 볼륨별 휴지통 한도와 감사 기록)는 항목마다 그대로다. 휴지통 사용량은 묶음마다 새로 읽는다.
- 스캔 하나가 통째로 거부되면(없어짐, 오래됨, 현재 스캔 아님) 그 묶음만 보고하고 다음 스캔을 계속한다. 실행기가 배치를 멈추면(영구 삭제 경보, 시간 초과, 감사 기록 실패. 마지막 항목에서 멈춰도 `trash.service.BatchState`로 알 수 있다) 또는 항목이 시간 초과·중단되면 나머지 스캔은 실행하지 않고 `batch_aborted`로 보고한다. 파일 사용 중 같은 보통의 항목 오류(`executor_error`)는 단일 배치에서처럼 멈추지 않는다.
- 예외(Ctrl+C, 실행기 시작 실패)로 끝나도 이미 실행한 스캔과 진행 중이던 항목은 `CleanSession.last_run`에 남고, 나머지는 `batch_aborted`로 기록된 뒤 예외를 다시 던진다. 실행한 항목은 `on_result`로, 실행하지 않은 확인 항목(계획 제외, 거부된 스캔, 멈춘 실행)은 `on_excluded`로 모두 전달된다.
- 이동할 때 `project_idle_days`를 다시 볼 때도(실행기 4단계) `unit: child_dirs` 항목은 엔진과 같은 프로젝트 폴더(일치한 폴더의 위)를 잰다.
- 결과는 `MultiSummary` 하나로 모은다: 결과, 제외, 경보, "휴지통 확인", 종료 코드(어느 묶음이든 ERROR면 ERROR, 아무것도 실행되지 않고 거부만 있으면 REFUSED, 제외·PARTIAL이 있으면 PARTIAL, 아니면 OK).

## 결과

- (+) 엔진·세션만으로 드라이브 선택 → 드라이브 스캔 → 크기순 공간 보기 → 여러 드라이브의 확인 항목 이동까지 할 수 있다. GUI는 이 API 위에 화면만 얹는다.
- (+) 안전 논증: 등급은 저장된 판정의 함수일 뿐이다. 옮길 수 있음·미리 선택은 `build_plan`의 집합과 같다(테스트가 같음을 확인). 새 엔진 변경(`drive_root_child`)과 새 규칙(`explain_only`)은 판정을 더 엄격하게만 만들고, 새 match `marker_dir`는 설계상 선택 가능 항목을 만들 수 없다. 이동은 항목마다 기존 실행기 게이트를 그대로 지난다.
- (−) 큰 드라이브 스캔은 오래 걸리고 scan.db가 커진다(100만 엔트리당 약 0.3 GB, §11). 서브트리 축약(§4.2)은 여전히 후속 과제다.
- (−) 게임 표시 예외 때문에 표시 등급이 엔진 판정과 어긋나는 경우가 하나 생긴다(보호 영역 안의 런처 게임: 판정 never, 표시 확인 필요). 옮길 수 없음과 미리 선택 안 됨은 테스트로 고정했다.
- (−) 100 MiB 하한에서는 항목 수가 많다. 상한(폴더·파일 각 500)과 알림으로 묶어 둔다.
- (−) 표지를 쓰지 않는 런처의 사용자 지정 위치(Ubisoft, GOG, Riot의 다른 폴더 이름)는 인식하지 못한다. 미분류 잔여로 나온다.
- (−) 캐시 규칙은 실기기 검증 전까지 꺼져 있다.
- 후속 과제: 캐시 규칙 실기기 검증과 활성화, 휴지통 크기 표시(`$Recycle.Bin`은 이름으로 제외되어 크기를 재지 않는다), 공간 보기 GUI 화면(별도 작업).
