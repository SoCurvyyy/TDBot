"""Settings from the environment (systemd loads /etc/autd-bot/.env).

Secret values are never logged. Only key names appear in error messages.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field

REQUIRED = (
    "DISCORD_TOKEN",
    "ROBLOX_API_KEY",
    "UNIVERSE_ID",
    "GUILD_ID",
    "CH_CASES",
    "CH_BANS",
    "CH_AUDIT",
)
ROLE_KEYS = ("ROLE_OWNER", "ROLE_ADMIN", "ROLE_SENIORMOD", "ROLE_MOD", "ROLE_TRIALMOD")


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Config:
    discord_token: str = field(repr=False)
    roblox_api_key: str = field(repr=False)
    universe_id: int
    guild_id: int
    ch_cases: int
    ch_bans: int
    ch_audit: int
    roles: dict[str, frozenset[int]]  # level (OWNER, ADMIN, ...) -> Discord role IDs
    poll_seconds: int
    state_dir: str

    @property
    def staff_role_ids(self) -> set[int]:
        return {rid for ids in self.roles.values() for rid in ids}


def _int(name: str, raw: str) -> int:
    try:
        return int(raw.strip())
    except ValueError:
        raise ConfigError(f"{name} must be a number") from None


def _ids(name: str, raw: str) -> frozenset[int]:
    """One or more IDs separated by commas, spaces or |."""
    parts = [p for p in re.split(r"[\s,|]+", raw.strip()) if p]
    return frozenset(_int(name, p) for p in parts)


def load() -> Config:
    env = os.environ
    missing = [k for k in REQUIRED if not env.get(k, "").strip()]
    if missing:
        raise ConfigError("Missing settings in /etc/autd-bot/.env: " + ", ".join(missing))

    roles = {key.removeprefix("ROLE_"): _ids(key, env.get(key, "")) for key in ROLE_KEYS}
    if not any(roles.values()):
        raise ConfigError("Set at least one ROLE_* id in /etc/autd-bot/.env")

    poll = _int("POLL_SECONDS", env.get("POLL_SECONDS", "60") or "60")
    return Config(
        discord_token=env["DISCORD_TOKEN"].strip(),
        roblox_api_key=env["ROBLOX_API_KEY"].strip(),
        universe_id=_int("UNIVERSE_ID", env["UNIVERSE_ID"]),
        guild_id=_int("GUILD_ID", env["GUILD_ID"]),
        ch_cases=_int("CH_CASES", env["CH_CASES"]),
        ch_bans=_int("CH_BANS", env["CH_BANS"]),
        ch_audit=_int("CH_AUDIT", env["CH_AUDIT"]),
        roles=roles,
        poll_seconds=max(15, poll),
        state_dir=env.get("STATE_DIR", "/var/lib/autd-bot"),
    )
