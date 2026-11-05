# 릴리스 절차

`v0.0.x` 프리뷰(서명 없음)와 이후 릴리스를 내는 순서다. 근거는 DESIGN §12와 ADR-0008이고,
자동화는 `.github/workflows/release.yml`이 맡는다. 바깥으로 나가는 동작(저장소 생성, push, 태그,
PyPI 업로드, 릴리스 공개)은 모두 메인테이너가 직접 한다.

## 0. 먼저 정할 것

- **저장소 URL**: `https://github.com/ggreing/storage-advisor`로 가정했다. `pyproject.toml`의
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

1. GitHub에 **공개** 저장소 `ggreing/storage-advisor`를 만든다. 빌드 출처 증명(artifact
   attestation)은 Free/Pro 플랜에서 공개 저장소만 쓸 수 있다.
2. `git remote add origin https://github.com/ggreing/storage-advisor.git` 후 `main`을 push하고
   CI(`ci.yml`)가 모두 통과하는지 확인한다(Windows/Linux/macOS × 3.12–3.14, `package` job).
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
| PyPI Project Name | `storage-advisor` | `storage-advisor` |
| Owner | `ggreing` | `ggreing` |
| Repository name | `storage-advisor` | `storage-advisor` |
| Workflow name | `release.yml` | `release.yml` |
| Environment name | `testpypi` | `pypi` |

워크플로 파일 이름이나 환경 이름을 바꾸면 여기도 다시 등록해야 업로드가 된다.

## 4. 태그 전 점검

- [ ] `main`의 최신 커밋에서 CI가 모두 녹색이다.
- [ ] `src/storage_advisor/__about__.py`의 `__version__`이 릴리스 버전과 같다.
- [ ] `CHANGELOG.md`에 `## [X.Y.Z] - YYYY-MM-DD` 절이 있고, 비어 있는 `## [Unreleased]`가 그
      위에 있다. 끝의 비교 링크도 고쳤다.
- [ ] `uv lock --check`가 통과한다(CI의 `uv sync --locked`와 같은 조건).
- [ ] 로컬 점검(선택, 결과물은 `dist/`·`build/`에만 생기고 git에서 무시된다):

  ```console
  py -3.13 -m uv build --no-sources
  py -3.13 -m uv run --with twine twine check --strict dist/*.whl dist/*.tar.gz
  py -3.13 -m uv sync --locked --group build
  py -3.13 -m uv run pyinstaller packaging/pyinstaller/stadv.spec --noconfirm --clean --distpath dist/pyinstaller --workpath build/pyinstaller
  py -3.13 -m uv run python packaging/check_exe.py dist/pyinstaller/stadv
  py -3.13 -m uv run python packaging/smoke_exe.py dist/pyinstaller/stadv/stadv.exe --scan-root .
  py -3.13 -m uv run python packaging/make_zip.py dist/pyinstaller/stadv --out dist
  py -3.13 -m uv run python packaging/sha256sums.py dist/*.whl dist/*.tar.gz dist/*.zip --out dist/SHA256SUMS
  ```

  공개하는 파일은 **반드시 워크플로가 만든 것**이다. 로컬 결과물은 올리지 않는다(빌드 출처 증명은
  워크플로가 만든 파일에만 붙는다).
- [ ] 아래 6절의 수동 거부 매트릭스를 이번 버전으로 VM에서 돌렸다(아직 한 번도 수행하지 않음).

## 5. 태그와 확인

```console
git tag -a v0.0.1 -m "Storage Advisor 0.0.1 (unsigned preview)"
git push origin v0.0.1
```

`Release` 워크플로가 다음 순서로 돈다.

1. `plan`: 태그 형식, `__version__`, CHANGELOG 절을 확인하고 업로드 대상(testpypi/pypi/none)을 정한다.
2. `test`: Windows + Python 3.13에서 ruff, mypy, pytest.
3. `dist`(ubuntu): wheel + sdist, `twine check --strict`, 카탈로그 포함 여부, 새 venv 설치 후 실행.
4. `exe`(windows): python.org Python 3.13으로 PyInstaller onedir 빌드(UPX 없음) →
   `check_exe.py`(longPathAware, asInvoker, 버전 리소스, UPX 없음, 카탈로그·pywin32·라이선스
   포함) → `smoke_exe.py`(읽기 전용 명령, 임시 `STADV_HOME`) → zip.
5. `checksums`: `SHA256SUMS` 생성과 `sha256sum -c`, `actions/attest-build-provenance`로 빌드
   출처 증명.
6. `publish-testpypi` 또는 `publish-pypi`: 환경 승인 대기 → Trusted Publishing으로 업로드
   (PEP 740 attestation 포함).
7. `github-release`: **초안(draft)** 릴리스를 만들고 zip, wheel, sdist, `SHA256SUMS`를 붙인다.
   본문은 "Unsigned preview" 경고 + 검증 방법 + CHANGELOG 절이다. `v0.0.x`는 pre-release로 표시된다.

확인할 것:

- [ ] TestPyPI(또는 PyPI) 페이지에 `0.0.1`이 보이고 README가 제대로 렌더링된다.
- [ ] 초안 릴리스의 파일을 받아 검증한다.

  ```console
  sha256sum -c SHA256SUMS
  gh attestation verify stadv-0.0.1-win-x64.zip --repo ggreing/storage-advisor
  gh attestation verify storage_advisor-0.0.1-py3-none-any.whl --repo ggreing/storage-advisor
  gh attestation verify storage_advisor-0.0.1.tar.gz --repo ggreing/storage-advisor
  ```

- [ ] 깨끗한 Windows(VM 권장)에서 zip을 풀고 `stadv.exe --version`, `doctor`를 실행한다.
      SmartScreen 경고가 README FAQ대로 나오는지 본다.
- [ ] wheel 설치 확인: `uv tool install <릴리스의 wheel URL>` 후 `stadv --version`.
      TestPyPI에서 직접 설치해 보려면 의존성은 PyPI에서 받도록 한다(TestPyPI에는 같은 이름의
      엉뚱한 패키지가 있을 수 있다):
      `uv pip install --no-deps --index-url https://test.pypi.org/simple/ storage-advisor==0.0.1`
      후 `uv pip install typer rich platformdirs pyyaml "pywin32==312; sys_platform == 'win32'"`.
- [ ] 초안을 검토하고 **Publish release**를 누른다.

## 6. 수동 거부 매트릭스 (DESIGN §7.5) — 아직 수행하지 않음

실제 휴지통을 쓰는 검사이므로 **버릴 수 있는 Windows VM에서만** 한다. 개발 PC에서는 하지 않는다
(이 PC는 OneDrive/필터 드라이버 근처의 대량 I/O로 BSOD가 난 적이 있다). 각 항목마다 작은 테스트
폴더를 만들고 `stadv scan <폴더>` → `stadv clean --select <핸들> --execute --yes`를 실행한다.
기대 결과는 모두 **거부(exit 3), 아무것도 이동하지 않음, `audit.jsonl`에 거부 기록**이다.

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
- [ ] 같은 VM에서 `STADV_TEST_RECYCLE=1 uv run pytest tests/test_trash_recycle_real.py`를 돌렸다.

## 7. 릴리스 후

- [ ] `CHANGELOG.md`에 새 `## [Unreleased]`가 있는지 확인한다.
- [ ] SignPath Foundation 코드 서명을 신청한다(요건: 이미 공개된 릴리스, ADR-0008). v0.1.0은
      서명된 exe를 목표로 한다.
- [ ] 문제가 있으면: GitHub 초안은 지우면 된다. PyPI/TestPyPI는 같은 버전을 다시 올릴 수 없으므로
      **yank**하고 다음 패치 버전(`0.0.2`)으로 다시 낸다. 태그를 지울 때는
      `git push origin :refs/tags/v0.0.1`.
