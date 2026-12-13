# -*- coding: utf-8 -*-
import discord
from discord.ext import commands, tasks
from discord import app_commands
from typing import Optional
import json
import os
from datetime import datetime
from urllib.parse import quote
import aiohttp
import config

# ==================== CONFIG ====================
GUILD_ID = config.GUILD_ID
CONTEST_CHANNEL_ID = config.CONTEST_CHANNEL_ID
CONTEST_WINNER_ROLE_ID = config.CONTEST_WINNER_ROLE_ID
CONTEST_ANNOUNCE_CHANNEL_ID = config.CONTEST_ANNOUNCE_CHANNEL_ID
TEST_MODE = os.getenv("CONTEST_TEST_MODE", "false").lower() == "true"  # Testing mode, disables date restrictions
SUBMISSION_DEADLINE_DAY = 20  # Last day of the preliminary round (submissions + first vote)
FINALIST_COUNT = 5  # How many top-ratio submissions advance to the final round
# ================================================

import os as _os
CONTEST_DATA_FILE = _os.path.join(_os.path.dirname(_os.path.dirname(_os.path.abspath(__file__))), ".contest_data.json")


# ==================== DATABASE ====================
def load_contest_db():
    if os.path.exists(CONTEST_DATA_FILE):
        try:
            with open(CONTEST_DATA_FILE, 'r') as f:
                return json.load(f)
        except Exception as e:
            print(f"[Contest] Failed to load DB, using defaults: {e}")
            return get_default_db()
    return get_default_db()


def get_default_db():
    return {
        "current_month": f"{datetime.now().year}-{datetime.now().month:02d}",
        "submissions": {},
        "finalists": [],
        "finalists_posted": False,
        "month_locked": False,
        "summary_posted": False,
        "last_processed": None
    }


def save_contest_db(data):
    try:
        with open(CONTEST_DATA_FILE, 'w') as f:
            json.dump(data, f, indent=2)
    except Exception as e:
        print(f"[Contest] Failed to save DB: {e}")


def current_month_key() -> str:
    return f"{datetime.now().year}-{datetime.now().month:02d}"


async def has_allowed_role(interaction: discord.Interaction) -> bool:
    """Allow access for configured moderator roles or server admins."""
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


def extract_platform(url: str) -> str:
    """Extract the platform name from a URL"""
    url_lower = url.lower()
    if "youtube" in url_lower or "youtu.be" in url_lower:
        return "🎥 YouTube"
    elif "spotify" in url_lower:
        return "🟢 Spotify"
    elif "soundcloud" in url_lower:
        return "🔊 SoundCloud"
    return "🎵 Unknown"


def vote_ratio(vote: dict) -> float:
    """Up-vote ratio used to rank submissions for the final round (ties broken by balance)."""
    total = vote["upvotes"] + vote["downvotes"]
    return (vote["upvotes"] / total) if total > 0 else 0.0


def build_song_link_view(link: str) -> discord.ui.View:
    """A view with a single Link-style button so clicking it opens the song directly (instead of the image preview)."""
    view = discord.ui.View(timeout=None)
    view.add_item(discord.ui.Button(label="▶️ Open Song", style=discord.ButtonStyle.link, url=link))
    return view


def build_setup_embed() -> discord.Embed:
    now = datetime.now()
    month_name = now.strftime("%B %Y")
    embed = discord.Embed(
        title=f"🎵 Song of the Month - {month_name}",
        description=(
            "Submit a song you love and let the community vote for the best one!\n\n"
            "📨 **How to submit**\n"
            "• Click **Add Song** below and paste a link.\n"
            "• Supported platforms: YouTube, Spotify, SoundCloud.\n"
            "• Only **one submission per person** per edition.\n\n"
            "🗳️ **How voting works**\n"
            f"• **Day 1-{SUBMISSION_DEADLINE_DAY}**: Preliminary round — every submission is posted here with 👍/👎 reactions.\n"
            f"• On day {SUBMISSION_DEADLINE_DAY}, the **top {FINALIST_COUNT}** submissions by vote ratio (👍 ÷ total votes) advance.\n"
            f"• **Day {SUBMISSION_DEADLINE_DAY}-31**: Final Round — vote again, but only on the top {FINALIST_COUNT}.\n"
            "• **Day 1 of next month**: the Final Round winner is announced automatically 🏆\n\n"
            "🏆 **Prize**\n"
            "The winner becomes **DJ of the Month**. Receives a special amount of XP and a role for the month.\n\n"
        ),
        color=discord.Color.purple()
    )
    embed.set_footer(text="DJ of the Month - special role!")
    return embed


# ==================== MODAL ====================
class SongSubmissionModal(discord.ui.Modal, title="🎵 Submit a Song"):
    def __init__(self, cog: "SongContestCog"):
        super().__init__()
        self.cog = cog

    song_link = discord.ui.TextInput(
        label="Song link",
        placeholder="YouTube / Spotify / SoundCloud link",
        required=True,
        max_length=500
    )

    async def on_submit(self, interaction: discord.Interaction):
        await self.cog.submit_song(interaction, self.song_link.value)


# ==================== BUTTON ====================
class ContestButtonView(discord.ui.View):
    def __init__(self, cog: "SongContestCog"):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="🎵 Add Song", style=discord.ButtonStyle.primary, custom_id="contest_submit_song")
    async def submit_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.cog.submissions_locked():
            await interaction.response.send_message(
                "❌ Submissions for this month are closed!",
                ephemeral=True
            )
            return

        await interaction.response.send_modal(SongSubmissionModal(self.cog))


class SongContestCog(commands.Cog):
    """Monthly song contest / DJ-of-the-month voting system."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.db = load_contest_db()
        self.session: Optional[aiohttp.ClientSession] = None

    async def cog_load(self):
        self.session = aiohttp.ClientSession()
        self.bot.add_view(ContestButtonView(self))
        if not self.contest_scheduler.is_running():
            self.contest_scheduler.start()

    async def cog_unload(self):
        self.contest_scheduler.cancel()
        if self.session:
            await self.session.close()

    def submissions_locked(self) -> bool:
        if TEST_MODE:
            return False
        return self.db.get("month_locked", False) or datetime.now().day > SUBMISSION_DEADLINE_DAY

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

    # ==================== SUBMIT SONG ====================
    async def submit_song(self, interaction: discord.Interaction, link: str):
        """Handles song submission"""
        user_id = str(interaction.user.id)
        current_month = current_month_key()

        # Date validation (TEST_MODE disables restrictions)
        if self.submissions_locked():
            await interaction.response.send_message(
                "❌ Submissions for this month are closed!",
                ephemeral=True
            )
            return

        # Link validation
        link = link.strip()
        if not any(domain in link.lower() for domain in ["youtube.com", "youtu.be", "spotify.com", "soundcloud.com"]):
            await interaction.response.send_message(
                "❌ Supported: YouTube, Spotify, SoundCloud",
                ephemeral=True
            )
            return

        # Check whether the user already submitted a song this month
        existing = self.db["submissions"].get(user_id)
        if existing and existing.get("month") == current_month:
            await interaction.response.send_message(
                "❌ You can only submit 1 song per edition!",
                ephemeral=True
            )
            return

        # Post the submission embed to the contest channel
        channel = await self.get_channel_safe(CONTEST_CHANNEL_ID)
        if not channel:
            await interaction.response.send_message(
                "❌ Contest channel not found!",
                ephemeral=True
            )
            return

        # Fetching the song's metadata can take a moment, so acknowledge the interaction first
        await interaction.response.defer(ephemeral=True)

        metadata = await self.fetch_song_metadata(link)
        song_title = (metadata.get("title") or "Untitled song")[:256]
        thumbnail_url = metadata.get("thumbnail")

        embed = discord.Embed(
            title=f"🎵 {song_title}",
            url=link,
            description=f"[Open song →]({link})",
            color=discord.Color.blue()
        )
        embed.add_field(name="Submitted by", value=interaction.user.mention, inline=False)
        if thumbnail_url:
            embed.set_image(url=thumbnail_url)
        embed.set_footer(text="Vote: 👍 for, 👎 against")

        msg = await channel.send(embed=embed, view=build_song_link_view(link))
        await msg.add_reaction("👍")
        await msg.add_reaction("👎")

        # Save the submission, including the message ID, to avoid a separate write
        self.db["submissions"][user_id] = {
            "link": link,
            "nickname": interaction.user.display_name,
            "title": song_title,
            "thumbnail": thumbnail_url,
            "month": current_month,
            "submitted_at": datetime.now().isoformat(),
            "message_id": msg.id
        }
        save_contest_db(self.db)

        await interaction.followup.send(
            f"✅ Song submitted!\n🔗 [Link]({link})",
            ephemeral=True
        )
        print(f"[Contest] Submission from {interaction.user.name}")

    async def fetch_song_metadata(self, link: str) -> dict:
        """Fetch title/artist/thumbnail for a song link via the platform's public oEmbed endpoint."""
        if self.session is None:
            return {}

        link_lower = link.lower()
        encoded = quote(link, safe="")

        if "youtube.com" in link_lower or "youtu.be" in link_lower:
            oembed_url = f"https://www.youtube.com/oembed?url={encoded}&format=json"
        elif "spotify.com" in link_lower:
            oembed_url = f"https://open.spotify.com/oembed?url={encoded}"
        elif "soundcloud.com" in link_lower:
            oembed_url = f"https://soundcloud.com/oembed?format=json&url={encoded}"
        else:
            return {}

        try:
            async with self.session.get(oembed_url, timeout=aiohttp.ClientTimeout(total=5)) as resp:
                if resp.status != 200:
                    return {}
                data = await resp.json(content_type=None)
        except Exception as e:
            print(f"[Contest] Metadata fetch failed: {e}")
            return {}

        return {
            "title": data.get("title"),
            "author": data.get("author_name"),
            "thumbnail": data.get("thumbnail_url")
        }

    async def tally_votes(self, channel: discord.abc.Messageable, entries: dict) -> dict:
        """Count up/down votes for a mapping of key -> {message_id, nickname, link, title, ...}."""
        votes = {}
        for key, sub in entries.items():
            message_id = sub.get("message_id")
            if not message_id:
                continue
            try:
                message = await channel.fetch_message(message_id)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                continue

            upvotes = 0
            downvotes = 0
            for reaction in message.reactions:
                if str(reaction.emoji) == "👍":
                    upvotes = max(reaction.count - 1, 0)  # minus the bot's own reaction
                elif str(reaction.emoji) == "👎":
                    downvotes = max(reaction.count - 1, 0)

            votes[key] = {
                "nickname": sub.get("nickname"),
                "link": sub.get("link"),
                "title": sub.get("title"),
                "thumbnail": sub.get("thumbnail"),
                "upvotes": upvotes,
                "downvotes": downvotes,
                "balance": upvotes - downvotes
            }
        return votes

    async def start_final_round(self):
        """Ranks preliminary submissions by vote ratio and reposts the top FINALIST_COUNT for a final vote."""
        channel = await self.get_channel_safe(CONTEST_CHANNEL_ID)
        self.db["finalists_posted"] = True

        if not channel:
            save_contest_db(self.db)
            return

        votes = await self.tally_votes(channel, self.db.get("submissions", {}))
        if not votes:
            save_contest_db(self.db)
            print("[Contest] No submissions to advance to the final round.")
            return

        ranked = sorted(votes.items(), key=lambda item: (vote_ratio(item[1]), item[1]["balance"]), reverse=True)
        top_entries = ranked[:FINALIST_COUNT]

        await channel.send(embed=discord.Embed(
            title="🏁 Final Round!",
            description=(
                f"The preliminary vote is over! Here are this edition's top {len(top_entries)} submissions "
                "by vote ratio. Cast your final votes below — the winner becomes **DJ of the Month**!"
            ),
            color=discord.Color.orange()
        ))

        finalists = []
        for user_id, data in top_entries:
            song_link = data.get("link")
            embed = discord.Embed(
                title=f"🏁 {data.get('title') or 'Untitled song'}",
                url=song_link,
                description=f"[Open song →]({song_link})",
                color=discord.Color.orange()
            )
            embed.add_field(name="Submitted by", value=f"<@{user_id}>", inline=False)
            if data.get("thumbnail"):
                embed.set_image(url=data["thumbnail"])
            embed.set_footer(text="Final Round - Vote: 👍 for, 👎 against")

            msg = await channel.send(embed=embed, view=build_song_link_view(song_link))
            await msg.add_reaction("👍")
            await msg.add_reaction("👎")

            finalists.append({
                "user_id": user_id,
                "link": data.get("link"),
                "nickname": data.get("nickname"),
                "title": data.get("title"),
                "thumbnail": data.get("thumbnail"),
                "message_id": msg.id
            })

        self.db["finalists"] = finalists
        save_contest_db(self.db)
        print(f"[Contest] Final round started with {len(finalists)} finalists.")

    async def announce_winner(self, guild: discord.Guild) -> Optional[discord.Embed]:
        """Tallies final round votes, assigns the winner role, posts the announcement, and returns the embed (or None if there are no votes)."""
        channel = await self.get_channel_safe(CONTEST_CHANNEL_ID)
        announce_channel = await self.get_channel_safe(CONTEST_ANNOUNCE_CHANNEL_ID)
        if not channel or not announce_channel:
            return None

        finalists = self.db.get("finalists", [])
        if not finalists:
            return None

        entries = {f["user_id"]: f for f in finalists}
        votes = await self.tally_votes(channel, entries)
        if not votes:
            return None

        winner_id, winner_data = max(votes.items(), key=lambda x: x[1]["balance"])
        winner_user_id = int(winner_id)

        if CONTEST_WINNER_ROLE_ID:
            try:
                role = guild.get_role(CONTEST_WINNER_ROLE_ID)
                member = guild.get_member(winner_user_id) or await guild.fetch_member(winner_user_id)
                if role and member:
                    for m in role.members:
                        if m.id != winner_user_id:
                            try:
                                await m.remove_roles(role)
                            except discord.Forbidden:
                                pass
                    await member.add_roles(role)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException) as e:
                print(f"[Contest] Role assignment error: {e}")

        embed = discord.Embed(
            title="🏆 Winner!",
            description=f"**{winner_data['nickname']}** - DJ of the Month! 🎵",
            color=discord.Color.gold()
        )
        embed.add_field(name="🎵 Song", value=winner_data.get("title") or "Untitled song", inline=False)
        embed.add_field(name="👍", value=winner_data['upvotes'], inline=True)
        embed.add_field(name="👎", value=winner_data['downvotes'], inline=True)
        embed.add_field(name="Balance", value=f"+{winner_data['balance']}", inline=True)
        embed.add_field(name="🔗 Link", value=f"[Link →]({winner_data['link']})", inline=False)

        await announce_channel.send(embed=embed)
        self.db["summary_posted"] = True
        save_contest_db(self.db)
        print("[Contest] Winner announced!")
        return embed

    # ==================== SCHEDULE (AUTOMATION) ====================
    @tasks.loop(hours=24)
    async def contest_scheduler(self):
        """Automatically locks submissions, starts the final round, announces the winner, and starts a new edition."""
        try:
            now = datetime.now()

            if not TEST_MODE and now.day > SUBMISSION_DEADLINE_DAY and not self.db.get("month_locked", False):
                self.db["month_locked"] = True
                save_contest_db(self.db)
                print("[Contest] Submissions locked for this month.")

            if not TEST_MODE and now.day > SUBMISSION_DEADLINE_DAY and not self.db.get("finalists_posted", False):
                await self.start_final_round()

            if now.day == 1 and self.db.get("last_processed") != current_month_key():
                guild = self.bot.get_guild(GUILD_ID.id)
                if guild and self.db.get("finalists") and not self.db.get("summary_posted", False):
                    await self.announce_winner(guild)

                self.db = get_default_db()
                self.db["last_processed"] = current_month_key()
                save_contest_db(self.db)

                channel = await self.get_channel_safe(CONTEST_CHANNEL_ID)
                if channel:
                    await channel.send(embed=build_setup_embed(), view=ContestButtonView(self))
                print("[Contest] New edition started automatically.")
        except Exception as e:
            # Never let an unexpected error kill the loop forever
            print(f"[Contest] contest_scheduler error: {e}")

    @contest_scheduler.before_loop
    async def before_contest_scheduler(self):
        await self.bot.wait_until_ready()

    # ==================== COMMANDS ====================
    @app_commands.command(name="setup-songcontest", description="[Moderator] Set up the contest panel")
    @app_commands.default_permissions(administrator=True)
    @app_commands.check(has_allowed_role)
    async def setup_contest(self, interaction: discord.Interaction):
        """Setup contest panel"""
        if CONTEST_CHANNEL_ID == 0:
            await interaction.response.send_message(
                "❌ CONTEST_CHANNEL_ID is not set!",
                ephemeral=True
            )
            return

        channel = await self.get_channel_safe(CONTEST_CHANNEL_ID)
        if not channel:
            await interaction.response.send_message("❌ Channel not found!", ephemeral=True)
            return

        await channel.send(embed=build_setup_embed(), view=ContestButtonView(self))
        await interaction.response.send_message("✅ Panel sent!", ephemeral=True)
        print("[Contest] Panel setup")

    @app_commands.command(name="contest-winner", description="[Moderator] Announce the contest winner")
    @app_commands.default_permissions(administrator=True)
    @app_commands.check(has_allowed_role)
    async def announce_winner_cmd(self, interaction: discord.Interaction):
        """Manual winner announcement"""
        await interaction.response.defer()

        embed = await self.announce_winner(interaction.guild)
        if embed is None:
            await interaction.followup.send("❌ No finalists yet, or no votes!", ephemeral=True)
            return

        await interaction.followup.send("✅ Winner announced!", ephemeral=True)

    @app_commands.command(name="contest-finalize", description="[Moderator] Manually start the final round (top submissions by vote ratio)")
    @app_commands.default_permissions(administrator=True)
    @app_commands.check(has_allowed_role)
    async def finalize_contest_cmd(self, interaction: discord.Interaction):
        """Manual final round trigger"""
        await interaction.response.defer(ephemeral=True)
        await self.start_final_round()
        finalists = self.db.get("finalists", [])
        if not finalists:
            await interaction.followup.send("❌ No submissions to advance to the final round!", ephemeral=True)
            return
        await interaction.followup.send(f"✅ Final round started with {len(finalists)} finalists!", ephemeral=True)

    @app_commands.command(name="contest-status", description="[Moderator] Show the current contest edition status")
    @app_commands.default_permissions(administrator=True)
    @app_commands.check(has_allowed_role)
    async def contest_status(self, interaction: discord.Interaction):
        submissions = self.db.get("submissions", {})
        finalists = self.db.get("finalists", [])
        current_month = current_month_key()
        month_subs = [s for s in submissions.values() if s.get("month") == current_month]

        embed = discord.Embed(title="📊 Contest Status", color=discord.Color.blue())
        embed.add_field(name="Edition", value=current_month, inline=True)
        embed.add_field(name="Submissions", value=str(len(month_subs)), inline=True)
        embed.add_field(name="Closed", value="Yes" if self.submissions_locked() else "No", inline=True)
        embed.add_field(name="Final round started", value="Yes" if self.db.get("finalists_posted") else "No", inline=True)
        embed.add_field(name="Finalists", value=str(len(finalists)), inline=True)
        embed.add_field(name="Winner announced", value="Yes" if self.db.get("summary_posted") else "No", inline=True)

        await interaction.response.send_message(embed=embed, ephemeral=True)

    @app_commands.command(name="contest-reset", description="[Moderator] Reset the contest")
    @app_commands.default_permissions(administrator=True)
    @app_commands.check(has_allowed_role)
    async def reset_contest(self, interaction: discord.Interaction):
        """Reset contest"""
        self.db = get_default_db()
        save_contest_db(self.db)
        await interaction.response.send_message("✅ Contest reset!", ephemeral=True)
        print("[Contest] Reset")

    @commands.Cog.listener()
    async def on_ready(self):
        print(f"[Contest] Ready as {self.bot.user.name}")


async def setup(bot: commands.Bot):
    await bot.add_cog(SongContestCog(bot))
