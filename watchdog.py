#!/usr/bin/env python3
"""QuestLAB Tibo 경보 워치독 (OpenAI Codex 사용량 리셋 자동 경보).

codex-reset.com 공용 JSON API(/api/forecast, /api/timeline, /api/feed)를 감시해
Tibo(@thsottiaux)의 리셋 예고·확정·Banked 리셋이 뜨면 군더더기 없는 경보 카드를
Discord Webhook으로 즉시 발송합니다.

외부 패키지 의존성 없음 (Python 3.10+ 표준 라이브러리만 사용).
Data attribution: codex-reset.com (CC BY 4.0)
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

API_BASE = "https://codex-reset.com"
USER_AGENT = "QuestLAB-TiboWatchdog/2.0 (+https://github.com/cgmaniac87/questlab-tibo-watchdog)"
KST = timezone(timedelta(hours=9))

# Discord Embed 경보 색상
COLOR_SIREN_RED = 0xEF4444     # 확정 초기화 / 긴급 경보
COLOR_WARN_AMBER = 0xF59E0B    # 곧 초기화 예고 / Banked 크레딧 도착
COLOR_STANDBY_TEAL = 0x2DD4BF  # 대기 상태

MAX_SEEN_IDS = 300


def fetch_json(path: str, timeout: int = 20) -> dict[str, Any]:
    req = urllib.request.Request(
        f"{API_BASE}{path}",
        headers={"User-Agent": USER_AGENT, "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fmt_kst(ts: str | None) -> str:
    if not ts:
        return ""
    try:
        dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        return dt.astimezone(KST).strftime("%m/%d %H:%M KST")
    except ValueError:
        return ""


def clean_quote(text: str | None) -> str:
    if not text:
        return ""
    cleaned = re.sub(r"\s*https://t\.co/\S+\s*$", "", text.strip())
    return cleaned.strip()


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


def build_alarm_payload(
    *,
    title: str,
    callout: str,
    quote: str | None,
    url: str | None,
    color: int,
    timestamp_iso: str | None,
    mention: str,
) -> dict[str, Any]:
    body_parts = [f"**{callout}**"]
    q = clean_quote(quote)
    if q:
        body_parts.append(f"\n> {q}")

    kst_str = fmt_kst(timestamp_iso)
    footer_parts = ["@thsottiaux", "Data: codex-reset.com"]
    if kst_str:
        footer_parts.insert(1, kst_str)

    embed: dict[str, Any] = {
        "title": title,
        "description": "\n".join(body_parts)[:3500],
        "color": color,
        "footer": {"text": " · ".join(footer_parts)},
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
        headers={"Content-Type": "application/json", "User-Agent": USER_AGENT},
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
    return {
        "initialized_at": datetime.now(timezone.utc).isoformat(),
        "last_reset_at": forecast.get("last_reset_at"),
        "last_alert_event_id": forecast.get("alert_event_id"),
        "seen_event_ids": [str(e.get("id")) for e in events if e.get("id")][:MAX_SEEN_IDS],
        "confirmed_event_ids": [
            str(e.get("id")) for e in events if e.get("id") and is_confirmed_reset(e)
        ][:MAX_SEEN_IDS],
        "seen_banked_obs_ids": [str(b.get("id")) for b in banked_obs if b.get("id")][:MAX_SEEN_IDS],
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

    events = list(reversed((timeline.get("events") or [])[:20]))
    for ev in events:
        ev_id = str(ev.get("id") or "")
        if not ev_id:
            continue

        summary = ev.get("summary") or ""
        url = ev.get("url")
        announced_at = ev.get("announced_at")

        # 1) 확정 리셋 완료
        if is_confirmed_reset(ev) and ev_id not in confirmed_event_ids:
            alerts.append(
                build_alarm_payload(
                    title="🚨 TIBO 경보! 코덱스 사용량 초기화 완료!",
                    callout="방금 초기화됐습니다! `/usage` 확인하고 바로 달리세요! ⚡",
                    quote=summary,
                    url=url,
                    color=COLOR_SIREN_RED,
                    timestamp_iso=announced_at,
                    mention=mention,
                )
            )
            confirmed_event_ids.add(ev_id)
            seen_event_ids.add(ev_id)
            notified_tweet_ids.add(ev_id)
            continue

        # 2) Banked 리셋 / 보너스 크레딧
        if is_banked_event(ev) and ev_id not in seen_event_ids:
            alerts.append(
                build_alarm_payload(
                    title="🎟️ TIBO 경보! 보너스(Banked) 리셋 도착!",
                    callout="보너스 리셋이 지급됐습니다! Usage 설정에서 바로 확인하세요! 🎁",
                    quote=summary,
                    url=url,
                    color=COLOR_WARN_AMBER,
                    timestamp_iso=announced_at,
                    mention=mention,
                )
            )
            seen_event_ids.add(ev_id)
            notified_tweet_ids.add(ev_id)
            continue

        # 3) 곧 초기화 예고 / 진행 공지 (비-답글)
        if (
            ev.get("group") == "reset"
            and not ev.get("is_reply")
            and ev_id not in seen_event_ids
        ):
            alerts.append(
                build_alarm_payload(
                    title="🚨 TIBO 경보! 곧 코덱스 초기화 예정!",
                    callout="곧 초기화란다! 빨리 남은 크레딧 살펴보고 털어두세요! 🔥",
                    quote=summary,
                    url=url,
                    color=COLOR_WARN_AMBER,
                    timestamp_iso=announced_at,
                    mention=mention if mention_on_signal else "",
                )
            )
            seen_event_ids.add(ev_id)
            notified_tweet_ids.add(ev_id)
            continue

        seen_event_ids.add(ev_id)

    # 4) Banked 리셋 실계정 도착 관측
    for obs in list(reversed((feed.get("banked_observations") or [])[:10])):
        obs_id = str(obs.get("id") or "")
        if not obs_id or obs_id in seen_banked_obs_ids:
            continue
        if obs.get("banked_state") == "available":
            alerts.append(
                build_alarm_payload(
                    title="🎟️ TIBO 경보! Banked 리셋 실계정 도착 확인!",
                    callout="보너스 리셋이 실제 계정에 들어왔습니다! 지금 수령하세요! 🎁",
                    quote=obs.get("text"),
                    url=f"{API_BASE}/timeline",
                    color=COLOR_WARN_AMBER,
                    timestamp_iso=obs.get("at"),
                    mention=mention,
                )
            )
        seen_banked_obs_ids.add(obs_id)

    # 5) 공식 예고 시그널 변경 감지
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
        alerts.append(
            build_alarm_payload(
                title="🚨 TIBO 경보! 곧 코덱스 초기화 예정!",
                callout="곧 초기화란다! 빨리 남은 크레딧 살펴보고 털어두세요! 🔥",
                quote=official_sig.get("summary") or latest_alert.get("summary"),
                url=official_sig.get("url") or latest_alert.get("url"),
                color=COLOR_WARN_AMBER,
                timestamp_iso=official_sig.get("at") or latest_alert.get("source_at"),
                mention=mention if mention_on_signal else "",
            )
        )

    # 6) last_reset_at 백업 감지
    curr_last_reset_at = forecast.get("last_reset_at")
    if (
        curr_last_reset_at
        and prev_last_reset_at
        and curr_last_reset_at != prev_last_reset_at
        and not any("초기화 완료" in a["embeds"][0]["title"] for a in alerts)
    ):
        alerts.append(
            build_alarm_payload(
                title="🚨 TIBO 경보! 코덱스 사용량 초기화 완료!",
                callout="방금 초기화됐습니다! `/usage` 확인하고 바로 달리세요! ⚡",
                quote=None,
                url=f"{API_BASE}/timeline",
                color=COLOR_SIREN_RED,
                timestamp_iso=curr_last_reset_at,
                mention=mention,
            )
        )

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


def build_current_status_alarm(forecast: dict[str, Any]) -> dict[str, Any]:
    sig = forecast.get("official_signal") or {}
    is_announced = str(forecast.get("mode") or "").lower() == "announced"
    if is_announced and sig.get("summary"):
        return build_alarm_payload(
            title="🚨 TIBO 경보! 곧 코덱스 초기화 예정!",
            callout="곧 초기화란다! 빨리 남은 크레딧 살펴보고 털어두세요! 🔥",
            quote=sig.get("summary"),
            url=sig.get("url") or API_BASE,
            color=COLOR_WARN_AMBER,
            timestamp_iso=sig.get("at") or forecast.get("updated_at"),
            mention="",
        )
    return build_alarm_payload(
        title="✅ Tibo 경보 감시 가동 중",
        callout="새 초기화 예고나 리셋이 뜨는 즉시 경보를 울립니다.",
        quote=None,
        url=API_BASE,
        color=COLOR_STANDBY_TEAL,
        timestamp_iso=forecast.get("updated_at"),
        mention="",
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="QuestLAB Tibo Codex Reset Watchdog")
    parser.add_argument("--state-file", default="state.json")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--send-bootstrap",
        action="store_true",
        help="최초 초기화 시 현재 경보 상태 카드 1건 발송",
    )
    parser.add_argument(
        "--test-alert",
        action="store_true",
        help="현재 최신 시그널 기준 경보 카드 1건을 미리보기 발송 (state 미변경)",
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
        print("[ERROR] DISCORD_WEBHOOK_URL 환경 변수가 비어 있습니다.", file=sys.stderr)
        return 1

    print("[INFO] Fetching codex-reset.com API...")
    forecast = fetch_json("/api/forecast")
    timeline = fetch_json("/api/timeline")
    feed = fetch_json("/api/feed")

    if args.test_alert:
        post_discord(webhook_url, build_current_status_alarm(forecast), dry_run=args.dry_run)
        return 0

    state_path = Path(args.state_file)
    state = load_state(state_path)

    if not state.get("seen_event_ids"):
        print("[INFO] First run detected — bootstrapping state baseline.")
        new_state = collect_initial_state(forecast, timeline, feed)
        if args.send_bootstrap or args.dry_run:
            post_discord(webhook_url, build_current_status_alarm(forecast), dry_run=args.dry_run)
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
        print(f"[INFO] {len(alerts)} new Tibo alert(s) detected! Sending...")
        for payload in alerts:
            post_discord(webhook_url, payload, dry_run=args.dry_run)
    else:
        print("[INFO] No new Tibo reset alerts.")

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
