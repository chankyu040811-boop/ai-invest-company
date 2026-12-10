# 🏢 AI 투자 컴퍼니

Claude 여러 명이 미국 자산운용사처럼 조직을 이뤄, 평일 밤 10시부터 미국장 마감까지(한국시간)
대표(나)와 함께 미국 주식에 투자하는 프로그램이에요. 텔레그램으로 실시간 대화해요.

> ⚠️ AI 의견은 확률적 판단이지 수익 보장이 아니에요. 실계좌 자동매매는 충분히 검증한 뒤에 켜세요.

## 조직도

| 부서 | 구성원 | 역할 |
|---|---|---|
| 투자위원회 | CIO (Opus 5.5) | 의장. 최종 결론 |
| | 버핏, 그레이엄, 린치, 피셔, 달리오, 드러켄밀러, 오닐 위원 | 각자의 투자 철학으로 의견 |
| 리서치본부 | 리서치본부장 (웹 검색) | 뉴스, 경제 일정, 실적, 신규 후보 |
| | 퀀트 애널리스트 (코드, 무료) | 이동평균, RSI, 52주 고점, PER/PEG, 모멘텀 스크리닝 |
| 리스크관리본부 | CRO | 반론, 손절가, 비중 |
| 트레이딩데스크 | 트레이더 | 가격·수량·타이밍이 담긴 주문 |
| 대표 | 나 | 최종 결정 |

## 하루 일과 (평일)

- **22:00** 출근 → 개장 전 정기 회의 (리서치 → 퀀트 → 위원 7명 → CRO → CIO → 트레이더)
- **개장 15분 후** 주문 처리 (모드에 따라 추천 / 가상 주문 / 증권사 주문 / 승인 버튼)
- **장중 5분마다** 가격 감시 (AI 비용 없음): 손절가, 목표가, 매수 구간, ±5% 급등락, 추적 손절
- **언제든** 텔레그램으로 질문하면 CIO가 긴급 회의로 답변
- **03:50** 야간조 교대 (GitHub 한 번 실행은 최대 6시간이라 두 번에 나눠 근무)
- **장 마감 20분 전** 마감 회의 (겨울 05:40, 여름 04:40), 마감 후 퇴근 (일일 성과 기록)
- 새벽 2시~아침 9시 알림은 무음으로 와요

## 거래 모드 (`config.yaml` → `trading.mode`)

| 모드 | 설명 | 필요한 것 |
|---|---|---|
| `manual` | AI는 추천만, 내가 직접 주문하고 `/buy`, `/sell` 로 기록 | 없음 |
| `sim` (기본) | 가상 500달러로 AI가 스스로 매매. 실력 검증용 | 없음 |
| `kis_paper` | 한국투자증권 **모의투자** 계좌로 자동 주문 | KIS 모의투자 키 |
| `kis_approve` | 실계좌. 주문마다 텔레그램 ✅/❌ 버튼으로 승인 | KIS 실전 키 |
| `kis_auto` | 실계좌. 안전장치 안에서 완전 자동 | KIS 실전 키 |

추천 순서: `sim` 2~4주 → `kis_paper` 2~4주 → `kis_approve` → (성과가 S&P500보다 나을 때만) `kis_auto`.
`/perf` 로 누적 성과와 S&P500을 비교해 보고 결정하세요.

**안전장치** (`config.yaml` 에서 조정): 1회 주문 $200 한도, 하루 6건, 한 종목 35%, 하루 -5%면 신규 매수 중단,
현재가와 3% 넘게 다른 지정가 거절, 지정가 주문만, 손절가 자동 매도, 추적 손절, `/halt` 즉시 정지.
증권사 API는 소수점 주문이 안 돼서 `kis_*` 모드에서는 정수 주만 주문해요.

---

## 설치 가이드 (약 20분)

### 1. Anthropic API 키
1. https://console.anthropic.com 가입
2. **Billing** 에서 크레딧 10달러 충전, **Limits** 에서 월 한도 25달러 정도로 설정
3. **API Keys** → Create Key → 복사해 두기 (`sk-ant-...`)

### 2. 텔레그램 봇
1. 텔레그램에서 **@BotFather** → `/newbot` → 이름 입력 → **토큰** 복사
2. 만든 봇과 대화방을 열고 아무 말이나 보내기
3. 브라우저에서 `https://api.telegram.org/bot<토큰>/getUpdates` 열기 → `"chat":{"id":123456789` 의 숫자가 **채팅 ID**

### 3. GitHub 저장소
1. github.com 에서 **New repository** → 이름 `ai-invest-company`, **Public** 으로 생성
2. 이 폴더의 파일을 모두 올리기 (Add file → Upload files, `.github` 폴더 포함)
3. 저장소 **Settings → Secrets and variables → Actions → New repository secret** 에 아래 등록

| 이름 | 값 |
|---|---|
| `ANTHROPIC_API_KEY` | 1번의 API 키 |
| `TELEGRAM_BOT_TOKEN` | 2번의 봇 토큰 |
| `TELEGRAM_CHAT_ID` | 2번의 채팅 ID |
| `PORTFOLIO_KEY` | 아무 긴 비밀번호 (장부 암호화용, 잃어버리면 장부 초기화) |

4. **Settings → Actions → General → Workflow permissions** 에서 **Read and write permissions** 선택 후 저장

### 4. 테스트
**Actions** 탭 → "AI 투자 컴퍼니 근무" → **Run workflow** → task 를 `hello` 로 실행 → 텔레그램에 인사가 오면 성공.
`meeting` 으로 실행하면 회의 한 번을 바로 볼 수 있어요. 그 뒤로는 평일 밤 10시에 자동으로 출근해요.

### 5. (나중에) 한국투자증권 자동매매
1. 한국투자증권 계좌 개설 + 해외주식 거래 신청
2. https://apiportal.koreainvestment.com 에서 KIS Developers 신청 → **모의투자** 계좌 신청 후 앱키/시크릿 발급
3. Secrets 에 `KIS_APP_KEY`, `KIS_APP_SECRET`, `KIS_ACCOUNT` (예: `12345678-01`) 등록
4. `config.yaml` 의 `trading.mode` 를 `kis_paper` 로 변경
5. 실전으로 갈 때는 **실전투자용** 앱키로 바꾸고 `kis_approve` 부터 시작

## 비용
- Claude API: 정기 회의 1회 약 $0.5~0.8, 질문 1회 약 $0.1~0.2, 마감 회의 약 $0.1 → 월 약 1.5~2.5만 원
- GitHub Actions: 공개 저장소는 무료
- 더 줄이려면 `config.yaml` 의 `committee` 를 `claude-haiku-5-5` 로

## 텔레그램 명령어
`/help` 전체 목록 · `/meeting [종목]` 위원회 회의 · `/portfolio` 장부 · `/perf` 성과 · `/orders` 대기 주문 ·
`/watch` `/unwatch` 관심 종목 · `/stop` `/target` 손절·목표가 · `/deposit` 입금 · `/halt` `/resume` 정지·재개 · `/bye` 퇴근
