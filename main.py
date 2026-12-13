# -*- coding: utf-8 -*-
"""Single entrypoint that starts the bot and loads every feature as an extension (cog).

Each file under cogs/ is independent and self-contained; this file only wires
them together so we run ONE Discord connection (one bot.run()) instead of a
separate process per feature.
"""
import discord
from discord.ext import commands
import config

INITIAL_EXTENSIONS = [
    "cogs.intro",
    "cogs.warn",
    "cogs.counter",
    "cogs.feed",
    "cogs.qabot",
    "cogs.chatorg",
    "cogs.songcontest",
    "cogs.appinfo",
    "cogs.auxsing",
    "cogs.leader",
    "cogs.personal_vc",
    "cogs.reminder",
    "cogs.suggestie",
    "cogs.qa",
]


class DizzyFOFBot(commands.Bot):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True  # privileged: needed for text-channel moderation / XP / chat filters
        intents.members = True          # privileged: needed for member counts, roles and DM-all
        super().__init__(command_prefix="!", intents=intents)

    async def setup_hook(self):
        for extension in INITIAL_EXTENSIONS:
            try:
                await self.load_extension(extension)
                print(f"[Main] Loaded extension: {extension}")
            except Exception as e:
                print(f"[Main] Failed to load extension {extension}: {e}")

        if isinstance(config.GUILD_ID, discord.Object):
            guild = config.GUILD_ID
        else:
            guild = discord.Object(id=int(config.GUILD_ID))

        self.tree.copy_global_to(guild=guild)
        await self.tree.sync(guild=guild)
        print("[Main] Synced slash commands")


bot = DizzyFOFBot()


@bot.event
async def on_ready():
    print(f"[Main] Logged in as {bot.user.name} ({bot.user.id})")


bot.run(config.BOT_TOKEN)
