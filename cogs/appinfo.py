# -*- coding: utf-8 -*-
import discord
from discord.ext import commands
from discord import app_commands
import config
from datetime import datetime

APPINFO_CHANNEL_ID = config.APPINFO_CHANNEL_ID


async def has_allowed_role(interaction: discord.Interaction) -> bool:
    if not config.ALLOWED_COMMAND_ROLES:
        return True

    user_role_ids = [role.id for role in interaction.user.roles]
    has_role = any(role_id in user_role_ids for role_id in config.ALLOWED_COMMAND_ROLES)

    if not has_role:
        await interaction.response.send_message(
            "❌ You don't have permission to use this command.",
            ephemeral=True,
        )
    return has_role


class AppInfoCog(commands.Cog):
    """Reports the status of the bot's loaded features (cogs)."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @app_commands.command(name="appinfo", description="Send app status embed with running bot status")
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.check(has_allowed_role)
    async def appinfo(self, interaction: discord.Interaction):
        channel = interaction.channel
        if not channel:
            await interaction.response.send_message("❌ This command must be used in a text channel.", ephemeral=True)
            return

        status_lines = [f"✅ {cog_name} — loaded" for cog_name in sorted(self.bot.cogs.keys())]

        embed = discord.Embed(
            title="📊 App Status",
            description="\n".join(status_lines) or "No cogs loaded.",
            color=discord.Color.blue(),
        )
        embed.add_field(
            name="Updated",
            value=datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S UTC"),
            inline=False,
        )
        embed.set_footer(text="DizzyFOF Bot Dashboard")

        await channel.send(embed=embed)
        await interaction.response.send_message("✅ Status embed sent.", ephemeral=True)

    @commands.Cog.listener()
    async def on_ready(self):
        print(f"[AppInfo] Ready as {self.bot.user.name}")


async def setup(bot: commands.Bot):
    await bot.add_cog(AppInfoCog(bot))
