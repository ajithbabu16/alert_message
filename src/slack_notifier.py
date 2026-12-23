"""Slack Block Kit clean box-table formatter and webhook sender for game stability alerts."""

from __future__ import annotations

from typing import Any, Optional

import requests

from src.models import BuildStabilityMetrics, GameStabilityReport

MAX_GAMES_PER_MESSAGE = 18  # Keeps total blocks well below Slack's 50-block limit.


def _fmt_pct(value: Optional[float]) -> str:
    return f"{value:.2f}%" if value is not None else "N/A"


def _short_name(name: str, width: int = 18) -> str:
    """Drop verbose subtitles after ':' and truncate cleanly for compact Slack tables."""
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


def _box_table(
    headers: list[str],
    rows: list[list[str]],
    aligns: list[str],
    sub_headers: Optional[list[str]] = None,
) -> str:
    """Render a compact, crisp Unicode box-drawing table for Slack monospace blocks."""
    width_sources = [headers, *rows]
    if sub_headers:
        width_sources.append(sub_headers)
    widths = [
        max(len(src[i]) for src in width_sources)
        for i in range(len(headers))
    ]

    def _fmt_cell(text: str, width: int, align: str) -> str:
        if align == "r":
            return text.rjust(width)
        if align == "c":
            return text.center(width)
        return text.ljust(width)

    top = "┌" + "┬".join("─" * (w + 2) for w in widths) + "┐"
    mid = "├" + "┼".join("─" * (w + 2) for w in widths) + "┤"
    bot = "└" + "┴".join("─" * (w + 2) for w in widths) + "┘"

    header_line = "│" + "│".join(
        f" {_fmt_cell(headers[i], widths[i], aligns[i])} " for i in range(len(headers))
    ) + "│"
    header_lines = [header_line]
    if sub_headers:
        header_lines.append(
            "│" + "│".join(
                f" {_fmt_cell(sub_headers[i], widths[i], aligns[i])} " for i in range(len(headers))
            ) + "│"
        )

    body_lines = [
        "│" + "│".join(
            f" {_fmt_cell(row[i], widths[i], aligns[i])} " for i in range(len(headers))
        ) + "│"
        for row in rows
    ]

    lines = [top, *header_lines, mid]
    for idx, body_line in enumerate(body_lines):
        lines.append(body_line)
        if idx < len(body_lines) - 1:
            lines.append(mid)
    lines.append(bot)

    return "```\n" + "\n".join(lines) + "\n```"


def _build_play_table(
    reports: list[GameStabilityReport],
    crash_threshold: float,
    anr_threshold: float,
) -> Optional[str]:
    play_reports = [r for r in reports if r.play_current_build is not None or r.play_overall is not None]
    if not play_reports:
        return None

    headers = ["Game", "Ver", "CurC%", "CurA%", "AllC%", "AllA%", "Active(7d)", "St"]
    aligns = ["l", "l", "r", "r", "r", "r", "r", "c"]
    rows: list[list[str]] = []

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
                _short_name(r.game_name, 18),
                ver,
                _fmt_pct(cur_c),
                _fmt_pct(cur_a),
                _fmt_pct(all_c),
                _fmt_pct(all_a),
                f"{users:,}",
                status,
            ]
        )

    return _box_table(headers, rows, aligns)


def _fmt_fb_cell(count: Optional[int], users: Optional[int]) -> str:
    if count is None:
        return "-"
    u = users if users is not None else 0
    return f"{count:,} ({u:,})"


def _build_firebase_table(reports: list[GameStabilityReport]) -> Optional[str]:
    fb_reports = [r for r in reports if r.firebase_current_build is not None or r.firebase_overall is not None]
    if not fb_reports:
        return None

    has_cf = any(
        (r.firebase_current_build and r.firebase_current_build.crash_free_users_pct is not None)
        or (r.firebase_overall and r.firebase_overall.crash_free_users_pct is not None)
        for r in fb_reports
    )

    rows: list[list[str]] = []
    if has_cf:
        headers = ["Game", "OS", "Build", "CurCF", "CurFatal", "AllCF", "AllFatal"]
        sub_headers = ["", "", "", "", "Issue (User)", "", "Issue (User)"]
        aligns = ["l", "c", "l", "r", "r", "r", "r"]
    else:
        headers = ["Game", "OS", "Build", "CurFatal", "CurANR", "AllFatal", "AllANR"]
        sub_headers = ["", "", "", "Issue (User)", "Issue (User)", "Issue (User)", "Issue (User)"]
        aligns = ["l", "c", "l", "r", "r", "r", "r"]

    for r in fb_reports:
        cur = r.firebase_current_build
        all_m = r.firebase_overall
        ver = (
            f"{cur.version_name or ''}+{cur.version_code}"
            if (cur and cur.version_code)
            else "-"
        )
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
                    _short_name(r.game_name, 16),
                    os_label,
                    _short_name(ver, 11),
                    cur_cf,
                    cur_fatal,
                    all_cf,
                    all_fatal,
                ]
            )
        else:
            rows.append(
                [
                    _short_name(r.game_name, 16),
                    os_label,
                    _short_name(ver, 11),
                    cur_fatal,
                    cur_anr,
                    all_fatal,
                    all_anr,
                ]
            )

    return _box_table(headers, rows, aligns, sub_headers=sub_headers)


def build_slack_payload(
    reports: list[GameStabilityReport],
    crash_threshold: float,
    anr_threshold: float,
    part_label: str = "",
) -> dict[str, Any]:
    """Build Slack Block Kit payload with clean box-drawing tables and minimal emojis."""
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

    blocks: list[dict[str, Any]] = [
        {
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": f"Game Stability Report — Last {lookback} Days{suffix}",
                "emoji": False,
            },
        },
        {
            "type": "context",
            "elements": [
                {
                    "type": "mrkdwn",
                    "text": (
                        f"*{len(reports)}* tracked  ·  *{alert_count}* alert(s)  ·  "
                        f"Thresholds: Crash >= {crash_threshold:.2f}% | ANR >= {anr_threshold:.2f}%"
                    ),
                }
            ],
        },
    ]

    play_table = _build_play_table(reports, crash_threshold, anr_threshold)
    if play_table:
        blocks.append(
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": f"*Google Play Console (User-Perceived)*\n{play_table}"},
            }
        )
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

    fb_table = _build_firebase_table(reports)
    if fb_table:
        blocks.append(
            {
                "type": "section",
                "text": {"type": "mrkdwn", "text": f"*Firebase Crashlytics*\n{fb_table}"},
            }
        )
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
