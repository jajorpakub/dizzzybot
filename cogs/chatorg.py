# -*- coding: utf-8 -*-
import re
import discord
from discord.ext import commands
from discord import app_commands
import asyncio
import config

# ==================== CONFIG ====================
DAILY_MUSIC_CHANNEL_ID = config.DAILY_MUSIC_CHANNEL_ID  # Daily music channel
REELS_CHANNEL_ID = 1554110231808839730
ALLOWED_DOMAINS = ["youtube.com", "youtu.be", "spotify.com", "soundcloud.com"]
# ================================================


async def has_allowed_role(interaction: discord.Interaction) -> bool:
    """Check if user has one of the allowed roles"""
    if not hasattr(config, "ALLOWED_COMMAND_ROLES") or not config.ALLOWED_COMMAND_ROLES:
        return True

    user_role_ids = [role.id for role in interaction.user.roles]
    has_role = any(role_id in user_role_ids for role_id in config.ALLOWED_COMMAND_ROLES)

    if not has_role:
        await interaction.response.send_message(
            "❌ You don't have permission to use this command.",
            ephemeral=True
        )
    return has_role


async def is_allowed_music_message(content: str) -> bool:
    text = content.lower()
    return any(domain in text for domain in ALLOWED_DOMAINS)


def is_allowed_reels_message(message: discord.Message) -> bool:
    text = message.content.strip()
    has_url = bool(re.search(r"https?://\S+", text, re.IGNORECASE))
    has_image_or_video_attachment = any(
        attachment.content_type and attachment.content_type.startswith(("image/", "video/"))
        for attachment in message.attachments
    )
    has_media_embed = any(
        embed.type in {"image", "video", "gifv", "link"} or getattr(embed, "thumbnail", None) is not None
        for embed in message.embeds
    )
    return has_url or has_image_or_video_attachment or has_media_embed


class ChatOrgCog(commands.Cog):
    """Keeps certain channels on-topic (music links only / media only) and provides moderation utilities."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        # Ignoruj wiadomości wysłane przez boty
        if message.author.bot:
            return

        # Filtrowanie wiadomości na kanale muzycznym
        if message.channel.id == DAILY_MUSIC_CHANNEL_ID:
            if not await is_allowed_music_message(message.content):
                try:
                    # Tylko usuwamy wiadomość – bez wysyłania jakiegokolwiek komunikatu
                    await message.delete()
                except Exception as e:
                    print(f"[Chat Org] Błąd przy usuwaniu wiadomości: {e}")
                return

        # Filtrowanie wiadomości na kanale typu reels/tiktok-like
        if message.channel.id == REELS_CHANNEL_ID:
            if not is_allowed_reels_message(message):
                try:
                    await message.delete()
                except Exception as e:
                    print(f"[Chat Org] Błąd przy usuwaniu wiadomości na kanale reels: {e}")
                return

    # --- DM ALL COMMAND ---
    @app_commands.command(name="dm-all", description="Wyślij wiadomość prywatną do wszystkich użytkowników serwera")
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.check(has_allowed_role)
    async def dm_all(self, interaction: discord.Interaction, message: str, delay_seconds: float = 0.5):
        """
        Send a private message to all non-bot members of the server.

        Args:
            message: Text to send in the DM.
            delay_seconds: Delay between messages to avoid Discord rate limits.
        """
        if interaction.guild is None:
            await interaction.response.send_message("❌ Ta komenda działa tylko na serwerze.", ephemeral=True)
            return

        delay_seconds = max(0.0, min(float(delay_seconds), 2.0))
        members = [member for member in interaction.guild.members if not member.bot]

        if not members:
            await interaction.response.send_message("⚠️ Brak użytkowników do wysłania wiadomości.", ephemeral=True)
            return

        # Publiczne "myśli..." – widoczne dla wszystkich na kanale
        await interaction.response.defer(ephemeral=False)

        total = len(members)
        sent = 0
        failed = 0

        print(f"[DM-ALL] Start: {total} użytkowników do wysłania (wywołał: {interaction.user})")

        for index, member in enumerate(members, start=1):
            try:
                await member.send(message)
                sent += 1
                status = "OK"
            except (discord.Forbidden, discord.HTTPException, discord.NotFound) as e:
                failed += 1
                status = f"BŁĄD ({type(e).__name__})"
            except Exception as e:
                failed += 1
                status = f"BŁĄD ({e})"

            # Postęp w konsoli, np. [DM-ALL] 15/240 | OK | Nick
            print(f"[DM-ALL] {index}/{total} | {status} | {member} "
                  f"(wysłane: {sent}, błędy: {failed})")

            if delay_seconds > 0 and index < total:
                await asyncio.sleep(delay_seconds)

        print(f"[DM-ALL] Koniec: wysłano {sent}/{total}, błędy: {failed}")

        summary = (
            f"📨 **DM-ALL zakończone**\n"
            f"✅ Wysłano: **{sent}/{total}**\n"
            f"❌ Błędy: **{failed}**"
        )

        # Publiczna odpowiedź na czacie. Token interakcji wygasa po 15 min,
        # więc przy dużym serwerze wysyłamy zwykłą wiadomość na kanał jako zapas.
        try:
            await interaction.followup.send(summary)
        except (discord.HTTPException, discord.NotFound):
            try:
                await interaction.channel.send(summary)
            except Exception as e:
                print(f"[DM-ALL] Nie udało się wysłać podsumowania na kanał: {e}")

    # --- CLEAN COMMAND ---
    @app_commands.command(name="clean", description="Delete ALL messages in the channel")
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.check(has_allowed_role)
    async def clean_channel(self, interaction: discord.Interaction, amount: int = 100):
        """
        Clean channel - deletes ALL messages without any filters.

        Args:
            amount: Number of messages to delete (max 500, default 100)
        """
        amount = max(1, min(amount, 500))

        # Odpowiedź ukryta (ephemeral), żeby nie blokować czyszczenia
        await interaction.response.defer(ephemeral=True)

        try:
            # purge() bez parametru 'check' usuwa każdą wiadomość
            # bulk=True usuwa hurtowo (szybko), starsze niż 14 dni usuwa pojedynczo
            deleted_messages = await interaction.channel.purge(
                limit=amount,
                bulk=True
            )
            deleted_count = len(deleted_messages)

            embed = discord.Embed(
                title="🧹 Channel Cleaned",
                description=f"✅ Usunięto **{deleted_count}** wiadomości na kanale {interaction.channel.mention}.",
                color=discord.Color.green()
            )
            embed.set_footer(text=f"Wywołane przez {interaction.user.display_name}")
            embed.timestamp = discord.utils.utcnow()

            await interaction.followup.send(embed=embed, ephemeral=True)
            print(f"[Chat Org] Deleted {deleted_count} messages in #{interaction.channel.name}")

        except discord.Forbidden:
            await interaction.followup.send("❌ Bot nie ma uprawnień `Zarządzanie wiadomościami` na tym kanale!", ephemeral=True)
        except Exception as e:
            print(f"[Chat Org] Error cleaning channel: {e}")
            await interaction.followup.send(f"❌ Błąd podczas czyszczenia: {str(e)}", ephemeral=True)

    @commands.Cog.listener()
    async def on_ready(self):
        print(f"[Chat Org] Ready as {self.bot.user.name}")


async def setup(bot: commands.Bot):
    await bot.add_cog(ChatOrgCog(bot))