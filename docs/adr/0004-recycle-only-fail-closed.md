# ADR-0004: 휴지통 전용·Fail-Closed 실행기 (Windows에서 send2trash 미사용)

- 상태: 승인 (2026-11-01 사용자 결정: "휴지통 이동까지", 네이티브 명령은 텍스트 안내만)
- 관련: DESIGN §7

## 맥락

- send2trash 2.1.0의 Windows 구현은 두 경로(IFileOperation, SHFileOperation) 모두 `FOF_NOCONFIRMATION`을 쓰고 `FOF_WANTNUKEWARNING`은 쓰지 않는다. 그래서 휴지통이 없는 위치에서 **경고 없이 영구 삭제될 수 있다.** 해당 위치는 네트워크·UNC, 다수의 FAT/exFAT·이동식 드라이브, NukeOnDelete 볼륨, MaxCapacity 초과 항목이다. 플래그와 Windows 동작에서 끌어낸 강한 추론이며 재현은 아직이다.
- 휴지통으로 옮겨도 디스크 공간은 비울 때까지 확보되지 않는다.
- OneDrive sync root 안의 항목을 삭제하면 클라우드와 모든 기기로 전파된다.
- 스캔과 삭제 사이에 junction이 바뀌는 TOCTOU 공격 면이 있다. BleachBit의 관리자 모드 임의 삭제 취약점 사례가 있다.

## 결정

- Windows에서는 **IFileOperation 실행기를 직접 구현**한다. 전용 STA 스레드에서 항목 하나당 operation 하나를 실행하며, pywin32를 버전 고정으로 쓴다.
  - 플래그: `FOFX_RECYCLEONDELETE | FOF_NOCONFIRMATION | FOF_NOERRORUI | FOF_SILENT | FOFX_EARLYFAILURE`. `FOF_WANTNUKEWARNING`은 UI를 띄우므로 의도적으로 쓰지 않는다.
  - progress sink:
    - `PreDeleteItem`: `TSF_DELETE_RECYCLE_IF_POSSIBLE`이 없으면 취소한다.
    - `PostDeleteItem`: `psiNewlyCreated == NULL`이면 경보를 남기고 남은 배치를 중단한다.
- 모든 단계는 **canonical 경로 하나**로 수행하며, IShellItem도 이 경로로 만든다. 항목마다 다음 순서를 거친다.
  1. 핸들 검증: `scan_uid`, 현재 스캔인지, 생성 후 24시간 이내인지.
  2. (volume serial, file ID) 일치 확인.
  3. 구조 보호·보호 목록 재검사(하위 보호 경로 탐침 포함).
  4. **디렉터리 재보행**으로 변경 여부와 placeholder 후손을 검사한다.
  5. 볼륨 pre-flight: 순수 드라이브 루트인지(폴더 마운트 거부), SUBST가 아닌지(로컬 대상 포함), DRIVE_FIXED·NTFS/ReFS인지, NoRecycleFiles·NukeOnDelete가 아닌지, 경로가 260자 미만인지, 누적 크기가 남은 휴지통 용량 이하인지(오래된 항목이 밀려 나가는 것을 방지).
  - 하나라도 실패하면 **거부**한다. 비대화형 `--yes`에서는 재확인 조건에 걸린 항목을 **건너뛴다**.
- 디렉터리는 하나의 항목으로 휴지통에 보낸다.
- 실행 전후로 `audit.jsonl`에 기록한다.
- 네이티브 정리 명령(`docker system prune` 등)은 **텍스트 안내만** 한다. 휴지통 비우기는 제공하지 않는다.
- Tier 2(macOS, Linux)는 v0.1에서 `clean`을 비활성화한다. 플랫폼별 Fail-Closed 프로토콜과 테스트가 갖춰진 뒤에 활성화한다.
- 휴지통 한도는 실행기에서 거부하는 것으로 끝내지 않고 `report`의 실행 계획에 반영한다. 한도를 넘는 항목은 미리 explain_only로 표시하고 대안을 안내한다.

## 결과

- (+) 원칙상 "휴지통으로 가지 못하면 아무 일도 일어나지 않는다".
- (−) Windows 전용 COM 코드(pywin32 또는 comtypes)를 유지보수해야 한다. 이 모듈은 분기 커버리지 100%와 VM 통합 테스트(SMB, FAT32, NukeOnDelete)를 요구한다.
- (−) 네트워크 드라이브나 USB에 있는 정리 대상은 처리할 수 없다. 탐색기에서 직접 지우도록 안내한다.
- **M0-S1 실측 (2026-11-01, 비관리자)**:
  - 무경고 영구 삭제 확인: SUBST 경로, 260자 이상 경로, 하위에 260자 이상 경로를 가진 폴더에서 send2trash, SHFileOperation, 설계 플래그의 IFileOperation 모두 **오류 없이 영구 삭제**했다. 이로써 이 ADR의 전제가 실측으로 확인됐다.
  - 방어 유효성 확인: PreDeleteItem에서 0x80이 없을 때 **예외를 raise**하면 삭제가 취소되고 데이터가 보존된다. 값을 반환하는 방식은 pywin32에서 무시된다.
  - 반증된 가정: "psiNewlyCreated가 NULL이면 영구 삭제"는 틀렸다. 취소된 경우에도 NULL이 나오므로 `SUCCEEDED(hr)`와 함께 판정해야 한다.
  - 미검증: SMB, FAT, NukeOnDelete, MaxCapacity, 폴더 마운트, NoRecycleFiles는 관리자 매트릭스로 검증한다. 그 전까지는 볼륨 화이트리스트(순수 드라이브 루트 + 볼륨 GUID + NTFS/ReFS + DRIVE_FIXED)를 유지한다.
  - 상세 결과: `spikes/m0_s1_recycle/RESULTS.md`
