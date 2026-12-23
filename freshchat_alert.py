"""CLI entrypoint for hourly/59-minute Freshchat-to-Slack alert polling."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

from dotenv import load_dotenv

from src.freshchat_watcher import DEFAULT_STATE_FILE, sync_freshchat_to_slack


def main() -> int:
    load_dotenv()

    parser = argparse.ArgumentParser(description="Poll Freshchat for new conversations and alert Slack.")
    parser.add_argument("--dry-run", action="store_true", help="Print Slack payloads without sending or updating state.")
    parser.add_argument(
        "--lookback-minutes",
        type=int,
        default=int(os.getenv("FRESHCHAT_LOOKBACK_MINUTES", "59")),
        help="Initial lookback window in minutes when no state file exists yet (default: 59).",
    )
    args = parser.parse_args()

    domain = os.getenv("FRESHCHAT_DOMAIN", "quriousbit.myfreshworks.com")
    api_key = os.getenv("FRESHCHAT_API_KEY") or os.getenv("FRESHCHAT_API_TOKEN", "")
    account_id = os.getenv("FRESHCHAT_ACCOUNT_ID", "1066405154130663")
    webhook_url = os.getenv("SLACK_WEBHOOK_URL") or os.getenv("FRESHCHAT_SLACK_WEBHOOK_URL", "")
    state_file = Path(os.getenv("FRESHCHAT_STATE_FILE", str(DEFAULT_STATE_FILE)))

    if not api_key:
        print("Error: FRESHCHAT_API_KEY is not set in .env or environment variables.")
        return 1

    result = sync_freshchat_to_slack(
        domain=domain,
        api_key=api_key,
        account_id=account_id,
        webhook_url=webhook_url,
        state_file=state_file,
        lookback_minutes=args.lookback_minutes,
        dry_run=args.dry_run,
    )
    print(
        f"Freshchat check complete: {result['new_alerts']} new alert(s) "
        f"(window: {result['checked_window_minutes']} min)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
