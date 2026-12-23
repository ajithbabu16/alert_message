"""Unit tests for Freshchat hourly/59-minute watcher and deduplication."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

from src.freshchat_watcher import (
    build_freshchat_slack_payload,
    collect_new_conversations,
    load_state,
    resolve_game_name,
    save_state,
)


class _FakeFreshchatClient:
    def __init__(self, contacts, timelines):
        self._contacts = contacts
        self._timelines = timelines

    def get_recent_contacts(self, per_page: int = 50):
        return self._contacts

    def get_contact_timeline(self, contact_id):
        return self._timelines.get(contact_id, [])

    def build_conversation_url(self, contact_id, conv_id):
        if conv_id:
            return f"https://quriousbit.myfreshworks.com/crm/messaging/a/1066405154130663/inbox/0/0/conversation/{conv_id}"
        return f"https://quriousbit.myfreshworks.com/crm/sales/contacts/{contact_id}"


def test_resolve_game_name():
    assert resolve_game_name({"cf_gid": "6"}) == "Arrow Crossword"
    assert resolve_game_name({"cf_gid": "99"}) == "Game ID 99"
    assert resolve_game_name({}) == "Freshchat Web/Mobile"


def test_collect_new_conversations_respects_cutoff_and_dedup():
    now = datetime(2026, 12, 23, 7, 0, 0, tzinfo=timezone.utc)
    cutoff = now - timedelta(minutes=59)

    contacts = [
        {
            "id": 1,
            "display_name": "Old Player",
            "email": "old@example.com",
            "updated_at": (cutoff - timedelta(minutes=5)).isoformat(),
            "custom_field": {"cf_gid": "6"},
        },
        {
            "id": 2,
            "display_name": "Already Seen",
            "email": "seen@example.com",
            "updated_at": (now - timedelta(minutes=10)).isoformat(),
            "custom_field": {"cf_gid": "3"},
        },
        {
            "id": 3,
            "display_name": "New Player",
            "email": "new@example.com",
            "updated_at": (now - timedelta(minutes=15)).isoformat(),
            "custom_field": {
                "cf_gid": "5",
                "cf_device_maker": "Samsung",
                "cf_device_model": "S24",
                "cf_os_version": "Android 15",
                "cf_level": "12",
                "cf_coins": "500",
                "cf_geo": "IN",
            },
        },
    ]
    timelines = {
        2: [
            {
                "action_type": "CONVERSATION_CREATED",
                "action_data": {
                    "conversation_id": "200",
                    "event_timestamp": (now - timedelta(minutes=10)).isoformat(),
                    "subject": "Already notified",
                },
            }
        ],
        3: [
            {
                "action_type": "CONVERSATION_CREATED",
                "action_data": {
                    "conversation_id": "300",
                    "event_timestamp": (now - timedelta(minutes=15)).isoformat(),
                    "subject": "Missing coins",
                },
            }
        ],
    }

    client = _FakeFreshchatClient(contacts, timelines)
    items = collect_new_conversations(client, cutoff_dt=cutoff, notified_keys={"conv_200"})
    assert len(items) == 2
    by_key = {i["alert_key"]: i for i in items}
    assert "conv_300" in by_key
    assert by_key["conv_300"]["game"] == "Zen Crostics"
    assert any(k.startswith("conv_200_upd_") for k in by_key)

    payload = build_freshchat_slack_payload(by_key["conv_300"])
    att = payload["attachments"][0]
    assert att["color"] == "#2563EB"
    assert "Freshchat New Chat — Zen Crostics" in att["blocks"][0]["text"]["text"]
    assert "Missing coins" in att["blocks"][3]["text"]["text"]
    assert att["blocks"][3]["accessory"]["text"]["text"] == "Open in Freshchat"

    followup = next(v for k, v in by_key.items() if k.startswith("conv_200_upd_"))
    followup_payload = build_freshchat_slack_payload(followup)
    assert followup_payload["attachments"][0]["color"] == "#F59E0B"
    assert "Freshchat Follow-up — CodeWords (Cryptogram)" in followup_payload["attachments"][0]["blocks"][0]["text"]["text"]


def test_state_round_trip(tmp_path: Path):
    state_file = tmp_path / "freshchat_state.json"
    ts = datetime(2026, 12, 23, 7, 0, 0, tzinfo=timezone.utc)
    save_state(state_file, ts, {"conv_1", "conv_2"})
    loaded_ts, loaded_keys = load_state(state_file)
    assert loaded_ts == ts
    assert loaded_keys == {"conv_1", "conv_2"}
