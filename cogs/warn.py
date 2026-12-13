# -*- coding: utf-8 -*-
import discord
from discord.ext import commands
from discord import app_commands
import json
import os
from datetime import datetime, timezone
import config

# ==================== CONFIGURATION ====================
DATA_FILE = "warns.json"
WARN_LOG_CHANNEL_ID = 1555239961333334016  # Moderation channel for warn logs
# ========================================================


def load_data():
    if os.path.exists(DATA_FILE):
        try:
            with open(DATA_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            print(f"[DB Error] Failed to load JSON file: {e}")
            return {}
    return {}


async def has_allowed_role(interaction: discord.Interaction) -> bool:
    """Allow access for configured role IDs or server admins."""
    if not hasattr(config, "ALLOWED_COMMAND_ROLES") or not config.ALLOWED_COMMAND_ROLES:
        return True

    if interaction.user.guild_permissions.administrator:
        return True

    user_role_ids = [role.id for role in interaction.user.roles]
    has_role = any(role_id in user_role_ids for role_id in config.ALLOWED_COMMAND_ROLES)

    if not has_role:
        await interaction.response.send_message(
            "❌ Nie masz uprawnień do użycia tej komendy.",
            ephemeral=True
        )
    return has_role


class WarnCog(commands.Cog):
    """Moderation warnings system."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.warn_data = load_data()

    def save_data(self):
        try:
            with open(DATA_FILE, "w", encoding="utf-8") as f:
                json.dump(self.warn_data, f, indent=4)
        except Exception as e:
            print(f"[DB Error] Failed to save JSON file: {e}")

    def ensure_user_exists(self, user_id: str):
        if user_id not in self.warn_data:
            self.warn_data[user_id] = {
                "warns": []
            }

    async def send_mod_log(self, guild: discord.Guild, embed: discord.Embed):
        """Send a log embed to the configured moderation channel, if it exists."""
        channel = guild.get_channel(WARN_LOG_CHANNEL_ID)
        if channel is None:
            try:
                channel = await guild.fetch_channel(WARN_LOG_CHANNEL_ID)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                return
        try:
            await channel.send(embed=embed)
        except (discord.Forbidden, discord.HTTPException):
            pass

    # --- COMMANDS ---

    @app_commands.command(name="warn", description="[Moderator] Issue a warning to a user")
    @app_commands.default_permissions(administrator=True)
    @app_commands.check(has_allowed_role)
    async def warn(self, interaction: discord.Interaction, user: discord.Member, reason: str = "No reason provided"):
        if user.bot:
            await interaction.response.send_message("❌ You cannot warn a bot!", ephemeral=True)
            return

        # Check hierarchy to prevent kicking members with higher/equal roles
        if user.top_role >= interaction.guild.me.top_role:
            await interaction.response.send_message("❌ Bot lacks high enough permissions to manage this user!", ephemeral=True)
            return

        user_id = str(user.id)
        self.ensure_user_exists(user_id)

        warn_entry = {
            "reason": reason,
            "date": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            "admin": interaction.user.display_name
        }

        self.warn_data[user_id]["warns"].append(warn_entry)
        total_warns = len(self.warn_data[user_id]["warns"])

        try:
            if total_warns == 1:
                warning_message = f"⚠️ You received your first warning on **{interaction.guild.name}**.\n**Reason:** {reason}\n**Status:** 1/3\nPlease avoid breaking the rules."
            elif total_warns == 2:
                warning_message = f"⚠️ You received your second warning on **{interaction.guild.name}**.\n**Reason:** {reason}\n**Status:** 2/3\nOne more warning will result in a ban."
            else:
                warning_message = f"⚠️ You received your third warning on **{interaction.guild.name}**.\n**Reason:** {reason}\n**Status:** 3/3\nThis may lead to a server ban after admin confirmation."

            await user.send(warning_message)
        except Exception:
            pass

        embed = discord.Embed(
            title="⚠️ Warning Issued!",
            color=discord.Color.orange()
        )
        embed.description = f"User {user.mention} received a warning from **{interaction.user.display_name}**.\n\n**Reason:** {reason}\n**Current status:** `{total_warns}/3`"

        log_embed = discord.Embed(
            title="⚠️ New Warn",
            color=discord.Color.orange(),
            timestamp=datetime.now(timezone.utc)
        )
        log_embed.add_field(name="User", value=f"{user.mention} (`{user.id}`)", inline=False)
        log_embed.add_field(name="Moderator", value=interaction.user.display_name, inline=False)
        log_embed.add_field(name="Reason", value=reason, inline=False)
        log_embed.add_field(name="Status", value=f"{total_warns}/3", inline=False)
        await self.send_mod_log(interaction.guild, log_embed)

        # HANDLE 3RD WARN (WAIT FOR ADMIN CONFIRMATION BEFORE BAN)
        if total_warns >= 3:
            confirm_embed = discord.Embed(
                title="🚨 3 WARNINGS REACHED",
                description=f"{user.mention} has reached **3/3 warnings**.\n\nDo you want to ban them from the server?",
                color=discord.Color.red()
            )
            confirm_embed.add_field(name="Reason", value=reason, inline=False)
            confirm_embed.add_field(name="Warn count", value=f"{total_warns}/3", inline=False)

            view = discord.ui.View(timeout=30)
            confirm_button = discord.ui.Button(label="Ban user", style=discord.ButtonStyle.danger, emoji="🚫")
            cancel_button = discord.ui.Button(label="Cancel", style=discord.ButtonStyle.secondary, emoji="✖️")

            async def confirm_ban_callback(button_interaction: discord.Interaction):
                try:
                    await interaction.guild.ban(user, reason="Reached 3 warning limit.")
                    self.warn_data[user_id]["warns"] = []
                    self.save_data()

                    try:
                        await user.send(f"🚫 You were banned from **{interaction.guild.name}** for reaching 3 warnings!\n**Last Reason:** {reason}")
                    except Exception:
                        pass

                    result_embed = discord.Embed(
                        title="✅ User Banned",
                        description=f"{user.mention} was banned after reaching **3 warnings**.",
                        color=discord.Color.red()
                    )
                    await button_interaction.response.edit_message(embed=result_embed, view=None)

                    ban_log_embed = discord.Embed(
                        title="🚫 User Banned (3 Warns)",
                        color=discord.Color.red(),
                        timestamp=datetime.now(timezone.utc)
                    )
                    ban_log_embed.add_field(name="User", value=f"{user.mention} (`{user.id}`)", inline=False)
                    ban_log_embed.add_field(name="Banned by", value=button_interaction.user.display_name, inline=False)
                    ban_log_embed.add_field(name="Last reason", value=reason, inline=False)
                    await self.send_mod_log(interaction.guild, ban_log_embed)
                except discord.Forbidden:
                    fail_embed = discord.Embed(
                        title="⚠️ Ban Failed",
                        description="Bot does not have permission to ban this user.",
                        color=discord.Color.orange()
                    )
                    await button_interaction.response.edit_message(embed=fail_embed, view=None)

            async def cancel_callback(button_interaction: discord.Interaction):
                cancelled_embed = discord.Embed(
                    title="❌ Ban Cancelled",
                    description=f"Ban for {user.mention} was cancelled by admin.",
                    color=discord.Color.orange()
                )
                await button_interaction.response.edit_message(embed=cancelled_embed, view=None)

            confirm_button.callback = confirm_ban_callback
            cancel_button.callback = cancel_callback
            view.add_item(confirm_button)
            view.add_item(cancel_button)

            self.save_data()
            await interaction.response.send_message(embed=confirm_embed, view=view)
            return

        self.save_data()
        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="warns", description="Check your current active warnings")
    async def warns(self, interaction: discord.Interaction):
        user_id = str(interaction.user.id)
        self.ensure_user_exists(user_id)

        user_warns = self.warn_data[user_id].get("warns", [])

        embed = discord.Embed(
            title=f"⚠️ Your Warnings ({len(user_warns)}/3)",
            color=discord.Color.yellow() if user_warns else discord.Color.green()
        )

        if not user_warns:
            embed.description = "You're clean! You have no warnings. 🎉"
        else:
            for idx, w in enumerate(user_warns, 1):
                embed.add_field(
                    name=f"Warning #{idx} — {w['date']}",
                    value=f"**Reason:** {w['reason']}\n**Issued by:** {w['admin']}",
                    inline=False
                )

        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="cwarns", description="[Moderator] Check a user's warning history")
    @app_commands.default_permissions(administrator=True)
    @app_commands.check(has_allowed_role)
    async def cwarns(self, interaction: discord.Interaction, user: discord.Member):
        user_id = str(user.id)
        self.ensure_user_exists(user_id)

        user_warns = self.warn_data[user_id].get("warns", [])

        embed = discord.Embed(
            title=f"📋 Warning History: {user.display_name}",
            color=discord.Color.blue()
        )

        if not user_warns:
            embed.description = "This user has no active warnings."
        else:
            for idx, w in enumerate(user_warns, 1):
                embed.add_field(
                    name=f"Warning #{idx} ({w['date']})",
                    value=f"**Reason:** {w['reason']}\n**Admin:** {w['admin']}",
                    inline=False
                )

        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="warnlist", description="[Moderator] List all users with active warnings (mod channel only)")
    @app_commands.default_permissions(administrator=True)
    @app_commands.check(has_allowed_role)
    async def warnlist(self, interaction: discord.Interaction):
        if interaction.channel_id != WARN_LOG_CHANNEL_ID:
            channel_mention = f"<#{WARN_LOG_CHANNEL_ID}>"
            await interaction.response.send_message(
                f"❌ Tej komendy można użyć tylko na kanale {channel_mention}.",
                ephemeral=True
            )
            return

        embed = discord.Embed(
            title="📋 Active Warnings List",
            color=discord.Color.blue()
        )

        users_with_warns = {uid: data for uid, data in self.warn_data.items() if data.get("warns")}

        if not users_with_warns:
            embed.description = "No users currently have active warnings. 🎉"
        else:
            for uid, data in users_with_warns.items():
                user_warns = data["warns"]
                lines = []
                for idx, w in enumerate(user_warns, 1):
                    lines.append(f"**#{idx}** ({w['date']}) — {w['reason']} *(by {w['admin']})*")
                embed.add_field(
                    name=f"<@{uid}> — {len(user_warns)}/3",
                    value="\n".join(lines),
                    inline=False
                )

        await interaction.response.send_message(embed=embed)

    @app_commands.command(name="clearwarns", description="[Moderator] Clear warnings for a user")
    @app_commands.default_permissions(administrator=True)
    @app_commands.check(has_allowed_role)
    async def clearwarns(self, interaction: discord.Interaction, user: discord.Member):
        user_id = str(user.id)
        self.ensure_user_exists(user_id)

        self.warn_data[user_id]["warns"] = []
        self.save_data()

        await interaction.response.send_message(f"🧹 Successfully cleared warnings for {user.mention}.", ephemeral=True)

        clear_log_embed = discord.Embed(
            title="🧹 Warnings Cleared",
            color=discord.Color.green(),
            timestamp=datetime.now(timezone.utc)
        )
        clear_log_embed.add_field(name="User", value=f"{user.mention} (`{user.id}`)", inline=False)
        clear_log_embed.add_field(name="Cleared by", value=interaction.user.display_name, inline=False)
        await self.send_mod_log(interaction.guild, clear_log_embed)

    @commands.Cog.listener()
    async def on_ready(self):
        print(f"[Warn] Ready as {self.bot.user.name}")


async def setup(bot: commands.Bot):
    await bot.add_cog(WarnCog(bot))
