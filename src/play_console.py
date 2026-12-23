"""Google Play Developer Reporting API client for Crash & ANR metrics."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from google.oauth2 import service_account
from googleapiclient.discovery import build

from src.models import BuildStabilityMetrics

PLAY_REPORTING_SCOPE = "https://www.googleapis.com/auth/playdeveloperreporting"


def _to_api_date(dt: datetime) -> dict[str, int]:
    return {"year": dt.year, "month": dt.month, "day": dt.day}


def _extract_metric_value(metric_entry: dict[str, Any]) -> float:
    """Extract numeric value from a Play Reporting API MetricValue object."""
    if "decimalValue" in metric_entry:
        return float(metric_entry["decimalValue"].get("value", 0.0))
    if "int64Value" in metric_entry:
        return float(metric_entry["int64Value"])
    return 0.0


def _weighted_rate_pct(rows: list[dict[str, Any]], metric_name: str) -> tuple[Optional[float], int]:
    """Compute user-weighted rate percentage across daily metric rows."""
    total_users = 0
    weighted_sum = 0.0
    has_metric = False

    for row in rows:
        metrics = {m["metric"]: _extract_metric_value(m) for m in row.get("metrics", [])}
        users = int(metrics.get("distinctUsers", 0))
        if metric_name in metrics:
            has_metric = True
            weight = users if users > 0 else 1
            weighted_sum += metrics[metric_name] * 100.0 * weight
            total_users += weight

    if not has_metric or total_users == 0:
        return None, 0

    actual_users = sum(
        int(
            next(
                (_extract_metric_value(m) for m in r.get("metrics", []) if m["metric"] == "distinctUsers"),
                0,
            )
        )
        for r in rows
    )
    return round(weighted_sum / total_users, 4), actual_users


def _extract_dimension(row: dict[str, Any], dimension_name: str) -> Optional[str]:
    for dim in row.get("dimensions", []):
        if dim.get("dimension") == dimension_name:
            if "stringValue" in dim:
                return dim["stringValue"]
            if "int64Value" in dim:
                return str(dim["int64Value"])
    return None


class PlayConsoleClient:
    """Queries overall and per-versionCode crash & ANR rates from Play Console."""

    def __init__(self, credentials_path: str) -> None:
        creds = service_account.Credentials.from_service_account_file(
            credentials_path,
            scopes=[PLAY_REPORTING_SCOPE],
        )
        self.service = build("playdeveloperreporting", "v1beta1", credentials=creds, cache_discovery=False)

    def list_all_apps(self) -> list[dict[str, str]]:
        """Discover all Play Console apps accessible to this service account."""
        apps: list[dict[str, str]] = []
        page_token: Optional[str] = None

        while True:
            kwargs: dict[str, Any] = {"pageSize": 100}
            if page_token:
                kwargs["pageToken"] = page_token
            resp = self.service.apps().search(**kwargs).execute(num_retries=3)
            for app in resp.get("apps", []):
                pkg = app.get("packageName") or app.get("name", "").removeprefix("apps/")
                if pkg:
                    apps.append(
                        {
                            "package_name": pkg,
                            "name": app.get("displayName") or pkg,
                        }
                    )
            page_token = resp.get("nextPageToken")
            if not page_token:
                break

        return apps

    def _query_metric_set(
        self,
        resource_type: str,
        package_name: str,
        metrics: list[str],
        lookback_days: int,
        dimensions: Optional[list[str]] = None,
    ) -> list[dict[str, Any]]:
        # Play Developer Reporting API data typically lags by ~2 days.
        end_dt = datetime.now(timezone.utc) - timedelta(days=2)
        start_dt = end_dt - timedelta(days=max(lookback_days - 1, 0))

        body: dict[str, Any] = {
            "timelineSpec": {
                "aggregationPeriod": "DAILY",
                "startTime": _to_api_date(start_dt),
                "endTime": _to_api_date(end_dt),
            },
            "metrics": metrics,
            "pageSize": 1000,
        }
        if dimensions:
            body["dimensions"] = dimensions

        vitals = self.service.vitals()
        if resource_type == "crashrate":
            request = vitals.crashrate().query(
                name=f"apps/{package_name}/crashRateMetricSet",
                body=body,
            )
        elif resource_type == "anrrate":
            request = vitals.anrrate().query(
                name=f"apps/{package_name}/anrRateMetricSet",
                body=body,
            )
        else:
            raise ValueError(f"Unsupported resource_type: {resource_type}")

        response = request.execute(num_retries=3)
        return response.get("rows", [])

    def fetch_game_metrics(
        self,
        package_name: str,
        lookback_days: int = 7,
        current_version_code: Optional[str] = None,
    ) -> tuple[BuildStabilityMetrics, Optional[BuildStabilityMetrics], Optional[BuildStabilityMetrics]]:
        """Return (overall_metrics, current_build_metrics, previous_build_metrics) from Play Console."""
        crash_overall_rows = self._query_metric_set(
            "crashrate",
            package_name,
            ["crashRate", "userPerceivedCrashRate", "distinctUsers"],
            lookback_days,
        )
        anr_overall_rows = self._query_metric_set(
            "anrrate",
            package_name,
            ["anrRate", "userPerceivedAnrRate", "distinctUsers"],
            lookback_days,
        )

        crash_pct, crash_users = _weighted_rate_pct(crash_overall_rows, "crashRate")
        up_crash_pct, _ = _weighted_rate_pct(crash_overall_rows, "userPerceivedCrashRate")
        anr_pct, anr_users = _weighted_rate_pct(anr_overall_rows, "anrRate")
        up_anr_pct, _ = _weighted_rate_pct(anr_overall_rows, "userPerceivedAnrRate")

        overall = BuildStabilityMetrics(
            label="Overall",
            crash_rate_pct=crash_pct,
            user_perceived_crash_rate_pct=up_crash_pct,
            anr_rate_pct=anr_pct,
            user_perceived_anr_rate_pct=up_anr_pct,
            distinct_users=max(crash_users, anr_users),
        )

        # Query per-versionCode breakdown to get current and previous builds.
        crash_ver_rows = self._query_metric_set(
            "crashrate",
            package_name,
            ["crashRate", "userPerceivedCrashRate", "distinctUsers"],
            lookback_days,
            dimensions=["versionCode"],
        )
        anr_ver_rows = self._query_metric_set(
            "anrrate",
            package_name,
            ["anrRate", "userPerceivedAnrRate", "distinctUsers"],
            lookback_days,
            dimensions=["versionCode"],
        )

        versions = sorted(
            {
                v
                for r in crash_ver_rows + anr_ver_rows
                if (v := _extract_dimension(r, "versionCode")) is not None
                and (not v.isdigit() or int(v) % 2 == 0)
            },
            key=lambda x: int(x) if x.isdigit() else -1,
            reverse=True,
        )

        target_version = str(current_version_code) if current_version_code is not None else (versions[0] if versions else None)
        if target_version is None:
            return overall, None, None

        def _metrics_for(version: str, label: str) -> BuildStabilityMetrics:
            c_rows = [r for r in crash_ver_rows if _extract_dimension(r, "versionCode") == version]
            a_rows = [r for r in anr_ver_rows if _extract_dimension(r, "versionCode") == version]
            c_pct, c_users = _weighted_rate_pct(c_rows, "crashRate")
            up_c_pct, _ = _weighted_rate_pct(c_rows, "userPerceivedCrashRate")
            a_pct, a_users = _weighted_rate_pct(a_rows, "anrRate")
            up_a_pct, _ = _weighted_rate_pct(a_rows, "userPerceivedAnrRate")
            return BuildStabilityMetrics(
                label=label,
                version_code=version,
                crash_rate_pct=c_pct,
                user_perceived_crash_rate_pct=up_c_pct,
                anr_rate_pct=a_pct,
                user_perceived_anr_rate_pct=up_a_pct,
                distinct_users=max(c_users, a_users),
            )

        current_build = _metrics_for(target_version, "Current Build")

        previous_version: Optional[str] = None
        if target_version.isdigit():
            target_num = int(target_version)
            candidates = [v for v in versions if v.isdigit() and int(v) < target_num]
            previous_version = candidates[0] if candidates else None
        else:
            candidates = [v for v in versions if v != target_version]
            previous_version = candidates[0] if candidates else None

        previous_build = _metrics_for(previous_version, "Previous Build") if previous_version else None
        return overall, current_build, previous_build
