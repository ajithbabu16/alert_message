"""Unit tests for Play Console metric aggregation, Firebase table parsing, and Slack formatting."""

from src.firebase_crashlytics import parse_crashlytics_table_name
from src.models import BuildStabilityMetrics, GameStabilityReport
from src.play_console import _weighted_rate_pct
from src.slack_notifier import any_threshold_breached, build_slack_payload, build_slack_payloads


def test_weighted_rate_pct():
    rows = [
        {
            "metrics": [
                {"metric": "crashRate", "decimalValue": {"value": "0.0100"}},
                {"metric": "distinctUsers", "int64Value": "100"},
            ]
        },
        {
            "metrics": [
                {"metric": "crashRate", "decimalValue": {"value": "0.0200"}},
                {"metric": "distinctUsers", "int64Value": "300"},
            ]
        },
    ]
    rate_pct, total_users = _weighted_rate_pct(rows, "crashRate")
    assert total_users == 400
    assert rate_pct == 1.75


def test_parse_crashlytics_table_name():
    assert parse_crashlytics_table_name("com_quriousbit_jumbotileblast_ANDROID") == (
        "com.quriousbit.jumbotileblast",
        "Android",
    )
    assert parse_crashlytics_table_name("com_quriousbit_jumbotileblast_IOS") == (
        "com.quriousbit.jumbotileblast",
        "iOS",
    )
    assert parse_crashlytics_table_name("com_quriousbit_arrow_crossword_ANDROID_REALTIME") == (
        "com.quriousbit.arrow.crossword",
        "Android",
    )
    assert parse_crashlytics_table_name("com_quriousbit_arrow_crossword_IOS_REALTIME") == (
        "com.quriousbit.arrow.crossword",
        "iOS",
    )
    assert parse_crashlytics_table_name("unrelated_table") is None


def test_threshold_breached_and_slack_payload():
    report = GameStabilityReport(
        game_name="Jumbo Tile Blast",
        package_name="com.quriousbit.jumbotileblast",
        lookback_days=7,
        platform="Android",
        play_current_build=BuildStabilityMetrics(
            label="Current Build",
            version_code="142",
            crash_rate_pct=1.50,
            user_perceived_crash_rate_pct=1.20,
            anr_rate_pct=0.30,
            user_perceived_anr_rate_pct=0.20,
            distinct_users=5000,
        ),
        play_overall=BuildStabilityMetrics(
            label="Overall",
            crash_rate_pct=0.80,
            user_perceived_crash_rate_pct=0.60,
            anr_rate_pct=0.25,
            user_perceived_anr_rate_pct=0.15,
            distinct_users=50000,
        ),
    )

    assert any_threshold_breached([report], crash_threshold=1.09, anr_threshold=0.47) is True
    assert any_threshold_breached([report], crash_threshold=2.0, anr_threshold=0.47) is False

    payload = build_slack_payload([report], crash_threshold=1.09, anr_threshold=0.47)
    assert "blocks" in payload
    header_text = payload["blocks"][0]["text"]["text"]
    body_text = payload["blocks"][2]["text"]["text"]
    assert "Game Stability Report" in header_text
    assert "Jumbo Tile Blast" in body_text
    assert "v142" in body_text
    assert "1.20%" in body_text
    assert "ALERT" in body_text


def test_slack_payload_chunking_for_many_games():
    reports = [
        GameStabilityReport(
            game_name=f"Game {i}",
            package_name=f"com.quriousbit.game{i}",
            lookback_days=7,
            platform="iOS",
            firebase_overall=BuildStabilityMetrics(
                label="Overall",
                fatal_crashes=i,
                anr_events=0,
                affected_users=i,
            ),
        )
        for i in range(25)
    ]
    payloads = build_slack_payloads(reports, crash_threshold=1.09, anr_threshold=0.47)
    assert len(payloads) == 2
    assert "(1/2)" in payloads[0]["blocks"][0]["text"]["text"]
    assert "(2/2)" in payloads[1]["blocks"][0]["text"]["text"]
