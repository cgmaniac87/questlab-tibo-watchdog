# 🚨 QuestLAB Tibo 경보 워치독

OpenAI Codex 총괄 **Tibo (`@thsottiaux`)** 의 사용량 리셋 확정·예고·Banked 리셋 지급을 24시간 클라우드에서 감시해 Discord `#🚨ㆍtibo-경보` 채널로 자동 전송하는 초경량 워치독입니다.

- **외부 패키지 0개** (Python 3.12 표준 라이브러리만 사용, 실행 시간 약 3~5초)
- **API 키 불필요** (`codex-reset.com` 무료 공용 JSON API 사용 · CC BY 4.0)
- **무료 운영**: **Public 레포**로 올리면 GitHub Actions 완전 무제한 무료 (`DISCORD_WEBHOOK_URL`은 GitHub Secrets에 암호화 보관되므로 외부 노출 없음)

---

## 3분 배포 방법

1. **GitHub에 새 Public 레포 생성** (예: `questlab-tibo-watchdog`)
2. 이 폴더의 파일 전체(`.github/workflows/tibo-watchdog.yml`, `watchdog.py`, `state.json`, `README.md`)를 업로드/푸시합니다.
3. Discord `#🚨ㆍtibo-경보` 채널 → **채널 편집 → 연동 → 웹후크 → 새 웹후크** → **웹후크 URL 복사**
4. GitHub 레포 → **Settings → Secrets and variables → Actions → New repository secret**
   - Name: `DISCORD_WEBHOOK_URL`
   - Secret: 방금 복사한 웹후크 URL 붙여넣기
5. GitHub 레포 → **Actions** 탭 → **QuestLAB Tibo Watchdog** → **Run workflow** 클릭!
   - 최초 1회 실행 시 과거 90여 건을 도배하지 않고 기준선(`state.json`)을 기록한 뒤, Discord에 **"✅ QuestLAB Tibo 경보 워치독 가동 시작!"** 확인 카드를 띄웁니다.
   - 이후 매 10분마다 자동 감시하며, 새 리셋 확정/예고/Banked 리셋이 뜨는 즉시 경보를 보냅니다.

---

## 선택 옵션 (`.github/workflows/tibo-watchdog.yml`)

- `DISCORD_MENTION`: 기본값 `@everyone` (특정 역할만 멘션하려면 `'<@&역할ID>'`, 멘션 끄려면 `''`)
- `MENTION_ON_SIGNAL`: 기본값 `'true'` (Tibo가 "내일 리셋 예정" 같은 예고를 띄웠을 때도 알림을 울려 남은 한도를 소진할 타이밍을 알려줌)
- Private 레포로 쓰고 싶다면 `cron: '*/10 * * * *'`를 `cron: '*/30 * * * *'`로 변경하세요 (월 ~1,440분으로 GitHub Free 2,000분 이내 유지).
