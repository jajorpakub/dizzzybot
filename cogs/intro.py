# -*- coding: utf-8 -*-
import random
import discord
from discord import app_commands
from discord.ext import commands
import config

TARGET_CHANNEL_ID = config.TARGET_CHANNEL_ID


async def has_allowed_role(interaction: discord.Interaction) -> bool:
    """Check if user has one of the allowed roles"""
    if not config.ALLOWED_COMMAND_ROLES:
        return True  # If no roles in config, allow for everyone

    user_role_ids = [role.id for role in interaction.user.roles]
    has_role = any(role_id in user_role_ids for role_id in config.ALLOWED_COMMAND_ROLES)

    if not has_role:
        await interaction.response.send_message(
            "❌ You don't have permission to use this command.",
            ephemeral=True
        )
    return has_role


# --- FORM (MODAL) ---
class IntroModal(discord.ui.Modal, title="Introduce yourself!"):
    def __init__(self, bot_instance: commands.Bot):
        super().__init__()
        self.bot = bot_instance

    nickname = discord.ui.TextInput(
        label="Name or nickname",
        placeholder="e.g. haha / polish",
        required=True,
        max_length=100
    )

    location = discord.ui.TextInput(
        label="Where you from",
        placeholder="e.g. Poland, Krakow",
        required=True,
        max_length=100
    )

    fav_music = discord.ui.TextInput(
        label="Favorite music / artists",
        placeholder="e.g. ASAP Rocky, Drake, Travis Scott",
        style=discord.TextStyle.paragraph,
        required=True
    )

    how_found = discord.ui.TextInput(
        label="How you found DizzyFOF",
        placeholder="e.g. reaction to KLASYK by Zabson",
        required=True
    )

    random_fact = discord.ui.TextInput(
        label="Something random / Best reactions",
        placeholder="Tell us something about yourself or reactions you rock with...",
        style=discord.TextStyle.paragraph,
        required=False
    )

    async def on_submit(self, interaction: discord.Interaction):
        target_channel = interaction.guild.get_channel(TARGET_CHANNEL_ID)

        if not target_channel:
            await interaction.response.send_message("Target channel not found!", ephemeral=True)
            return

        embed = discord.Embed(
            title=f"\U0001F44B Introduction: {self.nickname.value}",
            color=discord.Color.green()
        )

        if interaction.user.avatar:
            embed.set_thumbnail(url=interaction.user.avatar.url)

        embed.add_field(name="\U0001F403 Where you from", value=self.location.value, inline=False)
        embed.add_field(name="\U0001F3B5 Favorite music / artists", value=self.fav_music.value, inline=False)
        embed.add_field(name="\U0001F50D How you found DizzyFOF", value=self.how_found.value, inline=False)

        if self.random_fact.value:
            embed.add_field(name="\U0001F4AC Something random / Favorite reactions", value=self.random_fact.value, inline=False)

        embed.set_footer(
            text=f"Sent by {interaction.user}",
            icon_url=interaction.user.display_avatar.url
        )

        await target_channel.send(embed=embed)

        # Delete the most recent "Welcome" button message
        try:
            async for message in target_channel.history(limit=20):
                # Look for the welcome embed message
                if message.author == self.bot.user and message.embeds:
                    for embed in message.embeds:
                        if "Welcome to DizzyFOF Community" in embed.title:
                            await message.delete()
                            print(f"[INTRO] Deleted old button message {message.id}")
                            break
        except Exception as e:
            print(f"[INTRO] Error deleting old message: {e}")

        # Send new welcome button message
        welcome_embed = discord.Embed(
            title="\U0001F44B Welcome to DizzyFOF Community!",
            description="Click the button below to fill out the form and introduce yourself to everyone!",
            color=discord.Color.gold()
        )
        new_msg = await target_channel.send(embed=welcome_embed, view=IntroButtonView(self.bot))
        print(f"[INTRO] Posted new button message {new_msg.id}")

        await interaction.response.send_message("Your introduction has been submitted!", ephemeral=True)


# --- BUTTON VIEW (PERSISTENT BUTTON) ---
class IntroButtonView(discord.ui.View):
    def __init__(self, bot_instance: commands.Bot):
        super().__init__(timeout=None)
        self.bot = bot_instance

    @discord.ui.button(
        label="Introduce Yourself",
        style=discord.ButtonStyle.green,
        emoji="\U0001F44B",
        custom_id="intro_button_persistent"
    )
    async def open_modal_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(IntroModal(self.bot))


class IntroCog(commands.Cog):
    """Welcome / introduction form feature."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self):
        # Register the button view so it works even after bot restart
        self.bot.add_view(IntroButtonView(self.bot))

    @app_commands.command(name="introduce-yourself", description="Fill out the form to introduce yourself to the community!")
    @app_commands.default_permissions(administrator=True)
    async def introduce_yourself(self, interaction: discord.Interaction):
        await interaction.response.send_modal(IntroModal(self.bot))

    @app_commands.command(name="send-intro-button", description="Send the permanent introduction button to this channel")
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.check(has_allowed_role)
    async def send_intro_button(self, interaction: discord.Interaction):
        embed = discord.Embed(
            title="\U0001F44B Welcome to DizzyFOF Community!",
            description="Click the button below to fill out the form and introduce yourself to everyone!",
            color=discord.Color.gold()
        )
        await interaction.channel.send(embed=embed, view=IntroButtonView(self.bot))
        await interaction.response.send_message("Button message sent!", ephemeral=True)

    @app_commands.command(name="reactions", description="List the users who reacted to a message, grouped by emoji")
    @app_commands.default_permissions(administrator=True)
    @app_commands.describe(
        message_id="The ID of the message",
        channel="Channel containing the message (defaults to this channel)"
    )
    @app_commands.check(has_allowed_role)
    async def reactions(self, interaction: discord.Interaction, message_id: str, channel: discord.TextChannel = None):
        await interaction.response.defer()

        target_channel = channel or interaction.channel

        try:
            msg_id = int(message_id)
        except ValueError:
            await interaction.followup.send("❌ Invalid message ID.", ephemeral=True)
            return

        try:
            message = await target_channel.fetch_message(msg_id)
        except discord.NotFound:
            await interaction.followup.send("❌ Message not found in that channel.", ephemeral=True)
            return
        except discord.Forbidden:
            await interaction.followup.send("❌ I don't have permission to read that channel.", ephemeral=True)
            return
        except Exception as e:
            await interaction.followup.send(f"❌ Error fetching message: {e}", ephemeral=True)
            return

        if not message.reactions:
            await interaction.followup.send("This message has no reactions.", ephemeral=True)
            return

        embed = discord.Embed(
            title="📋 Reaction Users",
            description=f"[Jump to message]({message.jump_url})",
            color=discord.Color.blurple()
        )

        reaction_data = []
        for reaction in message.reactions:
            users = [user async for user in reaction.users()]
            if users:
                reaction_data.append((reaction.emoji, reaction.count, users))

        for r_emoji, count, users in reaction_data:
            names = ", ".join(u.mention for u in users)
            if len(names) > 1000:
                names = names[:1000] + f"... (+{len(users)} total)"

            embed.add_field(name=f"{r_emoji} ({count})", value=names, inline=False)

        if not embed.fields:
            await interaction.followup.send("Couldn't resolve any reaction users.", ephemeral=True)
            return

        await interaction.followup.send(embed=embed)

        # Second embed: plain-text copyable version (no mentions) so the list can be pasted elsewhere
        copy_embed = discord.Embed(
            title="📋 Reaction Users (copyable)",
            color=discord.Color.blurple()
        )

        for r_emoji, count, users in reaction_data:
            names = ", ".join(u.display_name for u in users)
            if len(names) > 1000:
                names = names[:1000] + f"... (+{len(users)} total)"

            copy_embed.add_field(name=f"{r_emoji} ({count})", value=names, inline=False)

        await interaction.followup.send(embed=copy_embed)

    @app_commands.command(name="pick-winners", description="Randomly draw winners from the people who reacted to a message")
    @app_commands.default_permissions(administrator=True)
    @app_commands.describe(
        message_id="The ID of the message",
        winners="How many winners to draw",
        channel="Channel containing the message (defaults to this channel)",
        emoji="Optional: only draw from people who used this specific reaction (defaults to all reactions combined)",
        exclude="Optional: user IDs or mentions to exclude from the draw, separated by spaces"
    )
    @app_commands.check(has_allowed_role)
    async def pick_winners(
        self,
        interaction: discord.Interaction,
        message_id: str,
        winners: app_commands.Range[int, 1, 50],
        channel: discord.TextChannel = None,
        emoji: str = None,
        exclude: str = None,
    ):
        await interaction.response.defer()

        target_channel = channel or interaction.channel

        try:
            msg_id = int(message_id)
        except ValueError:
            await interaction.followup.send("❌ Invalid message ID.", ephemeral=True)
            return

        try:
            message = await target_channel.fetch_message(msg_id)
        except discord.NotFound:
            await interaction.followup.send("❌ Message not found in that channel.", ephemeral=True)
            return
        except discord.Forbidden:
            await interaction.followup.send("❌ I don't have permission to read that channel.", ephemeral=True)
            return
        except Exception as e:
            await interaction.followup.send(f"❌ Error fetching message: {e}", ephemeral=True)
            return

        if not message.reactions:
            await interaction.followup.send("This message has no reactions.", ephemeral=True)
            return

        reaction_data = []
        for reaction in message.reactions:
            users = [user async for user in reaction.users()]
            if users:
                reaction_data.append((reaction.emoji, reaction.count, users))

        if emoji:
            match = next((r for r in reaction_data if str(r[0]) == emoji), None)
            if match is None:
                await interaction.followup.send(f"❌ No one reacted with `{emoji}` on that message.", ephemeral=True)
                return
            pool = list(match[2])
            pool_label = f"reaction {match[0]}"
        else:
            # Combine reactors across all emojis, de-duplicated so each person counts once
            seen = {}
            for _, _, users in reaction_data:
                for u in users:
                    seen[u.id] = u
            pool = list(seen.values())
            pool_label = "all reactions combined"

        # Bots can't win a giveaway
        pool = [u for u in pool if not u.bot]

        if exclude:
            excluded_ids = set()
            for token in exclude.replace(",", " ").split():
                cleaned = token.strip("<@!>")
                if cleaned.isdigit():
                    excluded_ids.add(int(cleaned))
            pool = [u for u in pool if u.id not in excluded_ids]

        if not pool:
            await interaction.followup.send("❌ No eligible users left to draw from.", ephemeral=True)
            return

        winners_count = min(winners, len(pool))
        picked = random.sample(pool, k=winners_count)

        winners_embed = discord.Embed(
            title="🎉 Winner Draw",
            description=f"[Jump to message]({message.jump_url})\nPool: **{len(pool)}** eligible user(s) ({pool_label})",
            color=discord.Color.gold()
        )
        winners_embed.add_field(
            name=f"🏆 Winner{'s' if winners_count != 1 else ''} ({winners_count})",
            value="\n".join(f"🏆 {w.mention}" for w in picked),
            inline=False
        )
        if winners > len(pool):
            winners_embed.set_footer(text=f"Requested {winners} winners, but only {len(pool)} eligible user(s) were available.")

        await interaction.followup.send(embed=winners_embed)

    @commands.Cog.listener()
    async def on_ready(self):
        print(f"[Intro] Ready as {self.bot.user.name}")


async def setup(bot: commands.Bot):
    await bot.add_cog(IntroCog(bot))
