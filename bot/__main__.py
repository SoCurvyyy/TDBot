"""Entry point: python -m bot"""

from __future__ import annotations

import asyncio
import logging
import sys

import discord
from discord import app_commands

from . import actions, commands, config, views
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
        self.results = actions.Results(self.rbx)
        self.poller = Poller(self.rbx, self.store, self.post)
        self.ready_event = asyncio.Event()
        self.channels = {"cases": cfg.ch_cases, "bans": cfg.ch_bans, "audit": cfg.ch_audit}
        commands.setup(self.tree, cfg, self.rbx)

    def invite_url(self) -> str:
        # View Channel + Send Messages + Embed Links = 1024 + 2048 + 16384
        return (
            f"https://discord.com/oauth2/authorize?client_id={self.application_id}"
            f"&scope=bot+applications.commands&permissions=19456&guild_id={self.cfg.guild_id}"
        )

    async def setup_hook(self) -> None:
        self.add_dynamic_items(views.ActionButton)  # buttons on alerts keep working after a restart
        self.loop.create_task(self._sync_commands())
        self.loop.create_task(run_forever(self.poller, self.cfg.poll_seconds, self.ready_event))

    async def _sync_commands(self) -> None:
        """Register slash commands in GUILD_ID. A failure is logged and retried; it never stops the bot."""
        guild = discord.Object(id=self.cfg.guild_id)
        while True:
            try:
                synced = await self.tree.sync(guild=guild)
                log.info("Slash commands registered in guild %s: %s", self.cfg.guild_id, ", ".join("/" + c.name for c in synced))
                return
            except discord.Forbidden:
                log.error(
                    "Cannot register slash commands in guild %s (Missing Access). The bot is not in that server, "
                    "or was invited without the applications.commands scope. Invite it with: %s  (retrying in 5 minutes)",
                    self.cfg.guild_id, self.invite_url(),
                )
            except discord.HTTPException as e:
                log.error("Slash command registration failed (%s); retrying in 5 minutes", e.status)
            await asyncio.sleep(300)

    async def on_ready(self) -> None:
        log.info("Online as %s (id %s), in %d server(s)", self.user, self.user.id if self.user else "?", len(self.guilds))
        if self.get_guild(self.cfg.guild_id) is None:
            log.error("The bot is not a member of GUILD_ID %s. Invite it with: %s", self.cfg.guild_id, self.invite_url())
        for key, cid in self.channels.items():
            if self.get_channel(cid) is None:
                log.warning("Channel CH_%s (%s) not found or not visible to the bot", key.upper(), cid)
        self.ready_event.set()

    async def on_guild_join(self, guild: discord.Guild) -> None:
        log.info("Joined server %s (%s)", guild.name, guild.id)

    async def post(self, key: str, embed: discord.Embed, view: discord.ui.View | None = None) -> None:
        cid = self.channels[key]
        channel = self.get_channel(cid) or await self.fetch_channel(cid)
        kw = {"view": view} if view is not None and view.children else {}
        await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none(), **kw)

    async def close(self) -> None:
        await self.rbx.close()
        await super().close()


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s", stream=sys.stdout)
    # httpx logs every request URL at INFO; keep the journal readable.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    discord.VoiceClient.warn_nacl = False  # the bot never uses voice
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
