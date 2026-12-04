"""Phase 2: staff actions through the game's BotQueue (SPEC section 5).

The bot never edits case records. It appends a command to Settings/BotQueue, pings the
AUTDSecurity topic, and waits for the matching Id in Settings/BotResults. A lobby server
runs the command through the Staff Panel's own code and re-checks every permission.

This module has no Discord imports so it can be tested offline.
"""

from __future__ import annotations

import asyncio
import logging
import random
import re
import secrets
import time
import uuid
from dataclasses import dataclass
from typing import Any, Callable, Iterable

from .roblox import STORE_SETTINGS, RobloxError, VersionConflict

log = logging.getLogger("autd.actions")

GROUP_ID = 33956972          # AUTD group (Security.Config.GroupId)
APPEAL = "https://discord.gg/Dg2fgTCYSA"
QUEUE_KEY = "BotQueue"
RESULTS_KEY = "BotResults"
LINKS_KEY = "DiscordLinks"
APPEND_ATTEMPTS = 5
RESULT_POLL_SECONDS = 5
RESULT_WAIT_SECONDS = 120
COMMAND_MAX_AGE = 3600       # the game refuses older commands
NO_SERVER = "No lobby server is running; the action will run when one starts."
LINK_FIRST = "Link your Roblox account first: run /link."

# ---------------------------------------------------------------- roles
# Discord role levels from .env (ROLE_*) -> role names used by the game. Trial Mod is Discord only.
ROLE_NAMES = {"TRIALMOD": "TrialMod", "MOD": "Mod", "SENIORMOD": "SeniorMod", "ADMIN": "Admin", "OWNER": "Owner"}
ROLE_ORDER = {"TrialMod": 0, "Mod": 1, "SeniorMod": 2, "Admin": 3, "Owner": 4}
ROLE_TITLE = {"TrialMod": "Trial Moderators", "Mod": "Moderators", "SeniorMod": "Senior Moderators",
              "Admin": "Administrators", "Owner": "Owners"}
# Group rank floor per role (Security.Config.StaffRanks / BotQueue MINRANK).
MIN_RANK = {"Mod": 250, "SeniorMod": 251, "Admin": 252, "Owner": 254}

# Lowest role that may send each action (SPEC 5 table). LinkStart / Unlink need no game permission,
# but Trial Mods cannot send actions at all.
ACTION_MIN_ROLE = {
    "LinkStart": "Mod", "Unlink": "Mod",
    "Clear": "Mod",
    "Confirm": "SeniorMod", "Hold": "SeniorMod", "TempBan": "SeniorMod",
    "PermBan": "Admin", "Unban": "Admin", "Restore": "Admin",
    "SetRule": "Owner", "Pause": "Owner",
}
BAN_ACTIONS = ("TempBan", "PermBan")
REASON_REQUIRED = set(BAN_ACTIONS)

# Case buttons, in display order: (button id, game action, label).
CASE_BUTTONS = [
    ("Clear", "Clear", "Clear"),
    ("Confirm", "Confirm", "Confirm"),
    ("HoldOn", "Hold", "Hold results"),
    ("HoldOff", "Hold", "Release hold"),
    ("TempBan", "TempBan", "Temp ban"),
    ("PermBan", "PermBan", "Perm ban"),
    ("Unban", "Unban", "Unban"),
    ("Restore", "Restore", "Restore rewards"),
]
BUTTON_ACTION = {b: a for b, a, _ in CASE_BUTTONS}


def member_role(role_ids: Iterable[int], configured: dict[str, Iterable[int]]) -> str | None:
    """Highest staff role a Discord member has, as a game role name ("TrialMod" for Trial / Junior Mods)."""
    have = set(role_ids)
    best = None
    for level, ids in configured.items():
        name = ROLE_NAMES.get(level)
        if name and have & set(ids) and (best is None or ROLE_ORDER[name] > ROLE_ORDER[best]):
            best = name
    return best


def allowed(role: str | None, action: str) -> bool:
    need = ACTION_MIN_ROLE.get(action)
    return bool(role and need and ROLE_ORDER[role] >= ROLE_ORDER[need])


def denied_message(action: str) -> str:
    need = ACTION_MIN_ROLE.get(action, "Owner")
    if need == "Mod":
        return "Trial Moderators cannot send actions."
    return f"{ROLE_TITLE[need]} and above can use {action}."


def case_buttons(record: dict | None) -> list[str]:
    """Buttons that make sense for the case's current state (the game re-checks everything)."""
    record = record or {}
    banned = record.get("Status") == "Banned"
    out = ["Clear", "Confirm", "HoldOff" if record.get("Hold") else "HoldOn"]
    out += ["Unban"] if banned else ["TempBan", "PermBan"]
    if any(isinstance(h, dict) and not h.get("Applied") and not h.get("Restore") for h in record.get("HeldRewards") or []):
        out.append("Restore")
    return out


def visible_buttons(record: dict | None, role: str | None) -> list[str]:
    """Case buttons limited to what this member's Discord role allows (used for /case)."""
    return [b for b in case_buttons(record) if allowed(role, BUTTON_ACTION[b])]


# ---------------------------------------------------------------- commands
_CTRL = re.compile(r"[\x00-\x1f\x7f]")
LINK_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0, O, 1, I


def clean_reason(text: Any) -> str:
    return _CTRL.sub(" ", str(text or "")).strip()[:200]


def link_code(length: int = 6) -> str:
    return "".join(secrets.choice(LINK_ALPHABET) for _ in range(length))


def make_command(action: str, arg: dict, *, discord_id: int, discord_name: str, role: str) -> dict:
    arg = {k: v for k, v in arg.items() if v is not None}
    if "Reason" in arg:
        arg["Reason"] = clean_reason(arg["Reason"])
        if not arg["Reason"]:
            del arg["Reason"]
    return {
        "Id": str(uuid.uuid4()),
        "At": int(time.time()),
        "Action": action,
        "Arg": arg,
        "By": {"DiscordId": str(discord_id), "DiscordName": _CTRL.sub(" ", discord_name)[:40], "Role": role},
    }


async def append(rbx, cmd: dict, attempts: int = APPEND_ATTEMPTS) -> None:
    """Append one command to BotQueue with a version-matched write. Retries on 409 / 412."""
    for attempt in range(attempts):
        value, version = await rbx.get_entry_versioned(STORE_SETTINGS, QUEUE_KEY)
        queue = value if isinstance(value, list) else []
        if any(isinstance(c, dict) and c.get("Id") == cmd["Id"] for c in queue):
            return  # an earlier attempt landed but its reply was lost
        try:
            await rbx.set_entry(STORE_SETTINGS, QUEUE_KEY, queue + [cmd], match_version=version)
            return
        except VersionConflict:
            log.info("BotQueue changed while appending (attempt %d of %d); retrying", attempt + 1, attempts)
            await asyncio.sleep(0.2 * (attempt + 1) + random.uniform(0, 0.3))
    raise RobloxError("BotQueue is busy; could not queue the action. Try again.")


async def queue(rbx, cmd: dict) -> None:
    """Append a command, then ping the lobby servers so one picks it up at once."""
    await append(rbx, cmd)
    log.info("Queued %s %s for %s (Discord %s)", cmd["Action"], cmd["Id"], cmd["Arg"].get("UserId", "-"), cmd["By"]["DiscordId"])
    try:
        await rbx.publish({"Kind": "BotQueue"})
    except Exception as e:  # lobby servers also check the queue every 60 seconds
        log.warning("MessagingService ping failed: %s", e)


async def links(rbx) -> dict:
    v = await rbx.get_entry(STORE_SETTINGS, LINKS_KEY)
    return v if isinstance(v, dict) else {}


# ---------------------------------------------------------------- results
class Results:
    """Watches BotResults every few seconds while any command is waiting, and resolves by Id."""

    def __init__(self, rbx, interval: float = RESULT_POLL_SECONDS):
        self.rbx = rbx
        self.interval = interval
        self._waiting: dict[str, tuple[asyncio.Future, float]] = {}
        self._task: asyncio.Task | None = None

    def watch(self, cmd_id: str, keep_for: float = COMMAND_MAX_AGE + 120) -> asyncio.Future:
        fut = asyncio.get_running_loop().create_future()
        self._waiting[cmd_id] = (fut, time.monotonic() + keep_for)
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._loop())
        return fut

    async def _loop(self) -> None:
        while self._waiting:
            await asyncio.sleep(self.interval)
            now = time.monotonic()
            for cid, (fut, until) in list(self._waiting.items()):
                if fut.done() or now > until:
                    self._waiting.pop(cid, None)
                    if not fut.done():
                        fut.cancel()
            if not self._waiting:
                break
            try:
                rows = await self.rbx.get_entry(STORE_SETTINGS, RESULTS_KEY)
            except Exception as e:
                log.warning("Reading BotResults failed: %s", e)
                continue
            for row in rows if isinstance(rows, list) else []:
                if isinstance(row, dict):
                    entry = self._waiting.pop(str(row.get("Id")), None)
                    if entry and not entry[0].done():
                        entry[0].set_result(row)


# ---------------------------------------------------------------- running an action
@dataclass
class Actor:
    discord_id: int
    discord_name: str
    role: str  # game role name from member_role()


@dataclass
class Outcome:
    ok: bool | None          # None = still waiting for a lobby server
    message: str
    late: asyncio.Future | None = None  # resolves with the BotResults row if it arrives later


async def run(rbx, results: Results, actor: Actor, action: str, arg: dict, *,
              wait: float = RESULT_WAIT_SECONDS, case_lookup: Callable | None = None) -> Outcome:
    """Queue one action, ping the servers and wait for its result (SPEC 5 write protocol)."""
    if not allowed(actor.role, action):
        return Outcome(False, denied_message(action))
    if action in REASON_REQUIRED and not clean_reason(arg.get("Reason")):
        return Outcome(False, "Write a reason first.")
    if action not in ("LinkStart", "Unlink"):
        link = (await links(rbx)).get(str(actor.discord_id))
        if not isinstance(link, dict) or not isinstance(link.get("UserId"), int):
            return Outcome(False, LINK_FIRST)

    cmd = make_command(action, arg, discord_id=actor.discord_id, discord_name=actor.discord_name, role=actor.role)
    fut = results.watch(cmd["Id"])
    try:
        await queue(rbx, cmd)
    except Exception:
        fut.cancel()
        raise

    try:
        row = await asyncio.wait_for(asyncio.shield(fut), timeout=wait)
        return Outcome(bool(row.get("Ok")), str(row.get("Message") or ("Done." if row.get("Ok") else "Refused.")))
    except asyncio.TimeoutError:
        pass

    if action in BAN_ACTIONS:
        return await ban_fallback(rbx, results, actor, action, arg, fut, case_lookup=case_lookup)
    return Outcome(None, NO_SERVER, late=fut)


def ban_messages(action: str, arg: dict, case_id: str, actor_name: str) -> tuple[str, str, int | None]:
    days = max(1, min(30, int(arg.get("Days") or 1))) if action == "TempBan" else None
    display = f"Banned for exploiting. Case {case_id}. Appeal in our Discord: {APPEAL}"
    if days:
        display += f" ({days} day{'' if days == 1 else 's'})"
    private = f"{case_id} | {action} by Discord:{actor_name}: {clean_reason(arg.get('Reason'))}"
    return display, private, days * 86400 if days else None


async def fallback_check(rbx, actor: Actor, action: str, target: int) -> str | None:
    """The game's checks for a ban, done here because the fallback bypasses the game.
    Returns a refusal message, or None when the ban may go ahead."""
    link = (await links(rbx)).get(str(actor.discord_id))
    if not isinstance(link, dict) or not isinstance(link.get("UserId"), int):
        return LINK_FIRST
    me = link["UserId"]
    if me == target:
        return "You cannot act on your own case."
    my_rank = await rbx.group_rank(me, GROUP_ID)
    group_role = next((r for r, floor in sorted(MIN_RANK.items(), key=lambda kv: -kv[1]) if my_rank >= floor), None)
    if not group_role:
        return f"Your linked Roblox account ({link.get('Name')}) is not AUTD staff."
    role = actor.role if ROLE_ORDER[actor.role] <= ROLE_ORDER[group_role] else group_role
    if not allowed(role, action):
        return denied_message(action)
    mine = min(my_rank, MIN_RANK[role])
    theirs = await rbx.group_rank(target, GROUP_ID)
    if theirs >= 250 and theirs >= mine:
        return "That player is staff of your rank or higher."
    return None


async def ban_fallback(rbx, results: Results, actor: Actor, action: str, arg: dict, original: asyncio.Future,
                       *, case_lookup: Callable | None = None) -> Outcome:
    """No lobby answered a ban within 2 minutes: ban through User Restrictions, then queue AlreadyBanned."""
    target = int(arg["UserId"])
    try:
        refusal = await fallback_check(rbx, actor, action, target)
    except Exception as e:
        log.warning("Ban fallback checks failed for %s: %s", target, e)
        return Outcome(None, NO_SERVER + " The ban could not be applied directly because the rank checks failed.", late=original)
    if refusal:
        return Outcome(False, refusal)

    record = await case_lookup(target) if case_lookup else None
    case_id = f"AC-{target}-{(record or {}).get('CaseNumber') or 1}"
    display, private, seconds = ban_messages(action, arg, case_id, actor.discord_name)
    await rbx.ban_user(target, seconds=seconds, display_reason=display, private_reason=private)
    log.info("Ban fallback: %s applied to %s by Discord %s", action, target, actor.discord_id)

    record_cmd = make_command(action, {**arg, "AlreadyBanned": True},
                              discord_id=actor.discord_id, discord_name=actor.discord_name, role=actor.role)
    await queue(rbx, record_cmd)
    days = f" for {seconds // 86400} days" if seconds else " permanently"
    return Outcome(True, f"No lobby server answered within 2 minutes, so the player was banned{days} directly "
                         f"through Roblox. The case will be updated when a lobby server starts.")
