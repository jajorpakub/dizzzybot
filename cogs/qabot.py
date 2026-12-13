# -*- coding: utf-8 -*-
import discord
from discord.ext import commands
from discord.ui import Button, View, Modal, TextInput
import config

# ==================== CONFIG ====================
QA_CHANNEL_ID = config.QA_CHANNEL_ID  # #q-and-a CHANNEL ID
# ================================================


# --- MODAL FORM ---
class QAModal(Modal, title="Ask a Question"):
    question_title = TextInput(
        label="Title / Topic",
        placeholder="e.g. Next stream, PC specs, games...",
        max_length=50,
        required=True
    )

    question_body = TextInput(
        label="Your Question",
        style=discord.TextStyle.paragraph,
        placeholder="Type your question here in detail...",
        max_length=1000,
        required=True
    )

    async def on_submit(self, interaction: discord.Interaction):
        # Confirmation message for the user (ephemeral)
        await interaction.response.send_message("✅ Your question has been submitted!", ephemeral=True)

        channel = interaction.guild.get_channel(QA_CHANNEL_ID)
        if not channel:
            return

        # Create question Embed
        embed = discord.Embed(
            title=f"❓ {self.question_title.value}",
            description=self.question_body.value,
            color=discord.Color.gold()
        )
        embed.set_author(name=interaction.user.display_name, icon_url=interaction.user.display_avatar.url)
        embed.set_footer(text="Vote using the reactions below!")
        embed.timestamp = discord.utils.utcnow()

        # Send question message to the channel
        qa_message = await channel.send(embed=embed)

        # Add voting reactions
        await qa_message.add_reaction("👍")
        await qa_message.add_reaction("👎")

        # Create thread under the question
        thread_name = f"❓ {interaction.user.display_name}: {self.question_title.value}"
        thread = await qa_message.create_thread(
            name=thread_name[:100],
            auto_archive_duration=1440
        )

        # Welcome message inside the thread
        await thread.send(
            f"Hey {interaction.user.mention}! Your Q&A thread has been created.\n"
            f"Community members can vote on your question using 👍 / 👎 reactions under the main post."
        )


# --- BUTTON VIEW ---
class QAView(View):
    def __init__(self):
        super().__init__(timeout=None)  # Persistent button

    @discord.ui.button(label="Ask a Question ❓", style=discord.ButtonStyle.primary, custom_id="qa_ask_button")
    async def ask_button(self, interaction: discord.Interaction, button: Button):
        await interaction.response.send_modal(QAModal())


def has_allowed_role_check():
    """Check dla komend prefix - sprawdza role"""
    async def predicate(ctx: commands.Context) -> bool:
        if not config.ALLOWED_COMMAND_ROLES:
            return True

        user_role_ids = [role.id for role in ctx.author.roles]
        has_role = any(role_id in user_role_ids for role_id in config.ALLOWED_COMMAND_ROLES)

        if not has_role:
            await ctx.send("❌ You don't have permission to use this command.", delete_after=5)
        return has_role
    return commands.check(predicate)


class QABotCog(commands.Cog):
    """Community Q&A panel with a persistent button + voting threads."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self):
        # Register persistent view for the button
        self.bot.add_view(QAView())
        print("[QA] Registered persistent QAView.")

    # Admin command to send the Q&A panel
    @commands.command(name="setup_qa")
    @commands.has_permissions(administrator=True)
    @has_allowed_role_check()
    async def setup_qa(self, ctx: commands.Context):
        """Admin command to send the static Q&A panel with button"""
        embed = discord.Embed(
            title="❓ Community Q&A",
            description=(
                "Have a question for the streamer or community?\n\n"
                "Click the button below to fill out the form! "
                "Your question will be posted with an active thread for discussions and voting."
            ),
            color=discord.Color.blurple()
        )
        embed.set_footer(text="Click 'Ask a Question' below")

        await ctx.send(embed=embed, view=QAView())
        await ctx.message.delete()

    # Command to close/archive thread
    @commands.command(name="close")
    @commands.has_permissions(manage_threads=True)
    @has_allowed_role_check()
    async def close_thread(self, ctx: commands.Context):
        """Closes and archives a Q&A thread"""
        if isinstance(ctx.channel, discord.Thread):
            await ctx.send("✅ This question has been addressed. Closing the thread...")
            await ctx.channel.edit(archived=True, locked=True)
        else:
            await ctx.send("❌ You can only use this command inside a Q&A thread!")

    @commands.Cog.listener()
    async def on_ready(self):
        print(f"[QA] Ready as {self.bot.user.name}")


async def setup(bot: commands.Bot):
    await bot.add_cog(QABotCog(bot))
