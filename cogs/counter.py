# -*- coding: utf-8 -*-
import asyncio
import urllib.request
import urllib.error
import json
import discord
from discord.ext import commands, tasks
import config

# ==================== CONFIG ====================
DISCORD_COUNTER_CHANNEL_ID = config.DISCORD_COUNTER_CHANNEL_ID
YT_COUNTER_CHANNEL_ID = config.YT_COUNTER_CHANNEL_ID
STREAM_STATUS_CHANNEL_ID = config.STREAM_STATUS_CHANNEL_ID
YT_API_KEY = config.YT_API_KEY
YT_CHANNEL_ID = config.YT_CHANNEL_ID
TWITCH_CLIENT_ID = config.TWITCH_CLIENT_ID
TWITCH_CLIENT_SECRET = config.TWITCH_CLIENT_SECRET
TWITCH_CHANNEL_NAME = config.TWITCH_CHANNEL_NAME
# ================================================

twitch_access_token = None


def get_twitch_access_token():
    global twitch_access_token
    url = f"https://id.twitch.tv/oauth2/token?client_id={TWITCH_CLIENT_ID}&client_secret={TWITCH_CLIENT_SECRET}&grant_type=client_credentials"
    try:
        req = urllib.request.Request(url, method='POST')
        with urllib.request.urlopen(req, timeout=10) as response:
            data = json.loads(response.read().decode())
            twitch_access_token = data.get('access_token')
            return twitch_access_token
    except Exception as e:
        print(f"[Twitch Auth] Error fetching access token: {e}")
        return None


def get_twitch_stream_info():
    global twitch_access_token

    if not TWITCH_CLIENT_ID or not TWITCH_CLIENT_SECRET or not TWITCH_CHANNEL_NAME:
        return False, None

    if not twitch_access_token:
        twitch_access_token = get_twitch_access_token()

    url = f"https://api.twitch.tv/helix/streams?user_login={TWITCH_CHANNEL_NAME.lower()}"
    headers = {
        'Client-ID': TWITCH_CLIENT_ID,
        'Authorization': f'Bearer {twitch_access_token}'
    }

    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=10) as response:
            data = json.loads(response.read().decode())
            stream_data = data.get('data', [])
            if not stream_data:
                return False, None
            stream = stream_data[0]
            return bool(stream.get('type') == 'live'), stream.get('title', '')
    except urllib.error.HTTPError as e:
        if e.code == 401:
            twitch_access_token = get_twitch_access_token()
            return get_twitch_stream_info()
        print(f"[Twitch API] HTTP Error: {e}")
        return False, None
    except Exception as e:
        print(f"[Twitch API] Error fetching stream info: {e}")
        return False, None


def get_yt_subscribers():
    url = f"https://www.googleapis.com/youtube/v3/channels?part=statistics&id={YT_CHANNEL_ID}&key={YT_API_KEY}"
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
        with urllib.request.urlopen(req, timeout=10) as response:
            data = json.loads(response.read().decode())
            subs = data['items'][0]['statistics']['subscriberCount']
            return int(subs)
    except Exception as e:
        print(f"[YT Counter] Error fetching sub count: {e}")
        return None


class CounterCog(commands.Cog):
    """Keeps a few voice channel names updated with live stats (member count, YT subs, stream status)."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def cog_load(self):
        if not self.update_counters.is_running():
            self.update_counters.start()

    def cog_unload(self):
        self.update_counters.cancel()

    async def _safe_edit_channel(self, channel, new_name, channel_label):
        if channel.name == new_name:
            return

        try:
            await channel.edit(name=new_name)
            print(f"[Counter] Updated {channel_label} channel to: {new_name}")
        except discord.HTTPException as exc:
            if exc.status == 429:
                retry_after = getattr(exc, "retry_after", 0) or 300
                print(f"[Counter] Rate limited while updating {channel_label}. Retrying in {retry_after}s.")
                await asyncio.sleep(retry_after)
                try:
                    await channel.edit(name=new_name)
                    print(f"[Counter] Updated {channel_label} channel after retry: {new_name}")
                except Exception as retry_exc:
                    print(f"[Counter] Error updating {channel_label} after retry: {retry_exc}")
            else:
                print(f"[Counter] Error updating {channel_label} channel: {exc}")
        except Exception as e:
            print(f"[Counter] Error updating {channel_label} channel: {e}")

    @tasks.loop(minutes=10)
    async def update_counters(self):
        try:
            channel = self.bot.get_channel(DISCORD_COUNTER_CHANNEL_ID)
            if channel:
                human_count = sum(1 for member in channel.guild.members if not member.bot)
                new_name = f"\U0001FAC2 | dc fam >> {human_count} <<"
                await self._safe_edit_channel(channel, new_name, "Discord")

            channel = self.bot.get_channel(YT_COUNTER_CHANNEL_ID)
            if channel:
                # Blocking network call - run off the event loop so it can't freeze the bot's heartbeat
                subs_count = await asyncio.to_thread(get_yt_subscribers)
                if subs_count is not None:
                    new_name = f"\U0001F4FB | yt subs >> {subs_count} <<"
                    await self._safe_edit_channel(channel, new_name, "YT")

            channel = self.bot.get_channel(STREAM_STATUS_CHANNEL_ID)
            if channel:
                # Blocking network call - run off the event loop so it can't freeze the bot's heartbeat
                is_live, _ = await asyncio.to_thread(get_twitch_stream_info)
                new_name = "🔴 | LIVE NOW" if is_live else "⚫ | STREAM OFFLINE"
                await self._safe_edit_channel(channel, new_name, "Stream")
        except Exception as e:
            # Never let an unexpected error kill the loop forever
            print(f"[Counter] update_counters error: {e}")

    @update_counters.before_loop
    async def before_counters(self):
        await self.bot.wait_until_ready()

    @commands.Cog.listener()
    async def on_ready(self):
        print(f"[Counter] Ready as {self.bot.user.name}")


async def setup(bot: commands.Bot):
    await bot.add_cog(CounterCog(bot))
