# -*- coding: utf-8 -*-
import discord
from discord import app_commands
from discord.ext import commands, tasks
from datetime import datetime, timezone
import json
import os
import time
import config

# ==================== CONFIGURATION ====================
# Set your channel ID where the leaderboard embed should live
LEADERBOARD_CHANNEL_ID = 1553870531747389570  # <--- Change to your actual Leaderboard Channel ID

# Paste the message ID here AFTER the bot sends the first leaderboard message
LEADERBOARD_MESSAGE_ID = 1553870531747389570

# Roles awarded for reaching a minimum level. Example: level 5+ gets Level 5 role,
# level 10+ gets Level 10 role, etc.
LEVEL_ROLES = {
    5: 1558015963968831588,
    10: 222222222222222222,
    15: 333333333333333333,
}

# Users with these roles are excluded from leaderboard rankings.
EXCLUDED_ROLE_IDS = {
    1343275119639920720,
    1343275207984680960,
    1553482479309033514,
    1446928002117275708,
}

DATA_FILE = "levels.json"
# ========================================================


def get_required_xp(level: int) -> int:
    return 50 * (level ** 2) + 100


def get_current_month_key() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m")


def member_has_excluded_role(member: discord.Member) -> bool:
    return any(role.id in EXCLUDED_ROLE_IDS for role in member.roles)


# --- INTERACTIVE LEADERBOARD BUTTON VIEW ---
class LeaderboardView(discord.ui.View):
    def __init__(self, cog: "LeaderCog"):
        super().__init__(timeout=None)  # Persistent view (never expires)
        self.cog = cog

    @discord.ui.button(
        label="Check My Rank",
        style=discord.ButtonStyle.primary,
        emoji="📊",
        custom_id="leaderboard_check_xp_btn"
    )
    async def check_xp_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        user_id = str(interaction.user.id)
        data = self.cog.user_data.get(user_id, {"xp": 0, "level": 0, "monthly_xp": 0})

        lvl = data.get("level", 0)
        xp = data.get("xp", 0)
        m_xp = data.get("monthly_xp", 0)
        req_xp = get_required_xp(lvl)

        embed = discord.Embed(
            title=f"📊 Profile: {interaction.user.display_name}",
            color=discord.Color.blue()
        )
        embed.set_thumbnail(url=interaction.user.display_avatar.url)
        embed.add_field(name="Total Level", value=f"**{lvl}**", inline=True)
        embed.add_field(name="Total XP Progress", value=f"**{xp} / {req_xp}**", inline=True)
        embed.add_field(name="This Month XP", value=f"**{m_xp} XP**", inline=True)
        embed.set_footer(text="Only you can see this message")

        await interaction.response.send_message(embed=embed, ephemeral=True)


class LeaderCog(commands.Cog):
    """XP / leveling system with an auto-refreshing leaderboard."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.user_data = self.load_data()
        self.msg_cooldowns = {}
        self.leaderboard_message_id = LEADERBOARD_MESSAGE_ID

    def load_data(self):
        if os.path.exists(DATA_FILE):
            try:
                with open(DATA_FILE, "r", encoding="utf-8") as f:
                    return json.load(f)
            except Exception as e:
                print(f"[DB Error] Failed to load JSON: {e}")
                return {}
        return {}

    def save_data(self):
        try:
            with open(DATA_FILE, "w", encoding="utf-8") as f:
                json.dump(self.user_data, f, indent=4)
        except Exception as e:
            print(f"[DB Error] Failed to save JSON: {e}")

    async def cog_load(self):
        self.bot.add_view(LeaderboardView(self))
        if not self.voice_xp_loop.is_running():
            self.voice_xp_loop.start()
        if not self.update_leaderboard.is_running():
            self.update_leaderboard.start()

    def cog_unload(self):
        self.voice_xp_loop.cancel()
        self.update_leaderboard.cancel()

    # --- XP & LEVEL LOGIC ---
    async def sync_member_level_roles(self, member: discord.Member):
        user_id = str(member.id)
        user_level = self.user_data.get(user_id, {}).get("level", 0)

        roles_to_add = []
        roles_to_remove = []

        for level_threshold, role_id in sorted(LEVEL_ROLES.items()):
            role = member.guild.get_role(role_id)
            if not role:
                continue

            if user_level >= level_threshold:
                if role not in member.roles:
                    roles_to_add.append(role)
            else:
                if role in member.roles:
                    roles_to_remove.append(role)

        if roles_to_add:
            try:
                await member.add_roles(*roles_to_add, reason=f"Level role sync for level {user_level}")
                for role in roles_to_add:
                    print(f"[Role Granted] Added {role.name} to {member.display_name}")
            except discord.Forbidden:
                print(f"[Warning] Cannot assign level roles for {member.display_name}. Check bot role hierarchy in server settings!")

        if roles_to_remove:
            try:
                await member.remove_roles(*roles_to_remove, reason=f"Level role sync for level {user_level}")
                for role in roles_to_remove:
                    print(f"[Role Removed] Removed {role.name} from {member.display_name}")
            except discord.Forbidden:
                print(f"[Warning] Cannot remove level roles for {member.display_name}. Check bot role hierarchy in server settings!")

    async def sync_all_level_roles(self):
        for guild in self.bot.guilds:
            for member in guild.members:
                try:
                    await self.sync_member_level_roles(member)
                except Exception as e:
                    print(f"[Role Sync Error] {guild.name}/{member.display_name}: {e}")

    async def add_xp(self, member: discord.Member, amount: int):
        user_id = str(member.id)
        current_month = get_current_month_key()

        if user_id not in self.user_data:
            self.user_data[user_id] = {
                "xp": 0,
                "level": 0,
                "monthly_xp": 0,
                "monthly_history": {},
                "last_month": current_month
            }

        user_entry = self.user_data[user_id]
        user_entry.setdefault("monthly_history", {})

        # Automatic reset of monthly XP on new month
        previous_month = user_entry.get("last_month")
        if previous_month != current_month:
            if previous_month and user_entry.get("monthly_xp", 0) > 0:
                user_entry["monthly_history"][previous_month] = user_entry.get("monthly_xp", 0)
            user_entry["monthly_xp"] = 0
            user_entry["last_month"] = current_month

        user_entry["xp"] += amount
        user_entry["monthly_xp"] += amount

        current_xp = user_entry["xp"]
        current_lvl = user_entry["level"]

        # Check level up
        while current_xp >= get_required_xp(current_lvl):
            user_entry["level"] += 1
            current_lvl = user_entry["level"]
            print(f"[Level-Up] {member.display_name} reached Level {current_lvl}!")

        await self.sync_member_level_roles(member)
        self.save_data()

    # --- EVENTS (Message & Voice XP) ---
    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot or not message.guild:
            return

        user_id = message.author.id
        now = time.time()

        # 5-second cooldown per user
        if user_id not in self.msg_cooldowns or (now - self.msg_cooldowns[user_id]) >= 5:
            self.msg_cooldowns[user_id] = now
            await self.add_xp(message.author, 5)  # 5 XP per message

    # Voice XP task loop (Gives 30 XP per minute)
    @tasks.loop(minutes=1)
    async def voice_xp_loop(self):
        for guild in self.bot.guilds:
            for vc in guild.voice_channels:
                for member in vc.members:
                    try:
                        if member.bot or not member.voice or member.voice.self_mute or member.voice.self_deaf or vc == guild.afk_channel:
                            continue

                        await self.add_xp(member, 0)  # Voice XP temporarily disabled
                    except Exception as e:
                        # Never let a single member/guild error kill the whole loop forever
                        print(f"[Voice XP Error] {guild.name}/{vc.name} - {member}: {e}")

    @voice_xp_loop.before_loop
    async def before_voice_xp_loop(self):
        await self.bot.wait_until_ready()

    # --- AUTO-REFRESHING LEADERBOARD EMBED ---
    @tasks.loop(seconds=600)  # Update every 10 minutes
    async def update_leaderboard(self):
        try:
            await self._refresh_leaderboard_message()
        except Exception as e:
            # Never let a single bad refresh kill the whole loop forever
            print(f"[Leaderboard Error] {e}")

    @update_leaderboard.before_loop
    async def before_update_leaderboard(self):
        await self.bot.wait_until_ready()

    async def _refresh_leaderboard_message(self):
        if not LEADERBOARD_CHANNEL_ID:
            return

        channel = self.bot.get_channel(LEADERBOARD_CHANNEL_ID)
        if not channel:
            try:
                channel = await self.bot.fetch_channel(LEADERBOARD_CHANNEL_ID)
            except Exception:
                print(f"[Leaderboard Warning] Could not find channel with ID {LEADERBOARD_CHANNEL_ID}")
                return

        medals = ["🥇", "🥈", "🥉"]
        current_month_str = get_current_month_key()

        # 1. SORT ALL-TIME (Total Level & XP)
        visible_alltime = []
        for user_id_str, data in self.user_data.items():
            user_id = int(user_id_str)
            user = channel.guild.get_member(user_id) or self.bot.get_user(user_id)
            if isinstance(user, discord.Member) and member_has_excluded_role(user):
                continue
            visible_alltime.append((user_id_str, data))

        sorted_alltime = sorted(
            visible_alltime,
            key=lambda x: (x[1].get("level", 0), x[1].get("xp", 0)),
            reverse=True
        )

        alltime_text = ""
        for index, (user_id_str, data) in enumerate(sorted_alltime[:5], start=1):
            user_id = int(user_id_str)
            user = channel.guild.get_member(user_id) or self.bot.get_user(user_id)
            username = user.display_name if user else f"User ({user_id_str})"

            prefix = medals[index - 1] if index <= 3 else f"`#{index}`"
            req_xp = get_required_xp(data.get("level", 0))
            alltime_text += f"{prefix} **{username}** — Lvl **{data.get('level', 0)}** `({data.get('xp', 0)}/{req_xp} XP)`\n"

        if not alltime_text:
            alltime_text = "No active users yet."

        # 2. SORT MONTHLY (Current Month XP Gain)
        visible_monthly = []
        for user_id_str, data in self.user_data.items():
            user_id = int(user_id_str)
            user = channel.guild.get_member(user_id) or self.bot.get_user(user_id)
            if isinstance(user, discord.Member) and member_has_excluded_role(user):
                continue
            visible_monthly.append((user_id_str, data))

        sorted_monthly = sorted(
            visible_monthly,
            reverse=True
        )

        monthly_text = ""
        for index, (user_id_str, data) in enumerate(sorted_monthly[:5], start=1):
            m_xp = data.get("monthly_xp", 0)
            if m_xp <= 0:
                continue

            user_id = int(user_id_str)
            user = channel.guild.get_member(user_id) or self.bot.get_user(user_id)
            username = user.display_name if user else f"User ({user_id_str})"

            prefix = medals[index - 1] if index <= 3 else f"`#{index}`"
            monthly_text += f"{prefix} **{username}** — **+{m_xp} XP** gained\n"

        if not monthly_text:
            monthly_text = "No activity recorded this month yet."

        # EMBED CONSTRUCTION
        embed = discord.Embed(
            title="🏆 SERVER LEADERBOARD 🏆",
            description="*(Updates automatically every minute)*",
            color=discord.Color.gold()
        )

        rules_text = (
            "💬 **Text Chat:** +5 XP per msg (5s cooldown)\n"
            "🎙️ **Voice:** Temporarily disabled"
        )
        embed.add_field(name="⚙️ XP System", value=rules_text, inline=False)
        embed.add_field(name="👑 All-Time Top 5", value=alltime_text, inline=False)
        embed.add_field(name=f"📅 Monthly Top 5 ({current_month_str})", value=monthly_text, inline=False)

        embed.set_footer(text="Chat Org • Last Updated")
        embed.timestamp = discord.utils.utcnow()

        view = LeaderboardView(self)

        if self.leaderboard_message_id:
            try:
                msg = await channel.fetch_message(self.leaderboard_message_id)
                await msg.edit(embed=embed, view=view)
                return
            except discord.NotFound:
                pass

        # Send first leaderboard message
        new_msg = await channel.send(embed=embed, view=view)
        self.leaderboard_message_id = new_msg.id
        print(f"\n==================================================")
        print(f"[LEADERBOARD] CREATED NEW LEADERBOARD MESSAGE!")
        print(f"[LEADERBOARD] Copy this ID into LEADERBOARD_MESSAGE_ID: {new_msg.id}")
        print(f"==================================================\n")

    # --- USER COMMAND: /RANK ---
    @app_commands.command(name="rank", description="Check your current level and XP progression")
    async def rank(self, interaction: discord.Interaction, user: discord.Member = None):
        target = user or interaction.user
        user_id = str(target.id)

        data = self.user_data.get(user_id, {"xp": 0, "level": 0, "monthly_xp": 0})
        lvl = data.get("level", 0)
        xp = data.get("xp", 0)
        m_xp = data.get("monthly_xp", 0)
        req_xp = get_required_xp(lvl)

        embed = discord.Embed(
            title=f"📊 Rank Profile: {target.display_name}",
            color=discord.Color.blue()
        )
        embed.set_thumbnail(url=target.display_avatar.url)
        embed.add_field(name="Total Level", value=f"**{lvl}**", inline=True)
        embed.add_field(name="XP Progress", value=f"**{xp} / {req_xp}**", inline=True)
        embed.add_field(name="Monthly XP", value=f"**{m_xp} XP**", inline=True)

        await interaction.response.send_message(embed=embed, ephemeral=True)

    # --- ADMIN COMMAND: /ADDXP ---
    @app_commands.command(name="addxp", description="[Admin] Add custom XP to a user")
    @app_commands.checks.has_permissions(administrator=True)
    async def add_xp_command(self, interaction: discord.Interaction, user: discord.Member, amount: int):
        if amount <= 0:
            await interaction.response.send_message("❌ XP amount must be greater than 0.", ephemeral=True)
            return

        await self.add_xp(user, amount)

        user_id = str(user.id)
        new_lvl = self.user_data[user_id]["level"]
        new_xp = self.user_data[user_id]["xp"]

        embed = discord.Embed(
            title="✅ XP Added Successfully",
            description=f"Added **{amount} XP** to {user.mention}.\nCurrent status: **Level {new_lvl}** (`{new_xp} XP`)",
            color=discord.Color.green()
        )
        await interaction.response.send_message(embed=embed)

    # --- ADMIN COMMAND: /RESETXP ---
    @app_commands.command(name="resetxp", description="[Admin] Reset a user's XP and Level to 0")
    @app_commands.checks.has_permissions(administrator=True)
    async def reset_xp_command(self, interaction: discord.Interaction, user: discord.Member):
        user_id = str(user.id)

        if user_id in self.user_data:
            current_month = get_current_month_key()
            self.user_data[user_id] = {
                "xp": 0,
                "level": 0,
                "monthly_xp": 0,
                "monthly_history": {},
                "last_month": current_month
            }
            self.save_data()

        embed = discord.Embed(
            title="🔄 Level Progress Reset",
            description=f"Successfully reset level and XP for {user.mention} back to **0**.",
            color=discord.Color.red()
        )
        await interaction.response.send_message(embed=embed, ephemeral=True)

    @commands.Cog.listener()
    async def on_ready(self):
        print(f"[Leader] Ready as {self.bot.user.name}")
        await self.sync_all_level_roles()


async def setup(bot: commands.Bot):
    await bot.add_cog(LeaderCog(bot))
