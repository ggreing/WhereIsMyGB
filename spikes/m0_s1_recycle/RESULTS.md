# M0-S1 결과: Windows 휴지통 이동 실측 (비관리자)

> 관련: DESIGN §7.1, §7.2, §13 M0-S1 · ADR-0004 · 원자료: [`results.json`](results.json)
> 실행: 2026-11-01, Windows 11 Pro 10.0.26200, **비관리자**, Python 3.13.1, **pywin32 312**, **Send2Trash 2.1.0**, `LongPathsEnabled=1`.
> C: NTFS, BitBucket `MaxCapacity=49702`(MB), `NukeOnDelete=0`, NoRecycleFiles 미설정.

## 방법

- 더미(`stadv-s1-dummy-*`)는 모두 `%TEMP%\claude\...\scratchpad\s1_sandbox\`(C:, OneDrive 밖)에 만들었다. 실행 1건마다 `probe.py`를 별도 프로세스로 띄웠다.
- 판정 기준
  - **휴지통**: 대상이 사라졌고, 해당 볼륨의 `$Recycle.Bin\<SID>`에 원래 경로가 대상인 새 `$I`/`$R` 쌍이 생겼다. Shell 휴지통 폴더(CSIDL_BITBUCKET) 열거로 교차 확인했다.
  - **영구**: 대상이 사라졌는데 `$I`/`$R` 쌍이 없다.
  - **거부**: 대상이 남아 있다. 디렉터리는 하위 파일 수까지 원래대로 남았는지 확인했다.
  - (리뷰 보정) `probe.py`의 자동 판정은 `$I` 원래 경로에 대상 **파일명이 포함되는지**만 보고 `$R` 존재는 판정에 쓰지 않는다. 리뷰에서 `results.json`을 다시 검사한 결과, "휴지통" 31건 모두 `$I` 원래 경로가 대상 전체 경로(및 canonical 경로)와 **정확히 일치**하고 `$R`이 존재하며 Shell 휴지통 열거에서 1건씩 잡혔다. "영구" 판정은 모두 새 `$I`가 0건, Shell 휴지통(전 볼륨) 일치 0건, 실제 C: 경로에 잔여물 없음이었고, 이후 C: 휴지통 전체(323개 `$I`)에도 해당 이름이 없었다.
  - sink는 `IFileOperation::DeleteItem(item, sink)`의 **항목별 sink**로 등록했다(`Advise` 아님). IFileOperation 실행 40건 중 39건(나머지 1건은 `\\?\` 경로라 IShellItem 생성 단계에서 실패)에서 PreDeleteItem/PostDeleteItem이 합계 각 58회 호출됐고, `StartOperations`/`FinishOperations`는 0회였다(항목별 sink에는 오지 않는다). 설계가 FinishOperations를 쓰려면 `Advise`가 별도로 필요하다.
- 메서드
  - `ifo`: 설계 플래그를 쓴 IFileOperation이다. 플래그는 `FOFX_RECYCLEONDELETE|FOF_NOCONFIRMATION|FOF_NOERRORUI|FOF_SILENT|FOFX_EARLYFAILURE`(0x00180414)이고, 전용 STA 스레드에서 항목 하나씩 실행했다.
  - `send2trash`: 기본 백엔드다. pywin32가 있으면 `win.modern`의 IFileOperation 경로를 탄다.
  - `shfileop`: ctypes로 호출한 `SHFileOperationW`다. 플래그는 `FOF_ALLOWUNDO|FOF_NOCONFIRMATION|FOF_NOERRORUI|FOF_SILENT`.
- `ifo`의 sink 모드
  - `observe`: 기록만 한다.
  - `enforce`: PreDeleteItem에 0x80이 없으면 E_ABORT를 raise한다.
  - `post-abort`: PostDeleteItem에서 hr이 성공인데 psiNewlyCreated가 NULL이면 E_ABORT를 raise한다.
  - `design`: `enforce`와 `post-abort`를 함께 건다.

## 결과표

TSF 표기: `0x282` = `RENAME_EXIST | DELETE_RECYCLE_IF_POSSIBLE(0x80) | COPY_LOCALIZED_NAME`, `0x202` = 0x80이 빠진 값, `0x002` = 하위 항목. `S_DPC` = `COPYENGINE_S_DONT_PROCESS_CHILDREN`, `S_NH` = `COPYENGINE_S_NOT_HANDLED`.

| 실험 | ifo (observe) | send2trash | SHFileOperationW | PreDeleteItem TSF | PostDeleteItem | 설계 sink |
|---|---|---|---|---|---|---|
| E1 파일 (C:, 192자) | 휴지통 | 휴지통 | 휴지통 | `0x282` | newly=`$R…`, hr=S_DPC | 휴지통 (정상 통과)¹ |
| E2 디렉터리 트리 (최장 하위 경로 245자) | 휴지통 | 휴지통 | 휴지통 | `0x282` 1회 (하위 콜백 없음) | newly=`$R…` (폴더 1개) | — |
| E3 SUBST 파일 (`Z:\…`) | **영구** | **영구** | **영구** (rc=0) | `0x202` | **NULL**, hr=S_DPC (성공) | enforce: **거부·보존** / post-abort: **영구** (사후 경보만) |
| E3 SUBST 디렉터리 | **영구** | **영구** | **영구** (rc=0) | 최상위 `0x202`, 하위마다 `0x002` | 모두 NULL (최상위 S_NH) | enforce·post-abort 모두 **거부·보존**(3/3) |
| E3 SUBST 항목을 canonical 경로(C:\…)로 실행 | 휴지통 (design) | | | `0x282` | newly=`$R…` | 휴지통 |
| E4 파일 >260 (313–320자, 일반 경로) | **영구** | **영구** | **영구** (rc=0) | `0x202` | NULL, hr=S_DPC | enforce: **거부** / post-abort: **영구** |
| E4 파일 >260, `\\?\` 접두 | 거부 (`SHCreateItemFromParsingName` E_INVALIDARG) | **영구** (접두를 벗기고 실행) | 거부 (`DE_INVALIDFILES` 0x7C) | — | — | — |
| E4b 파일 길이 경계 256–262 | ≤259 휴지통 / **≥260 영구** | | ≤259 휴지통 / **≥260 영구** | ≤259 `0x282`, ≥260 `0x202` | | |
| E5 디렉터리(196–203자) + 하위 >260 (330–338자) | **영구** | **영구** | **영구** (rc=0) | **최상위 `0x282`(!)**, 이후 하위마다 `0x002` | 최상위 NULL+S_NH, 하위 NULL (flags `0x1002`) | enforce·post-abort·design 모두 **거부·보존**(2/2) |
| E5b 최장 하위 경로 경계 256–262 | ≤259 휴지통 / **≥260 트리 전체 영구** | | 같음 | ≥260: 최상위 `0x282` → 하위 `0x002` | | |
| E6 PreDeleteItem에서 E_ABORT를 **return** | **휴지통** (반환값 무시됨) | | | `0x282` | newly=`$R…` | — |
| E6 E_ABORT를 **raise** (파일 / 트리) | 거부·보존. PerformOperations가 `0x80004004` raise, `GetAnyOperationsAborted=False` | | | | NULL, hr=E_ABORT | — |
| E6 `HRESULT_FROM_WIN32(ERROR_CANCELLED)` raise | 거부. PerformOperations가 `0x800704C7` raise, Aborted=False | | | | NULL, hr=0x800704C7 | — |
| E7 부모 디렉터리 핸들을 연 채 | 휴지통 | | 휴지통 | `0x282` | `$R…` | — |
| E7 대상 디렉터리 / 대상 파일 핸들을 연 채 | 휴지통 | | 휴지통 | `0x282` | `$R…` | — |
| E7 **하위 파일** 핸들을 연 채 | 거부 (`COPYENGINE_E_ACCESS_DENIED_SRC` 0x80270021) | | 거부 (`DE_ACCESSDENIEDSRC` 0x78) | `0x282` | NULL, hr=실패 | 3/3 보존 |

¹ (리뷰 보정) E1 자체는 `observe` 모드로만 실행했다. "설계 sink가 정상 항목을 통과시킨다"는 근거는 C: 일반 파일에 대한 E3 canonical(`design`)과 E6 `enforce` 실행이다. 마찬가지로 E3 SUBST 파일·디렉터리는 `design` 모드가 아니라 `enforce`와 `post-abort`를 각각 실행했다.

E7의 핸들은 §4.3 `canonical()`과 같은 방식으로 열었다: `FILE_READ_ATTRIBUTES`, share R|W|D, `BACKUP_SEMANTICS|OPEN_REPARSE_POINT`.

**SUBST 진단값** (E3, `Z:` → sandbox 폴더):
- `QueryDosDeviceW("Z:")`는 `\??\C:\…\s1_sandbox\e3s`를 반환했다.
- `GetFinalPathNameByHandleW`는 Z: 경로로 연 핸들에서 `\\?\C:\…\e3s\<dummy>`, 즉 실제 C: 경로를 돌려줬다.
- `GetVolumePathNameW`는 드라이브 루트와 **파일** 경로에서 **ERROR_INVALID_PARAMETER(87)**로 실패했다. (리뷰 보정) 그러나 **디렉터리** 경로(`Z:\<dir>`)에서는 **성공하고 디렉터리 자신(`Z:\<dir>\`)을 볼륨 경로로 돌려줬다**(`results.json` E3 디렉터리 실행 5건, 리뷰 재확인). 이 가짜 루트에 대해 `GetVolumeInformationW`는 144(ERROR_DIR_NOT_ROOT), `GetVolumeNameForVolumeMountPointW`는 4390(ERROR_NOT_A_REPARSE_POINT)으로 실패했다.
- `GetVolumeNameForVolumeMountPointW("Z:\")`는 87로 실패했다.
- `GetDriveTypeW("Z:\")`는 **FIXED**, 파일시스템은 **NTFS**, 볼륨 serial은 C:와 같았다(`0x8AB22AE1`). (리뷰 보정) 이 세 값은 최종 실행의 `results.json`에는 없다. 리뷰에서 진단 전용(삭제 없음)으로 다시 측정해 `results.json`의 `review.subst_recheck`에 넣었다.
- `SHQueryRecycleBinW`는 `Z:\`, 파일, 디렉터리 경로 모두 `0x80070003`을 반환했다.

**참고 (읽기 전용 조회)**: 이 PC의 `G:`(레이블 "Google Drive")는 **DRIVE_FIXED + FAT32**이고 `SHQueryRecycleBinW`가 **S_OK**(0개)를 돌려준다. 클라우드 볼륨이라 삭제 실험은 하지 않았다.

## 놀라운 점

1. **pywin32는 sink 메서드의 반환값을 무시한다.** PreDeleteItem에서 `return E_ABORT`를 해도 그대로 휴지통으로 이동했다. 작업을 취소하려면 `COMException(hresult=…)`을 **raise**해야 한다. 그래서 send2trash의 sink가 `0x80004005`를 반환하는 코드는 아무 효과가 없다.
2. **하위 경로가 260자 이상인 디렉터리는 최상위 PreDeleteItem에 0x80이 붙어서 온다.** 영구 삭제로 빠지는 순간은 두 신호로만 보인다. 하나는 최상위 PostDeleteItem의 `NULL` + `S_NOT_HANDLED`이고, 다른 하나는 이어서 하위 항목마다 들어오는 0x80 없는 PreDeleteItem이다. 최상위 항목만 검사하는 sink는 이 경우를 놓친다.
3. **psiNewlyCreated가 NULL인 것은 영구 삭제만의 신호가 아니다.** 취소나 실패 때도 NULL이 온다(hr=E_ABORT 등). 반대로 성공 hr인 `S_DONT_PROCESS_CHILDREN`은 휴지통 이동과 영구 삭제에서 똑같이 나온다.
4. **sink가 취소해도 `GetAnyOperationsAborted()`는 False다.** 결과는 PerformOperations의 HRESULT(pywin32에서는 `com_error`)와 사후 검증으로 판단해야 한다.
5. **SUBST 드라이브는 `GetDriveTypeW`/파일시스템/serial 검사를 모두 통과한다.** 세 메서드 모두 rc=0, 예외 없이 **조용히 영구 삭제**했다. 로컬 대상을 가리키는 SUBST도 마찬가지다.
6. **경계는 정확히 260자다.** 259자는 휴지통으로 가고 260자는 영구 삭제된다. `LongPathsEnabled=1`이어도 같다. 이 규칙은 디렉터리의 **가장 깊은 하위 경로**에도 똑같이 적용되고, 걸리면 **트리 전체**가 영구 삭제된다.
7. **조상이나 대상 자신의 핸들은 이동을 막지 않는다.** **하위 항목의 핸들**은 share R|W|D로 열었어도 디렉터리 이동을 막는다. 이때는 아무것도 지워지지 않는 안전한 실패다.
8. 구현 메모
   - pywin32 312에서는 `win32com.server.util.wrap(obj, IID_IFileOperationProgressSink)`가 실패한다. 클라이언트 측 인터페이스가 없기 때문이다. `pythoncom.WrapObject(DefaultPolicy(obj), IID_IFileOperationProgressSink)`를 써야 한다.
   - 영구 삭제 fallback에서 하위 PostDeleteItem flags에 문서에 없는 비트 `0x1000`이 나타났다.

## 설계 가정 판정 (DESIGN §7.1 / §7.2 / ADR-0004)

| # | 가정 | 판정 | 근거 |
|---|---|---|---|
| A1 | send2trash는 휴지통이 불가한 곳에서 경고 없이 영구 삭제할 수 있다 (§7.2 "⚠ M0-S1에서 재현") | **CONFIRMED** | E3·E4·E5에서 예외와 오류 없이 영구 삭제됐다. `\\?\` 경로도 접두를 벗겨서 영구 삭제했다 |
| A2 | PreDeleteItem에 `TSF_DELETE_RECYCLE_IF_POSSIBLE`이 없으면 취소해서 영구 삭제를 막을 수 있다 | **CONFIRMED (조건부)** | E3·E4·E5에서 enforce가 모두 거부했고 데이터가 보존됐다. 단, ① raise로만 동작하고 return은 무시된다. ② 최상위만이 아니라 **모든** PreDeleteItem 호출을 검사해야 한다(E5) |
| A3 | PostDeleteItem `psiNewlyCreated == NULL`은 곧 영구 삭제다 | **REFUTED (보정 필요)** | 취소나 실패 때도 NULL이다(E6, E7). 판정식은 `SUCCEEDED(hrDelete) && NULL`이어야 한다. 파일은 이 시점에 이미 지워져 있어 **사후 경보**만 가능하다(E3, E4 post-abort). 디렉터리는 여기서 raise하면 하위 삭제를 막는다(E3 dir, E5 post-abort) |
| A4 | 로컬 대상 SUBST도 차단해야 하며 `QueryDosDeviceW`의 `\??\`로 판별된다 | **CONFIRMED** | SUBST에서는 세 메서드 모두 영구 삭제했다. 드라이브 유형·FS·serial 검사로는 걸러지지 않는다. 잡아내는 신호는 `\??\` 검사와, (리뷰 보정) 볼륨 GUID 조회(`GetVolumeNameForVolumeMountPointW`) 실패 또는 루트가 아닌 볼륨 경로다 |
| A5 | `canonical()`이 SUBST를 실제 경로로 해석한다 (§4.3) | **CONFIRMED** | GetFinalPathNameByHandleW가 C:\ 경로를 반환했다. canonical 경로로 실행하면 휴지통으로 갔다 |
| A6 | canonical 경로가 260자 미만이면 안전하다 | **REFUTED (문구 그대로는 불충분, 경계값은 확인)** | (리뷰 보정: 원래 "CONFIRMED (범위 보정)") 대상 경로가 196–203자인 디렉터리도 하위 경로가 260자 이상이면 트리 전체가 영구 삭제됐다(E5). 경계는 259/260이다. 단, 대상 경로뿐 아니라 **최장 하위 경로**에도 적용해야 한다(E5, E5b). `\\?\`로는 우회할 수 없다(E4) |
| A7 | 디렉터리는 한 항목으로 이동하며, 같은 볼륨 안에서는 rename이다 | **CONFIRMED** (rename 부분은 미측정) | E2에서 Pre/Post가 1쌍만 오고 `$R` 폴더 하나가 생겼다. (리뷰 보정) "rename으로 처리된다"는 file ID 비교나 소요 시간으로 직접 측정하지 않았다 |
| A8 | (S1 질문) 조상 핸들이 rename을 막는가 | **REFUTED (막지 않음)** | 부모나 자기 핸들은 막지 않는다. **하위 핸들은 막는다**(안전한 실패) |
| A9 | `SHQueryRecycleBinW` 성공만으로 휴지통이 있다고 보지 않는다 | **UNTESTED (근거 불충분)** | (리뷰 보정: 원래 "CONFIRMED (간접)") Google Drive(G:, FAT32 고정 디스크)가 S_OK(0개)를 반환했지만, 고정 FAT32 볼륨은 휴지통을 지원하므로 그곳에 휴지통이 **없다는** 증거가 아니다. G: 조회 결과는 `results.json`에도 없다. SUBST에서는 오히려 실패(`0x80070003`)해 거짓 양성이 아니었다. 관련 사실: C:는 S_OK인데도 260자 이상 항목은 영구 삭제됐다(E4/E5). 즉 "볼륨 단위 성공이 항목 단위 휴지통 이동을 보장하지 않는다"는 것은 확인됐다. 규칙 자체는 fail-closed라 유지한다 |
| — | SMB/UNC, FAT32·exFAT(이동식), NukeOnDelete, MaxCapacity(초과·밀어내기), 폴더 마운트 볼륨 | **UNTESTED** | 관리자 권한이 필요하다. [`admin_matrix.ps1`](admin_matrix.ps1)로 수행한다 |
| — | NoRecycleFiles, ReFS, OneDrive placeholder, Windows 10 22H2, 관리자 토큰에서의 동작 | **UNTESTED** | NoRecycleFiles는 전역 정책이라 admin_matrix에서도 일부러 제외했다 |

## §7.1 반영 제안

1. **7단계 PreDeleteItem**: 하위 항목을 포함한 **모든 호출**에서 0x80이 없으면 `COMException(E_ABORT)`를 **raise**한다. 반환값으로 처리하는 구현은 금지한다.
2. **7단계 PostDeleteItem**: `SUCCEEDED(hrDelete) && psiNewlyCreated == NULL`이면 raise E_ABORT를 하고 경보를 남긴 뒤 남은 배치를 중단한다. 파일에서는 사후 경보로만 동작하므로 **1차 방어선은 pre-flight와 PreDeleteItem**이다.
3. **결과 판정**: `GetAnyOperationsAborted()`에 의존하지 않는다. PerformOperations의 HRESULT, 대상 부재, psiNewlyCreated가 가리키는 `$R` 존재를 **모두** 확인해야 "휴지통"으로 기록한다. (리뷰 보정) 반대로 PerformOperations가 실패해도 "아무 일도 없었다"고 기록하면 안 된다. E3·E4 파일의 `post-abort`에서는 PerformOperations가 E_ABORT를 raise했지만 파일은 이미 영구 삭제된 뒤였다. 실패 시에는 대상이 아직 있는지 확인해 "거부(보존)"와 "영구 삭제 후 경보"를 구분해 감사 기록에 남긴다.
4. **5단계 260자 규칙**: 4단계 재보행에서 최장 하위 경로 길이를 계산한다. 이 값이 **260 이상**이면 거부한다. `report`의 실행 계획에도 "경로가 너무 김 — 상위 폴더 선택"이라는 사유로 미리 반영한다.
5. **5단계 볼륨 API 실패**: `GetVolumePathNameW`나 `GetVolumeNameForVolumeMountPointW`가 실패하면 **거부**한다(fail-closed). SUBST 파일 경로와 드라이브 루트에서는 87로 실패한다. (리뷰 보정) SUBST **디렉터리** 경로에서는 `GetVolumePathNameW`가 실패하지 않고 디렉터리 자신을 돌려주므로 "실패하면 거부"만으로는 부족하다. 결과가 정확히 `X:\` 형태인지 확인하고(§7.1의 "순수 드라이브 루트" 조건), 그 루트에 대한 `GetVolumeNameForVolumeMountPointW` 성공까지 요구한다. `QueryDosDeviceW`의 `\??\` 검사는 유지한다. SUBST는 DRIVE_FIXED·NTFS·serial 검사를 통과하기 때문이다. 단, 이 검사들은 canonical 경로 기준이므로 정상 흐름에서 SUBST 항목은 이미 실제 C: 경로로 바뀌어 있다(A5). 이 검사는 canonical화를 거치지 않은 경로가 실행기에 들어오는 경우를 막는 2차 방어선이다.
6. **4단계 재보행 핸들**: 재보행에서 연 **하위 항목 핸들은 실행 전에 모두 닫는다**. 대상이나 조상 핸들은 TOCTOU 방어용으로 열어 둬도 된다.
7. IShellItem에는 `\\?\` 접두를 넣지 않는다(E_INVALIDARG). §4.3의 canonical이 이미 접두를 제거하므로 지금 설계와 맞는다.

## 휴지통에 남은 더미 (비우지 않음)

C:의 `$Recycle.Bin\S-1-5-21-…-1001`에 **133개**가 남아 있다. 정식 실행분 31개와 탐색 실행분이 섞여 있다. 모두 원래 위치가 `…\scratchpad\s1_sandbox\` 아래이고 이름이 `stadv-s1-dummy-`로 시작한다. 삭제 시각은 2026-11-01 12:56–13:07 UTC다.

탐색기 휴지통에서 `stadv-s1-dummy`로 검색한 뒤 선택해서 삭제하면 된다. 아래 명령은 목록만 보여주고 아무것도 지우지 않는다.

```powershell
(New-Object -ComObject Shell.Application).NameSpace(10).Items() | Where-Object { $_.Name -like 'stadv-s1-dummy*' } | Select-Object Name, Path
```

<details><summary>$R 이름 133개</summary>

`$RHKMD59.txt`, `$RG4XQ1R.txt`, `$R41V8GL.txt`, `$R4OIRWW.txt`, `$RVOWQKK`, `$RNKKIDB`, `$RWSVU3K`, `$RUARHFB.txt`, `$R161D06.txt`, `$RYTEHXW`, `$RKV8CRL`, `$RY2NHEC.txt`, `$RMJ8CEB`, `$RGG9GPS.txt`, `$RVAABB4`, `$R5PIRPM`, `$RPSHSCD`, `$RGE7CIA`, `$R44HXSW`, `$RCPDIVH`, `$R81G0KS`, `$RRYTFYG`, `$RZTTHGR`, `$RYJCULO`, `$RS629UI`, `$RWW1J4P`, `$ROI384S`, `$R72W9XF`, `$R5D2G1L`, `$RLDMB8G`, `$RIERJLZ`, `$REULI1L`, `$R3MS0Y7`, `$R76UC25`, `$RUDA3DE`, `$RIZLVOW`, `$RGPPXIA`, `$RRFQEPK`, `$R964CXU`, `$RAVWQLP`, `$R965NAK`, `$R9Q9LAQ`, `$R5DZQ5F`, `$R070X4T`, `$RJU744F`, `$RVFPPLG`, `$RXEX2JP`, `$RHV789D`, `$RFF7ZSK`, `$RCQ460B`, `$RIW5OWR`, `$RU2GSK2`, `$R1B93J7.txt`, `$RNVC4Y4`, `$RDWYCY0.txt`, `$R0SE2KR`, `$RFBHDK4`, `$RU10WO9.txt`, `$RX32VYR`, `$RDPETTQ.txt`, `$RQ9SW24`, `$RKBNRNO`, `$R7FYD08`, `$RKMTS1K`, `$RM4HBV5`, `$RJG90GL`, `$RE0UV4G`, `$RJZHGZZ`, `$RY13CDT`, `$RCRNFWU`, `$RYMK3Q0`, `$RTYL9QL`, `$R2L3TOL.txt`, `$RRLX00U.txt`, `$RP77UVE.txt`, `$RN5I7WK`, `$RR474KW`, `$RH9PULL`, `$RYAVFWZ.txt`, `$RQ3K1L9.txt`, `$RHM8THU.txt`, `$RPYQCFU.txt`, `$RBY7R55.txt`, `$RF0MUM2.txt`, `$R24WBUD.txt`, `$ROE1GZT.txt`, `$RFJUYS2`, `$R1AUUMT`, `$RB0CA03`, `$R7Y7OF4`, `$RXXDPVN`, `$RDKG95Y`, `$RVN0GPL`, `$RB316JJ`, `$RTMGM0Y.txt`, `$RBVW099.txt`, `$RY5AVSO`, `$RG101N7`, `$RPMA8EL.txt`, `$R3NCD8Y`, `$REJT8PQ`, `$RUPVP6R.txt`, `$R8Z9R0M.txt`, `$RZC6RNV.txt`, `$RQV75J9.txt`, `$ROHIKRC`, `$RJ0HZQD`, `$RIW1ROL`, `$R6GZ4Y8.txt`, `$R1POYTK.txt`, `$RNTWBL2.txt`, `$RTPXON3.txt`, `$RWEXO6B.txt`, `$RC8RZE9.txt`, `$RFUX5UP.txt`, `$RDY5U1V.txt`, `$R2HVPS9.txt`, `$R073UZG`, `$RE8XE30`, `$RQR40B6`, `$RJ7395A`, `$R6VNX4P`, `$R2YVEOH`, `$RLO8DRR`, `$RV8SO6C`, `$RJBZCC2.txt`, `$RWJG5IU.txt`, `$RFR1OIE`, `$RMJPFN6`, `$RNF35BW.txt`, `$R32Z96O`, `$R6LXXOL`, `$R9MIW7X.txt`

</details>

sandbox 폴더는 비어 있다. 영구 삭제되었거나 거부되어 남은 더미는 실행 중에 모두 지웠다. SUBST 매핑도 해제됐다(`subst` 출력 없음).

## 파일

- `probe.py`: `python probe.py --method ifo|send2trash|shfileop --target PATH [--sink-mode …] [--hold-handle P]`. JSON을 출력한다.
- `run_nonadmin.py`: `python run_nonadmin.py --sandbox <dir>`. E1–E7과 E4b·E5b를 실행하고 `results.json`을 쓴다.
- `admin_matrix.ps1`: **실행하지 않았다.** (리뷰 보정) 안전 가드 3개를 추가했다: ① BitBucket 값은 이 스크립트가 만든 VHD의 GUID이고 키가 아직 없을 때만 쓴다(기존 키가 있으면 수정하지 않고 중단). ② 같은 이름의 SMB 공유가 이미 있으면 중단한다(이전에는 finally에서 남의 공유를 지울 수 있었다). ③ `net use`가 성공했을 때만 드라이브 문자를 정리 대상으로 기록한다. 구문 검사만 했고 실행하지 않았다. 관리자 PowerShell에서 실행하면 임시 VHDX(NTFS/FAT32/exFAT/Nuke/MaxCap/폴더 마운트)와 SMB 공유를 만들어 같은 매트릭스를 돌린다. 끝나면 모두 정리하고 요약을 출력한다.
- `results.json`: 원자료다. 로컬 경로와 사용자 SID가 들어 있으니 **공개 저장소에 커밋하기 전에 검토**해야 한다.
- 재현 환경: `py -3.13 -m venv <venv>` 후 `<venv>\Scripts\pip install pywin32==312 Send2Trash==2.1.0`.

## 독립 리뷰 (2026-11-01)

- **재현성 점검**: `results.json`의 72건을 다시 집계했다. 위 결과표의 판정·TSF 플래그·hr 값은 원자료와 일치한다. 모든 실행이 비관리자(`elevated=false`)였고 Python 3.13.1, pywin32 312, Send2Trash 2.1.0이다. 실행 중 probe의 stderr 출력은 없었다.
- **거부 사례의 데이터 보존**: 거부 판정 디렉터리는 모두 원래 파일 수가 남았다(E3 3/3 ×2, E5 2/2 ×3, E6 3/3, E7 3/3 ×2). 실행 후 지운 잔여물 14건은 정확히 거부 판정 14건이다.
- **send2trash 코드 확인**: 2.1.0의 sink는 `PreDeleteItem`에서 `0x80004005`를 **반환**만 한다(`send2trash/win/IFileOperationProgressSink.py`). E6 결과(반환값 무시)와 E3–E5의 영구 삭제가 이를 뒷받침한다.
- **환경값**: `LongPathsEnabled=1`은 리뷰에서 읽기 전용으로 다시 확인했다(`results.json`에는 없음). C: BitBucket `MaxCapacity=49702`, `NukeOnDelete=0`, NoRecycleFiles 미설정은 `results.json`에 있다.
- **정리 상태**: `subst` 출력 없음, sandbox 비어 있음. C: 휴지통의 `stadv-s1` 항목은 133개이고 모두 `$R`이 존재하며 원래 경로가 sandbox 아래다. 위 목록과 정확히 일치한다. `results.json`의 `recycled_items` 31개는 모두 이 133개에 포함된다.
- **리뷰가 추가한 원자료**: `results.json`의 `review` 키(SUBST 진단 재측정, 판정 재검증 요약). SUBST 재측정은 sandbox 안의 더미 1개·빈 폴더 1개로 볼륨 정보만 조회했고, 삭제나 휴지통 이동은 하지 않았다. 매핑과 더미는 바로 제거했다.
