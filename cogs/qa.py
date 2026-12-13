"""Cog collecting user questions for the Q&A with Dizzy (discord.py 2.x)."""

import asyncio
from datetime import datetime
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import commands

QUESTIONS_FILE = Path(__file__).with_name("questions.txt")
file_lock = asyncio.Lock()


class QuestionForm(discord.ui.Modal, title="Q&A with Dizzy"):
    nickname = discord.ui.TextInput(
        label="Your nickname",
        style=discord.TextStyle.short,
        placeholder="Enter your nickname",
        max_length=32,
    )
    question = discord.ui.TextInput(
        label="Your question",
        style=discord.TextStyle.paragraph,
        placeholder="What would you like to ask Dizzy?",
        min_length=5,
        max_length=500,
    )

    async def on_submit(self, interaction: discord.Interaction):
        # One question = one line in the file
        nickname = " ".join(self.nickname.value.split())
        question = " ".join(self.question.value.split())
        if not nickname or not question:
            await interaction.response.send_message(
                "Please fill in both fields.", ephemeral=True
            )
            return

        date = datetime.now().strftime("%Y-%m-%d %H:%M")
        line = (
            f"[{date}] {nickname} "
            f"(Discord: {interaction.user}, ID: {interaction.user.id}): {question}\n"
        )

        async with file_lock:
            with QUESTIONS_FILE.open("a", encoding="utf-8") as file:
                file.write(line)

        await interaction.response.send_message(
            "✅ Your question has been saved, thanks!", ephemeral=True
        )

    async def on_error(self, interaction: discord.Interaction, error: Exception):
        print(f"[Q&A] Form error: {error!r}")
        if not interaction.response.is_done():
            await interaction.response.send_message(
                "❌ Couldn't save your question, please try again.", ephemeral=True
            )


class QuestionPanel(discord.ui.View):
    """Button that opens the form. Keeps working after a bot restart."""

    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(
        label="Ask a question",
        emoji="❓",
        style=discord.ButtonStyle.primary,
        custom_id="qa_dizzy:ask",
    )
    async def ask(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(QuestionForm())


class QADizzy(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self):
        self.bot.add_view(QuestionPanel())

    @app_commands.command(name="question", description="Post a message with the question button")
    @app_commands.describe(channel="Where to post the message (defaults to this channel)")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    async def question(
        self, interaction: discord.Interaction, channel: discord.TextChannel | None = None
    ):
        target = channel or interaction.channel
        embed = discord.Embed(
            title="🎤 Q&A with Dizzy",
            description="Click the button below and type in your question.",
            color=discord.Color.blurple(),
        )
        try:
            await target.send(embed=embed, view=QuestionPanel())
        except discord.Forbidden:
            await interaction.response.send_message(
                f"❌ I don't have permission to post in {target.mention}.", ephemeral=True
            )
            return

        await interaction.response.send_message(
            f"✅ Posted in {target.mention}.", ephemeral=True
        )

    @app_commands.command(name="questions", description="Download the collected questions")
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_guild=True)
    async def questions(self, interaction: discord.Interaction):
        if not QUESTIONS_FILE.exists():
            await interaction.response.send_message("There are no questions yet.", ephemeral=True)
            return

        await interaction.response.send_message(
            file=discord.File(QUESTIONS_FILE), ephemeral=True
        )


async def setup(bot: commands.Bot):
    await bot.add_cog(QADizzy(bot))