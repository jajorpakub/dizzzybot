# -*- coding: utf-8 -*-
import discord
from discord import app_commands
from discord.ext import commands
import json
import os
import config

# ==================== CONFIGURATION ====================
AUX_SING_CHANNEL_ID = config.AUX_SING_CHANNEL_ID
DATA_FILE = "aux_sing_data.json"
# ========================================================


def load_data():
    if os.path.exists(DATA_FILE):
        try:
            with open(DATA_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            print(f"[AuxSing] Failed to load data: {e}")
    return {"artists": [], "submitted_users": [], "summary_message_id": None}


def save_data(data):
    try:
        with open(DATA_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=4)
    except Exception as e:
        print(f"[AuxSing] Failed to save data: {e}")


async def has_allowed_role(interaction: discord.Interaction) -> bool:
    if interaction.user.guild_permissions.administrator:
        return True

    if getattr(config, "ALLOWED_COMMAND_ROLES", None):
        user_role_ids = [role.id for role in interaction.user.roles]
        if any(role_id in user_role_ids for role_id in config.ALLOWED_COMMAND_ROLES):
            return True

    await interaction.response.send_message(
        "❌ You don't have permission to use this command.",
        ephemeral=True
    )
    return False


# --- FORM (MODAL) ---
class AuxSingModal(discord.ui.Modal, title="🎤 Sing for Tournament"):
    def __init__(self, cog: "AuxSingCog"):
        super().__init__()
        self.cog = cog

    nick = discord.ui.TextInput(
        label="Nick",
        placeholder="Your nick",
        required=True,
        max_length=100
    )

    twitch_nick = discord.ui.TextInput(
        label="Twitch Nick",
        placeholder="Your Twitch nick",
        required=True,
        max_length=100
    )

    artist = discord.ui.TextInput(
        label="ONE artist you represent",
        placeholder="e.g. Travis Scott",
        required=True,
        max_length=100
    )

    async def on_submit(self, interaction: discord.Interaction):
        cog = self.cog
        user_id = str(interaction.user.id)
        if user_id in cog.data.get("submitted_users", []):
            await interaction.response.send_message(
                "❌ You have already submitted an entry!",
                ephemeral=True
            )
            return

        artist_name = self.artist.value.strip()
        taken_artists = [a.lower() for a in cog.data.get("artists", [])]
        if artist_name.lower() in taken_artists:
            await interaction.response.send_message(
                f"❌ {artist_name} has already been claimed by someone else. Please pick a different artist!",
                ephemeral=True
            )
            return

        channel = await cog.get_channel_safe(AUX_SING_CHANNEL_ID)

        if not channel:
            await interaction.response.send_message(
                "❌ Submission channel not found!",
                ephemeral=True
            )
            return

        message = (
            f"Nick: {self.nick.value}\n"
            f"Twitch Nick: {self.twitch_nick.value}\n"
            f"Artist: {artist_name}"
        )

        await channel.send(message)

        cog.data.setdefault("artists", []).append(artist_name)
        cog.data.setdefault("submitted_users", []).append(user_id)
        save_data(cog.data)
        await cog.update_artist_summary(channel)
        await cog.update_user_summary(channel)

        await interaction.response.send_message("✅ Your submission has been sent!", ephemeral=True)


# --- BUTTON VIEW (PERSISTENT BUTTON) ---
class AuxSingButtonView(discord.ui.View):
    def __init__(self, cog: "AuxSingCog"):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(
        label="Sing for tournament",
        style=discord.ButtonStyle.green,
        emoji="🎤",
        custom_id="auxsing_button_persistent"
    )
    async def open_modal_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        user_id = str(interaction.user.id)
        if user_id in self.cog.data.get("submitted_users", []):
            await interaction.response.send_message(
                "❌ You have already submitted an entry!",
                ephemeral=True
            )
            return

        await interaction.response.send_modal(AuxSingModal(self.cog))


class AuxSingCog(commands.Cog):
    """AUX Wars sign-up tournament."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.data = load_data()

    async def cog_load(self):
        # Register the persistent button view so it keeps working after a restart
        self.bot.add_view(AuxSingButtonView(self))

    async def get_channel_safe(self, channel_id: int):
        """Return a channel from cache, falling back to an API fetch."""
        if not channel_id:
            return None
        channel = self.bot.get_channel(channel_id)
        if channel is None:
            try:
                channel = await self.bot.fetch_channel(channel_id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                return None
        return channel

    async def update_artist_summary(self, channel: discord.abc.Messageable):
        """Keep a single message in the channel up to date with every submitted artist so far."""
        artists = self.data.get("artists", [])
        artists_text = ", ".join(artists) if artists else "No submissions yet."
        summary_text = f"**Artists submitted so far ({len(artists)}):** {artists_text}"

        msg_id = self.data.get("summary_message_id")
        if msg_id:
            try:
                msg = await channel.fetch_message(msg_id)
                await msg.edit(content=summary_text)
                return
            except discord.NotFound:
                pass
            except Exception as e:
                print(f"[AuxSing] Failed to edit summary message: {e}")

        new_msg = await channel.send(summary_text)
        self.data["summary_message_id"] = new_msg.id
        save_data(self.data)

    async def update_user_summary(self, channel: discord.abc.Messageable):
        """Keep a single message in the channel up to date, pinging every user who submitted so far."""
        submitted_users = self.data.get("submitted_users", [])
        mentions_text = ", ".join(f"<@{uid}>" for uid in submitted_users) if submitted_users else "No submissions yet."
        summary_text = f"**Participants submitted so far ({len(submitted_users)}):** {mentions_text}"
        allowed_mentions = discord.AllowedMentions(users=True, everyone=False, roles=False)

        msg_id = self.data.get("user_summary_message_id")
        if msg_id:
            try:
                msg = await channel.fetch_message(msg_id)
                await msg.edit(content=summary_text, allowed_mentions=allowed_mentions)
                return
            except discord.NotFound:
                pass
            except Exception as e:
                print(f"[AuxSing] Failed to edit user summary message: {e}")

        new_msg = await channel.send(summary_text, allowed_mentions=allowed_mentions)
        self.data["user_summary_message_id"] = new_msg.id
        save_data(self.data)

    # --- SLASH COMMAND ---
    @app_commands.command(name="auxsing", description="[Admin] Reset submissions and post the AUX Wars tournament sign-up button in this channel")
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.check(has_allowed_role)
    async def auxsing(self, interaction: discord.Interaction):
        self.data = {"artists": [], "submitted_users": [], "summary_message_id": None, "user_summary_message_id": None}
        save_data(self.data)

        embed = discord.Embed(
            title="🎤 AUX Wars - Sign Up",
            description="Click the button below to sign up for the tournament and propose your artist!",
            color=discord.Color.gold()
        )
        await interaction.channel.send(embed=embed, view=AuxSingButtonView(self))
        await interaction.response.send_message("✅ Sent! Submission list has been reset.", ephemeral=True)

    @commands.Cog.listener()
    async def on_ready(self):
        print(f"[AuxSing] Ready as {self.bot.user.name}")


async def setup(bot: commands.Bot):
    await bot.add_cog(AuxSingCog(bot))
