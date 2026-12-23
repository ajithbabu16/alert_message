"""Firebase Crashlytics BigQuery export client for Android & iOS Crash & ANR metrics."""

from __future__ import annotations

from typing import Any, Optional

from google.cloud import bigquery
from google.oauth2 import service_account

from src.models import BuildStabilityMetrics


def _package_to_crashlytics_table(package_name: str, platform: str = "ANDROID") -> str:
    """Convert Android package name or iOS bundle ID to Crashlytics BigQuery table name."""
    sanitized = package_name.replace(".", "_").replace("-", "_")
    return f"{sanitized}_{platform.upper()}"


def parse_crashlytics_table_name(table_id: str) -> Optional[tuple[str, str]]:
    """Parse `<pkg_underscored>_ANDROID[_REALTIME]` or `_IOS[_REALTIME]` into `(package_name, platform)`."""
    for suffix, platform in (
        ("_ANDROID_REALTIME", "Android"),
        ("_IOS_REALTIME", "iOS"),
        ("_ANDROID", "Android"),
        ("_IOS", "iOS"),
    ):
        if table_id.endswith(suffix):
            return table_id[: -len(suffix)].replace("_", "."), platform
    return None


class FirebaseCrashlyticsClient:
    """Queries overall and current-build Crashlytics fatal & ANR counts from BigQuery."""

    def __init__(self, credentials_path: str, project_id: str) -> None:
        creds = service_account.Credentials.from_service_account_file(credentials_path)
        job_project = getattr(creds, "project_id", None) or project_id
        self.client = bigquery.Client(project=job_project, credentials=creds)
        self.project_id = project_id

    def list_sessions_tables(self, sessions_dataset: str = "firebase_sessions") -> dict[tuple[str, str], str]:
        """Return available Firebase Sessions tables keyed by `(package_name, platform)`."""
        by_key: dict[tuple[str, str], str] = {}
        try:
            for table in self.client.list_tables(f"{self.project_id}.{sessions_dataset}"):
                parsed = parse_crashlytics_table_name(table.table_id)
                if not parsed:
                    continue
                key = parsed
                is_realtime = table.table_id.endswith("_REALTIME")
                if key not in by_key or is_realtime:
                    by_key[key] = table.table_id
        except Exception:
            # Sessions dataset may not be enabled or shared yet; degrade gracefully.
            return {}
        return by_key

    def _query_session_users(
        self,
        sessions_table_name: str,
        sessions_dataset: str,
        lookback_days: int,
        build_version: Optional[str] = None,
    ) -> Optional[int]:
        """Query total distinct users from Firebase Sessions BigQuery export."""
        table_ref = f"`{self.project_id}.{sessions_dataset}.{sessions_table_name}`"
        build_filter = ""
        params = [bigquery.ScalarQueryParameter("lookback_days", "INT64", lookback_days)]
        if build_version is not None:
            build_filter = "AND application.build_version = @version_code"
            params.append(bigquery.ScalarQueryParameter("version_code", "STRING", str(build_version)))

        query = f"""
        SELECT COUNT(DISTINCT installation_uuid) AS total_users
        FROM {table_ref}
        WHERE event_timestamp >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL @lookback_days DAY)
        {build_filter}
        """
        try:
            rows = list(
                self.client.query(
                    query,
                    job_config=bigquery.QueryJobConfig(query_parameters=params),
                ).result()
            )
            return int(rows[0].total_users) if rows else 0
        except Exception:
            return None

    def list_all_apps(self, dataset: str = "firebase_crashlytics") -> list[dict[str, str]]:
        """Discover all Android & iOS Crashlytics tables, preferring `_REALTIME` tables."""
        by_key: dict[tuple[str, str], dict[str, str]] = {}
        for table in self.client.list_tables(f"{self.project_id}.{dataset}"):
            parsed = parse_crashlytics_table_name(table.table_id)
            if not parsed:
                continue
            pkg, platform = parsed
            key = (pkg, platform)
            is_realtime = table.table_id.endswith("_REALTIME")
            if key not in by_key or is_realtime:
                by_key[key] = {
                    "table_id": table.table_id,
                    "package_name": pkg,
                    "platform": platform,
                }
        return list(by_key.values())

    def fetch_table_metrics(
        self,
        table_name: str,
        dataset: str = "firebase_crashlytics",
        lookback_days: int = 7,
        current_version_code: Optional[str] = None,
        sessions_table_name: Optional[str] = None,
        sessions_dataset: str = "firebase_sessions",
    ) -> tuple[BuildStabilityMetrics, Optional[BuildStabilityMetrics], Optional[BuildStabilityMetrics]]:
        """Return (overall, current_build, previous_build) for a Crashlytics BigQuery table."""
        table_ref = f"`{self.project_id}.{dataset}.{table_name}`"

        overall_query = f"""
        SELECT
            COUNTIF(error_type = 'FATAL' OR (is_fatal = TRUE AND error_type != 'ANR')) AS fatal_crashes,
            COUNTIF(error_type = 'ANR') AS anr_events,
            COUNT(DISTINCT installation_uuid) AS affected_users,
            COUNT(DISTINCT IF(error_type = 'FATAL' OR (is_fatal = TRUE AND error_type != 'ANR'), installation_uuid, NULL)) AS fatal_users,
            COUNT(DISTINCT IF(error_type = 'ANR', installation_uuid, NULL)) AS anr_users
        FROM {table_ref}
        WHERE event_timestamp >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL @lookback_days DAY)
        """
        job_config = bigquery.QueryJobConfig(
            query_parameters=[
                bigquery.ScalarQueryParameter("lookback_days", "INT64", lookback_days),
            ]
        )
        overall_rows = list(self.client.query(overall_query, job_config=job_config).result())
        overall_row = overall_rows[0] if overall_rows else None

        overall_fatal_users = int(overall_row.fatal_users) if overall_row else 0
        overall_cf_pct: Optional[float] = None
        if sessions_table_name:
            total_u = self._query_session_users(sessions_table_name, sessions_dataset, lookback_days)
            if total_u and total_u > 0:
                overall_cf_pct = round(max(0.0, (1.0 - (overall_fatal_users / total_u)) * 100.0), 2)

        overall = BuildStabilityMetrics(
            label="Overall",
            fatal_crashes=int(overall_row.fatal_crashes) if overall_row else 0,
            anr_events=int(overall_row.anr_events) if overall_row else 0,
            affected_users=int(overall_row.affected_users) if overall_row else 0,
            fatal_users=overall_fatal_users,
            anr_users=int(overall_row.anr_users) if overall_row else 0,
            crash_free_users_pct=overall_cf_pct,
        )

        build_filter = "AND MOD(SAFE_CAST(application.build_version AS INT64), 2) = 0"
        params = [bigquery.ScalarQueryParameter("lookback_days", "INT64", lookback_days)]
        if current_version_code is not None and str(current_version_code).isdigit():
            build_filter += " AND SAFE_CAST(application.build_version AS INT64) <= @version_code_num"
            params.append(bigquery.ScalarQueryParameter("version_code_num", "INT64", int(current_version_code)))

        build_query = f"""
        SELECT
            application.build_version AS build_version,
            ANY_VALUE(application.display_version) AS display_version,
            COUNTIF(error_type = 'FATAL' OR (is_fatal = TRUE AND error_type != 'ANR')) AS fatal_crashes,
            COUNTIF(error_type = 'ANR') AS anr_events,
            COUNT(DISTINCT installation_uuid) AS affected_users,
            COUNT(DISTINCT IF(error_type = 'FATAL' OR (is_fatal = TRUE AND error_type != 'ANR'), installation_uuid, NULL)) AS fatal_users,
            COUNT(DISTINCT IF(error_type = 'ANR', installation_uuid, NULL)) AS anr_users,
            MAX(event_timestamp) AS last_seen
        FROM {table_ref}
        WHERE event_timestamp >= TIMESTAMP_SUB(CURRENT_TIMESTAMP(), INTERVAL @lookback_days DAY)
        {build_filter}
        GROUP BY build_version
        ORDER BY SAFE_CAST(build_version AS INT64) DESC, last_seen DESC
        LIMIT 2
        """
        build_rows = list(
            self.client.query(
                build_query,
                job_config=bigquery.QueryJobConfig(query_parameters=params),
            ).result()
        )
        if not build_rows:
            return overall, None, None

        def _row_to_build(b: Any, label: str) -> BuildStabilityMetrics:
            build_fatal_users = int(b.fatal_users)
            build_cf_pct: Optional[float] = None
            if sessions_table_name:
                total_build_u = self._query_session_users(
                    sessions_table_name,
                    sessions_dataset,
                    lookback_days,
                    build_version=b.build_version,
                )
                if total_build_u and total_build_u > 0:
                    build_cf_pct = round(max(0.0, (1.0 - (build_fatal_users / total_build_u)) * 100.0), 2)
            return BuildStabilityMetrics(
                label=label,
                version_code=b.build_version,
                version_name=b.display_version,
                fatal_crashes=int(b.fatal_crashes),
                anr_events=int(b.anr_events),
                affected_users=int(b.affected_users),
                fatal_users=build_fatal_users,
                anr_users=int(b.anr_users),
                crash_free_users_pct=build_cf_pct,
            )

        current_build = _row_to_build(build_rows[0], "Current Build")
        previous_build = _row_to_build(build_rows[1], "Previous Build") if len(build_rows) > 1 else None
        return overall, current_build, previous_build

    def fetch_game_metrics(
        self,
        package_name: str,
        dataset: str = "firebase_crashlytics",
        lookback_days: int = 7,
        current_version_code: Optional[str] = None,
        platform: str = "ANDROID",
    ) -> tuple[BuildStabilityMetrics, Optional[BuildStabilityMetrics], Optional[BuildStabilityMetrics]]:
        """Return (overall, current_build, previous_build) by package_name and platform."""
        table_name = _package_to_crashlytics_table(package_name, platform=platform)
        return self.fetch_table_metrics(
            table_name=table_name,
            dataset=dataset,
            lookback_days=lookback_days,
            current_version_code=current_version_code,
        )
