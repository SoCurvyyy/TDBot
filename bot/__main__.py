"""Entry point: python -m bot"""

from __future__ import annotations

import asyncio
import logging
import sys

import discord
from discord import app_commands

from . import commands, config
from .poller import Poller, run_forever
from .roblox import Roblox
from .store import Store

log = logging.getLogger("autd")


class Bot(discord.Client):
    def __init__(self, cfg: config.Config):
        super().__init__(intents=discord.Intents.default())
        self.cfg = cfg
        self.tree = app_commands.CommandTree(self)
        self.rbx = Roblox(cfg.roblox_api_key, cfg.universe_id)
        self.store = Store(cfg.state_dir)
        self.poller = Poller(self.rbx, self.store, self.post)
        self.ready_event = asyncio.Event()
        self.channels = {"cases": cfg.ch_cases, "bans": cfg.ch_bans, "audit": cfg.ch_audit}
        commands.setup(self.tree, cfg, self.rbx)

    async def setup_hook(self) -> None:
        guild = discord.Object(id=self.cfg.guild_id)
        synced = await self.tree.sync(guild=guild)
        log.info("Slash commands registered in guild %s: %s", self.cfg.guild_id, ", ".join("/" + c.name for c in synced))
        self.loop.create_task(run_forever(self.poller, self.cfg.poll_seconds, self.ready_event))

    async def on_ready(self) -> None:
        log.info("Online as %s (id %s)", self.user, self.user.id if self.user else "?")
        for key, cid in self.channels.items():
            if self.get_channel(cid) is None:
                log.warning("Channel CH_%s (%s) not found or not visible to the bot", key.upper(), cid)
        self.ready_event.set()

    async def post(self, key: str, embed: discord.Embed) -> None:
        cid = self.channels[key]
        channel = self.get_channel(cid) or await self.fetch_channel(cid)
        await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    async def close(self) -> None:
        await self.rbx.close()
        await super().close()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s", stream=sys.stdout)
    # httpx logs every request URL at INFO; keep the journal readable.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        cfg = config.load()
    except config.ConfigError as e:
        log.error("%s", e)
        return 2
    bot = Bot(cfg)
    try:
        bot.run(cfg.discord_token, log_handler=None)
    except discord.LoginFailure:
        log.error("Discord rejected DISCORD_TOKEN. Check the value in /etc/autd-bot/.env.")
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
