"""CLI entrypoint for collecting Play Console & Firebase Crashlytics stability metrics and alerting Slack."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from src.firebase_crashlytics import FirebaseCrashlyticsClient
from src.models import BuildStabilityMetrics, GameStabilityReport
from src.play_console import PlayConsoleClient
from src.slack_notifier import any_threshold_breached, build_slack_payloads, send_slack_alert


def load_config(config_path: Path) -> dict[str, Any]:
    with config_path.open("r", encoding="utf-8") as f:
        return json.load(f)


def build_mock_reports(config: dict[str, Any], lookback_days: int) -> list[GameStabilityReport]:
    """Generate sample multi-game (Android + iOS) reports for testing Slack formatting."""
    return [
        GameStabilityReport(
            game_name="Jumbo Tile Blast",
            package_name="com.quriousbit.jumbotileblast",
            lookback_days=lookback_days,
            platform="Android",
            play_current_build=BuildStabilityMetrics(
                label="Current Build",
                version_code="142",
                crash_rate_pct=0.84,
                user_perceived_crash_rate_pct=0.61,
                anr_rate_pct=0.31,
                user_perceived_anr_rate_pct=0.22,
                distinct_users=18420,
            ),
            play_previous_build=BuildStabilityMetrics(
                label="Previous Build",
                version_code="141",
                crash_rate_pct=0.72,
                user_perceived_crash_rate_pct=0.50,
                anr_rate_pct=0.28,
                user_perceived_anr_rate_pct=0.19,
                distinct_users=21500,
            ),
            play_overall=BuildStabilityMetrics(
                label="Overall",
                crash_rate_pct=1.15,
                user_perceived_crash_rate_pct=0.92,
                anr_rate_pct=0.41,
                user_perceived_anr_rate_pct=0.29,
                distinct_users=142500,
            ),
            firebase_current_build=BuildStabilityMetrics(
                label="Current Build",
                version_code="142",
                version_name="1.4.2",
                fatal_crashes=154,
                anr_events=41,
                affected_users=119,
            ),
            firebase_previous_build=BuildStabilityMetrics(
                label="Previous Build",
                version_code="141",
                version_name="1.4.1",
                fatal_crashes=120,
                anr_events=33,
                affected_users=95,
            ),
            firebase_overall=BuildStabilityMetrics(
                label="Overall",
                fatal_crashes=1638,
                anr_events=412,
                affected_users=1290,
            ),
        ),
        GameStabilityReport(
            game_name="Jumbo Tile Blast",
            package_name="com.quriousbit.jumbotileblast",
            lookback_days=lookback_days,
            platform="iOS",
            firebase_current_build=BuildStabilityMetrics(
                label="Current Build",
                version_code="142",
                version_name="1.4.2",
                fatal_crashes=28,
                anr_events=0,
                affected_users=24,
            ),
            firebase_overall=BuildStabilityMetrics(
                label="Overall",
                fatal_crashes=310,
                anr_events=0,
                affected_users=245,
            ),
        ),
    ]


def collect_auto_discovered_reports(
    config: dict[str, Any],
    credentials_path: str,
    lookback_days: int,
    default_fb_project: str,
    default_bq_dataset: str,
) -> list[GameStabilityReport]:
    """Auto-discover all Play Console apps and all Firebase Crashlytics Android/iOS tables."""
    reports_by_key: dict[tuple[str, str], GameStabilityReport] = {}
    overrides = {
        (g["package_name"], g.get("platform", "Android")): g
        for g in config.get("games", [])
        if g.get("package_name")
    }

    # 1. Google Play Console: discover and query all apps.
    play_names: dict[str, str] = {}
    try:
        play_client = PlayConsoleClient(credentials_path)
        play_apps = play_client.list_all_apps()
        for app in play_apps:
            pkg = app["package_name"]
            play_names[pkg] = app["name"]
            override = overrides.get((pkg, "Android"), {})
            if override.get("enabled") is False:
                continue

            report = GameStabilityReport(
                game_name=override.get("name") or app["name"],
                package_name=pkg,
                lookback_days=lookback_days,
                platform="Android",
            )
            try:
                overall, current, previous = play_client.fetch_game_metrics(
                    package_name=pkg,
                    lookback_days=lookback_days,
                    current_version_code=override.get("current_version_code"),
                )
                report.play_overall = overall
                report.play_current_build = current
                report.play_previous_build = previous
            except Exception as exc:
                report.errors.append(f"Play Console error: {exc}")

            if config.get("skip_zero_user_apps", False) and (
                report.play_overall is None or report.play_overall.distinct_users == 0
            ) and not report.errors:
                continue

            reports_by_key[(pkg, "Android")] = report
    except Exception as exc:
        reports_by_key[("play_console", "Android")] = GameStabilityReport(
            game_name="Google Play Console",
            package_name="auto-discovery",
            lookback_days=lookback_days,
            platform="Android",
            errors=[f"Failed to list Play Console apps: {exc}"],
        )

    # 2. Firebase Crashlytics (BigQuery): discover and query all Android & iOS tables.
    if default_fb_project and default_bq_dataset:
        try:
            bq_client = FirebaseCrashlyticsClient(credentials_path, default_fb_project)
            fb_apps = bq_client.list_all_apps(dataset=default_bq_dataset)
            sessions_tables = bq_client.list_sessions_tables(sessions_dataset="firebase_sessions")
            for fb_app in fb_apps:
                pkg = fb_app["package_name"]
                platform = fb_app["platform"]
                table_id = fb_app["table_id"]
                override = overrides.get((pkg, platform), {})
                if override.get("enabled") is False:
                    continue

                key = (pkg, platform)
                if key not in reports_by_key:
                    reports_by_key[key] = GameStabilityReport(
                        game_name=override.get("name") or play_names.get(pkg) or pkg,
                        package_name=pkg,
                        lookback_days=lookback_days,
                        platform=platform,
                    )

                report = reports_by_key[key]
                detected_ver = override.get("current_version_code") or (
                    report.play_current_build.version_code if report.play_current_build else None
                )
                try:
                    fb_overall, fb_current, fb_previous = bq_client.fetch_table_metrics(
                        table_name=table_id,
                        dataset=default_bq_dataset,
                        lookback_days=lookback_days,
                        current_version_code=detected_ver,
                        sessions_table_name=sessions_tables.get((pkg, platform)),
                    )
                    report.firebase_overall = fb_overall
                    report.firebase_current_build = fb_current
                    report.firebase_previous_build = fb_previous
                except Exception as exc:
                    report.errors.append(f"Firebase BigQuery error: {exc}")

                if (
                    config.get("skip_zero_user_apps", False)
                    and report.play_overall is None
                    and (report.firebase_overall is None or (report.firebase_overall.affected_users or 0) == 0)
                    and not report.errors
                ):
                    reports_by_key.pop(key, None)
        except Exception as exc:
            reports_by_key[("firebase_crashlytics", "All")] = GameStabilityReport(
                game_name="Firebase Crashlytics",
                package_name=default_fb_project,
                lookback_days=lookback_days,
                platform="Android/iOS",
                errors=[f"Failed to list Crashlytics BigQuery tables: {exc}"],
            )

    return sorted(reports_by_key.values(), key=lambda r: (r.game_name.lower(), r.platform))


def collect_configured_reports(
    config: dict[str, Any],
    credentials_path: str,
    lookback_days: int,
    default_firebase_project: str,
) -> list[GameStabilityReport]:
    """Query only the explicit games listed in games.json."""
    play_client = PlayConsoleClient(credentials_path)
    bq_clients: dict[str, FirebaseCrashlyticsClient] = {}
    reports: list[GameStabilityReport] = []

    for game in config.get("games", []):
        if not game.get("enabled", True):
            continue

        platform = game.get("platform", "Android")
        report = GameStabilityReport(
            game_name=game["name"],
            package_name=game["package_name"],
            lookback_days=lookback_days,
            platform=platform,
        )
        version_code = game.get("current_version_code")

        if platform.lower() == "android":
            try:
                overall, current, previous = play_client.fetch_game_metrics(
                    package_name=game["package_name"],
                    lookback_days=lookback_days,
                    current_version_code=version_code,
                )
                report.play_overall = overall
                report.play_current_build = current
                report.play_previous_build = previous
            except Exception as exc:
                report.errors.append(f"Play Console error: {exc}")

        fb_project = game.get("firebase_project_id") or default_firebase_project
        bq_dataset = game.get("bigquery_dataset")
        if fb_project and bq_dataset:
            try:
                if fb_project not in bq_clients:
                    bq_clients[fb_project] = FirebaseCrashlyticsClient(credentials_path, fb_project)
                detected_ver = version_code or (
                    report.play_current_build.version_code if report.play_current_build else None
                )
                fb_overall, fb_current, fb_previous = bq_clients[fb_project].fetch_game_metrics(
                    package_name=game["package_name"],
                    dataset=bq_dataset,
                    lookback_days=lookback_days,
                    current_version_code=detected_ver,
                    platform=platform,
                )
                report.firebase_overall = fb_overall
                report.firebase_current_build = fb_current
                report.firebase_previous_build = fb_previous
            except Exception as exc:
                report.errors.append(f"Firebase BigQuery error: {exc}")

        reports.append(report)

    return reports


def main() -> int:
    load_dotenv()

    parser = argparse.ArgumentParser(description="Send Play Console & Firebase Crashlytics alerts to Slack.")
    parser.add_argument("--config", default="games.json", help="Path to games configuration JSON.")
    parser.add_argument("--dry-run", action="store_true", help="Print Slack payload without sending.")
    parser.add_argument("--mock", action="store_true", help="Use mock metrics instead of querying Google APIs.")
    args = parser.parse_args()

    config = load_config(Path(args.config))
    thresholds = config.get("thresholds", {})
    crash_threshold = float(thresholds.get("crash_rate_pct", 1.09))
    anr_threshold = float(thresholds.get("anr_rate_pct", 0.47))

    lookback_days = int(os.getenv("LOOKBACK_DAYS", "7"))
    alert_only = os.getenv("ALERT_ONLY_ON_THRESHOLD", "false").lower() == "true"
    webhook_url = os.getenv("SLACK_WEBHOOK_URL", "")
    credentials_path = os.getenv("GOOGLE_APPLICATION_CREDENTIALS", "./service-account.json")
    default_fb_project = os.getenv("FIREBASE_PROJECT_ID", "jumbo-tileblast")
    default_bq_dataset = config.get("firebase_bigquery_dataset", "firebase_crashlytics")

    if args.mock:
        reports = build_mock_reports(config, lookback_days)
    else:
        if not Path(credentials_path).is_file():
            print(
                f"Error: Service account JSON not found at '{credentials_path}'.\n"
                "Copy your 'play-reviews-reader@quriousbit-dashboard.iam.gserviceaccount.com' "
                "JSON key to 'c:\\crashes_anr_alert\\service-account.json' or set "
                "GOOGLE_APPLICATION_CREDENTIALS in .env to its full path."
            )
            return 1

        if config.get("auto_discover", True):
            reports = collect_auto_discovered_reports(
                config=config,
                credentials_path=credentials_path,
                lookback_days=lookback_days,
                default_fb_project=default_fb_project,
                default_bq_dataset=default_bq_dataset,
            )
        else:
            reports = collect_configured_reports(
                config=config,
                credentials_path=credentials_path,
                lookback_days=lookback_days,
                default_firebase_project=default_fb_project,
            )

    if alert_only and not any_threshold_breached(reports, crash_threshold, anr_threshold):
        print("No thresholds breached and ALERT_ONLY_ON_THRESHOLD=true; skipping Slack alert.")
        return 0

    payloads = build_slack_payloads(reports, crash_threshold, anr_threshold)

    if args.dry_run:
        print(json.dumps(payloads, indent=2))
        return 0

    for payload in payloads:
        send_slack_alert(webhook_url, payload)
    print(f"Sent stability report for {len(reports)} game(s) across {len(payloads)} Slack message(s).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
