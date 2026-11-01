# ADR-0006: BYOK는 httpx 직접 어댑터 + 기본 마스킹

- 상태: 승인 (마스킹 기본값은 2026-11-01 사용자 결정), 어댑터 방식은 제안
- 관련: DESIGN §8.4, §8.7

## 맥락

- LiteLLM은 코어 의존성만 23개(boto3, tokenizers 등)이고, 2026-03에 PyPI 공급망 침해(자격증명 탈취 코드)가 있었다. any-llm은 공식 SDK들을 감싸는 구조라서 SDK보다 가벼워질 수 없다.
- 우리가 필요한 것은 provider마다 비스트리밍 엔드포인트 하나뿐이다(OpenAI 호환 `/chat/completions`, Anthropic `/v1/messages`).
- Anthropic의 OpenAI 호환 계층은 프로덕션 용도가 아니라고 명시돼 있다. 또 thinking 비활성과 샘플링 파라미터 제어가 불가능하다.
- 파일 경로에는 사용자명, 회사명, 프로젝트명 같은 개인정보가 들어 있다.

## 결정

- 자체 `LLMBackend` 프로토콜 아래에 어댑터 세 종류를 둔다.
  - LlamaServer: 로컬 엔진
  - OpenAI 호환: provider별 quirks 프로필로 OpenAI, Gemini, Ollama, LM Studio를 처리
  - Anthropic 네이티브
  - 모두 httpx로 구현한다. 공식 SDK는 의존성에 넣지 않는다.
- 출력 스키마는 모든 provider가 지원하는 공통 부분집합만 쓴다. 폴백 단계(json_schema → json_object → 프롬프트 지시)를 두고, 응답은 항상 pydantic으로 검증한다.
- 클라우드 백엔드로 보낼 때는 **마스킹이 기본**이다(`balanced`). 사용자명, 조직명, 이메일 치환에 더해, 설치마다 다른 비밀키로 만든 HMAC 토큰을 쓴다. 유지 목록과 형태 토큰을 적용하고, 요청 안에서만 쓰는 id로 역매핑한다.
- `--show-payload`로 전송 내용을 미리 볼 수 있고, 첫 호출 전에 동의를 받는다. 비용을 추정해 보여주고 `--max-cost`로 상한을 건다.
- 모델 ID와 가격표는 데이터 파일로 관리한다(`last_verified` 포함, 사용자가 덮어쓸 수 있음).

## 결과

- (+) 의존성이 최소화되고 exe가 가벼워지며, API 키를 보관하는 도구로서 공급망 위험이 줄어든다.
- (−) provider API가 바뀌면 직접 대응해야 한다. 각 어댑터는 150–300줄 정도로 예상한다.
- (−) 마스킹은 재식별 위험을 0으로 만들지 못한다. 문서에 정직하게 명시한다.
