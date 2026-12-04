"""Discord embeds. Plain and professional: no emoji, one accent colour per tier,
times in Discord's <t:unix:R> format."""

from __future__ import annotations

import json
import math
from typing import Any

import discord

from . import rules as R

PROFILE = "https://www.roblox.com/users/{}/profile"
FIELD_MAX = 1024


def ts(unix: Any) -> str:
    try:
        return f"<t:{int(unix)}:R>"
    except (TypeError, ValueError):
        return "unknown"


def player_link(record: dict) -> str:
    uid = record.get("UserId")
    return f"[{record.get('Name') or 'User ' + str(uid)}]({PROFILE.format(uid)}) (`{uid}`)"


def clip(text: str, n: int = FIELD_MAX) -> str:
    return text if len(text) <= n else text[: n - 3] + "..."


def evidence_block(raw: Any, limit: int = 900) -> str:
    """Evidence is a JSON string (max 800 chars) in the game. Pretty-print it and trim."""
    try:
        obj = json.loads(raw) if isinstance(raw, str) else raw
        text = json.dumps(obj, indent=2, ensure_ascii=False)
    except (TypeError, ValueError):
        text = str(raw)
    if len(text) > limit:
        text = text[: limit - 4] + "\n..."
    return f"```json\n{text}\n```"


def count_line(record: dict, tier: str) -> str:
    ban_at = R.TIER_BAN_AT.get(tier)
    n = R.independent(record, tier)
    if ban_at is None:
        return f"{n} independent in {R.WINDOW_DAYS} days (this tier never bans)"
    return f"{n} of {ban_at} independent in {R.WINDOW_DAYS} days"


def detail_text(d: Any) -> str:
    if d is None or d == "":
        return "-"
    if isinstance(d, str):
        return d
    return json.dumps(d, ensure_ascii=False)


# ---------------------------------------------------------------- poller alerts
def incident(record: dict, inc: dict) -> discord.Embed:
    rule = inc.get("Rule") or "Unknown"
    tier = inc.get("Tier") or R.RULES.get(rule, {}).get("tier", "Unknown")
    tier_text = tier + (" (Shadow)" if inc.get("Shadow") else "")
    e = discord.Embed(
        title=f"New incident: {rule}",
        description=R.RULES.get(rule, {}).get("description", ""),
        color=R.TIER_COLOR.get(tier, R.COLOR_INFO),
    )
    e.add_field(name="Player", value=player_link(record), inline=False)
    e.add_field(name="Case", value=R.case_id(record), inline=True)
    e.add_field(name="Status", value=record.get("Status") or "-", inline=True)
    e.add_field(name="Hold", value="Yes" if record.get("Hold") else "No", inline=True)
    e.add_field(name="Tier", value=tier_text, inline=True)
    e.add_field(name="Count", value=count_line(record, tier), inline=True)
    e.add_field(name="When", value=ts(inc.get("At")), inline=True)
    if inc.get("Paused"):
        e.add_field(name="Note", value="Recorded while enforcement was paused.", inline=False)
    e.add_field(name="Evidence", value=evidence_block(inc.get("Evidence")), inline=False)
    number = incident_number(record, inc)
    e.set_footer(text=(f"Incident #{number} | " if number else "") + f"Place {inc.get('Place', '-')} | Group {str(inc.get('Group', '-'))[:40]}")
    return e


def incident_number(record: dict, inc: dict) -> int | None:
    """1-based position in the case's Incidents list: the Index the game's Clear action uses."""
    for i, x in enumerate(record.get("Incidents") or [], start=1):
        if x is inc or (x.get("Rule") == inc.get("Rule") and x.get("Group") == inc.get("Group")):
            return i
    return None


def ban(record: dict) -> discord.Embed:
    b = record.get("Ban") or {}
    auto = b.get("By") == "Auto"
    e = discord.Embed(title=f"Banned: {record.get('Name')}", color=R.COLOR_BAN)
    e.add_field(name="Player", value=player_link(record), inline=False)
    e.add_field(name="Case", value=b.get("CaseId") or R.case_id(record), inline=True)
    e.add_field(name="Kind", value="Automatic" if auto else (b.get("Kind") or "-"), inline=True)
    days = b.get("Days")
    e.add_field(name="Length", value=f"{days} days" if days else "Permanent", inline=True)
    e.add_field(name="By", value="Anti-cheat" if auto else str(b.get("By") or "-"), inline=True)
    e.add_field(name="When", value=ts(b.get("At")), inline=True)
    if auto:
        e.add_field(
            name="Trigger",
            value=f"{b.get('Rule', '-')} ({b.get('Tier', '-')}), {b.get('Count', '-')} independent incidents",
            inline=False,
        )
    if b.get("Reason"):
        e.add_field(name="Reason", value=clip(str(b["Reason"])), inline=False)
    if b.get("Studio"):
        e.set_footer(text="Issued from Studio")
    return e


def unban(record: dict) -> discord.Embed:
    last = next(
        (a for a in reversed(record.get("Actions") or []) if isinstance(a, dict) and a.get("Action") == "Unban"),
        {},
    )
    e = discord.Embed(title=f"Unbanned: {record.get('Name')}", color=R.COLOR_UNBAN)
    e.add_field(name="Player", value=player_link(record), inline=False)
    e.add_field(name="Case", value=R.case_id(record), inline=True)
    e.add_field(name="By", value=str(last.get("ByName") or last.get("By") or "-"), inline=True)
    e.add_field(name="When", value=ts(last.get("At") or record.get("Updated")), inline=True)
    if last.get("Detail"):
        e.add_field(name="Reason", value=clip(detail_text(last["Detail"])), inline=False)
    return e


def status_change(record: dict, old: str | None) -> discord.Embed:
    e = discord.Embed(
        title=f"Case {R.case_id(record)}: {old or 'New'} to {record.get('Status')}",
        color=R.COLOR_STATUS,
    )
    e.add_field(name="Player", value=player_link(record), inline=False)
    if record.get("ReviewReason") and record.get("Status") == "Review":
        e.add_field(name="Review reason", value=clip(str(record["ReviewReason"])), inline=False)
    last = (record.get("Actions") or [None])[-1]
    if isinstance(last, dict):
        e.add_field(
            name="Last staff action",
            value=clip(f"{last.get('Action')} by {last.get('ByName') or last.get('By')} {ts(last.get('At'))}: {detail_text(last.get('Detail'))}"),
            inline=False,
        )
    e.add_field(name="Updated", value=ts(record.get("Updated")), inline=True)
    return e


def audit(entry: dict) -> discord.Embed:
    e = discord.Embed(title=f"Staff action: {entry.get('Action', '-')}", color=R.COLOR_AUDIT)
    by = entry.get("ByName") or entry.get("By") or "-"
    if entry.get("By") and entry.get("ByName"):
        by = f"[{entry['ByName']}]({PROFILE.format(entry['By'])}) (`{entry['By']}`)"
    e.add_field(name="By", value=str(by), inline=True)
    e.add_field(name="When", value=ts(entry.get("At")), inline=True)
    e.add_field(name="Detail", value=clip(detail_text(entry.get("Detail"))), inline=False)
    return e


# ---------------------------------------------------------------- /case pages
INCIDENTS_PER_PAGE = 5


def case_pages(record: dict) -> list[discord.Embed]:
    status = record.get("Status") or "-"
    color = R.COLOR_BAN if status == "Banned" else R.COLOR_INFO
    head = discord.Embed(title=f"Case {R.case_id(record)}", color=color)
    head.add_field(name="Player", value=player_link(record), inline=False)
    head.add_field(name="Status", value=status, inline=True)
    head.add_field(name="Hold", value="Yes" if record.get("Hold") else "No", inline=True)
    head.add_field(name="Opened", value=ts(record.get("Created")), inline=True)
    head.add_field(name="Updated", value=ts(record.get("Updated")), inline=True)
    if record.get("ReviewReason"):
        head.add_field(name="Review reason", value=clip(str(record["ReviewReason"])), inline=False)

    b = record.get("Ban")
    if isinstance(b, dict):
        kind = "Automatic" if b.get("By") == "Auto" else (b.get("Kind") or "-")
        length = f"{b['Days']} days" if b.get("Days") else "Permanent"
        head.add_field(
            name="Ban",
            value=clip(f"{kind}, {length}, by {b.get('By')} {ts(b.get('At'))}" + (f"\nReason: {b['Reason']}" if b.get("Reason") else "")),
            inline=False,
        )

    tiers = sorted({i.get("Tier") for i in record.get("Incidents") or [] if i.get("Tier")})
    if tiers:
        head.add_field(name="Counts", value="\n".join(f"{t}: {count_line(record, t)}" for t in tiers), inline=False)

    held = record.get("HeldRewards") or []
    if held:
        lines = []
        for h in held[-5:]:
            nums = ", ".join(f"{k} {v}" for k, v in ((h.get("Gains") or {}).get("Num") or {}).items()) or "items/units"
            state = "restored" if h.get("Applied") else ("restore pending" if h.get("Restore") else "held")
            lines.append(f"{ts(h.get('At'))}: {nums} ({state})")
        head.add_field(name=f"Held rewards ({len(held)})", value=clip("\n".join(lines)), inline=False)

    actions = [a for a in record.get("Actions") or [] if isinstance(a, dict)]
    if actions:
        lines = [
            f"{ts(a.get('At'))} {a.get('Action')} by {a.get('ByName') or a.get('By')}: {detail_text(a.get('Detail'))[:120]}"
            for a in reversed(actions[-5:])
        ]
        head.add_field(name="Last staff actions", value=clip("\n".join(lines)), inline=False)

    incs = list(reversed(list(enumerate(record.get("Incidents") or [], start=1))))  # (number, incident), newest first
    pages_n = max(1, math.ceil(len(incs) / INCIDENTS_PER_PAGE))
    head.description = f"{len(incs)} incident(s) on record."
    pages = [head]
    for p in range(pages_n if incs else 0):
        chunk = incs[p * INCIDENTS_PER_PAGE : (p + 1) * INCIDENTS_PER_PAGE]
        e = discord.Embed(title=f"Case {R.case_id(record)}: incidents", color=color)
        for number, inc in chunk:
            flags = [f for f, on in (("Shadow", inc.get("Shadow")), ("Cleared", inc.get("Cleared")), ("Paused", inc.get("Paused"))) if on]
            name = f"#{number} {inc.get('Rule')} ({inc.get('Tier')})" + (f" [{', '.join(flags)}]" if flags else "")
            ev = evidence_block(inc.get("Evidence"), limit=700)
            extra = f"\nCleared by {inc['ClearedBy']}" if inc.get("ClearedBy") else ""
            e.add_field(name=clip(name, 256), value=clip(f"{ts(inc.get('At'))}{extra}\n{ev}"), inline=False)
        pages.append(e)
    for i, e in enumerate(pages):
        e.set_footer(text=f"Page {i + 1} of {len(pages)}")
    return pages
