# -*- coding: utf-8 -*-
import asyncio
import json
import os
import re
import sys
import time
from typing import Optional, Union

# Make `import config` work when this file is run directly from cogs/
ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT_DIR not in sys.path:
    sys.path.insert(0, ROOT_DIR)

import discord
from discord import app_commands
from discord.ext import commands, tasks

import config

# ==================== CONFIG ====================
# Channel where the "active reminders" list embed lives (set your ID here)
REMIND_LIST_CHANNEL_ID = 1564332486484295724
# Channel where every fired reminder is ALSO posted (0 = disabled).
# The reminder is still sent to the channel where /remind was used.
REMIND_EXTRA_CHANNEL_ID = 1564332486484295724

DATA_FILE = os.path.join(ROOT_DIR, "reminders.json")
MIN_SECONDS = 10
MAX_SECONDS = 365 * 24 * 3600
MAX_REMINDERS_PER_USER = 10
# ================================================

UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}
DURATION_TOKEN = re.compile(r"(\d+)\s*([smhdw])", re.IGNORECASE)


def parse_duration(text: str) -> Optional[int]:
    """Parse strings like '10m', '2h', '1d 30m', '1h30m' into seconds. Returns None if invalid."""
    text = text.strip().lower()
    if not text:
        return None
    pos = 0
    total = 0
    for match in DURATION_TOKEN.finditer(text):
        # Only whitespace allowed between tokens
        if text[pos:match.start()].strip():
            return None
        total += int(match.group(1)) * UNIT_SECONDS[match.group(2)]
        pos = match.end()
    if text[pos:].strip() or total == 0:
        return None
    return total


def format_duration(seconds: int) -> str:
    parts = []
    for label, size in (("d", 86400), ("h", 3600), ("m", 60), ("s", 1)):
        if seconds >= size:
            parts.append(f"{seconds // size}{label}")
            seconds %= size
    return " ".join(parts) or "0s"


async def has_allowed_role(interaction: discord.Interaction) -> bool:
    """Only server admins or members with a role from ALLOWED_COMMAND_ROLES may use these commands."""
    if interaction.user.guild_permissions.administrator:
        return True

    allowed = getattr(config, "ALLOWED_COMMAND_ROLES", None) or []
    if any(role.id in allowed for role in interaction.user.roles):
        return True

    await interaction.response.send_message(
        "❌ You don't have permission to use this command.",
        ephemeral=True
    )
    return False


class Remind(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.lock = asyncio.Lock()
        self.data = self.load_data()

    # ---------- storage ----------
    def load_data(self) -> dict:
        if os.path.exists(DATA_FILE):
            try:
                with open(DATA_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    data.setdefault("reminders", [])
                    data.setdefault("next_id", 1)
                    data.setdefault("list_message_id", None)
                    return data
            except Exception as e:
                print(f"[Remind] Failed to load data: {e}")
        return {"reminders": [], "next_id": 1, "list_message_id": None}

    def save_data(self):
        try:
            with open(DATA_FILE, "w", encoding="utf-8") as f:
                json.dump(self.data, f, indent=4)
        except Exception as e:
            print(f"[Remind] Failed to save data: {e}")

    # ---------- lifecycle ----------
    async def cog_load(self):
        self.check_reminders.start()

    async def cog_unload(self):
        self.check_reminders.cancel()

    # ---------- list embed ----------
    def build_list_embed(self) -> discord.Embed:
        reminders = sorted(self.data["reminders"], key=lambda r: r["due"])
        embed = discord.Embed(
            title="⏰ Active Reminders",
            color=discord.Color.blurple(),
        )
        if not reminders:
            embed.description = "No active reminders."
        else:
            lines = []
            for r in reminders:
                ping = ""
                if r.get("ping_id"):
                    ping = f" • ping <@&{r['ping_id']}>" if r.get("ping_type") == "role" else f" • ping <@{r['ping_id']}>"
                text = r["text"] if len(r["text"]) <= 80 else r["text"][:77] + "..."
                lines.append(f"`#{r['id']}` <t:{r['due']}:R> (<t:{r['due']}:f>) — {text}\n└ by <@{r['user_id']}>{ping}")
            description = "\n".join(lines)
            if len(description) > 4000:
                description = description[:3990] + "\n..."
            embed.description = description
        embed.set_footer(text=f"{len(reminders)} active • Last updated")
        embed.timestamp = discord.utils.utcnow()
        return embed

    async def refresh_list(self):
        if not REMIND_LIST_CHANNEL_ID:
            return
        channel = self.bot.get_channel(REMIND_LIST_CHANNEL_ID)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(REMIND_LIST_CHANNEL_ID)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                print(f"[Remind] Could not find list channel {REMIND_LIST_CHANNEL_ID}")
                return

        embed = self.build_list_embed()
        msg_id = self.data.get("list_message_id")
        if msg_id:
            try:
                msg = await channel.fetch_message(msg_id)
                await msg.edit(embed=embed)
                return
            except discord.NotFound:
                pass
            except Exception as e:
                print(f"[Remind] Failed to edit list message: {e}")
                return

        try:
            new_msg = await channel.send(embed=embed)
            self.data["list_message_id"] = new_msg.id
            self.save_data()
        except Exception as e:
            print(f"[Remind] Failed to send list message: {e}")

    # ---------- scheduler ----------
    @tasks.loop(seconds=10)
    async def check_reminders(self):
        try:
            now = int(time.time())
            async with self.lock:
                due = [r for r in self.data["reminders"] if r["due"] <= now]
                if not due:
                    return
                self.data["reminders"] = [r for r in self.data["reminders"] if r["due"] > now]
                self.save_data()

            for r in due:
                await self.fire(r)
            await self.refresh_list()
        except Exception as e:
            # Never let an unexpected error kill the loop forever
            print(f"[Remind] check_reminders error: {e}")

    @check_reminders.before_loop
    async def before_check(self):
        await self.bot.wait_until_ready()

    async def fire(self, r: dict):
        channel = self.bot.get_channel(r["channel_id"])
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(r["channel_id"])
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                channel = None

        mentions = [f"<@{r['user_id']}>"]
        user_ids = [r["user_id"]]
        role_ids = []
        if r.get("ping_id"):
            if r.get("ping_type") == "role":
                mentions.append(f"<@&{r['ping_id']}>")
                role_ids.append(r["ping_id"])
            elif r["ping_id"] != r["user_id"]:
                mentions.append(f"<@{r['ping_id']}>")
                user_ids.append(r["ping_id"])

        embed = discord.Embed(
            title="⏰ Reminder",
            description=r["text"],
            color=discord.Color.gold(),
        )
        embed.set_footer(text=f"Set by user ID {r['user_id']} • #{r['id']}")
        embed.timestamp = discord.utils.utcnow()

        allowed = discord.AllowedMentions(
            everyone=False,
            users=[discord.Object(id=i) for i in user_ids],
            roles=[discord.Object(id=i) for i in role_ids],
        )

        sent = False
        try:
            if channel is not None:
                await channel.send(content=" ".join(mentions), embed=embed, allowed_mentions=allowed)
                sent = True
        except (discord.Forbidden, discord.HTTPException) as e:
            print(f"[Remind] Failed to send reminder #{r['id']} to channel: {e}")

        # Additionally post to the fixed extra channel (if configured and different)
        if REMIND_EXTRA_CHANNEL_ID and REMIND_EXTRA_CHANNEL_ID != r["channel_id"]:
            try:
                extra = self.bot.get_channel(REMIND_EXTRA_CHANNEL_ID) or await self.bot.fetch_channel(REMIND_EXTRA_CHANNEL_ID)
                await extra.send(content=" ".join(mentions), embed=embed, allowed_mentions=allowed)
                sent = True
            except Exception as e:
                print(f"[Remind] Failed to send reminder #{r['id']} to extra channel: {e}")

        if sent:
            return

        # Fallback: DM the creator
        try:
            user = self.bot.get_user(r["user_id"]) or await self.bot.fetch_user(r["user_id"])
            await user.send(embed=embed)
        except Exception as e:
            print(f"[Remind] Failed to DM reminder #{r['id']}: {e}")

    # ---------- commands ----------
    @app_commands.command(name="remind", description="[Moderator] Set a reminder (e.g. 10m, 2h, 1d 30m)")
    @app_commands.default_permissions(administrator=True)
    @app_commands.check(has_allowed_role)
    @app_commands.describe(
        when="In how long, e.g. 10m, 2h, 1d, 1h30m (units: s, m, h, d, w)",
        about="What should I remind about?",
        ping="Optional: user or role to ping as well",
    )
    async def remind(
        self,
        interaction: discord.Interaction,
        when: str,
        about: app_commands.Range[str, 1, 500],
        ping: Optional[Union[discord.Member, discord.Role]] = None,
    ):
        seconds = parse_duration(when)
        if seconds is None:
            await interaction.response.send_message(
                "❌ Invalid time. Use e.g. `10m`, `2h`, `1d`, `1h30m` (units: s, m, h, d, w).",
                ephemeral=True,
            )
            return
        if seconds < MIN_SECONDS:
            await interaction.response.send_message(f"❌ Minimum is {MIN_SECONDS} seconds.", ephemeral=True)
            return
        if seconds > MAX_SECONDS:
            await interaction.response.send_message("❌ Maximum is 365 days.", ephemeral=True)
            return

        ping_id = None
        ping_type = None
        if ping is not None:
            if isinstance(ping, discord.Role):
                if ping.is_default():
                    await interaction.response.send_message("❌ You cannot ping @everyone.", ephemeral=True)
                    return
                ping_id, ping_type = ping.id, "role"
            else:
                if ping.bot:
                    await interaction.response.send_message("❌ You cannot ping a bot.", ephemeral=True)
                    return
                ping_id, ping_type = ping.id, "user"

        async with self.lock:
            user_count = sum(1 for r in self.data["reminders"] if r["user_id"] == interaction.user.id)
            if user_count >= MAX_REMINDERS_PER_USER:
                await interaction.response.send_message(
                    f"❌ You already have {MAX_REMINDERS_PER_USER} active reminders.", ephemeral=True
                )
                return

            due = int(time.time()) + seconds
            reminder = {
                "id": self.data["next_id"],
                "user_id": interaction.user.id,
                "channel_id": interaction.channel_id,
                "guild_id": interaction.guild_id,
                "text": about,
                "ping_id": ping_id,
                "ping_type": ping_type,
                "due": due,
            }
            self.data["next_id"] += 1
            self.data["reminders"].append(reminder)
            self.save_data()

        ping_text = ""
        if ping is not None:
            ping_text = f"\n👥 Will also ping {ping.mention}"
        await interaction.response.send_message(
            f"✅ Reminder `#{reminder['id']}` set for <t:{due}:f> (<t:{due}:R>, in {format_duration(seconds)}).\n"
            f"📝 {about}{ping_text}",
            allowed_mentions=discord.AllowedMentions.none(),
        )
        await self.refresh_list()

    @app_commands.command(name="remind-cancel", description="[Moderator] Cancel a reminder")
    @app_commands.default_permissions(administrator=True)
    @app_commands.check(has_allowed_role)
    @app_commands.describe(reminder_id="Reminder ID (shown as #ID in the list)")
    async def remind_cancel(self, interaction: discord.Interaction, reminder_id: int):
        async with self.lock:
            target = next((r for r in self.data["reminders"] if r["id"] == reminder_id), None)
            if target is None:
                await interaction.response.send_message("❌ Reminder not found.", ephemeral=True)
                return
            self.data["reminders"].remove(target)
            self.save_data()

        await interaction.response.send_message(f"🗑️ Reminder `#{reminder_id}` cancelled.")
        await self.refresh_list()


async def setup(bot: commands.Bot):
    await bot.add_cog(Remind(bot))


# ==================== STANDALONE MODE ====================
# Lets you run this file as its own pm2 process: pm2 start remind.py --name remind
if __name__ == "__main__":
    class RemindBot(commands.Bot):
        def __init__(self):
            intents = discord.Intents.default()
            intents.members = True
            super().__init__(command_prefix="!", intents=intents)

        async def setup_hook(self):
            await self.add_cog(Remind(self))
            guild = config.GUILD_ID
            self.tree.copy_global_to(guild=guild)
            await self.tree.sync(guild=guild)
            print("[Remind] Synced commands")

        async def on_ready(self):
            print(f"[Remind] Logged in as {self.user.name}")

    RemindBot().run(config.BOT_TOKEN)