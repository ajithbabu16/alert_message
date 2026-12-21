"""Slack Block Kit formatter and webhook sender for game stability alerts."""

from __future__ import annotations

from typing import Any, Optional

import requests

from src.models import BuildStabilityMetrics, GameStabilityReport

MAX_GAMES_PER_MESSAGE = 18  # Keeps total blocks well below Slack's 50-block limit.


def _fmt_pct(value: Optional[float]) -> str:
    return f"{value:.2f}%" if value is not None else "N/A"


def _status_badge(
    metrics: Optional[BuildStabilityMetrics],
    crash_threshold: float,
    anr_threshold: float,
) -> str:
    if metrics is None:
        return ":white_circle:"
    crash = (
        metrics.user_perceived_crash_rate_pct
        if metrics.user_perceived_crash_rate_pct is not None
        else (metrics.crash_rate_pct or 0.0)
    )
    anr = (
        metrics.user_perceived_anr_rate_pct
        if metrics.user_perceived_anr_rate_pct is not None
        else (metrics.anr_rate_pct or 0.0)
    )
    if crash >= crash_threshold or anr >= anr_threshold:
        return ":rotating_light:"
    return ":large_green_circle:"


def any_threshold_breached(
    reports: list[GameStabilityReport],
    crash_threshold: float,
    anr_threshold: float,
) -> bool:
    """Return True if any game's overall or current build breaches thresholds."""
    for report in reports:
        for m in (report.play_current_build, report.play_overall):
            if m is None:
                continue
            crash = (
                m.user_perceived_crash_rate_pct
                if m.user_perceived_crash_rate_pct is not None
                else (m.crash_rate_pct or 0.0)
            )
            anr = (
                m.user_perceived_anr_rate_pct
                if m.user_perceived_anr_rate_pct is not None
                else (m.anr_rate_pct or 0.0)
            )
            if crash >= crash_threshold or anr >= anr_threshold:
                return True
    return False


def _format_play_line(
    title: str,
    m: Optional[BuildStabilityMetrics],
    crash_threshold: float,
    anr_threshold: float,
) -> str:
    if m is None:
        return f"• *{title}* — _No data_"
    badge = _status_badge(m, crash_threshold, anr_threshold)
    ver = f" (`v{m.version_code}`)" if m.version_code else ""
    crash_val = m.user_perceived_crash_rate_pct if m.user_perceived_crash_rate_pct is not None else m.crash_rate_pct
    anr_val = m.user_perceived_anr_rate_pct if m.user_perceived_anr_rate_pct is not None else m.anr_rate_pct
    crash_free = (100.0 - crash_val) if crash_val is not None else None
    anr_free = (100.0 - anr_val) if anr_val is not None else None
    return (
        f"• *{title}{ver}* — {badge} "
        f"Crash-Free: *{_fmt_pct(crash_free)}* (`{_fmt_pct(crash_val)}`)  |  "
        f"ANR-Free: *{_fmt_pct(anr_free)}* (`{_fmt_pct(anr_val)}`)  |  "
        f"Users: {m.distinct_users:,}"
    )


def _format_firebase_line(
    title: str,
    m: Optional[BuildStabilityMetrics],
    platform: str,
) -> str:
    if m is None:
        return f"• *{title}* — _No data_"
    ver = f" (`{m.version_name or ''}+{m.version_code}`)" if m.version_code else ""
    fatal_u = m.fatal_users if m.fatal_users is not None else m.affected_users or 0
    anr_u = m.anr_users if m.anr_users is not None else 0
    cf_part = f"Crash-Free: *{m.crash_free_users_pct:.2f}%*  |  " if m.crash_free_users_pct is not None else ""
    anr_part = f"  |  ANRs: *{m.anr_events:,}* ({anr_u:,} users)" if platform.lower() == "android" else ""
    return (
        f"• *{title}{ver}* — "
        f"{cf_part}"
        f"Fatal: *{m.fatal_crashes:,}* ({fatal_u:,} users){anr_part}"
    )


def build_slack_payload(
    reports: list[GameStabilityReport],
    crash_threshold: float,
    anr_threshold: float,
    part_label: str = "",
) -> dict[str, Any]:
    """Build Slack Block Kit payload for a batch of games."""
    breached = any_threshold_breached(reports, crash_threshold, anr_threshold)
    header_icon = "🚨" if breached else "✅"
    lookback = reports[0].lookback_days if reports else 7
    suffix = f" {part_label}" if part_label else ""

    blocks: list[dict[str, Any]] = [
        {
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": f"{header_icon} Game Stability Report — Last {lookback} Days{suffix}",
                "emoji": True,
            },
        },
        {
            "type": "context",
            "elements": [
                {
                    "type": "mrkdwn",
                    "text": f"User-Perceived Thresholds: Crash >= *{crash_threshold:.2f}%*  |  ANR >= *{anr_threshold:.2f}%*",
                }
            ],
        },
        {"type": "divider"},
    ]

    for report in reports:
        lines = [f"*🎮 {report.game_name}* (`{report.platform}` · `{report.package_name}`)"]

        if report.play_current_build is not None or report.play_overall is not None:
            lines.append("*Play Console*")
            lines.append(_format_play_line("Current Build", report.play_current_build, crash_threshold, anr_threshold))
            lines.append(_format_play_line(f"Overall ({lookback}d)", report.play_overall, crash_threshold, anr_threshold))

        if report.firebase_current_build is not None or report.firebase_overall is not None:
            lines.append("*Firebase Crashlytics*")
            lines.append(_format_firebase_line("Current Build", report.firebase_current_build, report.platform))
            lines.append(_format_firebase_line(f"Overall ({lookback}d)", report.firebase_overall, report.platform))

        if report.errors:
            lines.append("⚠️ *Notes:* " + "; ".join(report.errors))

        blocks.append(
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": "\n".join(lines)},
            }
        )
        blocks.append({"type": "divider"})

    return {"blocks": blocks}


def build_slack_payloads(
    reports: list[GameStabilityReport],
    crash_threshold: float,
    anr_threshold: float,
) -> list[dict[str, Any]]:
    """Split reports into Slack-safe chunks if there are many games."""
    if not reports:
        return [build_slack_payload([], crash_threshold, anr_threshold)]

    chunks = [reports[i : i + MAX_GAMES_PER_MESSAGE] for i in range(0, len(reports), MAX_GAMES_PER_MESSAGE)]
    total = len(chunks)
    payloads: list[dict[str, Any]] = []
    for idx, chunk in enumerate(chunks, start=1):
        part_label = f"({idx}/{total})" if total > 1 else ""
        payloads.append(build_slack_payload(chunk, crash_threshold, anr_threshold, part_label=part_label))
    return payloads


def send_slack_alert(webhook_url: str, payload: dict[str, Any], timeout: int = 15) -> None:
    """Post Block Kit payload to Slack Incoming Webhook."""
    if not webhook_url:
        raise ValueError("SLACK_WEBHOOK_URL is not configured.")
    resp = requests.post(webhook_url, json=payload, timeout=timeout)
    resp.raise_for_status()
