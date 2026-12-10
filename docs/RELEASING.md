# 릴리스 절차

`v0.0.x` 프리뷰(서명 없음)와 이후 릴리스를 내는 순서다. 근거는 DESIGN §12와 ADR-0008이고,
자동화는 `.github/workflows/release.yml`이 맡는다. 바깥으로 나가는 동작(저장소 생성, push, 태그,
PyPI 업로드, 릴리스 공개)은 모두 메인테이너가 직접 한다.

## 0. 먼저 정할 것

- **저장소 URL**: `https://github.com/ggreing/WhereIsMyGB`로 가정했다. `pyproject.toml`의
  `[project.urls]`, README 3종, `CHANGELOG.md` 끝의 링크, `packaging/release_notes.py`,
  `packaging/make_zip.py`가 이 주소를 쓴다. 이름을 바꾸면 이 파일들을 함께 고친다.
- **패키지를 어디에 올릴지**: 워크플로 기본값은 다음과 같다.
  - `v0.0.*` 태그와 pre-release 태그(`v0.1.0rc1` 등): **TestPyPI**(`testpypi` 환경).
  - `v0.1.0` 이후의 정식 태그: **PyPI**(`pypi` 환경).
  - `v0.0.x`를 PyPI에 올리려면 태그를 push한 뒤가 아니라, Actions에서 `Release` 워크플로를
    **태그를 골라**(`Use workflow from` → Tags → `v0.0.x`) `publish: pypi`로 직접 실행한다.
    PyPI는 같은 버전을 다시 올릴 수 없으므로, 0.0.1은 TestPyPI에서 먼저 확인하기를 권한다.
    PyPI에 올리지 않은 프리뷰는 GitHub 릴리스의 wheel로 설치한다(README 참고).

## 1. 저장소와 Actions 준비 (처음 한 번)

1. 저장소 `ggreing/WhereIsMyGB`는 만들었고 지금은 **비공개**다. 릴리스 전에 **공개**로 바꾼다. 빌드
   출처 증명(artifact attestation)은 Free/Pro 플랜에서 공개 저장소만 쓸 수 있다.
2. `main`은 push했다. CI(`ci.yml`)가 모두 통과하는지 확인한다(Windows/Linux/macOS × 3.12–3.14,
   3.15는 실패 허용, `package`·`installer` job).
3. Settings → Actions → General
   - Workflow permissions: **Read repository contents** (기본 읽기 전용; 각 job이 필요한 권한만
     따로 선언한다).
   - "Allow GitHub Actions to create and approve pull requests": 끈다.
4. Settings → Branches: `main` 보호(PR 필수, CI 통과 필수, force push 금지)를 권한다.
5. Settings → Tags(Rulesets): `v*` 태그는 메인테이너만 만들 수 있게 제한한다.

## 2. 배포 환경(Environments) 만들기

Settings → Environments에서 두 개를 만든다.

| 환경 | 용도 | 권장 보호 규칙 |
|---|---|---|
| `testpypi` | TestPyPI 업로드 | Required reviewers: 본인, Deployment branches and tags: **Selected** → 태그 `v*` |
| `pypi` | PyPI 업로드 | Required reviewers: 본인, 태그 `v*`만, (선택) Wait timer 5분 |

환경에는 비밀 값(secret)을 넣지 않는다. Trusted Publishing은 OIDC 토큰만 쓴다.

## 3. Trusted Publisher 등록

프로젝트가 아직 없으므로 **pending publisher**로 등록한다. TestPyPI와 PyPI는 계정이 따로다.

- TestPyPI: <https://test.pypi.org/manage/account/publishing/>
- PyPI: <https://pypi.org/manage/account/publishing/>

| 항목 | TestPyPI | PyPI |
|---|---|---|
| PyPI Project Name | `whereismygb` | `whereismygb` |
| Owner | `ggreing` | `ggreing` |
| Repository name | `WhereIsMyGB` | `WhereIsMyGB` |
| Workflow name | `release.yml` | `release.yml` |
| Environment name | `testpypi` | `pypi` |

워크플로 파일 이름이나 환경 이름을 바꾸면 여기도 다시 등록해야 업로드가 된다.

## 4. 태그 전 점검

- [ ] `main`의 최신 커밋에서 CI가 모두 녹색이다.
- [ ] `src/whereismygb/__about__.py`의 `__version__`이 릴리스 버전과 같다.
- [ ] 지금 `[0.0.1]` 절은 이전 이름(Storage Advisor)으로 쓴 것이고, 이름 변경·AI·새 디자인은 `[Unreleased]`에
      있다. 첫 공개 릴리스 전에 합치거나 버전을 올린다.
- [ ] `CHANGELOG.md`에 `## [X.Y.Z] - YYYY-MM-DD` 절이 있고, 비어 있는 `## [Unreleased]`가 그
      위에 있다. 끝의 비교 링크도 고쳤다.
- [ ] `uv lock --check`가 통과한다(CI의 `uv sync --locked`와 같은 조건).
- [ ] 로컬 점검(선택, 결과물은 `dist/`·`build/`에만 생기고 git에서 무시된다):

  ```console
  py -3.13 -m uv build --no-sources
  py -3.13 -m uv run --with twine twine check --strict dist/*.whl dist/*.tar.gz
  UV_LINK_MODE=copy py -3.13 -m uv sync --locked --no-dev --group build
  py -3.13 -m uv run --no-sync pyinstaller packaging/pyinstaller/whereismygb.spec --noconfirm --clean --distpath dist/pyinstaller --workpath build/pyinstaller
  py -3.13 -m uv run --no-sync python packaging/check_exe.py dist/pyinstaller/whereismygb
  py -3.13 -m uv run --no-sync python packaging/smoke_exe.py dist/pyinstaller/whereismygb/whereismygb.exe --scan-root .
  py -3.13 -m uv run --no-sync python packaging/make_zip.py dist/pyinstaller/whereismygb --out dist
  py -3.13 -m uv run --no-sync python packaging/sha256sums.py dist/*.whl dist/*.tar.gz dist/*.zip --out dist/SHA256SUMS
  UV_LINK_MODE=copy py -3.13 -m uv sync --locked   # 개발 환경으로 되돌리기
  ```

- [ ] 설치 프로그램 로컬 점검(선택, 아래 "Windows 설치 프로그램 빌드" 참고):

  ```console
  UV_LINK_MODE=copy py -3.13 -m uv sync --locked --no-dev --group build --extra gui --extra cloud
  py -3.13 -m uv run --no-sync python packaging/build_installer.py --iscc "<Inno Setup 6 폴더>\ISCC.exe"
  UV_LINK_MODE=copy py -3.13 -m uv sync --locked   # 개발 환경으로 되돌리기
  ```

  공개하는 파일은 **반드시 워크플로가 만든 것**이다. 로컬 결과물은 올리지 않는다(빌드 출처 증명은
  워크플로가 만든 파일에만 붙는다).
- [ ] 아래 6절의 수동 거부 매트릭스를 이번 버전으로 VM에서 돌렸다(아직 한 번도 수행하지 않음).

## 5. 태그와 확인

```console
git tag -a v0.0.1 -m "WhereIsMyGB 0.0.1 (unsigned preview)"
git push origin v0.0.1
```

`Release` 워크플로가 다음 순서로 돈다.

1. `plan`: 태그 형식, `__version__`, CHANGELOG 절을 확인하고 업로드 대상(testpypi/pypi/none)을 정한다.
2. `test`: Windows + Python 3.13에서 ruff, mypy, pytest.
3. `dist`(ubuntu): wheel + sdist, `twine check --strict`, 카탈로그 포함 여부, 새 venv 설치 후 실행.
4. `exe`(windows): python.org Python 3.13으로 PyInstaller onedir 빌드(UPX 없음) →
   `check_exe.py`(longPathAware, asInvoker, 버전 리소스, UPX 없음, 카탈로그·pywin32·라이선스
   포함) → `smoke_exe.py`(읽기 전용 명령, 임시 `WHEREISMYGB_HOME`) → zip.
5. `installer`(windows): Inno Setup 6.7.4를 내려받아 SHA-256과 Authenticode 서명(Pyrsys B.V.)을
   확인한 뒤 러너에 설치한다 → `uv sync ... --extra gui --extra cloud` → `build_installer.py`가 GUI
   onedir 빌드(`whereismygb-app.spec`, 창에는 Claude SDK 포함) → 로컬 AI 엔진(고정한 llama.cpp
   b12360 zip을 크기·SHA-256으로 확인, `engine\`에 `llama-server`와 필요한 DLL만, `--version` 실행
   확인) → `check_exe.py`(창 모드 exe·아이콘, `whereismygb.exe`에 Qt·Claude SDK 없음, 줄인 Qt가
   별도 파일, 라이선스 문서, 엔진 파일) → `smoke_gui_exe.py`(`WhereIsMyGB-App.exe --smoke`, offscreen,
   아무것도 스캔하지 않음, Claude SDK import와 엔진 위치 확인) → ISCC로
   `WhereIsMyGB-<버전>-setup-x64.exe`를 만든다. 설치 프로그램은 실행하지 않는다.
6. `checksums`: zip, setup.exe, wheel, sdist의 `SHA256SUMS` 생성과 `sha256sum -c`,
   `actions/attest-build-provenance`로 빌드 출처 증명.
7. `publish-testpypi` 또는 `publish-pypi`: 환경 승인 대기 → Trusted Publishing으로 업로드
   (PEP 740 attestation 포함).
8. `github-release`: **초안(draft)** 릴리스를 만들고 setup.exe, zip, wheel, sdist, `SHA256SUMS`를
   붙인다.
   본문은 "Unsigned preview" 경고 + 검증 방법 + CHANGELOG 절이다. `v0.0.x`는 pre-release로 표시된다.

확인할 것:

- [ ] TestPyPI(또는 PyPI) 페이지에 `0.0.1`이 보이고 README가 제대로 렌더링된다(README 그림은
      상대 경로라 PyPI 페이지에는 나오지 않는다. 필요하면 공개 후 절대 URL로 바꾼다).
- [ ] 초안 릴리스의 파일을 받아 검증한다.

  ```console
  sha256sum -c SHA256SUMS
  gh attestation verify WhereIsMyGB-0.0.1-setup-x64.exe --repo ggreing/WhereIsMyGB
  gh attestation verify whereismygb-0.0.1-win-x64.zip --repo ggreing/WhereIsMyGB
  gh attestation verify whereismygb-0.0.1-py3-none-any.whl --repo ggreing/WhereIsMyGB
  gh attestation verify whereismygb-0.0.1.tar.gz --repo ggreing/WhereIsMyGB
  ```

- [ ] 깨끗한 Windows(VM 권장)에서 zip을 풀고 `whereismygb.exe --version`, `doctor`를 실행한다.
      SmartScreen 경고가 README FAQ대로 나오는지 본다.
- [ ] 같은 VM에서 아래 "설치 프로그램 수동 점검"을 한다.
- [ ] wheel 설치 확인: `uv tool install <릴리스의 wheel URL>` 후 `whereismygb --version`.
      TestPyPI에서 직접 설치해 보려면 의존성은 PyPI에서 받도록 한다(TestPyPI에는 같은 이름의
      엉뚱한 패키지가 있을 수 있다):
      `uv pip install --no-deps --index-url https://test.pypi.org/simple/ whereismygb==0.0.1`
      후 `uv pip install typer rich platformdirs pyyaml "pywin32==312; sys_platform == 'win32'"`.
- [ ] 초안을 검토하고 **Publish release**를 누른다.

## Windows 설치 프로그램 빌드 (ADR-0010, DESIGN §12)

`packaging/build_installer.py`가 다음을 차례로 한다. 결과물은 `dist/`·`build/`에만 생긴다.

빌드 환경에는 `gui`와 `cloud` extra가 모두 있어야 한다:
`uv sync --locked --no-dev --group build --extra gui --extra cloud`. 창(`WhereIsMyGB-App.exe`)에는
Claude SDK(`anthropic`)와 그 의존성이 들어가고, `whereismygb.exe`에는 들어가지 않는다
(`spec_common.CLOUD_EXCLUDES`; pydantic과 그 의존성은 Typer도 쓰므로 양쪽에 들어간다). 독립 콘솔 zip(`whereismygb.spec`)은 extra 없이 빌드한다.

1. PyInstaller `packaging/pyinstaller/whereismygb-app.spec` → `dist/pyinstaller/WhereIsMyGB/`
   (`WhereIsMyGB-App.exe` + `whereismygb.exe` + `_internal/`, onedir, UPX 없음)
2. 로컬 AI 엔진(ADR-0014): `LLAMA_URL`(llama.cpp b12360 `win-cpu-x64` zip, 25,097,627 바이트,
   SHA-256 `eae17260…4e17`)을 `build/cache/llama.cpp/`에 한 번 받는다. 이미 있으면 확인 후
   재사용하고, 크기·해시가 다르면 **빌드를 멈춘다**(파일을 직접 지우고 다시 빌드). zip에서
   `llama-server.exe`와 그 import 폐포(`ENGINE_FILES`: `llama-server-impl.dll`, `llama-common.dll`,
   `llama.dll`, `mtmd.dll`, `ggml.dll`, `ggml-base.dll`, `libomp.dll`), 실행 중 고르는 CPU 백엔드
   `ggml-cpu-*.dll` 14개, `LICENSE-LLVM-OpenMP`만 `dist/pyinstaller/WhereIsMyGB/engine/`에 넣고,
   llama.cpp MIT 라이선스(`packaging/licenses/llama.cpp-MIT.txt` → `LICENSE-llama.cpp.txt`)와
   번들에 이미 있는 VC++ 런타임 DLL 사본(`MSVCP140.dll`, `VCRUNTIME140*.dll`)을 더한다. 나머지
   30개 파일(다른 도구, `ggml-rpc.dll`, RPC 서버)은 넣지 않는다. PE import 표로 폐포를 다시
   확인하고 `engine\llama-server.exe --version`을 실행한다(빌드 중 실행하는 유일한 업스트림
   바이너리이며 모델은 읽지 않는다).
3. `packaging/check_exe.py dist/pyinstaller/WhereIsMyGB`
4. `packaging/smoke_gui_exe.py dist/pyinstaller/WhereIsMyGB/WhereIsMyGB-App.exe`
5. `ISCC.exe /DAppVersion=<버전> /DAppVersionNumeric=<X.Y.Z.0> ... packaging/installer/whereismygb.iss`
   → `dist/WhereIsMyGB-<버전>-setup-x64.exe`
6. onedir과 setup.exe 크기, setup.exe의 SHA-256 출력

ISCC는 `--iscc`, 환경 변수 `ISCC`, `build/tools/innosetup/ISCC.exe`, `PATH`, 기본 Inno Setup 6
설치 폴더 순서로 찾는다. 없으면 4단계까지 하고 종료 코드 2로 끝난다(`--no-installer`면 0).

엔진 버전을 올릴 때는 `build_installer.py`의 `LLAMA_*`와 `ENGINE_*`, ADR-0014,
THIRD_PARTY_NOTICES.md, 설치 프로그램 라이선스 요약을 함께 고친다. AI 모델은 설치 프로그램에
넣지 않는다(사용자가 AI를 켜고 동의한 뒤 앱이 huggingface.co에서 받는다).

**ISCC 구하기.** 릴리스는 CI가 고정한 Inno Setup으로 만든다(값은 `build_installer.py`의
`INNO_SETUP_*`와 `release.yml`이 같아야 하며 테스트가 확인한다).

| 도구 | 버전 | 출처 | SHA-256 |
|---|---|---|---|
| Inno Setup | 6.7.4 | `https://github.com/jrsoftware/issrc/releases/download/is-6_7_4/innosetup-6.7.4.exe` (Authenticode: Pyrsys B.V.) | `a549929319f9120716677c685535ca4671e4b937b5fdc87e2585f32d8eb30e8c` (GitHub 자산 digest = `.issig`의 file-hash) |
| innoextract | 1.9 | `https://github.com/dscharrer/innoextract/releases/download/1.9/innoextract-1.9-windows.zip` (GPG `ADE9 6537 03D4 ADE0 E997 7581 2855 5A66 D7E1 DEC9`) | `6989342c9b026a00a72a38f23b62a8e6a22cc5de69805cf47d68ac2fec993065` (constexpr.org SHA256SUMS와 같음) |

개발 PC에서 설치 프로그램을 실행하지 않고 ISCC를 꺼내려고 innoextract 1.9(최신 릴리스)를
시험했지만 Inno Setup 6.7.x 설치 파일을 읽지 못한다("Could not determine setup data version",
6.2.x까지 지원). 대신 Inno Setup 자체의 **포터블 모드**로 저장소 안에 설치한다(관리자 불필요).
위 해시와 Authenticode 서명을 확인한 뒤:

```powershell
build\tools\innosetup-download\innosetup-6.7.4.exe /PORTABLE=1 /CURRENTUSER /VERYSILENT `
  /SUPPRESSMSGBOXES /NORESTART /NOICONS /DIR="build\tools\innosetup"
py -3.13 -m uv run --no-sync python packaging/build_installer.py --iscc build\tools\innosetup\ISCC.exe
```

2026-11-08 실측: 설치 전후로 `HKCU\...\Uninstall`, `HKCU\Software\Classes`, `HKCU\Environment`,
`App Paths`, `HKCU\Software\Jordan Russell`을 비교했고 바뀐 것이 없었다(제거 항목·파일 연결 없음).
그렇지 않으면 CI(`ci.yml`의 `installer` job, 매 push)가 만든 `installer-ci` 아티팩트를 쓴다.

**설치 프로그램 수동 점검** (버릴 수 있는 Windows VM에서, 실제 사용자 폴더를 스캔하지 말 것):

- [ ] 일반 사용자 계정에서 setup.exe 실행: UAC 창이 뜨지 않는다. SmartScreen은 "추가 정보 → 실행".
- [ ] 설치 언어 선택(영어·한국어·일본어) → 환영 화면(현재 사용자만, 관리자 불필요) → 라이선스 페이지(제3자 요약 + MIT 원문) → 정보 페이지(하는 일·하지 않는 일, 개인정보, 권한, 설치 내용·위치, 레지스트리, 데이터, 제거, 요구 사항) → 설치 위치
      `%LOCALAPPDATA%\Programs\WhereIsMyGB`, 작업(바탕 화면 아이콘, PATH 추가: 기본 해제).
- [ ] 마지막 페이지의 "WhereIsMyGB 실행"(기본 체크)으로 창이 열린다. 작업 표시줄 아이콘이 새
      아이콘이다. 진단·정보 화면의 세 문서 버튼이 설치 폴더의 파일을 연다.
- [ ] 시작 메뉴에 WhereIsMyGB가 있다. PATH 작업을 골랐다면 새 터미널에서 `whereismygb --version`.
- [ ] `HKLM`에 아무것도 생기지 않았다. 제거 항목은 `HKCU\...\Uninstall\{C133E468-...}_is1`.
- [ ] 앱을 켠 채로 같은 setup.exe를 다시 실행(업그레이드): 앱을 닫겠다고 묻고 정상 설치된다.
- [ ] 이전 이름 설치에서 업그레이드(ADR-0012): 0.0.1 프리뷰 설치 프로그램으로 설치하고(PATH 작업과
      바탕 화면 아이콘 선택) 새 setup.exe를 실행한다. 폴더 화면 없이 `%LOCALAPPDATA%\Programs\WhereIsMyGB`에
      설치되고, 예전 설치 폴더와 예전 이름의 시작 메뉴·바탕 화면 바로 가기가 사라지며, 설정 > 앱에는
      WhereIsMyGB 하나만 있다. PATH에는 새 폴더만 있다. 마침 화면이 예전 데이터 폴더를 알려 주고,
      그 폴더는 그대로다. 이어서 제거하면 새 폴더가 사라진다.
- [ ] 설정 > 앱에서 제거: 설치 폴더가 사라지고, PATH에서 그 항목만 빠지며(다른 항목은 그대로),
      `%LOCALAPPDATA%\WhereIsMyGB`는 남는다는 안내가 나오고 실제로 남아 있다.

## 6. 수동 거부 매트릭스 (DESIGN §7.5) — 아직 수행하지 않음

실제 휴지통을 쓰는 검사이므로 **버릴 수 있는 Windows VM에서만** 한다. 개발 PC에서는 하지 않는다
(이 PC는 OneDrive/필터 드라이버 근처의 대량 I/O로 BSOD가 난 적이 있다). 각 항목마다 작은 테스트
폴더를 만들고 `whereismygb scan <폴더>` → `whereismygb clean --select <핸들> --execute --yes`를 실행한다.
기대 결과는 모두 **거부, 아무것도 이동하지 않음**이다. 실행 전체를 거부하면(1번 scan, 10번) exit 3,
항목 하나를 거부하면 exit 4다. 옮기기 전에 거부한 항목은 화면에만 나오고 `audit.jsonl`에는 남지 않는다.

| # | 상황 | 준비 | 결과 |
|---|---|---|---|
| 1 | SMB 공유 | `\\host\share` 또는 매핑 드라이브 | scan 단계에서 거부(원격) |
| 2 | FAT32 USB | FAT32로 포맷한 USB/VHD | 휴지통 없음 → 거부 |
| 3 | NukeOnDelete | 해당 볼륨 휴지통 속성에서 "즉시 제거" | 거부 |
| 4 | MaxCapacity 초과 | 휴지통 최대 크기를 대상보다 작게 | 거부 |
| 5 | 로컬 대상 SUBST | `subst X: C:\test` 후 `X:\...` | 거부 |
| 6 | 폴더 마운트 볼륨 | 디스크 관리에서 빈 NTFS 폴더에 볼륨 마운트 | 거부 |
| 7 | NoRecycleFiles 정책 | gpedit: "삭제된 파일을 휴지통으로 이동하지 않음" | 거부 |
| 8 | 260자 넘는 파일 | `\\?\` 경로로 만든 긴 파일 | 거부 |
| 9 | 하위 경로가 260자 넘는 폴더 | 폴더 자체는 짧고 안쪽이 긴 경우 | 거부 |
| 10 | 관리자 권한 실행 | 관리자 터미널에서 `clean --execute` | 거부(권한 정책 §7.4) |

- [ ] 1–10 결과와 Windows 빌드 번호를 릴리스 이슈에 기록했다.
- [ ] 같은 VM에서 `WHEREISMYGB_TEST_RECYCLE=1 uv run pytest tests/test_trash_recycle_real.py`를 돌렸다.

## 7. 릴리스 후

- [ ] `CHANGELOG.md`에 새 `## [Unreleased]`가 있는지 확인한다.
- [ ] SignPath Foundation 코드 서명을 신청한다(요건: 이미 공개된 릴리스, ADR-0008). v0.1.0은
      서명된 exe를 목표로 한다.
- [ ] 문제가 있으면: GitHub 초안은 지우면 된다. PyPI/TestPyPI는 같은 버전을 다시 올릴 수 없으므로
      **yank**하고 다음 패치 버전(`0.0.2`)으로 다시 낸다. 태그를 지울 때는
      `git push origin :refs/tags/v0.0.1`.
