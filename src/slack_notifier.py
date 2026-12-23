"""Slack Block Kit native table formatter and webhook sender for game stability alerts."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Optional

import requests

from src.models import BuildStabilityMetrics, GameStabilityReport

IST = timezone(timedelta(hours=5, minutes=30))
MAX_GAMES_PER_MESSAGE = 18


def _fmt_pct(value: Optional[float]) -> str:
    return f"{value:.2f}%" if value is not None else "N/A"


def _short_name(name: str, width: int = 18) -> str:
    """Drop verbose subtitles after ':' and truncate cleanly for compact tables."""
    base = name.split(":", 1)[0].strip()
    if len(base) <= width:
        return base
    return base[: width - 1] + "…"


def _effective_rates(m: Optional[BuildStabilityMetrics]) -> tuple[Optional[float], Optional[float]]:
    if m is None:
        return None, None
    crash = m.user_perceived_crash_rate_pct if m.user_perceived_crash_rate_pct is not None else m.crash_rate_pct
    anr = m.user_perceived_anr_rate_pct if m.user_perceived_anr_rate_pct is not None else m.anr_rate_pct
    return crash, anr


def _is_breached(
    crash_val: Optional[float],
    anr_val: Optional[float],
    crash_threshold: float,
    anr_threshold: float,
) -> bool:
    return (crash_val is not None and crash_val >= crash_threshold) or (
        anr_val is not None and anr_val >= anr_threshold
    )


def any_threshold_breached(
    reports: list[GameStabilityReport],
    crash_threshold: float,
    anr_threshold: float,
) -> bool:
    """Return True if any game's overall or current build breaches thresholds."""
    for report in reports:
        for m in (report.play_current_build, report.play_overall):
            crash, anr = _effective_rates(m)
            if _is_breached(crash, anr, crash_threshold, anr_threshold):
                return True
    return False


def _cell(text: str, bold: bool = False) -> dict[str, Any]:
    """Build a native Slack table cell with optional bold styling."""
    if not bold:
        return {"type": "raw_text", "text": text}
    return {
        "type": "rich_text",
        "elements": [
            {
                "type": "rich_text_section",
                "elements": [
                    {
                        "type": "text",
                        "text": text,
                        "style": {"bold": True},
                    }
                ],
            }
        ],
    }


def _native_table_block(
    headers: list[str],
    rows: list[list[dict[str, Any]]],
    aligns: list[str],
) -> dict[str, Any]:
    """Build a native Slack Block Kit `table` block (real grid, zero ASCII separators)."""
    align_map = {"l": "left", "c": "center", "r": "right"}
    return {
        "type": "table",
        "column_settings": [{"align": align_map.get(a, "left")} for a in aligns],
        "rows": [[_cell(h, bold=True) for h in headers], *rows],
    }


def _fmt_fb_cell(count: Optional[int], users: Optional[int]) -> str:
    if count is None:
        return "-"
    u = users if users is not None else 0
    return f"{count:,} ({u:,})"


def _build_play_table_block(
    reports: list[GameStabilityReport],
    crash_threshold: float,
    anr_threshold: float,
) -> Optional[dict[str, Any]]:
    play_reports = [r for r in reports if r.play_current_build is not None or r.play_overall is not None]
    if not play_reports:
        return None

    headers = ["Game", "Ver", "CurC%", "CurA%", "AllC%", "AllA%", "Act(7d)", "St"]
    aligns = ["l", "l", "r", "r", "r", "r", "r", "c"]
    rows: list[list[dict[str, Any]]] = []

    for r in play_reports:
        cur_c, cur_a = _effective_rates(r.play_current_build)
        all_c, all_a = _effective_rates(r.play_overall)
        ver = f"v{r.play_current_build.version_code}" if (r.play_current_build and r.play_current_build.version_code) else "-"
        breached = _is_breached(cur_c, cur_a, crash_threshold, anr_threshold) or _is_breached(
            all_c, all_a, crash_threshold, anr_threshold
        )
        if cur_c is None and cur_a is None and all_c is None and all_a is None:
            status = "N/A"
        else:
            status = "ALERT" if breached else "OK"
        users = r.play_overall.distinct_users if r.play_overall else (
            r.play_current_build.distinct_users if r.play_current_build else 0
        )
        rows.append(
            [
                _cell(_short_name(r.game_name, 22)),
                _cell(ver),
                _cell(_fmt_pct(cur_c), bold=True),
                _cell(_fmt_pct(cur_a), bold=True),
                _cell(_fmt_pct(all_c), bold=True),
                _cell(_fmt_pct(all_a), bold=True),
                _cell(f"{users:,}", bold=True),
                _cell(status, bold=(status == "ALERT")),
            ]
        )

    return _native_table_block(headers, rows, aligns)


def _build_firebase_table_block(reports: list[GameStabilityReport]) -> Optional[dict[str, Any]]:
    fb_reports = [r for r in reports if r.firebase_current_build is not None or r.firebase_overall is not None]
    if not fb_reports:
        return None

    has_cf = any(
        (r.firebase_current_build and r.firebase_current_build.crash_free_users_pct is not None)
        or (r.firebase_overall and r.firebase_overall.crash_free_users_pct is not None)
        for r in fb_reports
    )

    if has_cf:
        headers = ["Game", "OS", "Ver", "CurCF", "CurCrashes Events (User)", "AllCF", "AllCrashes Events (User)"]
        aligns = ["l", "c", "l", "r", "r", "r", "r"]
    else:
        headers = ["Game", "OS", "Ver", "CurCrashes Events (User)", "CurANR Events (User)", "AllCrashes Events (User)", "AllANR Events (User)"]
        aligns = ["l", "c", "l", "r", "r", "r", "r"]

    rows: list[list[dict[str, Any]]] = []
    for r in fb_reports:
        cur = r.firebase_current_build
        all_m = r.firebase_overall
        ver = f"v{cur.version_code}" if (cur and cur.version_code) else "-"
        is_android = r.platform.lower() == "android"
        os_label = "AND" if is_android else "iOS"
        cur_fatal = _fmt_fb_cell(cur.fatal_crashes, cur.fatal_users if cur.fatal_users is not None else cur.affected_users) if cur else "-"
        cur_anr = _fmt_fb_cell(cur.anr_events, cur.anr_users) if (cur and is_android) else "-"
        all_fatal = _fmt_fb_cell(all_m.fatal_crashes, all_m.fatal_users if all_m.fatal_users is not None else all_m.affected_users) if all_m else "-"
        all_anr = _fmt_fb_cell(all_m.anr_events, all_m.anr_users) if (all_m and is_android) else "-"

        if has_cf:
            cur_cf = _fmt_pct(cur.crash_free_users_pct) if cur else "N/A"
            all_cf = _fmt_pct(all_m.crash_free_users_pct) if all_m else "N/A"
            rows.append(
                [
                    _cell(_short_name(r.game_name, 20)),
                    _cell(os_label),
                    _cell(ver),
                    _cell(cur_cf, bold=True),
                    _cell(cur_fatal, bold=(cur_fatal != "-")),
                    _cell(all_cf, bold=True),
                    _cell(all_fatal, bold=(all_fatal != "-")),
                ]
            )
        else:
            rows.append(
                [
                    _cell(_short_name(r.game_name, 20)),
                    _cell(os_label),
                    _cell(ver),
                    _cell(cur_fatal, bold=(cur_fatal != "-")),
                    _cell(cur_anr, bold=(cur_anr != "-")),
                    _cell(all_fatal, bold=(all_fatal != "-")),
                    _cell(all_anr, bold=(all_anr != "-")),
                ]
            )

    return _native_table_block(headers, rows, aligns)


def _build_play_compare_table_block(reports: list[GameStabilityReport]) -> Optional[dict[str, Any]]:
    compare_reports = [
        r for r in reports if r.play_current_build is not None and r.play_previous_build is not None
    ]
    if not compare_reports:
        return None

    headers = ["Game", "Builds", "CurC%", "PrevC%", "CurA%", "PrevA%"]
    aligns = ["l", "l", "r", "r", "r", "r"]
    rows: list[list[dict[str, Any]]] = []

    for r in compare_reports:
        cur_c, cur_a = _effective_rates(r.play_current_build)
        prev_c, prev_a = _effective_rates(r.play_previous_build)
        cv = r.play_current_build.version_code or "-"
        pv = r.play_previous_build.version_code or "-"
        rows.append(
            [
                _cell(_short_name(r.game_name, 22)),
                _cell(f"v{cv} > v{pv}"),
                _cell(_fmt_pct(cur_c), bold=True),
                _cell(_fmt_pct(prev_c), bold=True),
                _cell(_fmt_pct(cur_a), bold=True),
                _cell(_fmt_pct(prev_a), bold=True),
            ]
        )

    return _native_table_block(headers, rows, aligns)


def _build_firebase_compare_table_block(reports: list[GameStabilityReport]) -> Optional[dict[str, Any]]:
    compare_reports = [
        r for r in reports if r.firebase_current_build is not None and r.firebase_previous_build is not None
    ]
    if not compare_reports:
        return None

    headers = ["Game", "OS", "Builds", "CurCrashes Events (User)", "PrevCrashes Events (User)", "CurANR Events (User)", "PrevANR Events (User)"]
    aligns = ["l", "c", "l", "r", "r", "r", "r"]
    rows: list[list[dict[str, Any]]] = []

    for r in compare_reports:
        cur = r.firebase_current_build
        prev = r.firebase_previous_build
        is_android = r.platform.lower() == "android"
        os_label = "AND" if is_android else "iOS"
        cv = cur.version_code or "-"
        pv = prev.version_code or "-"
        cur_f = _fmt_fb_cell(cur.fatal_crashes, cur.fatal_users if cur.fatal_users is not None else cur.affected_users)
        prev_f = _fmt_fb_cell(prev.fatal_crashes, prev.fatal_users if prev.fatal_users is not None else prev.affected_users)
        cur_a = _fmt_fb_cell(cur.anr_events, cur.anr_users) if is_android else "-"
        prev_a = _fmt_fb_cell(prev.anr_events, prev.anr_users) if is_android else "-"
        rows.append(
            [
                _cell(_short_name(r.game_name, 20)),
                _cell(os_label),
                _cell(f"v{cv} > v{pv}"),
                _cell(cur_f, bold=(cur_f != "-")),
                _cell(prev_f, bold=(prev_f != "-")),
                _cell(cur_a, bold=(cur_a != "-")),
                _cell(prev_a, bold=(prev_a != "-")),
            ]
        )

    return _native_table_block(headers, rows, aligns)


def build_slack_payload(
    reports: list[GameStabilityReport],
    crash_threshold: float,
    anr_threshold: float,
    part_label: str = "",
) -> dict[str, Any]:
    """Build Slack Block Kit payload using native Slack `table` blocks."""
    lookback = reports[0].lookback_days if reports else 7
    suffix = f" {part_label}" if part_label else ""

    play_reports = [r for r in reports if r.play_current_build is not None or r.play_overall is not None]
    alert_count = sum(
        1
        for r in play_reports
        if any(
            _is_breached(*_effective_rates(m), crash_threshold, anr_threshold)
            for m in (r.play_current_build, r.play_overall)
        )
    )

    now_ist = datetime.now(IST)
    timestamp_str = now_ist.strftime("%a, %d %b %Y · %I:%M %p IST")

    blocks: list[dict[str, Any]] = [
        {
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": f"Game Crashes & ANRs Stability Report — Last {lookback} Days{suffix}",
                "emoji": False,
            },
        },
        {
            "type": "context",
            "elements": [
                {
                    "type": "mrkdwn",
                    "text": (
                        f"*{timestamp_str}*  ·  *{len(reports)}* tracked  ·  *{alert_count}* alert(s)  ·  "
                        f"Thresholds: Crash >= *{crash_threshold:.2f}%* | ANR >= *{anr_threshold:.2f}%*"
                    ),
                }
            ],
        },
    ]

    play_table = _build_play_table_block(reports, crash_threshold, anr_threshold)
    if play_table:
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": "*Google Play Console (User-Perceived)*"}})
        blocks.append(play_table)
        blocks.append(
            {
                "type": "context",
                "elements": [
                    {
                        "type": "mrkdwn",
                        "text": "`Cur` Current Build  ·  `All` Overall (7d)  ·  `C%` Crash  ·  `A%` ANR  ·  `ALERT` above threshold",
                    }
                ],
            }
        )

    fb_table = _build_firebase_table_block(reports)
    if fb_table:
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": "*Firebase Crashlytics*"}})
        blocks.append(fb_table)
        blocks.append(
            {
                "type": "context",
                "elements": [
                    {
                        "type": "mrkdwn",
                        "text": "`Cur` Current Build  ·  `All` Overall (7d)  ·  `iOS` does not report ANRs",
                    }
                ],
            }
        )

    play_compare = _build_play_compare_table_block(reports)
    if play_compare:
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": "*Current vs Previous Build (Play Console)*"}})
        blocks.append(play_compare)

    fb_compare = _build_firebase_compare_table_block(reports)
    if fb_compare:
        blocks.append({"type": "section", "text": {"type": "mrkdwn", "text": "*Current vs Previous Build (Firebase)*"}})
        blocks.append(fb_compare)

    error_lines = [f"• *{r.game_name}* ({r.platform}): {'; '.join(r.errors)}" for r in reports if r.errors]
    if error_lines:
        blocks.append(
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": "*Notes*\n" + "\n".join(error_lines)},
            }
        )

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
