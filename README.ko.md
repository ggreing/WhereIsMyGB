[English](README.md) | **한국어** | [日本語](README.ja.md)

# Storage Advisor (가칭)

> **상태: pre-alpha, 설계 단계.** 아직 아무것도 정리하지 않는다. CLI에는 `--version`과
> 자리표시자 `doctor` 명령만 있다. 실제 데이터에 사용하지 말 것.

Storage Advisor는 Windows 우선 오픈소스 CLI 도구다. 로컬 디스크를 스캔해서 "무엇이 큰가"를 넘어
"**이걸 지워도 되는가, 왜 그런가**"를 설명한다.

## 앞으로 할 일

- **판정은 결정론적 규칙이 맡는다.** 구조 보호, 보호 목록(시스템 파일, 자격 증명, 공동인증서,
  가상 디스크, 메일 저장소), 선언형 YAML 규칙으로 각 항목을 `safe`, `likely safe`, `review`,
  `protected`로 분류한다. 항상 가장 엄격한 판정이 이긴다.
- **AI는 조언만 한다.** 로컬 초소형 모델(llama.cpp)이 규칙으로 분류되지 않은 큰 폴더를 요약하고
  정체를 설명한다. 정렬과 설명만 할 수 있고, 어떤 항목도 선택 가능하게 만들거나 위험도를 바꿀 수 없다.
- **개발·ML 잔여물을 안다.** `node_modules`, `.venv`, 빌드 산출물, 패키지 캐시, Hugging Face·Ollama
  모델(모델별), Docker/WSL 디스크, 국내 앱(카카오톡, 웨일, NPKI 보호).
- **정확한 용량.** 하드링크, 클라우드 placeholder, 휴지통 한도를 반영해 실제로 확보되는 용량을 계산한다.
- **실행 계획.** 휴지통으로 처리할 수 없는 항목(`docker system prune`, `ollama rm` 등)은 사용자가
  직접 실행할 명령을 텍스트로 안내한다.

## 안전 약속

- **휴지통 전용.** 사용자 파일에 대한 유일한 파괴적 행동은 *사용자가 명시적으로 선택한* 항목을
  휴지통으로 옮기는 것이다. 휴지통 이동이 보장되지 않는 위치(네트워크 드라이브, FAT/exFAT,
  `NukeOnDelete`, 용량 초과, 긴 경로, 관리자 권한 실행)에서는 거부한다. 휴지통을 비우거나
  영구 삭제하지 않는다.
- **기본 상태에서는 아무것도 PC 밖으로 나가지 않는다.** 텔레메트리, 자동 업데이트, 원격 규칙이 없다.
  기본 AI는 로컬에서 동작한다. 클라우드 AI(BYOK)는 옵트인이며, 전송 전에 경로를 마스킹한다.
- **권한을 스스로 올리지 않는다.** 관리자 권한을 요구하지 않으며, 관리자 권한으로 실행되면
  정리를 거부한다.
- OneDrive 등 동기화 폴더는 삭제가 모든 기기로 동기화되므로 추가 경고를 표시한다.

## 설계

- [설계 문서](docs/DESIGN.md)
- [아키텍처 결정 기록(ADR)](docs/adr/README.md)

## 개발 빠른 시작

요구 사항: Python 3.12 이상, [uv](https://docs.astral.sh/uv/).

```console
py -3.13 -m uv sync          # Windows. 그 외: uv sync
uv run pytest
uv run stadv --version
uv run stadv doctor
```

린트, 타입 검사, 규칙 리뷰 정책은 [CONTRIBUTING.md](CONTRIBUTING.md)(영문)를 참고한다.

## 라이선스

[MIT](LICENSE) © 2026 ggreing
