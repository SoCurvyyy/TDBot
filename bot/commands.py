"""Slash commands /case, /open, /rules, /stage, /link, /unlink. Only members with a staff role (SPEC section 4)
may use them. Replies are ephemeral (visible only to the staff member who ran the command)."""

from __future__ import annotations

import asyncio
import logging
import math

import discord
from discord import app_commands

from . import actions, embeds, views
from . import rules as R
from .config import Config
from .roblox import STORE_OPEN, Roblox, RobloxError

log = logging.getLogger("autd.commands")

# Histogram bucket upper edges, same as EDGES in Security.Runs (last one is infinity).
EDGES = [1, 2, 3, 5, 8, 12, 20, 30, 45, 60, 90, 120, 180, 240, 300, 420, 600, 900, 1200, 1800,
         2700, 3600, 5400, 7200, 10000, 20000, 50000, 100000, math.inf]


def hist_stats(h) -> dict:
    """Same maths as stats() in Security.Runs: sample count, average, 1st percentile (bucket edge)."""
    if not isinstance(h, dict) or not h.get("N"):
        return {"N": 0}
    n = int(h["N"])
    counts = h.get("Counts") or {}
    target = max(1, math.floor(n * 0.01))
    seen, p1 = 0, 0
    for i in range(1, len(EDGES) + 1):
        seen += int(counts.get(str(i), 0) or 0)
        if seen >= target:
            p1 = 0 if i == 1 else EDGES[i - 2]
            break
    return {"N": n, "Average": float(h.get("Sum", 0)) / n, "P1": p1}


class Pager(discord.ui.View):
    def __init__(self, pages: list[discord.Embed], owner_id: int):
        super().__init__(timeout=600)
        self.pages, self.i, self.owner_id = pages, 0, owner_id
        self._sync()

    def _sync(self):
        self.prev.disabled = self.i == 0
        self.next.disabled = self.i >= len(self.pages) - 1

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return interaction.user.id == self.owner_id

    @discord.ui.button(label="Previous", style=discord.ButtonStyle.secondary)
    async def prev(self, interaction: discord.Interaction, _):
        self.i = max(0, self.i - 1)
        self._sync()
        await interaction.response.edit_message(embed=self.pages[self.i], view=self)

    @discord.ui.button(label="Next", style=discord.ButtonStyle.secondary)
    async def next(self, interaction: discord.Interaction, _):
        self.i = min(len(self.pages) - 1, self.i + 1)
        self._sync()
        await interaction.response.edit_message(embed=self.pages[self.i], view=self)


def setup(tree: app_commands.CommandTree, cfg: Config, rbx: Roblox) -> None:
    guild = discord.Object(id=cfg.guild_id)
    staff = cfg.staff_role_ids

    def is_staff(interaction: discord.Interaction) -> bool:
        roles = getattr(interaction.user, "roles", None) or []
        return any(r.id in staff for r in roles)

    staff_only = app_commands.check(is_staff)

    @tree.error
    async def on_error(interaction: discord.Interaction, error: app_commands.AppCommandError):
        if isinstance(error, app_commands.CheckFailure):
            text = "You need a staff role to use this command."
        else:
            original = getattr(error, "original", error)
            log.error("Command /%s failed: %s", interaction.command.name if interaction.command else "?", original)
            text = "Could not reach Roblox right now. Try again in a minute." if isinstance(original, RobloxError) else "Something went wrong. It has been logged."
        if interaction.response.is_done():
            await interaction.followup.send(text, ephemeral=True)
        else:
            await interaction.response.send_message(text, ephemeral=True)

    @tree.command(name="case", description="Show a player's anti-cheat case", guild=guild)
    @app_commands.describe(player="Roblox username or user ID")
    @staff_only
    async def case(interaction: discord.Interaction, player: str):
        await interaction.response.defer(ephemeral=True, thinking=True)
        who = await rbx.resolve_user(player)
        if not who:
            await interaction.followup.send(f"No Roblox user found for `{player[:40]}`.", ephemeral=True)
            return
        uid, name = who
        record = await rbx.get_case(uid)
        if not record:
            await interaction.followup.send(f"{name} (`{uid}`) has no case.", ephemeral=True)
            return
        pages = embeds.case_pages(record)
        actor = views.actor_for(interaction)
        if len(pages) == 1:
            view = views.add_case_buttons(discord.ui.View(timeout=600), record, actor.role if actor else "TrialMod")
        else:
            view = views.add_case_buttons(Pager(pages, interaction.user.id), record, actor.role if actor else "TrialMod", first_row=1)
        await interaction.followup.send(embed=pages[0], view=view, ephemeral=True)

    @tree.command(name="link", description="Link your Discord account to your Roblox staff account", guild=guild)
    @app_commands.describe(show="Leave empty to get a link code, or pick status to see your current link")
    @app_commands.choices(show=[app_commands.Choice(name="status", value="status")])
    @staff_only
    async def link(interaction: discord.Interaction, show: app_commands.Choice[str] | None = None):
        await interaction.response.defer(ephemeral=True, thinking=True)
        actor = views.actor_for(interaction)
        if show is not None:
            entry = (await actions.links(rbx)).get(str(interaction.user.id))
            if isinstance(entry, dict) and entry.get("UserId"):
                text = (f"Linked to Roblox account {entry.get('Name')} (`{entry['UserId']}`) "
                        f"{embeds.ts(entry.get('At'))}. Actions run as that account, at the lower of your Discord "
                        f"role and its AUTD group role.")
            else:
                text = "Not linked. Run /link to get a code."
            await interaction.followup.send(text, ephemeral=True)
            return
        if not actions.allowed(actor.role, "LinkStart"):
            await interaction.followup.send(actions.denied_message("LinkStart"), ephemeral=True)
            return
        code = actions.link_code()
        cmd = actions.make_command("LinkStart", {"Code": code}, discord_id=actor.discord_id,
                                   discord_name=actor.discord_name, role=actor.role)
        await actions.queue(rbx, cmd)
        await interaction.followup.send(
            f"In Roblox, open the Staff Panel, go to the Discord tab, enter **{code}** within 15 minutes.", ephemeral=True
        )

    @tree.command(name="unlink", description="Remove the link between your Discord and Roblox accounts", guild=guild)
    @staff_only
    async def unlink(interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        actor = views.actor_for(interaction)
        outcome = await actions.run(rbx, interaction.client.results, actor, "Unlink", {})
        await views.deliver(interaction, outcome)

    @tree.command(name="open", description="Cases needing attention, newest first", guild=guild)
    @staff_only
    async def open_cases(interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        entries = await rbx.list_ordered(STORE_OPEN, 100)
        if not entries:
            await interaction.followup.send("No cases need attention.", ephemeral=True)
            return
        shown = [(int(k), v) for k, v in entries if k.isdigit()][:20]
        sem = asyncio.Semaphore(4)

        async def fetch(uid):
            async with sem:
                try:
                    return await rbx.get_case(uid)
                except RobloxError:
                    return None

        records = await asyncio.gather(*(fetch(uid) for uid, _ in shown))
        lines = []
        for (uid, updated), rec in zip(shown, records):
            if rec:
                hold = ", hold" if rec.get("Hold") else ""
                live = sum(1 for i in rec.get("Incidents") or [] if not i.get("Cleared"))
                lines.append(f"`{R.case_id(rec)}` {embeds.player_link(rec)}: {rec.get('Status')}{hold}, {live} incident(s), {embeds.ts(updated)}")
            else:
                lines.append(f"`{uid}`: case unavailable, {embeds.ts(updated)}")
        e = discord.Embed(title="Cases needing attention", description=embeds.clip("\n".join(lines), 4000), color=R.COLOR_INFO)
        e.set_footer(text=f"Showing {len(shown)} of {len(entries)}{'+' if len(entries) >= 100 else ''}. Use /case for details.")
        await interaction.followup.send(embed=e, ephemeral=True)

    @tree.command(name="rules", description="Anti-cheat rules, tiers and current modes", guild=guild)
    @staff_only
    async def rules_cmd(interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        settings = await rbx.get_settings()
        paused = settings.get("PauseAll") is True
        e = discord.Embed(
            title="Anti-cheat rules",
            description=("Enforcement is PAUSED for all rules." if paused else "Enforcement is not paused.")
            + (f"\nSettings changed {embeds.ts(settings['UpdatedAt'])}." if settings.get("UpdatedAt") else ""),
            color=R.COLOR_BAN if paused else R.COLOR_INFO,
        )
        for rule, info in R.RULES.items():
            ban_at = R.TIER_BAN_AT.get(info["tier"])
            bans = f"bans at {ban_at}" if ban_at else "never bans"
            e.add_field(
                name=f"{rule}: {R.rule_mode(settings, rule)}",
                value=embeds.clip(f"{info['tier']} ({bans}). {info['description']}"),
                inline=False,
            )
        await interaction.followup.send(embed=e, ephemeral=True)

    @tree.command(name="stage", description="Real-player clear stats for one stage", guild=guild)
    @app_commands.describe(mode="Game mode, e.g. Story", world="World", stage="Stage", difficulty="Difficulty")
    @staff_only
    async def stage(interaction: discord.Interaction, mode: str, world: str, stage: str, difficulty: str):
        await interaction.response.defer(ephemeral=True, thinking=True)
        h = await rbx.get_stage(mode, world, stage, difficulty)
        key = f"H:{mode}:{world}:{stage}:{difficulty}"
        if not h:
            await interaction.followup.send(f"No clears recorded for `{key}`. Names are case-sensitive.", ephemeral=True)
            return
        e = discord.Embed(title=f"Stage {mode} / {world} / {stage} / {difficulty}", color=R.COLOR_INFO)
        for label, part, unit in (("Clear time", "Seconds", "s"), ("Gems per clear", "Gems", "")):
            s = hist_stats(h.get(part))
            if s["N"]:
                value = f"Samples: {s['N']}\nAverage: {s['Average']:.1f}{unit}\n1st percentile: {s['P1']}{unit} or less"
            else:
                value = "No samples yet."
            e.add_field(name=label, value=value, inline=True)
        if h.get("UpdatedAt"):
            e.add_field(name="Updated", value=embeds.ts(h["UpdatedAt"]), inline=False)
        e.set_footer(text="1st percentile is the histogram bucket edge, as in the game.")
        await interaction.followup.send(embed=e, ephemeral=True)
