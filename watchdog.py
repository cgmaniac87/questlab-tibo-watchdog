#!/usr/bin/env python3
"""QuestLAB Tibo 경보 워치독 (OpenAI Codex 사용량 리셋 자동 알림).

codex-reset.com의 무료 공용 JSON API(/api/forecast, /api/timeline, /api/feed)를
주기적으로 폴링해 새로운 리셋 확정, Banked 리셋 지급, Tibo 공식 예고를 감지하고
Discord Webhook으로 알림을 발송합니다.

외부 패키지 의존성 없음 (Python 3.10+ 표준 라이브러리만 사용).
Data attribution: codex-reset.com (CC BY 4.0)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

API_BASE = "https://codex-reset.com"
USER_AGENT = "QuestLAB-TiboWatchdog/1.0 (+https://github.com/questlab)"
KST = timezone(timedelta(hours=9))

# Discord Embed 색상 (QuestLAB 테마)
COLOR_CONFIRMED_RESET = 0xEF4444  # 크림슨 레드 (긴급 확정 경보)
COLOR_BANKED_GRANT = 0xF59E0B     # 퀘스트 골드 (Banked / 크레딧 지급)
COLOR_SIGNAL_WATCH = 0x38BDF8     # 일렉트릭 시안 (Tibo 예고 / 임박 시그널)
COLOR_BOOTSTRAP = 0x2DD4BF        # 에메랄드 틸 (최초 가동 알림)

MAX_SEEN_IDS = 300


def fetch_json(path: str, timeout: int = 20) -> dict[str, Any]:
    url = f"{API_BASE}{path}"
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/json",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def parse_iso_utc(ts: str | None) -> datetime | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except ValueError:
        return None


def fmt_kst(ts: str | None) -> str:
    dt = parse_iso_utc(ts)
    if not dt:
        return "시각 정보 없음"
    kst_dt = dt.astimezone(KST)
    return kst_dt.strftime("%Y-%m-%d %H:%M KST")


def load_state(state_path: Path) -> dict[str, Any]:
    if not state_path.exists():
        return {}
    try:
        return json.loads(state_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return {}


def save_state(state_path: Path, state: dict[str, Any]) -> None:
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(
        json.dumps(state, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def is_confirmed_reset(event: dict[str, Any]) -> bool:
    if event.get("group") != "reset":
        return False
    return bool(
        event.get("confirmed")
        or event.get("announcement_state") == "announced"
        or event.get("observation_result") == "reset_observed"
    )


def is_banked_event(event: dict[str, Any]) -> bool:
    return bool(event.get("banked_grant") or event.get("group") == "credits")


def build_footer(forecast: dict[str, Any]) -> dict[str, str]:
    wait_ko = (forecast.get("wait_token") or {}).get("ko")
    pace_ko = (
        ((forecast.get("reset_outlook") or {}).get("pace") or {})
        .get("copy", {})
        .get("ko", {})
        .get("chip")
    )
    parts = ["QuestLAB Tibo 워치독", "Data: codex-reset.com"]
    if pace_ko:
        parts.insert(1, pace_ko)
    elif wait_ko:
        parts.insert(1, wait_ko)
    return {"text": " · ".join(parts)}


BAND_LABELS_KO = {
    "promise": "공식 약속",
    "likely": "유력 예고",
    "confirmed": "확정",
    "tease": "암시/티저",
    "watch": "예의주시",
}


def format_signal_status(forecast: dict[str, Any]) -> tuple[str, str]:
    """공식 예고 강도와 과거 주기 통계치를 혼동 없도록 분리해 포맷합니다."""
    mode = str(forecast.get("mode") or "").lower()
    probs = forecast.get("probabilities") or {}
    sig_score = forecast.get("signal_score") or {}
    score_val = sig_score.get("value") or probs.get("commitment_floor_percent")
    band = str(sig_score.get("band") or forecast.get("signal_tier") or "").lower()
    band_ko = BAND_LABELS_KO.get(band, band or "시그널")

    h24 = probs.get("rounded_24h", "?")
    h48 = probs.get("rounded_48h", "?")

    if mode == "announced" or (isinstance(score_val, (int, float)) and score_val >= 50):
        status_text = (
            f"🔔 **공식 예고 진행 중** (확신도 **{score_val}%** · {band_ko})"
            if score_val is not None
            else f"🔔 **공식 예고 진행 중** ({band_ko})"
        )
        baseline_text = f"24h {h24}% / 48h {h48}% *(과거 주기 통계만 반영 · 위 공식 예고 우선)*"
    else:
        status_text = "평시 감시 중 (진행 중인 공식 예고 없음)"
        baseline_text = f"24h {h24}% / 48h {h48}%"

    return status_text, baseline_text


def build_alert_payload(
    *,
    kind: str,
    title: str,
    description: str,
    url: str | None,
    color: int,
    timestamp_iso: str | None,
    forecast: dict[str, Any],
    mention: str,
    extra_fields: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    status_text, baseline_text = format_signal_status(forecast)
    fields: list[dict[str, Any]] = [
        {
            "name": "🎯 Tibo 공식 예고 상태",
            "value": status_text,
            "inline": False,
        },
        {
            "name": "🕒 발표/관측 시각",
            "value": fmt_kst(timestamp_iso),
            "inline": True,
        },
        {
            "name": "📊 과거 주기 통계 (참고용)",
            "value": baseline_text,
            "inline": True,
        },
    ]
    if extra_fields:
        fields.extend(extra_fields)

    fields.append(
        {
            "name": "✅ 지금 확인할 것",
            "value": "Codex CLI `/usage` 또는 ChatGPT `Settings > Usage & billing`에서 한도 초기화·Banked 리셋 수령 여부를 확인하세요!",
            "inline": False,
        }
    )

    embed: dict[str, Any] = {
        "title": title,
        "description": description[:3500],
        "color": color,
        "fields": fields,
        "footer": build_footer(forecast),
        "timestamp": timestamp_iso or datetime.now(timezone.utc).isoformat(),
    }
    if url:
        embed["url"] = url

    payload: dict[str, Any] = {
        "username": "🚨 Tibo 경보",
        "embeds": [embed],
    }
    if mention:
        payload["content"] = mention
    return payload


def post_discord(webhook_url: str, payload: dict[str, Any], dry_run: bool) -> None:
    if dry_run:
        print("=== [DRY RUN] Discord Payload ===")
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return

    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        webhook_url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            print(f"[OK] Discord webhook responded: HTTP {resp.status}")
    except urllib.error.HTTPError as e:
        err_body = e.read().decode("utf-8", "replace")
        raise RuntimeError(f"Discord webhook HTTP {e.code}: {err_body}") from e


def collect_initial_state(
    forecast: dict[str, Any],
    timeline: dict[str, Any],
    feed: dict[str, Any],
) -> dict[str, Any]:
    events = timeline.get("events") or []
    banked_obs = feed.get("banked_observations") or []

    seen_event_ids = [str(e.get("id")) for e in events if e.get("id")][:MAX_SEEN_IDS]
    confirmed_event_ids = [
        str(e.get("id")) for e in events if e.get("id") and is_confirmed_reset(e)
    ][:MAX_SEEN_IDS]
    seen_banked_obs_ids = [str(b.get("id")) for b in banked_obs if b.get("id")][:MAX_SEEN_IDS]

    return {
        "initialized_at": datetime.now(timezone.utc).isoformat(),
        "last_reset_at": forecast.get("last_reset_at"),
        "last_alert_event_id": forecast.get("alert_event_id"),
        "seen_event_ids": seen_event_ids,
        "confirmed_event_ids": confirmed_event_ids,
        "seen_banked_obs_ids": seen_banked_obs_ids,
    }


def detect_alerts(
    state: dict[str, Any],
    forecast: dict[str, Any],
    timeline: dict[str, Any],
    feed: dict[str, Any],
    mention: str,
    mention_on_signal: bool,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    seen_event_ids = set(state.get("seen_event_ids") or [])
    confirmed_event_ids = set(state.get("confirmed_event_ids") or [])
    seen_banked_obs_ids = set(state.get("seen_banked_obs_ids") or [])
    prev_last_reset_at = state.get("last_reset_at")
    prev_alert_event_id = state.get("last_alert_event_id")

    alerts: list[dict[str, Any]] = []
    notified_tweet_ids: set[str] = set()

    # 오래된 이벤트부터 순서대로 발송하기 위해 최근 20건을 시간순 정렬
    events = list(reversed((timeline.get("events") or [])[:20]))
    for ev in events:
        ev_id = str(ev.get("id") or "")
        if not ev_id:
            continue

        summary = (ev.get("summary") or "내용 없음").strip()
        url = ev.get("url")
        announced_at = ev.get("announced_at")

        # 1) 확정 리셋 (신규 확정 또는 기존 예고 -> 확정 승격)
        if is_confirmed_reset(ev) and ev_id not in confirmed_event_ids:
            alerts.append(
                build_alert_payload(
                    kind="confirmed_reset",
                    title="🚨 TIBO 경보! 코덱스 사용량 리셋 확정!",
                    description=f"**Tibo (`@thsottiaux`) 공지 / 관측:**\n> {summary}",
                    url=url,
                    color=COLOR_CONFIRMED_RESET,
                    timestamp_iso=announced_at,
                    forecast=forecast,
                    mention=mention,
                    extra_fields=[
                        {
                            "name": "🔎 검증 상태",
                            "value": f"`{ev.get('observation_result') or ev.get('announcement_state') or 'confirmed'}`",
                            "inline": True,
                        }
                    ],
                )
            )
            confirmed_event_ids.add(ev_id)
            seen_event_ids.add(ev_id)
            notified_tweet_ids.add(ev_id)
            continue

        # 2) 신규 Banked 리셋 / 보너스 크레딧 이벤트
        if is_banked_event(ev) and ev_id not in seen_event_ids:
            alerts.append(
                build_alert_payload(
                    kind="banked_grant",
                    title="🎟️ TIBO 경보! Banked 리셋 / 크레딧 지급!",
                    description=f"**Tibo (`@thsottiaux`) 공지:**\n> {summary}",
                    url=url,
                    color=COLOR_BANKED_GRANT,
                    timestamp_iso=announced_at,
                    forecast=forecast,
                    mention=mention,
                )
            )
            seen_event_ids.add(ev_id)
            notified_tweet_ids.add(ev_id)
            continue

        # 3) 아직 미확정이지만 새로운 비-답글 리셋 공지 포착
        if (
            ev.get("group") == "reset"
            and not ev.get("is_reply")
            and ev_id not in seen_event_ids
        ):
            alerts.append(
                build_alert_payload(
                    kind="reset_radar",
                    title="⚡ Tibo 리셋 공지 포착! (반영 진행/예정)",
                    description=f"**Tibo (`@thsottiaux`) 원문:**\n> {summary}\n\n💡 *리셋 전 남은 한도를 지금 털어두는 타이밍일 수 있습니다!*",
                    url=url,
                    color=COLOR_SIGNAL_WATCH,
                    timestamp_iso=announced_at,
                    forecast=forecast,
                    mention=mention if mention_on_signal else "",
                )
            )
            seen_event_ids.add(ev_id)
            notified_tweet_ids.add(ev_id)
            continue

        seen_event_ids.add(ev_id)

    # 4) Banked 리셋 실계정 도착 관측 (feed.banked_observations)
    banked_obs = list(reversed((feed.get("banked_observations") or [])[:10]))
    for obs in banked_obs:
        obs_id = str(obs.get("id") or "")
        if not obs_id or obs_id in seen_banked_obs_ids:
            continue
        if obs.get("banked_state") == "available":
            alerts.append(
                build_alert_payload(
                    kind="banked_observed",
                    title=obs.get("title") or "🎟️ Banked 리셋 실제 도착 확인!",
                    description=f"> {obs.get('text') or '모니터링 계정에 Banked 리셋이 도착했습니다.'}",
                    url=f"{API_BASE}/timeline",
                    color=COLOR_BANKED_GRANT,
                    timestamp_iso=obs.get("at"),
                    forecast=forecast,
                    mention=mention,
                )
            )
        seen_banked_obs_ids.add(obs_id)

    # 5) Forecast의 공식 시그널(예고) 변경 감지 (타임라인에서 아직 안 보낸 트윗일 때만)
    curr_alert_event_id = forecast.get("alert_event_id")
    official_sig = forecast.get("official_signal") or {}
    latest_alert = forecast.get("latest_alert") or {}
    sig_tweet_id = str(official_sig.get("tweet_id") or latest_alert.get("id") or "")

    if (
        curr_alert_event_id
        and curr_alert_event_id != prev_alert_event_id
        and sig_tweet_id not in notified_tweet_ids
        and latest_alert.get("state") == "active"
    ):
        sig_summary = (
            official_sig.get("summary")
            or latest_alert.get("summary")
            or "새로운 Tibo 리셋 시그널이 감지되었습니다."
        )
        sig_url = official_sig.get("url") or latest_alert.get("url")
        sig_at = official_sig.get("at") or latest_alert.get("source_at")
        sig_tier = forecast.get("signal_tier") or official_sig.get("signal_tier") or "watch"
        alerts.append(
            build_alert_payload(
                kind="signal_watch",
                title=f"⚡ Tibo 예고 경보! (신호 등급: {sig_tier})",
                description=f"**Tibo (`@thsottiaux`) 시그널:**\n> {sig_summary}\n\n💡 *곧 글로벌 리셋이 올 수 있으니 현재 남은 Codex 한도를 아낌없이 쓰세요!*",
                url=sig_url,
                color=COLOR_SIGNAL_WATCH,
                timestamp_iso=sig_at,
                forecast=forecast,
                mention=mention if mention_on_signal else "",
            )
        )

    # 6) 타임라인 ID와 별개로 last_reset_at이 새로 갱신됐는데 아직 확정 알림이 없었던 경우 백업
    curr_last_reset_at = forecast.get("last_reset_at")
    if (
        curr_last_reset_at
        and prev_last_reset_at
        and curr_last_reset_at != prev_last_reset_at
        and not any("리셋 확정" in a["embeds"][0]["title"] for a in alerts)
    ):
        alerts.append(
            build_alert_payload(
                kind="last_reset_changed",
                title="🚨 TIBO 경보! 코덱스 글로벌 리셋 갱신 감지!",
                description="`codex-reset.com`의 최근 리셋 시각(`last_reset_at`)이 새롭게 갱신되었습니다.",
                url=f"{API_BASE}/timeline",
                color=COLOR_CONFIRMED_RESET,
                timestamp_iso=curr_last_reset_at,
                forecast=forecast,
                mention=mention,
            )
        )

    # 최신 상태 생성 (리스트 길이 상한 유지)
    all_event_ids = [str(e.get("id")) for e in (timeline.get("events") or []) if e.get("id")]
    merged_seen = list(dict.fromkeys(all_event_ids + list(seen_event_ids)))[:MAX_SEEN_IDS]
    merged_confirmed = list(
        dict.fromkeys(
            [eid for eid in all_event_ids if eid in confirmed_event_ids]
            + list(confirmed_event_ids)
        )
    )[:MAX_SEEN_IDS]
    all_obs_ids = [str(b.get("id")) for b in (feed.get("banked_observations") or []) if b.get("id")]
    merged_obs = list(dict.fromkeys(all_obs_ids + list(seen_banked_obs_ids)))[:MAX_SEEN_IDS]

    new_state = {
        "initialized_at": state.get("initialized_at") or datetime.now(timezone.utc).isoformat(),
        "last_checked_at": datetime.now(timezone.utc).isoformat(),
        "last_reset_at": curr_last_reset_at,
        "last_alert_event_id": curr_alert_event_id,
        "seen_event_ids": merged_seen,
        "confirmed_event_ids": merged_confirmed,
        "seen_banked_obs_ids": merged_obs,
    }
    return alerts, new_state


def main() -> int:
    parser = argparse.ArgumentParser(description="QuestLAB Tibo Codex Reset Watchdog")
    parser.add_argument(
        "--state-file",
        default="state.json",
        help="상태 저장 JSON 파일 경로 (기본값: state.json)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="실제 Discord로 보내지 않고 페이로드만 콘솔에 출력",
    )
    parser.add_argument(
        "--send-bootstrap",
        action="store_true",
        help="최초 초기화 실행 시에도 현재 상태 요약 카드 1건을 Discord로 전송",
    )
    args = parser.parse_args()

    webhook_url = os.environ.get("DISCORD_WEBHOOK_URL", "").strip()
    mention = os.environ.get("DISCORD_MENTION", "@everyone").strip()
    mention_on_signal = os.environ.get("MENTION_ON_SIGNAL", "true").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )

    if not args.dry_run and not webhook_url:
        print(
            "[ERROR] DISCORD_WEBHOOK_URL 환경 변수가 비어 있습니다. "
            "GitHub Repository Secrets에 등록해 주세요.",
            file=sys.stderr,
        )
        return 1

    print("[INFO] Fetching codex-reset.com API...")
    forecast = fetch_json("/api/forecast")
    timeline = fetch_json("/api/timeline")
    feed = fetch_json("/api/feed")

    state_path = Path(args.state_file)
    state = load_state(state_path)

    # 최초 실행 (부트스트랩): 과거 90여 건을 도배하지 않고 기준선만 기록
    if not state.get("seen_event_ids"):
        print("[INFO] First run detected — bootstrapping state baseline.")
        new_state = collect_initial_state(forecast, timeline, feed)
        if args.send_bootstrap or args.dry_run:
            sig = forecast.get("official_signal") or {}
            sig_text = sig.get("summary") or "현재 감지된 신규 예고 없음"
            is_announced = str(forecast.get("mode") or "").lower() == "announced"
            bootstrap_title = (
                "🔔 QuestLAB Tibo 워치독 가동! (현재 공식 리셋 예고 진행 중)"
                if is_announced
                else "✅ QuestLAB Tibo 경보 워치독 가동 시작!"
            )
            bootstrap_payload = build_alert_payload(
                kind="bootstrap",
                title=bootstrap_title,
                description=(
                    "이제부터 `@thsottiaux`(Tibo)의 Codex 리셋 확정·예고·Banked 리셋을 "
                    "GitHub 클라우드에서 24시간 자동 감시합니다.\n\n"
                    f"**현재 최신 시그널:**\n> {sig_text}"
                ),
                url=sig.get("url") or API_BASE,
                color=COLOR_SIGNAL_WATCH if is_announced else COLOR_BOOTSTRAP,
                timestamp_iso=sig.get("at") or forecast.get("updated_at"),
                forecast=forecast,
                mention="",
                extra_fields=[
                    {
                        "name": "🕘 직전 확정 리셋",
                        "value": fmt_kst(forecast.get("last_reset_at")),
                        "inline": True,
                    }
                ],
            )
            post_discord(webhook_url, bootstrap_payload, dry_run=args.dry_run)

        if not args.dry_run:
            save_state(state_path, new_state)
            print(f"[OK] Baseline saved to {state_path} ({len(new_state['seen_event_ids'])} events tracked).")
        return 0

    alerts, new_state = detect_alerts(
        state=state,
        forecast=forecast,
        timeline=timeline,
        feed=feed,
        mention=mention,
        mention_on_signal=mention_on_signal,
    )

    if alerts:
        print(f"[INFO] {len(alerts)} new Tibo alert(s) detected! Sending to Discord...")
        for payload in alerts:
            post_discord(webhook_url, payload, dry_run=args.dry_run)
    else:
        print("[INFO] No new Tibo reset alerts.")

    # 실제 변경 사항이 있거나 최초 상태일 때만 저장 (불필요한 커밋 방지)
    significant_keys = (
        "last_reset_at",
        "last_alert_event_id",
        "seen_event_ids",
        "confirmed_event_ids",
        "seen_banked_obs_ids",
    )
    changed = any(state.get(k) != new_state.get(k) for k in significant_keys)
    if changed and not args.dry_run:
        save_state(state_path, new_state)
        print(f"[OK] State updated: {state_path}")
    else:
        print("[INFO] State unchanged; skipping state write.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
