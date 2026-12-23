"""Freshworks CRM Messaging (Freshchat) hourly/59-minute Slack watcher."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import requests

IST = timezone(timedelta(hours=5, minutes=30))

GAME_NAMES: dict[str, str] = {
    "1": "Block Blitz",
    "2": "Screw Pop",
    "3": "CodeWords (Cryptogram)",
    "4": "Associations",
    "5": "Zen Crostics",
    "6": "Arrow Crossword",
    "7": "Cozy Words",
    "8": "WordCraft",
}

DEFAULT_STATE_FILE = Path("state/freshchat_state.json")


def parse_timestamp(raw: Optional[str]) -> Optional[datetime]:
    """Parse ISO-8601 timestamp string into timezone-aware UTC datetime."""
    if not raw:
        return None
    text = raw.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def resolve_game_name(custom_field: dict[str, Any]) -> str:
    gid = custom_field.get("cf_gid")
    if gid is None or str(gid).strip() == "":
        return "Freshchat Web/Mobile"
    gid_str = str(gid).strip()
    return GAME_NAMES.get(gid_str, f"Game ID {gid_str}")


def load_state(state_file: Path) -> tuple[Optional[datetime], set[str]]:
    if not state_file.is_file():
        return None, set()
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
        last_checked = parse_timestamp(data.get("last_checked_at"))
        notified = set(data.get("notified_keys", []))
        return last_checked, notified
    except Exception:
        return None, set()


def save_state(state_file: Path, last_checked_at: datetime, notified_keys: set[str]) -> None:
    state_file.parent.mkdir(parents=True, exist_ok=True)
    # Keep state file bounded to the 2,000 most recent keys.
    keys_list = sorted(notified_keys)[-2000:]
    payload = {
        "last_checked_at": last_checked_at.astimezone(timezone.utc).isoformat(),
        "notified_keys": keys_list,
    }
    state_file.write_text(json.dumps(payload, indent=2), encoding="utf-8")


class FreshchatClient:
    """Reads recent contacts and conversation timeline events from Freshworks CRM."""

    def __init__(self, domain: str, api_key: str, account_id: str) -> None:
        self.domain = domain.strip().removeprefix("https://").removeprefix("http://").rstrip("/")
        self.api_key = api_key.strip()
        self.account_id = account_id.strip()
        self.headers = {
            "Authorization": f"Token token={self.api_key}",
            "Accept": "application/json",
            "Content-Type": "application/json",
        }

    def get_recent_contacts(self, per_page: int = 50) -> list[dict[str, Any]]:
        url = (
            f"https://{self.domain}/crm/sales/api/contacts/view/all"
            f"?page=1&per_page={per_page}&sort=updated_at&sort_type=desc"
        )
        resp = requests.get(url, headers=self.headers, timeout=20)
        resp.raise_for_status()
        return resp.json().get("contacts", [])

    def get_contact_timeline(self, contact_id: int | str) -> list[dict[str, Any]]:
        url = f"https://{self.domain}/crm/sales/api/contacts/{contact_id}/timeline_feeds"
        resp = requests.get(url, headers=self.headers, timeout=20)
        resp.raise_for_status()
        return resp.json().get("timeline_feeds", [])

    def build_conversation_url(self, contact_id: int | str, conv_id: Optional[str]) -> str:
        if conv_id:
            return f"https://{self.domain}/crm/messaging/a/{self.account_id}/inbox/0/0/conversation/{conv_id}"
        return f"https://{self.domain}/crm/sales/contacts/{contact_id}"


def collect_new_conversations(
    client: FreshchatClient,
    cutoff_dt: datetime,
    notified_keys: set[str],
    per_page: int = 50,
) -> list[dict[str, Any]]:
    """Return new Freshchat conversation items strictly after `cutoff_dt` and not in `notified_keys`."""
    new_items: list[dict[str, Any]] = []
    contacts = client.get_recent_contacts(per_page=per_page)

    for contact in contacts:
        contact_id = contact.get("id")
        if contact_id is None:
            continue

        contact_updated = parse_timestamp(contact.get("updated_at"))
        # Skip contacts whose latest update is already at or before cutoff_dt.
        if contact_updated is not None and contact_updated <= cutoff_dt:
            continue

        custom_field = contact.get("custom_field") or {}
        timeline = client.get_contact_timeline(contact_id)
        conv_events = [
            ev
            for ev in timeline
            if ev.get("action_type") in ("CONVERSATION_CREATED", "CONVERSATION_RESOLVED")
        ][:5]

        candidates: list[dict[str, Any]] = []
        if conv_events:
            for ev in conv_events:
                action_data = ev.get("action_data") or {}
                conv_id = str(action_data["conversation_id"]) if action_data.get("conversation_id") else None
                raw_ts = action_data.get("event_timestamp") or ev.get("created_at") or contact.get("updated_at")
                candidates.append(
                    {
                        "conv_id": conv_id,
                        "action_type": ev.get("action_type", "CONVERSATION_CREATED"),
                        "subject": action_data.get("subject") or "Player Chat Support",
                        "event_dt": parse_timestamp(raw_ts),
                    }
                )
        else:
            candidates.append(
                {
                    "conv_id": None,
                    "action_type": "CONVERSATION_UPDATED",
                    "subject": "Player Chat Support",
                    "event_dt": contact_updated,
                }
            )

        added_for_contact = False
        for item in candidates:
            conv_id = item["conv_id"]
            alert_key = f"conv_{conv_id}" if conv_id else f"contact_{contact_id}"
            event_dt = item["event_dt"]

            if alert_key in notified_keys:
                continue
            if event_dt is None or event_dt <= cutoff_dt:
                continue

            added_for_contact = True
            device_parts = [
                str(custom_field.get(k) or "").strip()
                for k in ("cf_device_maker", "cf_device_model")
            ]
            device = " ".join(p for p in device_parts if p) or str(custom_field.get("cf_device_type") or "N/A")

            new_items.append(
                {
                    "alert_key": alert_key,
                    "contact_id": contact_id,
                    "conv_id": conv_id,
                    "player_name": contact.get("display_name") or "Unknown Player",
                    "email": contact.get("email") or "N/A",
                    "game": resolve_game_name(custom_field),
                    "device": device,
                    "os_version": str(custom_field.get("cf_os_version") or "N/A"),
                    "level": str(custom_field.get("cf_level") or "N/A"),
                    "coins": str(custom_field.get("cf_coins") or "N/A"),
                    "geo": str(custom_field.get("cf_geo") or "N/A"),
                    "subject": item["subject"],
                    "action_type": item["action_type"],
                    "event_dt": event_dt,
                    "url": client.build_conversation_url(contact_id, conv_id),
                }
            )

        # Follow-up reply on an already-notified open conversation (updated_at > cutoff_dt).
        if not added_for_contact and contact_updated is not None and contact_updated > cutoff_dt:
            latest = candidates[0] if candidates else {}
            conv_id = latest.get("conv_id")
            upd_ts = int(contact_updated.timestamp())
            followup_key = f"conv_{conv_id}_upd_{upd_ts}" if conv_id else f"contact_{contact_id}_upd_{upd_ts}"
            if followup_key not in notified_keys:
                device_parts = [
                    str(custom_field.get(k) or "").strip()
                    for k in ("cf_device_maker", "cf_device_model")
                ]
                device = " ".join(p for p in device_parts if p) or str(custom_field.get("cf_device_type") or "N/A")
                new_items.append(
                    {
                        "alert_key": followup_key,
                        "contact_id": contact_id,
                        "conv_id": conv_id,
                        "player_name": contact.get("display_name") or "Unknown Player",
                        "email": contact.get("email") or "N/A",
                        "game": resolve_game_name(custom_field),
                        "device": device,
                        "os_version": str(custom_field.get("cf_os_version") or "N/A"),
                        "level": str(custom_field.get("cf_level") or "N/A"),
                        "coins": str(custom_field.get("cf_coins") or "N/A"),
                        "geo": str(custom_field.get("cf_geo") or "N/A"),
                        "subject": latest.get("subject") or "Player Chat Support",
                        "action_type": "CONVERSATION_UPDATED",
                        "event_dt": contact_updated,
                        "url": client.build_conversation_url(contact_id, conv_id),
                    }
                )

    # Keep only the most recent event per conversation/contact in this window.
    latest_by_chat: dict[str, dict[str, Any]] = {}
    for item in new_items:
        chat_id = f"conv_{item['conv_id']}" if item["conv_id"] else f"contact_{item['contact_id']}"
        prev = latest_by_chat.get(chat_id)
        if prev is None or item["event_dt"] >= prev["event_dt"]:
            latest_by_chat[chat_id] = item

    deduped = list(latest_by_chat.values())
    deduped.sort(key=lambda x: x["event_dt"])
    return deduped


def _clean_os_version(raw: str) -> str:
    """Shorten verbose OS strings like 'version 27.2.1 (build 24b156)' to '27.2.1'."""
    text = (raw or "").strip()
    if text.lower().startswith("version "):
        text = text[8:].strip()
    if " (" in text:
        text = text.split(" (", 1)[0].strip()
    return text or "N/A"


def _short_player(name: str) -> str:
    """Shorten long UUID-style player names for cleaner Slack cards."""
    text = (name or "Unknown Player").strip()
    if len(text) > 26:
        return text[:23] + "..."
    return text


def build_freshchat_slack_payload(item: dict[str, Any]) -> dict[str, Any]:
    """Build a polished, color-coded Slack card for a Freshchat conversation."""
    ts_ist = item["event_dt"].astimezone(IST).strftime("%a, %d %b %Y · %I:%M %p IST")
    status_meta = {
        "CONVERSATION_CREATED": ("New Chat", "#2563EB"),     # Royal blue
        "CONVERSATION_UPDATED": ("Follow-up", "#F59E0B"),    # Amber
        "CONVERSATION_RESOLVED": ("Resolved", "#16A34A"),    # Green
    }
    status_label, color = status_meta.get(item["action_type"], ("New Chat", "#2563EB"))

    player = _short_player(item["player_name"])
    geo = (item["geo"] or "N/A").upper()
    os_ver = _clean_os_version(item["os_version"])
    device_os = f"{item['device']} ({os_ver})" if os_ver != "N/A" else item["device"]
    level_coins = f"Lv {item['level']}" if item["coins"] == "N/A" else f"Lv {item['level']}  ·  {item['coins']} coins"

    blocks: list[dict[str, Any]] = [
        {
            "type": "header",
            "text": {
                "type": "plain_text",
                "text": f"Freshchat {status_label} — {item['game']}",
                "emoji": False,
            },
        },
        {
            "type": "context",
            "elements": [
                {
                    "type": "mrkdwn",
                    "text": f"*{ts_ist}*  ·  Region: *{geo}*",
                }
            ],
        },
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Player*\n{player}"},
                {"type": "mrkdwn", "text": f"*Email*\n{item['email']}"},
                {"type": "mrkdwn", "text": f"*Device / OS*\n{device_os}"},
                {"type": "mrkdwn", "text": f"*Progress*\n{level_coins}"},
            ],
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": f"*Topic:* `{item['subject']}`",
            },
            "accessory": {
                "type": "button",
                "text": {"type": "plain_text", "text": "Open in Freshchat", "emoji": False},
                "url": item["url"],
                "style": "primary",
            },
        },
    ]

    return {
        "attachments": [
            {
                "color": color,
                "blocks": blocks,
            }
        ]
    }


def sync_freshchat_to_slack(
    domain: str,
    api_key: str,
    account_id: str,
    webhook_url: str,
    state_file: Path = DEFAULT_STATE_FILE,
    lookback_minutes: int = 59,
    dry_run: bool = False,
    now_utc: Optional[datetime] = None,
) -> dict[str, int]:
    """Poll Freshchat for new conversations after the last checked timestamp and alert Slack."""
    run_time = (now_utc or datetime.now(timezone.utc)).astimezone(timezone.utc)
    last_checked, notified_keys = load_state(state_file)
    cutoff_dt = last_checked if last_checked is not None else (run_time - timedelta(minutes=lookback_minutes))

    client = FreshchatClient(domain=domain, api_key=api_key, account_id=account_id)
    new_items = collect_new_conversations(client=client, cutoff_dt=cutoff_dt, notified_keys=notified_keys)

    sent_count = 0
    for item in new_items:
        payload = build_freshchat_slack_payload(item)
        if dry_run:
            print(json.dumps(payload, indent=2))
            sent_count += 1
        else:
            if not webhook_url:
                raise ValueError("FRESHCHAT_SLACK_WEBHOOK_URL is not configured.")
            resp = requests.post(webhook_url, json=payload, timeout=15)
            resp.raise_for_status()
            notified_keys.add(item["alert_key"])
            sent_count += 1

    if not dry_run:
        save_state(state_file=state_file, last_checked_at=run_time, notified_keys=notified_keys)

    return {"new_alerts": sent_count, "checked_window_minutes": int((run_time - cutoff_dt).total_seconds() // 60)}
