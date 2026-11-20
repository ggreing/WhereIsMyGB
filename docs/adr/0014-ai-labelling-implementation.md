# ADR-0014: AI 세부 분류의 구현 방식 (phase 3 slice A)

- 상태: **승인** (2026-11-20 사용자 결정: 업스트림 엔진 번들, 공식 Anthropic SDK, Credential Manager, AI 기본 꺼짐, 동의 후 모델 다운로드, 100 MB 기준)
- 보완: ADR-0002(서명된 직접 빌드는 v0.1.0의 목표로 유지), ADR-0006(어댑터 방식 중 "httpx 직접 호출·SDK 미사용"은 제안 단계였다)
- 관련: ADR-0001, ADR-0003, ADR-0011, DESIGN §5.4, §8, §9.1, `PRODUCT.md`

## 맥락

- `PRODUCT.md`(2026-11-11 결정): 규칙이 설명하지 못하는 **100 MB 이상** 항목만 AI가 검사해 "AI 추정"으로 세부 분류를 붙인다. AI는 분류 이름과 설명만 붙이고 등급·선택 가능 여부·기본 선택은 바꾸지 못한다(ADR-0001).
- ADR-0002는 llama.cpp를 우리 CI에서 직접 빌드·서명하기로 했다. 그러나 SignPath 서명은 "이미 릴리스됨"이 요건이라 `v0.0.x` 프리뷰는 어차피 서명 없이 나간다. 프리뷰를 위해 CI 빌드 파이프라인을 먼저 만드는 것은 부담이 크다.
- ADR-0006의 "httpx로 직접 호출, 공식 SDK 미사용"은 상태가 **제안**이었다. Claude API는 2026-11 현재 모델별 요청 규칙이 자주 바뀐다(Claude Opus 5.5는 `thinking: disabled`·`budget_tokens`가 400, 샘플링 파라미터 400, 서버 측 거절 폴백 베타, `usage.iterations` 과금). 이를 직접 따라가는 것보다 공식 SDK의 타입과 재시도를 쓰는 편이 안전하다.
- 코어(규칙·스캔·정리)는 pydantic이나 HTTP 라이브러리 없이 동작해야 한다.

## 결정

**로컬 엔진: 프리뷰는 업스트림 바이너리를 빌드 때 번들한다**
- 업스트림 llama.cpp 릴리스 **b12360**(= v1.0.0, 커밋 `2d8a325029`)의 `win-cpu-x64` zip을 sha256 `eae1726047e0eaa707b1302929d196c999b96c2f243b21aea6e93bcebacc4e17`로 고정한다. 설치 프로그램 **빌드 때** 내려받아 검증하고 앱 exe 옆 `engine\` 폴더에 넣는다. **실행 중에는 절대 내려받지 않는다.**
- 서명되지 않은 프리뷰용이다. 서명된 `v0.1.0`부터는 ADR-0002대로 우리 CI 빌드·서명 엔진을 목표로 한다.
- 개발 실행은 `WHEREISMYGB_ENGINE_DIR`로 엔진 폴더를 지정한다.
- 실행 사양(`llm/engine.py`): `-m <모델> --host 127.0.0.1 --port <무작위 빈 포트> -c 4096 -np 1 -t max(1, 물리코어/2) --reasoning off --no-webui`. 실행할 때마다 새로 만든 API 키를 환경 변수 `LLAMA_API_KEY`로 넘긴다. b12360 README에서 `--api-key`의 환경 변수가 `LLAMA_API_KEY`이고, Qwen의 thinking을 끄는 서버 옵션이 `-rea, --reasoning [on|off|auto]`임을 확인했다. 요청마다 `chat_template_kwargs: {"enable_thinking": false}`도 보낸다. 엔진 환경에서 provider 키 변수와 `LLAMA_ARG_*`를 지운다. 콘솔 창 없음, BELOW_NORMAL, EcoQoS(가능하면), `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE` Job Object로 앱과 수명을 묶는다. `/health`가 200이 될 때까지 기다리고, 유휴 시간이 지나면 끈다.
- 시작 실패는 `missing_engine`, `missing_model`, `blocked`(Smart App Control·정책·백신), `start_failed`, `health_timeout` 다섯 코드로 진단해 안내하고, 앱은 규칙만으로 계속 동작한다.

**클라우드: Claude는 공식 SDK, OpenAI 호환은 표준 라이브러리**
- Claude는 공식 `anthropic` Python SDK(`anthropic==2.6.0`)를 쓴다. 새 선택 extra `cloud`로만 설치되고 `llm/anthropic_backend.py`가 **지연 import**한다. extra가 없으면 `sdk_missing`으로 안내하고 나머지 기능은 그대로다. SDK가 가져오는 pydantic·httpx2는 이 extra에만 든다.
- 요청 모양(claude-api 문서 기준): `client.beta.messages.create`, `output_config={"effort": "low", "format": {"type": "json_schema", ...}}`. `thinking`·`budget_tokens`·샘플링 파라미터·assistant prefill은 보내지 않는다. `messages.parse`는 pydantic 모델이 필요해 원시 스키마 형식을 쓴다. 서버 측 거절 폴백 `betas=["server-side-fallback-2026-07-01"]`, `fallbacks="default"`를 기본으로 켠다. 문서에 structured output과 충돌한다는 내용은 없어 함께 보낸다. 서버 측 폴백이 없는 Claude Haiku 5.5에는 보내지 않는다. `stop_reason == "refusal"`이면 그 항목들은 `unknown`이다. SDK의 타입별 예외를 구체적인 것부터 잡는다.
- 기본 모델은 `claude-opus-5-5`, 설정에서 `claude-sonnet-5-5`, `claude-haiku-5-5`를 고를 수 있다. 가격표는 데이터 파일 `llm/data/cloud_models.json`(입력/출력 $/MTok: opus-5-5 4/20, sonnet-5-5 2/10, haiku-5-5 0.10/0.50, `last_verified` 2026-11-20)이고, 사용자가 데이터 폴더의 같은 이름 파일로 덮어쓸 수 있다.
- OpenAI 호환 엔드포인트(번들 엔진, OpenAI, Ollama, LM Studio, Gemini의 OpenAI 호환 엔드포인트)는 `http.client`로 직접 호출한다. 출력 형식 사다리는 `json_schema` → `json_object` → 프롬프트 지시이며, 스키마 관련 400에서만 한 단계 내려간다.
- 원격 비용 가드: 실행 전 추정, 응답 `usage`로 실제 누적, 기본 상한 $1.00. 다음 요청의 최악 비용이 상한을 넘기면 보내기 전에 멈춘다. 가격을 모르는 모델은 사용자가 상한을 직접 정했을 때만 쓰며, 그때는 표의 가장 비싼 가격으로 계산한다.

**키, 동의, 기본값**
- API 키는 **Windows 자격 증명 관리자**(pywin32 `win32cred`, 대상 이름 `WhereIsMyGB/<provider>`)에만 둔다. 파일·로그·DB·예외 메시지에는 남기지 않는다. 환경 변수(`ANTHROPIC_API_KEY` 등)는 읽지 않는다. 사용자가 이 앱에 넣지 않은 키로 요청이 나가는 일을 막으려는 것이다.
- AI 기능은 **기본 꺼짐**이다. 로컬 모델(Qwen3.5-2B, RAM 8 GB 미만이면 0.8B)은 사용자가 동의한 뒤에만 내려받는다(빈 공간 확인, Range 재개, sha256·크기·GGUF 헤더 검증).
- 번들 엔진이 아닌 엔드포인트로는 (provider, host, 개인정보 수준)별 동의 기록이 있어야 보낸다. 동의 화면은 `preview_payload()`로 실제로 보낼 내용을 그대로 보여 준다.
- 대상: 공간 보기 항목 중 규칙이 설명하지 못하는 것(`subcategory_source == "none"`)으로 **100 MiB 이상**이며 보호·구조·위험 항목이 아닌 것. 크기순으로 로컬 20개, 클라우드 200개까지이고, 나머지는 건너뛴 개수로 보고한다.
- 표시: "AI 추정 · <분류 이름>"(영어 "AI guess · <label>"). 등급은 규칙이 정한 그대로다. 설명은 분류별 ko/en 템플릿에 모델의 짧은 이유(80자 이하, 정리한 글)를 덧붙인다. 모델의 자유 텍스트는 확인·이동 대화 상자에 쓰지 않는다.

## 결과

- (+) 프리뷰에서 엔진 CI 빌드 없이 로컬 AI를 시험할 수 있다. 실행 중 다운로드가 없으므로 공급망 위험은 빌드 때 sha256 확인 한 번으로 줄어든다.
- (+) Claude 요청 규칙 변화(사고 설정, 폴백, 과금 필드)를 SDK 업데이트로 따라간다. 코어와 기본 설치는 SDK 없이 그대로 가볍다.
- (+) 키가 디스크 파일에 남지 않는다.
- (−) 서명되지 않은 업스트림 엔진은 Smart App Control 강제 모드에서 막힌다. 그 경우 `blocked`로 안내하고 Ollama·LM Studio를 대안으로 권한다(ADR-0002와 같다).
- (−) `cloud` extra는 의존성 15개(pydantic, httpx2 등)를 더한다. 설치 프로그램에 넣을 때는 THIRD_PARTY_NOTICES와 PyInstaller 설정을 함께 갱신해야 한다(slice A에서는 넣지 않았고, slice B에서 창에만 넣으며 함께 갱신했다: DESIGN §10.5 〔AI GUI 결정〕).
- (−) 업스트림 엔진 버전과 SDK 버전을 직접 올려야 한다. 둘 다 정확한 버전과 해시로 고정한다.
