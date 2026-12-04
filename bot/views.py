"""Case action buttons and their modals (SPEC section 5, Buttons).

Buttons are DynamicItems: the custom_id carries the button and the Roblox user ID, so buttons on
alerts keep working after a restart. On shared alert messages every button for the case's state is
shown and the clicker's role is checked on click; on /case (only the clicker sees it) only the
buttons their role allows are shown. The game re-checks everything.
"""

from __future__ import annotations

import asyncio
import logging
import re

import discord

from . import actions as A

log = logging.getLogger("autd.views")

DANGER = {"TempBan", "PermBan"}
LABEL = {b: label for b, _, label in A.CASE_BUTTONS}


def actor_for(interaction: discord.Interaction) -> A.Actor | None:
    bot = interaction.client
    roles = [r.id for r in getattr(interaction.user, "roles", None) or []]
    role = A.member_role(roles, bot.cfg.roles)
    if role is None:
        return None
    return A.Actor(interaction.user.id, interaction.user.display_name, role)


async def deliver(interaction: discord.Interaction, outcome: A.Outcome) -> None:
    """Ephemeral reply with the game's message; a late result is sent as a follow-up if it arrives."""
    prefix = "" if outcome.ok is not False else "Refused: "
    await interaction.followup.send(prefix + outcome.message, ephemeral=True)
    if outcome.late is not None:
        async def later():
            try:
                row = await outcome.late
            except asyncio.CancelledError:
                return
            text = row.get("Message") or ("Done." if row.get("Ok") else "Refused.")
            try:  # interaction tokens last 15 minutes; after that the result is only in the logs and audit
                await interaction.followup.send(f"Update: {'' if row.get('Ok') else 'Refused: '}{text}", ephemeral=True)
            except discord.HTTPException:
                log.info("Late result %s for %s: %s", row.get("Id"), interaction.user.id, text)
        asyncio.create_task(later())


class ActionModal(discord.ui.Modal):
    def __init__(self, button: str, user_id: int):
        action = A.BUTTON_ACTION[button]
        super().__init__(title=f"{LABEL[button]}: {user_id}"[:45], timeout=600)
        self.button, self.action, self.user_id = button, action, user_id
        self.index = self.days = None
        if action == "Clear":
            self.index = discord.ui.TextInput(label="Incident number (blank clears all)", required=False, max_length=3,
                                              placeholder="e.g. 3, from /case")
            self.add_item(self.index)
        if action == "TempBan":
            self.days = discord.ui.TextInput(label="Days (1 to 30)", required=True, max_length=2, placeholder="7")
            self.add_item(self.days)
        required = action in A.REASON_REQUIRED
        self.reason = discord.ui.TextInput(label="Reason" + ("" if required else " (optional)"), style=discord.TextStyle.paragraph,
                                           required=required, max_length=200)
        self.add_item(self.reason)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        actor = actor_for(interaction)
        if actor is None:
            await interaction.response.send_message("You need a staff role to do this.", ephemeral=True)
            return
        arg: dict = {"UserId": self.user_id, "Reason": str(self.reason.value or "")}
        if self.index is not None and str(self.index.value).strip():
            if not str(self.index.value).strip().isdigit() or int(self.index.value) < 1:
                await interaction.response.send_message("The incident number must be a whole number from /case.", ephemeral=True)
                return
            arg["Index"] = int(self.index.value)
        if self.days is not None:
            raw = str(self.days.value).strip()
            if not raw.isdigit() or not 1 <= int(raw) <= 30:
                await interaction.response.send_message("Days must be a whole number from 1 to 30.", ephemeral=True)
                return
            arg["Days"] = int(raw)
        if self.button in ("HoldOn", "HoldOff"):
            arg["On"] = self.button == "HoldOn"

        await interaction.response.defer(ephemeral=True, thinking=True)
        bot = interaction.client
        try:
            outcome = await A.run(bot.rbx, bot.results, actor, self.action, arg, case_lookup=bot.rbx.get_case)
        except Exception as e:
            log.error("%s for %s failed: %s", self.action, self.user_id, e)
            await interaction.followup.send("Could not reach Roblox to queue this action. Try again in a minute.", ephemeral=True)
            return
        await deliver(interaction, outcome)

    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        log.error("Modal error: %s", error)
        if not interaction.response.is_done():
            await interaction.response.send_message("Something went wrong. It has been logged.", ephemeral=True)


class ActionButton(discord.ui.DynamicItem[discord.ui.Button], template=r"autd:a:(?P<b>[A-Za-z]+):(?P<uid>\d+)"):
    def __init__(self, button: str, user_id: int):
        super().__init__(
            discord.ui.Button(
                label=LABEL[button],
                style=discord.ButtonStyle.danger if button in DANGER else discord.ButtonStyle.secondary,
                custom_id=f"autd:a:{button}:{user_id}",
            )
        )
        self.button, self.user_id = button, user_id

    @classmethod
    async def from_custom_id(cls, interaction: discord.Interaction, item: discord.ui.Button, match: re.Match[str], /):
        if match["b"] not in A.BUTTON_ACTION:
            raise ValueError("unknown button")
        return cls(match["b"], int(match["uid"]))

    async def callback(self, interaction: discord.Interaction) -> None:
        actor = actor_for(interaction)
        action = A.BUTTON_ACTION[self.button]
        if actor is None:
            await interaction.response.send_message("You need a staff role to do this.", ephemeral=True)
            return
        if not A.allowed(actor.role, action):
            await interaction.response.send_message(A.denied_message(action), ephemeral=True)
            return
        try:
            link = (await A.links(interaction.client.rbx)).get(str(actor.discord_id))
        except Exception:
            link = {"UserId": 0}  # cannot check now; the game checks again
        if not isinstance(link, dict) or not isinstance(link.get("UserId"), int):
            await interaction.response.send_message(A.LINK_FIRST, ephemeral=True)
            return
        await interaction.response.send_modal(ActionModal(self.button, self.user_id))


def add_case_buttons(view: discord.ui.View, record: dict | None, role: str | None = None, *, first_row: int = 0) -> discord.ui.View:
    """Add case buttons to a view. role=None shows all buttons for the case state (shared alerts)."""
    uid = int((record or {}).get("UserId") or 0)
    if not uid:
        return view
    names = A.case_buttons(record) if role is None else A.visible_buttons(record, role)
    for i, b in enumerate(names):
        item = ActionButton(b, uid)
        item.item.row = first_row + i // 5
        view.add_item(item)
    return view


def alert_view(record: dict | None) -> discord.ui.View:
    return add_case_buttons(discord.ui.View(timeout=None), record)
