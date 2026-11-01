# ADR-0002: 로컬 엔진은 직접 빌드·서명한 llama-server 자식 프로세스

- 상태: **승인** (2026-11-01 사용자 결정. "llama.cpp 내장"의 구현 방식으로 llama-server 번들을 채택)
- 관련: DESIGN §8.5

## 맥락

사용자가 결정한 내용은 "별도 프로그램 설치 없이, 폐쇄망에서도 llama.cpp로 로컬 모델 구동"이다. 처음 검토한 구현은 llama-cpp-python을 같은 프로세스에 내장하는 방식이었다. 2026-11-01 조사에서 다음 사실을 확인했다.

- llama-cpp-python 0.3.36은 PyPI에 **소스 배포본(sdist)만** 있다. Windows에서 `pip install`하면 C++/CMake 빌드가 필요하므로 일반 사용자는 설치에 실패한다.
- 공식 CPU wheel(별도 인덱스)에는 `ggml-cpu.dll`이 하나뿐이고, Windows CI는 `GGML_NATIVE=off`를 설정하지 않는다. CI 머신의 명령어 셋(AVX2/AVX-512)에 맞춰 빌드됐을 수 있고, 그렇다면 구형 CPU에서 0xC000001D로 **CLI 프로세스 전체가 죽는다**. (추론 단계이며 미검증)
- 공식 llama.cpp 릴리스는 `GGML_BACKEND_DL` + CPU 명령어 셋별 DLL 14종을 제공한다. 런타임에 CPU를 보고 맞는 DLL을 고른다.
- Windows 11 Smart App Control은 서명되지 않은 네이티브 코드(DLL 포함)를 차단할 수 있다. SignPath는 우리 CI에서 빌드한 산출물에만 서명할 수 있다.

## 결정

- llama.cpp를 **고정 태그 기준으로 우리 CI에서 빌드**한다(`GGML_NATIVE=OFF`, `GGML_BACKEND_DL=ON`, `GGML_CPU_ALL_VARIANTS=ON`). 빌드한 `llama-server`와 DLL에 서명한다.
  - exe zip에는 그대로 포함한다(약 40–50 MB).
  - PyPI에서는 플랫폼별 엔진 wheel(옵셔널 extra `[local]`)로 배포한다.
- 엔진은 127.0.0.1에 무작위 포트와 무작위 `--api-key`로 띄운 자식 프로세스로 실행한다. Windows Job Object로 부모 프로세스와 수명을 묶는다.
- OpenAI 호환 HTTP로 통신하므로 클라우드 어댑터와 같은 코드 경로를 쓴다.
- 엔진 시작에 실패하면 원인을 진단해 안내하고 규칙 전용 모드로 폴백한다.
- 런타임에 서명되지 않은 업스트림 바이너리를 내려받지 않는다.

## 결과

- (+) 사용자 입장에서는 "내장"과 같다. 별도 설치가 없고 폐쇄망에서도 동작한다. 엔진 크래시가 CLI에 영향을 주지 않으며 CPU 호환성 문제도 해결된다.
- (+) 엔진을 GPU(Vulkan) 빌드 등으로 교체하기 쉽다.
- (−) 자식 프로세스 수명 관리(포트, 고아 프로세스, 헬스체크)와 llama.cpp CI 빌드라는 유지보수 부담이 생긴다.
- (−) 모델 로딩에 1–3초가 든다. 세션 동안 엔진을 유지하는 방식으로 완화한다.
- 대안으로 llama-cpp-python 자체 빌드 wheel이 있다. M0-S2가 실패할 때의 대안으로 남겨둔다.
- **서명 일정**: SignPath는 "이미 릴리스됨"을 요건으로 한다. 그래서 `v0.0.x` 프리뷰는 서명 없이 내고, `v0.1.0`부터 서명된 엔진을 목표로 한다. Smart App Control 강제 모드에서는 서명되지 않은 엔진이 차단되며 우회 방법이 없다. 이 경우 Ollama/LM Studio 연동(loopback)을 대체 경로로 안내한다.
- **배포 방식**: Windows x64 PyPI 설치에서는 엔진 wheel을 기본 의존성(환경 마커)으로 둔다. 기본 백엔드가 설치 직후 바로 동작하게 하기 위해서다.
- **실행 사양**: `-c 4096`, `-t 물리코어/2`, `--mmproj`는 쓰지 않는다. 프로세스는 BELOW_NORMAL 우선순위와 EcoQoS로 띄우고, API 키는 환경변수로 넘기며 provider 키는 환경에서 제거한다.
