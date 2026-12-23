"""Shared data models for game stability metrics."""

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class BuildStabilityMetrics:
    """Crash and ANR metrics for a specific build or overall app."""

    label: str
    version_code: Optional[str] = None
    version_name: Optional[str] = None
    crash_rate_pct: Optional[float] = None
    user_perceived_crash_rate_pct: Optional[float] = None
    anr_rate_pct: Optional[float] = None
    user_perceived_anr_rate_pct: Optional[float] = None
    distinct_users: int = 0
    fatal_crashes: Optional[int] = None
    anr_events: Optional[int] = None
    affected_users: Optional[int] = None
    fatal_users: Optional[int] = None
    anr_users: Optional[int] = None
    crash_free_users_pct: Optional[float] = None


@dataclass
class GameStabilityReport:
    """Combined stability report for a single game/platform."""

    game_name: str
    package_name: str
    lookback_days: int
    platform: str = "Android"
    play_overall: Optional[BuildStabilityMetrics] = None
    play_current_build: Optional[BuildStabilityMetrics] = None
    play_previous_build: Optional[BuildStabilityMetrics] = None
    firebase_overall: Optional[BuildStabilityMetrics] = None
    firebase_current_build: Optional[BuildStabilityMetrics] = None
    firebase_previous_build: Optional[BuildStabilityMetrics] = None
    errors: list[str] = field(default_factory=list)
