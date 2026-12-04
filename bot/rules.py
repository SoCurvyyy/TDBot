"""Rules, tiers and thresholds, copied from ServerScriptService.Security.Config
(Config.Version "2026-12-03 v3"). Keep in sync when the game's Config.lua changes.
"""

from __future__ import annotations

import time

WINDOW_DAYS = 30

# Independent incidents (distinct groups, 30-day window, no Shadow, not Cleared) that trigger an auto ban.
TIER_BAN_AT: dict[str, int | None] = {
    "Critical": 2,
    "High": 3,
    "Medium": 3,
    "Association": 1,
    "Observation": None,
    "Engineering": None,
}

TIER_COLOR = {
    "Critical": 0xB03A2E,
    "High": 0xCA6F1E,
    "Medium": 0xB7950B,
    "Association": 0x6C3483,
    "Observation": 0x2E86C1,
    "Engineering": 0x707B7C,
}
COLOR_BAN = 0x922B21
COLOR_UNBAN = 0x1E8449
COLOR_STATUS = 0x34495E
COLOR_AUDIT = 0x5D6D7E
COLOR_INFO = 0x2C3E50

RULES: dict[str, dict[str, str]] = {
    "Arrival.ForgedHandoff": {
        "tier": "Critical",
        "description": "Arrived in a battle with lobby handoff data on a public server. The lobby only ever sends players to reserved servers, so the teleport was made by the client.",
    },
    "Remote.WrongDirection": {
        "tier": "High",
        "description": "Fired a server-to-client remote from the client. The game's own scripts never do this.",
    },
    "Remote.Malformed": {
        "tier": "Medium",
        "description": "Sent a request the game's own UI cannot build (wrong types, extra arguments, impossible values).",
    },
    "Remote.Flood": {
        "tier": "Observation",
        "description": "Sent far more requests per second than the game's UI can produce.",
    },
    "Vending.Distance": {
        "tier": "Observation",
        "description": "Tried to buy from the Vending Machine from far away.",
    },
    "Summon.Location": {
        "tier": "Medium",
        "description": "Summoned while not standing in the summon circle. The summon screen only opens inside the circle.",
    },
    "Lobby.FastStart": {
        "tier": "Medium",
        "description": "Joined the lobby and started a battle (or created and started a party) faster than a real player can (script-like).",
    },
    "Battle.FastClear": {
        "tier": "Medium",
        "description": "Cleared a stage much faster than real players clear it (the limit comes from real clear times for that exact stage).",
    },
    "Battle.RewardSpike": {
        "tier": "Medium",
        "description": "Got far more gems from one clear than real players get from that exact stage.",
    },
    "Association.Strong": {
        "tier": "Association",
        "description": "Strongly linked to a banned exploiter: all three link types (party, gift, guild), or two or more runs with the exploiter that paid rewards.",
    },
    "Association.Weak": {
        "tier": "Observation",
        "description": "Linked to a banned exploiter in two ways and gained rewards from a run with them. Staff review: remove those gains or hold results.",
    },
}


def case_id(record: dict) -> str:
    return f"AC-{record.get('UserId')}-{record.get('CaseNumber') or 1}"


def incident_key(inc: dict) -> str:
    """The game stores at most one incident per (Rule, Group) on a case."""
    return f"{inc.get('Rule')}|{inc.get('Group')}"


def independent(record: dict, tier: str, now: float | None = None) -> int:
    """Same count as Cases.Independent in the game."""
    now = now or time.time()
    groups = set()
    for i in record.get("Incidents") or []:
        if (
            i.get("Tier") == tier
            and not i.get("Shadow")
            and not i.get("Cleared")
            and now - (i.get("At") or 0) <= WINDOW_DAYS * 86400
        ):
            groups.add(i.get("Group"))
    return len(groups)


def rule_mode(settings: dict, rule: str) -> str:
    """Live mode from Settings/Global. Every rule starts in Shadow in Config.lua."""
    o = (settings.get("Rules") or {}).get(rule) or {}
    if o.get("Off"):
        return "Off"
    if "Shadow" in o:
        return "Shadow" if o["Shadow"] else "Enforce"
    return "Shadow"
