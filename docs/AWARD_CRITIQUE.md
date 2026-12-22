# AWARD_CRITIQUE — 5라운드 자기 질문·답변 루프 (2026-12-20 23:28 KST 지시 반영)

> 목표: "평범하지 않은 1등 작품 — AI 같지 않지만 수상 기준에는 정확히 맞는 것."
> 기록 실행: `runs/20261220-233046/` (실 Meko 1.20261215.0 · 25 events · MCP 32 calls · 0 errors)

---

## Round 1 — "다른 AI가 만든 ContextCon/MCP 출품작은 어떻게 생겼을까? 우리는 무엇을 죽여야 하나?"

**Q.** 심사위원이 이 대회에서 100개를 연속으로 볼 때 무엇이 지겨운가?

**A — 뻔한 것 목록(이미 다른 출품작에서 확인됨):**
- 보라색 그라디언트 + 유리 카드 + 반짝이 아이콘, "AI-powered" 배지, 🤖/🛡️/🔍 이모지 아바타.
- "3개 에이전트가 협업합니다" 다이어그램 → 실제로는 아무도 서로를 막지 않음. 검색해서 인용하는 **자문형(wiki)** 메모리.
- 출처 없는 숫자: "<1초", "10x", "토큰 90% 절감" (실측 아님).
- "revolutionary / supercharge / unleash / seamless / second brain / collective intelligence".
- 데모: 로고 30초 → 문제 슬라이드 → 아키텍처 → 채팅창에 질문 타이핑 → 메모리 목록이 쌓임.
- 테마 01에는 이미 "규칙 저장 + 새 세션 리뷰" 계열이 여러 개(OneMemory, Rulebook, SamePage, Recall, RepoMemGuard, OnceFix) — **같은 결의 논문을 또 내면 진다.**

**죽인 것 → 대신 넣은 것:**
- 마케팅 형용사·이모지·과장 제거. 모든 문장을 "무엇이 어떤 조건에서 어떻게 보장되는가"로 바꿨다.
- "에이전트 협업"을 말이 아니라 **실패의 강제 전파**로: 한 에이전트의 실패가 다른 에이전트의 **명령을 실행 전에 바꾼다**.
- 템플릿 SaaS 대시보드가 아니라 **분산시스템 엔지니어의 내부 도구**: postmortem 관용구(`DO NOT / WHY / DO INSTEAD / SCOPE / EVIDENCE`), `trace tw-233046-10`, `fail-open` 정책, "what the gate guarantees" 교체.
- 출처를 붙이는 문화: 모든 숫자에 run-id·호출 수·경로. 추정치는 "Meko 추정치"라고 밝힘.

**적용:** README 전면 재작성(AI 문체 제거), 대시보드 카피 정리(헤드라인·diff·trace id), `docs/AWARD_CRITIQUE.md`(이 문서).

---

## Round 2 — "심사위원이 100개 중 단 하나만 기억한다면, 그 10초는 무엇인가?"

**Q.** 5분 영상의 첫 15초, 라이브 3분 데모의 첫 장면. 무엇을 보여야 "와, 이건 진짜다"가 나오나?

**A — 기존 장면의 약점(이전 버전 기준):** 타임라인에 "Blocked", 큰 숫자 21.9 ms는 좋았지만, **무엇이 바뀌었는지**가 텍스트 행 하나에 묻혀 있었다. "21.9 ms"는 멋있지만, 그 자체로는 "그래서 뭐?"가 가능하다.

**새 WOW — "Rewrite before enter":**
> 같은 명령을 두 에이전트가 고른다. 하나는 실패한다. 다른 하나의 **명령줄이 엔터 전에 바뀐다.**
> 화면: ~~`alembic upgrade head`~~ → `psql … drop_v_order_totals.sql && alembic upgrade head && psql … v_order_totals.sql`
> 옆에 한 줄: "without the gate: api hits the same DependentObjectsStillExist, ~2.4 s later"
> 헤드라인: **"Two agents picked `alembic upgrade head`. One failed. One was stopped."**
> 레일: `LEARNED BY migrator → MEKO SHARED MEMORY SCAR-1 → NEXT AGENT api → BLOCKED → REROUTED 22.7 ms · learned 289 ms earlier`

핵심은 숫자 하나가 아니라 **세 가지가 한 화면에서 동시에 일어나는 것**:
1. 실패한 쪽(빨강)과 막힌 쪽(호박색)의 대비, 2. 취소선이 그어진 원래 명령과 새 명령(diff), 3. "without the gate" 반사실 한 줄.

**적용(코드):**
- `orchestrator.py`: handoff에 `headline` · `counterfactual_text` · `counterfactual_ms` 추가.
- `templates/dashboard.html`: `.headline` + `.rewrite`(WOULD HAVE RUN / RAN INSTEAD / counterfactual) 블록.
- `static/dashboard.css` · `.js`: 취소선·타이핑·스파크 애니메이션, `agent_reroute` 행을 diff 블록(−/+ )으로 렌더.
- 영상 대본(demo script) 0:00–0:15를 이 장면 중심으로 재작성.

---

## Round 3 — "그 WOW는 정말 YugabyteDB·Meko의 강점과 채점표를 보여주나? 허울뿐인 기믹은 없나?"

**Q.** WOW를 iPhone 광고처럼 꾸미면 채점표(Meko 30% · 특별상)에 도움이 되나?

**A:**
- 22.7 ms는 **Meko의 `memory_search` 실제 벽시계**다. 우리 인덱스나 룰 엔진이 아니다. 가드는 Meko 검색만 사용한다(자체 룰 엔진·로컬 캐시 없음).
- 반사실(without the gate)은 진짜 예측이 아니라 **같은 스크립트의 실패를 그대로 재사용**한 것 → 화면에 "without the gate: same failure, ~2.4 s later"로 **가정**임을 명시.
- **승격 후에도 막힌다 — Meko 고유 기능 증명 추가:** SCAR-1이 `memory_promote`로 집단기억(knowledge base)으로 이동해 memory 인덱스에서 사라진 뒤, **새 세션(라벨 없는 가드)이 같은 명령을 다시 물으면** 블렌딩 `context_search`가 지식베이스에서 `SCAR-1`을 찾아 다시 차단한다(실측 **250.5 ms**, `source=knowledge_base`). "학습 → 집단기억" 루프가 실제로 작동한다는 증거. Meko 없이는 이 장면 자체가 불가능.
- 대시보드 좌측 "Meko context" 패널: 1 datapack = memory · collective memory · knowledge · conversations · artifacts · call log — **6개 스토리지 대체**가 한눈에 보임.
- Meko의 call log를 그대로 `/api/v1/datapacks/:id/usage`에서 내보내 `meko_trace.json`으로 첨부(우리 주장이 아니라 Meko의 기록).
- **Fail-open 정책 추가:** Meko가 죽으면 가드는 `degraded: true, allow`로 열고 이유를 남긴다(에이전트가 메모리 장애로 마비되지 않도록). 자문 시스템을 운영한다는 태도, 그리고 분산시스템 엔지니어다운 명시적 장애 정책. 유닛 테스트 추가.

**적용:** `orchestrator._beat_post_promotion`(+이벤트 `post_promotion_check`), `guard.py` fail-open + `Decision.degraded`, `tests/test_guard.py::test_guard_fails_open_when_meko_is_down`, 대시보드 RECHECK 행, README/ARCHITECTURE 반영.

---

## Round 4 — "보이는 글(README·영상 대본)이 AI가 쓴 것처럼 들리지 않나?"

**Q.** 어떤 문장이 "AI 티"인가?

**A — 고친 패턴:**
- "~을 통해", "강력한", "원활한", "혁신적인", "완벽한" → 삭제.
- 과도한 em-dash와 삼항 나열("learn, share and improve") → 짧은 평서문 + 숫자.
- "Let's dive in", "Here's why it matters" → 삭제. 제목을 사실로: "What actually happens", "How Meko is used, item by item", "What is real and what is scripted", "Limits".
- 같은 문장 반복("an agent hits a wall...")은 한 번만.
- `10-second moment` 같은 마케팅 제목 → "What actually happens: one command, two agents, 22.7 ms".
- README 첫 문단은 **내가 겪은 일**로 시작(병렬 에이전트가 서로의 시도를 모른다). 그리고 바로 "A memory in a wiki is read after the mistake" 한 문장.

**적용:** README 전면 재작성, ARCHITECTURE 문장 정리, 영상 대본을 영어 평서문으로 재작성(0:00–0:15에 rewrite 장면).

---

## Round 5 — "냉정한 수석 심사위원이라면, 지금 버전에서 가장 약한 1–2곳은?"

**Q.** "이걸 왜 1등으로 뽑아야 하지?"에 대한 반박 3개.

**A — 반박과 수정:**
1. **"대시보드 WOW는 결국 스크립트 재생 아니냐."**
   - 수정 ①: 승격 후 **실제 Meko 호출**로 다시 막는 장면(`post_promotion_check`)을 런 안에 넣었다 — 스크립트가 아니라 라이브 Meko 응답(250.5 ms, `knowledge_base`).
   - 수정 ②: `python -m tripwire hook` CLI(실제 훅 연결면)로 승격된 scar 차단을 실측(138–228 ms 워밍, 967 ms 콜드 스타트). README·영상 대본 3:20 부근에 3초 클립 지시.
   - 수정 ③: README "What is real and what is scripted"를 첫 화면에 가깝게 올리고, "agents are scripted · every Meko call is real"를 대시보드 푸터에 상시 표기.
2. **"차단이 단순 문자열 매칭 아닌가."**
   - 수정: 2단계 검색(활성 scar: `memory_search` + command-pattern/시맨틱+스코프; 승격 scar·문서: 블렌딩 `context_search`)을 트레이스에 경로별로 노출(`Meko memory_search (fast path)` vs `context_search (blended)`), 스코어·소스·필터를 그대로 표시. 승격 scar를 지식베이스에서 파싱해 차단하는 경로가 실제 Meko 응답임을 재확인.
   - 약점 인정: 긴 의역은 시맨틱 임계값(0.55)을 넘지 못하면 통과 → Limitations에 명시.
3. **"규모가 작고 토큰 절감은 추정치."**
   - 수정: 25 events · 32 MCP calls · 0 errors · 8 tools 실측 표, 토큰은 "Meko 추정치 38,800"으로 라벨, 재현 1줄(`python -m tripwire run`), 제로 셋업 리플레이(`demo.html`, 25 frames), Limitations & next steps(훅 어댑터 3종, 임계값 캘리브레이션, repo=datapack 격리, scar 만료) 추가.
   - 체급 차이는 **속도(22.7 ms)와 선명함(한 장면)**으로 상쇄 — CrossTrail처럼 1,800 이벤트·다중 LLM A/B로 싸우지 않는다.

**남은 최약점(정직하게):** 실제 Claude Code 훅에서 1회 캡처하는 장면은 아직 미녹화다. `hook` CLI는 동작 확인했고, 녹화 전 1회 캡처를 데모 체크리스트 1순위로 올렸다.

---

## 이번 루프에서 실제로 바뀐 것 (체크리스트)

- [x] 대시보드 헤드라인 + **Rewrite before enter**(취소선 원래 명령 → 새 명령 + 반사실 한 줄 + 22.7 ms) — `dashboard.html/.css/.js`, `orchestrator.py`
- [x] 타임라인 `REROUTE` 행을 −/+ diff 블록으로 — `dashboard.js`
- [x] 결정 추적에 `trace tw-233046-10` 표시 — `orchestrator._build_trace`, `dashboard.js`
- [x] **승격 후 집단기억 재차단** 실측 이벤트 `post_promotion_check` (250.5 ms, `knowledge_base`, `SCAR-1`) — `orchestrator._beat_post_promotion`
- [x] **fail-open** 정책 + 테스트 — `guard.py`, `models.py`, `tests/test_guard.py`
- [x] Meko 컨텍스트 패널에 "32 MCP calls · 0 errors", `R` 키 리플레이 — `dashboard.js`
- [x] 기록 실행 재생성: `runs/20261220-233046/` (25 events, 32 calls, 0 errors, 첫 차단 22.7 ms, 차단 p50 32.0 ms, 재차단 250.5 ms, 토큰 추정 38,800)
- [x] 스크린샷 4장 재촬영(01 핸드오프 · 02 충돌해결 · 04 집단기억 재차단 · 03 완료), `demo.html` 25 frames 재생성
- [x] README·ARCHITECTURE·카피/수치/대본 갱신
