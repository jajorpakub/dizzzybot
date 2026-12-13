# -*- coding: utf-8 -*-
import discord
from discord.ext import commands, tasks
from discord import app_commands
import asyncio
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import yt_dlp
import config
from datetime import datetime

import os as _os
_BASE_DIR = _os.path.dirname(_os.path.dirname(_os.path.abspath(__file__)))

# Pliki stanu (zapisywane obok bota)
FEED_SOURCES_FILE = _os.path.join(_BASE_DIR, ".feed_sources.json")        # listy kont TikTok / YouTube / Twitch
YT_LAST_IDS_FILE = _os.path.join(_BASE_DIR, ".last_youtube_ids.json")     # ostatnie ID filmu per kanał YouTube
# Stare pliki - używane tylko do jednorazowej migracji
YT_LAST_ID_FILE = _os.path.join(_BASE_DIR, ".last_youtube_id")
OLD_TIKTOK_USERS_FILE = _os.path.join(_BASE_DIR, ".feed_tiktok_users.json")

# ==================== CONFIG ====================
FEED_CHANNEL_ID = config.FEED_CHANNEL_ID
FEED_PING_ROLE_ID = config.FEED_PING_ROLE_ID
TIKTOK_USERS = config.TIKTOK_USERS
YT_CHANNEL_ID = config.YT_CHANNEL_ID
TWITCH_CLIENT_ID = config.TWITCH_CLIENT_ID
TWITCH_CLIENT_SECRET = config.TWITCH_CLIENT_SECRET
TWITCH_CHANNEL_NAME = config.TWITCH_CHANNEL_NAME
# ================================================

PLATFORMS = ("tiktok", "youtube", "twitch")
PLATFORM_LABELS = {"tiktok": "TikTok", "youtube": "YouTube", "twitch": "Twitch"}
PLATFORM_EMOJI = {"tiktok": "🎵", "youtube": "🎥", "twitch": "📺"}
PLATFORM_HINTS = {
    "tiktok": "Use a TikTok username (2-24 chars: letters, digits, `.` `_`), with or without @.",
    "youtube": "Use a @handle, a channel ID (`UC...`) or a channel URL.",
    "twitch": "Use a Twitch channel name (3-25 chars: letters, digits, `_`) or a twitch.tv URL.",
}

TIKTOK_RE = re.compile(r"^[A-Za-z0-9._]{2,24}$")
TWITCH_RE = re.compile(r"^[A-Za-z0-9_]{3,25}$")
YT_ID_RE = re.compile(r"^UC[A-Za-z0-9_-]{22}$")
YT_HANDLE_RE = re.compile(r"^@[A-Za-z0-9._-]{3,30}$")


# ==================== NORMALIZACJA ====================
def normalize_tiktok(raw):
    raw = str(raw).strip()
    m = re.search(r"tiktok\.com/@([^/?#\s]+)", raw)
    if m:
        raw = m.group(1)
    name = raw.lstrip('@').lower()
    return name if TIKTOK_RE.match(name) else None


def normalize_youtube(raw):
    raw = str(raw).strip()
    m = re.search(r"youtube\.com/(?:channel/(UC[A-Za-z0-9_-]{22})|(@[A-Za-z0-9._-]+))", raw)
    if m:
        raw = m.group(1) or m.group(2)
    if YT_ID_RE.match(raw):
        return raw  # ID kanału jest wrażliwe na wielkość liter
    if not raw.startswith('@'):
        raw = '@' + raw
    raw = raw.lower()
    return raw if YT_HANDLE_RE.match(raw) else None


def normalize_twitch(raw):
    raw = str(raw).strip()
    m = re.search(r"twitch\.tv/([A-Za-z0-9_]+)", raw)
    if m:
        raw = m.group(1)
    name = raw.lstrip('@').lower()
    return name if TWITCH_RE.match(name) else None


NORMALIZERS = {"tiktok": normalize_tiktok, "youtube": normalize_youtube, "twitch": normalize_twitch}


def as_list(value):
    """config może zawierać listę, pojedynczy string albo string po przecinkach."""
    if not value:
        return []
    if isinstance(value, str):
        return [v for v in re.split(r"[,\s]+", value) if v]
    return list(value)


def source_url(platform, key):
    if platform == "tiktok":
        return f"https://www.tiktok.com/@{key}"
    if platform == "youtube":
        return f"https://www.youtube.com/{key}" if key.startswith('@') else f"https://www.youtube.com/channel/{key}"
    return f"https://www.twitch.tv/{key}"


def source_label(platform, key):
    return f"@{key}" if platform == "tiktok" else key


async def has_allowed_role(interaction: discord.Interaction) -> bool:
    """Sprawdza czy użytkownik ma jedną z dozwolonych ról"""
    if not config.ALLOWED_COMMAND_ROLES:
        return True

    user_role_ids = [role.id for role in interaction.user.roles]
    has_role = any(role_id in user_role_ids for role_id in config.ALLOWED_COMMAND_ROLES)

    if not has_role:
        await interaction.response.send_message(
            "❌ You don't have permission to use this command.",
            ephemeral=True
        )
    return has_role


PLATFORM_CHOICES = [app_commands.Choice(name=PLATFORM_LABELS[p], value=p) for p in PLATFORMS]


class FeedCog(commands.Cog):
    """Posts new TikTok / YouTube / Twitch activity to a feed channel."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot

        # TikTok
        self.posted_tiktok_ids = set()
        self.tiktok_seeded = set()  # konta z zapisanym "punktem startowym" (bez pingu o starych filmach)

        # Twitch
        self.twitch_live = set()    # kanały, o których live już powiadomiono
        self._twitch_token = None
        self._twitch_token_exp = 0.0

        # Listy źródeł + ostatnie ID YouTube
        self.sources = self.load_sources()
        self.last_yt_ids = self.load_yt_ids()

    async def cog_load(self):
        if not self.check_feeds.is_running():
            self.check_feeds.start()

    def cog_unload(self):
        self.check_feeds.cancel()

    # ==================== ZAPIS / ODCZYT LIST ====================
    @staticmethod
    def _write_json_atomic(path, data):
        tmp = path + ".tmp"
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        _os.replace(tmp, path)  # zapis atomowy

    def default_sources(self):
        """Pierwszy start: zasiej listy z config.py."""
        raw = {
            "tiktok": as_list(TIKTOK_USERS),
            "youtube": as_list(YT_CHANNEL_ID),
            "twitch": as_list(TWITCH_CHANNEL_NAME),
        }
        result = {}
        for plat, items in raw.items():
            keys = []
            for item in items:
                key = NORMALIZERS[plat](item) or str(item).strip()
                if key and key.lower() not in [k.lower() for k in keys]:
                    keys.append(key)
            result[plat] = keys
        return result

    def load_sources(self):
        try:
            with open(FEED_SOURCES_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if isinstance(data, dict):
                sources = {p: [s for s in data.get(p, []) if isinstance(s, str)] for p in PLATFORMS}
                print("[Feed] Loaded sources: " + ", ".join(f"{p}={len(v)}" for p, v in sources.items()))
                return sources
        except FileNotFoundError:
            pass
        except Exception as e:
            print(f"[Feed] Error loading sources file: {e}")

        sources = self.default_sources()

        # Migracja ze starej wersji (sama lista TikTok w osobnym pliku)
        try:
            with open(OLD_TIKTOK_USERS_FILE, 'r', encoding='utf-8') as f:
                old = json.load(f)
            if isinstance(old, list):
                sources["tiktok"] = [u for u in old if isinstance(u, str)]
                print("[Feed] Migrated TikTok users from old file")
        except Exception:
            pass

        try:
            self._write_json_atomic(FEED_SOURCES_FILE, sources)
        except Exception as e:
            print(f"[Feed] Error saving initial sources: {e}")
        return sources

    def save_sources(self) -> bool:
        try:
            self._write_json_atomic(FEED_SOURCES_FILE, self.sources)
            return True
        except Exception as e:
            print(f"[Feed] Error saving sources: {e}")
            return False

    def load_yt_ids(self):
        try:
            with open(YT_LAST_IDS_FILE, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if isinstance(data, dict):
                print(f"[Feed] Loaded last YouTube IDs for {len(data)} channels")
                return data
        except FileNotFoundError:
            pass
        except Exception as e:
            print(f"[Feed] Error loading YouTube IDs: {e}")

        # Migracja: stary plik z jednym ID należał do kanału z configu
        ids = {}
        try:
            with open(YT_LAST_ID_FILE, 'r') as f:
                legacy = f.read().strip()
            if legacy and YT_CHANNEL_ID:
                first = as_list(YT_CHANNEL_ID)[0]
                ids[normalize_youtube(first) or first] = legacy
                print(f"[Feed] Migrated legacy YouTube ID: {legacy}")
        except FileNotFoundError:
            print("[Feed] No last YouTube ID file found")
        return ids

    def save_yt_ids(self):
        try:
            self._write_json_atomic(YT_LAST_IDS_FILE, self.last_yt_ids)
        except Exception as e:
            print(f"[Feed] Error saving YouTube IDs: {e}")

    def find_source(self, platform, key):
        """Zwraca zapisany klucz (bez względu na wielkość liter) albo None."""
        for existing in self.sources[platform]:
            if existing.lower() == key.lower():
                return existing
        return None

    # ==================== KOMENDY /feed ====================
    feed_group = app_commands.Group(
        name="feed",
        description="Manage followed TikTok / YouTube / Twitch accounts",
        default_permissions=discord.Permissions(administrator=True),
        guild_only=True,
    )

    async def probe_source(self, platform, key):
        """Sprawdza czy źródło istnieje. Zwraca dane potrzebne do 'punktu startowego'."""
        if platform == "tiktok":
            return await asyncio.to_thread(self.get_latest_tiktok, key)
        if platform == "youtube":
            videos = await asyncio.to_thread(self.get_latest_youtube, key, 1)
            if not videos:
                raise ValueError(f"YouTube channel **{key}** not found or has no public videos.")
            return videos[0]
        return await asyncio.to_thread(self.probe_twitch, key)

    def apply_seed(self, platform, key, probe):
        """Zapamiętuje aktualny stan, żeby świeżo dodane źródło nie pingowało o starych rzeczach."""
        if platform == "tiktok":
            if probe and probe.get('id'):
                self.posted_tiktok_ids.add(probe['id'])
            self.tiktok_seeded.add(key)
        elif platform == "youtube":
            self.last_yt_ids[key] = probe['id']
            self.save_yt_ids()
        elif platform == "twitch":
            if probe:  # kanał jest teraz live - nie pingujemy od razu
                self.twitch_live.add(key)

    @feed_group.command(name="add", description="Add a TikTok / YouTube / Twitch source to the feed")
    @app_commands.describe(
        platform="Which platform",
        name="TikTok @user, YouTube @handle / channel ID / URL, or Twitch channel"
    )
    @app_commands.choices(platform=PLATFORM_CHOICES)
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.check(has_allowed_role)
    async def feed_add(self, interaction: discord.Interaction, platform: app_commands.Choice[str], name: str):
        plat = platform.value
        label = PLATFORM_LABELS[plat]
        key = NORMALIZERS[plat](name)

        if not key:
            await interaction.response.send_message(f"❌ Invalid {label} name: `{name}`.\n{PLATFORM_HINTS[plat]}")
            return
        if self.find_source(plat, key):
            await interaction.response.send_message(f"ℹ️ **{source_label(plat, key)}** is already on the {label} list.")
            return

        await interaction.response.defer()

        try:
            probe = await self.probe_source(plat, key)
        except (ValueError, RuntimeError) as e:
            await interaction.followup.send(f"❌ {e}")
            return
        except Exception as e:
            print(f"[Feed] /feed add {plat} {key} - verification failed: {e}")
            await interaction.followup.send(
                f"❌ Could not verify **{source_label(plat, key)}** on {label} "
                f"(doesn't exist, is private, or the platform blocked the request)."
            )
            return

        if self.find_source(plat, key):  # ktoś dodał w międzyczasie
            await interaction.followup.send(f"ℹ️ **{source_label(plat, key)}** is already on the {label} list.")
            return

        self.apply_seed(plat, key, probe)
        self.sources[plat].append(key)

        total = len(self.sources[plat])
        if not self.save_sources():
            await interaction.followup.send(
                f"⚠️ Added **{source_label(plat, key)}**, but saving to file failed - it will be lost after restart."
            )
            return

        await interaction.followup.send(
            f"✅ Added **{source_label(plat, key)}** to {label} ({total} total).\n{source_url(plat, key)}"
        )
        print(f"[Feed] {interaction.user} added {plat} source {key}")

    @feed_group.command(name="remove", description="Remove a TikTok / YouTube / Twitch source from the feed")
    @app_commands.describe(platform="Which platform", name="Source to remove")
    @app_commands.choices(platform=PLATFORM_CHOICES)
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.check(has_allowed_role)
    async def feed_remove(self, interaction: discord.Interaction, platform: app_commands.Choice[str], name: str):
        plat = platform.value
        label = PLATFORM_LABELS[plat]
        key = NORMALIZERS[plat](name) or name.strip()
        stored = self.find_source(plat, key)

        if not stored:
            await interaction.response.send_message(f"❌ **{source_label(plat, key)}** is not on the {label} list.")
            return

        self.sources[plat].remove(stored)
        if plat == "tiktok":
            self.tiktok_seeded.discard(stored)
        elif plat == "youtube":
            if self.last_yt_ids.pop(stored, None) is not None:
                self.save_yt_ids()
        elif plat == "twitch":
            self.twitch_live.discard(stored)

        left = len(self.sources[plat])
        if not self.save_sources():
            await interaction.response.send_message(
                f"⚠️ Removed **{source_label(plat, stored)}**, but saving to file failed - it may come back after restart."
            )
            return

        await interaction.response.send_message(
            f"🗑️ Removed **{source_label(plat, stored)}** from {label} ({left} left)."
        )
        print(f"[Feed] {interaction.user} removed {plat} source {stored}")

    @feed_remove.autocomplete('name')
    async def feed_remove_autocomplete(self, interaction: discord.Interaction, current: str):
        selected = getattr(interaction.namespace, 'platform', None)
        platforms = [selected] if selected in PLATFORMS else list(PLATFORMS)
        current = current.strip().lstrip('@').lower()

        choices = []
        for plat in platforms:
            for key in self.sources[plat]:
                if current and current not in key.lower().lstrip('@'):
                    continue
                shown = source_label(plat, key)
                if len(platforms) > 1:
                    shown = f"{PLATFORM_LABELS[plat]}: {shown}"
                choices.append(app_commands.Choice(name=shown[:100], value=key[:100]))
        return choices[:25]

    @feed_group.command(name="list", description="Show all followed TikTok / YouTube / Twitch sources")
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.check(has_allowed_role)
    async def feed_list(self, interaction: discord.Interaction):
        embed = discord.Embed(title="📋 Feed sources", color=discord.Color.blurple())

        for plat in PLATFORMS:
            keys = self.sources[plat]
            if keys:
                text = "\n".join(f"• [{source_label(plat, k)}]({source_url(plat, k)})" for k in keys)
                if len(text) > 1000:
                    text = text[:1000].rsplit("\n", 1)[0] + "\n…"
            else:
                text = "_empty - use `/feed add`_"
            embed.add_field(
                name=f"{PLATFORM_EMOJI[plat]} {PLATFORM_LABELS[plat]} ({len(keys)})",
                value=text,
                inline=False
            )

        embed.set_footer(text="/feed add • /feed remove")
        await interaction.response.send_message(embed=embed)

    # ==================== TWITCH ====================
    def _get_twitch_token(self):
        if not TWITCH_CLIENT_ID or not TWITCH_CLIENT_SECRET:
            raise RuntimeError("Twitch credentials (client ID / secret) are not configured.")

        if self._twitch_token and time.time() < self._twitch_token_exp:
            return self._twitch_token

        params = urllib.parse.urlencode({
            "client_id": TWITCH_CLIENT_ID,
            "client_secret": TWITCH_CLIENT_SECRET,
            "grant_type": "client_credentials",
        })
        req = urllib.request.Request(f"https://id.twitch.tv/oauth2/token?{params}", method='POST')
        with urllib.request.urlopen(req, timeout=10) as response:
            data = json.loads(response.read().decode())

        token = data.get('access_token')
        if not token:
            raise RuntimeError("Twitch did not return an access token.")
        self._twitch_token = token
        self._twitch_token_exp = time.time() + max(int(data.get('expires_in', 3600)) - 300, 60)
        return token

    def twitch_get(self, endpoint, params):
        """GET do Twitch Helix; params to lista par (klucz, wartość). Przy 401 odświeża token."""
        url = f"https://api.twitch.tv/helix/{endpoint}?{urllib.parse.urlencode(params)}"
        for attempt in range(2):
            token = self._get_twitch_token()
            req = urllib.request.Request(url, headers={
                'Client-ID': TWITCH_CLIENT_ID,
                'Authorization': f'Bearer {token}',
            })
            try:
                with urllib.request.urlopen(req, timeout=10) as response:
                    return json.loads(response.read().decode())
            except urllib.error.HTTPError as e:
                if e.code == 401 and attempt == 0:
                    self._twitch_token = None
                    continue
                raise

    def get_twitch_streams(self, channels):
        """Zwraca {login: {'title', 'thumbnail', 'name'}} dla kanałów, które są teraz live."""
        live = {}
        for i in range(0, len(channels), 100):
            batch = channels[i:i + 100]
            data = self.twitch_get("streams", [("user_login", c) for c in batch])
            for stream in data.get('data', []):
                if stream.get('type', 'live') != 'live':
                    continue
                login = (stream.get('user_login') or '').lower()
                thumb = stream.get('thumbnail_url')
                if thumb:
                    thumb = thumb.replace('{width}', '1280').replace('{height}', '720') + f"?t={int(time.time())}"
                live[login] = {
                    'title': stream.get('title'),
                    'thumbnail': thumb,
                    'name': stream.get('user_name') or login,
                }
        return live

    def probe_twitch(self, channel):
        """Sprawdza czy kanał istnieje; zwraca dane live (albo None, jeśli offline)."""
        data = self.twitch_get("users", [("login", channel)])
        if not data.get('data'):
            raise ValueError(f"Twitch channel **{channel}** not found.")
        return self.get_twitch_streams([channel]).get(channel)

    def build_twitch_embed(self, login, info):
        url = f"https://www.twitch.tv/{login}"
        embed = discord.Embed(
            title="🔴 LIVE NOW",
            description=f"**[{info['name']}]({url})**\n{info['title'] or 'Now streaming'}",
            color=discord.Color.red()
        )
        if info.get('thumbnail'):
            embed.set_image(url=info['thumbnail'])
        embed.set_footer(text="Twitch Notification")
        embed.timestamp = discord.utils.utcnow()
        return embed

    # ==================== TIKTOK / YOUTUBE ====================
    def get_latest_tiktok(self, username):
        """Fetch latest video directly using yt-dlp"""
        ydl_opts = {
            'extract_flat': True,
            'playlistend': 1,
            'quiet': True,
            'no_warnings': True,
        }
        url = f"https://www.tiktok.com/@{username}"
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=False)
            if 'entries' in info and len(info['entries']) > 0:
                latest = info['entries'][0]
                return {
                    'id': latest.get('id'),
                    'title': latest.get('title', 'New TikTok Video!'),
                    'url': latest.get('url') or f"https://www.tiktok.com/@{username}/video/{latest.get('id')}",
                    'thumbnail': latest.get('thumbnail') or latest.get('thumbnails', [{}])[0].get('url')
                }
        return None

    def get_latest_youtube(self, channel_id, limit=3):
        """Pobierz najnowsze filmy z playlisty przesłanych filmów (UU...) w pełnym porządku chronologicznym"""

        if channel_id.startswith('UC'):
            playlist_id = 'UU' + channel_id[2:]
            url = f"https://www.youtube.com/playlist?list={playlist_id}"
        elif channel_id.startswith('@'):
            url = f"https://www.youtube.com/{channel_id}/videos"
        else:
            url = f"https://www.youtube.com/channel/{channel_id}/videos"

        ydl_opts = {
            'extract_flat': 'in_playlist',
            'playlistend': limit * 3,
            'quiet': True,
            'no_warnings': True,
            'ignoreerrors': True,
        }

        videos = []
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=False)
                entries = info.get('entries', []) if info else []

                for entry in entries:
                    if not entry or not entry.get('id'):
                        continue

                    video_id = entry.get('id')
                    title = entry.get('title', 'New YouTube Video!')

                    if title in ['[Private video]', '[Deleted video]']:
                        continue

                    timestamp = entry.get('timestamp')
                    upload_date_str = entry.get('upload_date')
                    dt_obj = None

                    if timestamp:
                        dt_obj = datetime.fromtimestamp(timestamp)
                    elif upload_date_str and len(upload_date_str) == 8:
                        try:
                            dt_obj = datetime.strptime(upload_date_str, "%Y%m%d")
                        except ValueError:
                            pass

                    videos.append({
                        'id': video_id,
                        'title': title,
                        'url': f"https://www.youtube.com/watch?v={video_id}",
                        'thumbnail': f"https://i.ytimg.com/vi/{video_id}/maxresdefault.jpg",
                        'date_obj': dt_obj,
                        'channel': entry.get('channel') or entry.get('uploader') or (info or {}).get('channel')
                    })

                    if len(videos) >= limit:
                        break
        except Exception as e:
            print(f"[Feed] yt-dlp YouTube Error: {e}")

        return videos

    # ==================== GŁÓWNA PĘTLA ====================
    @tasks.loop(minutes=5)
    async def check_feeds(self):
        channel = self.bot.get_channel(FEED_CHANNEL_ID)
        if not channel:
            return

        # ----------------------------------------------------
        # 1. TIKTOK CHECKING
        # ----------------------------------------------------
        for username in list(self.sources["tiktok"]):
            try:
                latest_video = await asyncio.to_thread(self.get_latest_tiktok, username)

                if latest_video and latest_video['id']:
                    video_id = latest_video['id']

                    # Pierwsze sprawdzenie danego konta tylko zapisuje aktualne ID,
                    # żeby nie wysyłać powiadomienia o starych filmikach.
                    if username not in self.tiktok_seeded:
                        self.posted_tiktok_ids.add(video_id)
                        self.tiktok_seeded.add(username)
                        continue

                    if video_id not in self.posted_tiktok_ids:
                        self.posted_tiktok_ids.add(video_id)

                        embed = discord.Embed(
                            title=f"🎵 New TikTok from @{username}",
                            description=f"[{latest_video['title']}]({latest_video['url']})",
                            color=discord.Color.from_rgb(254, 44, 85)
                        )
                        embed.set_author(name=f"@{username}", icon_url="https://www.tiktok.com/favicon.ico")
                        if latest_video.get('thumbnail'):
                            embed.set_image(url=latest_video['thumbnail'])
                        embed.set_footer(text="TikTok Notification")
                        embed.timestamp = discord.utils.utcnow()

                        await channel.send(content=f"🎵 **@{username}** uploaded a new TikTok!\n<@&{FEED_PING_ROLE_ID}>\n{latest_video['url']}", embed=embed)
                        print(f"[Feed] Posted new TikTok from @{username}: {video_id}")
                else:
                    # Konto bez filmów - od następnego przebiegu każdy nowy film ma być zgłoszony
                    self.tiktok_seeded.add(username)

            except Exception as e:
                print(f"[Feed] TikTok Error (@{username}): {e}")

        # ----------------------------------------------------
        # 2. TWITCH LIVE CHECKING
        # ----------------------------------------------------
        twitch_channels = list(self.sources["twitch"])
        if twitch_channels and TWITCH_CLIENT_ID and TWITCH_CLIENT_SECRET:
            try:
                live = await asyncio.to_thread(self.get_twitch_streams, twitch_channels)

                for login in twitch_channels:
                    info = live.get(login.lower())
                    if info:
                        if login not in self.twitch_live:
                            self.twitch_live.add(login)
                            embed = self.build_twitch_embed(login, info)
                            twitch_url = f"https://www.twitch.tv/{login}"
                            await channel.send(content=f"🔴 **{info['name']} is LIVE NOW** <@&{FEED_PING_ROLE_ID}>\n{twitch_url}", embed=embed)
                            print(f"[Feed] Posted Twitch live status for {login}")
                    else:
                        self.twitch_live.discard(login)
            except Exception as e:
                # Przy błędzie API nie zmieniamy stanu, żeby nie spamować po powrocie
                print(f"[Feed] Twitch feed check error: {e}")

        # ----------------------------------------------------
        # 3. YOUTUBE CHECKING
        # ----------------------------------------------------
        for yt_channel in list(self.sources["youtube"]):
            try:
                yt_videos = await asyncio.to_thread(self.get_latest_youtube, yt_channel, limit=1)
                if not yt_videos:
                    continue

                latest_yt = yt_videos[0]
                video_id = latest_yt['id']
                title = latest_yt['title']
                video_url = latest_yt['url']
                last_id = self.last_yt_ids.get(yt_channel)

                if last_id is None:
                    # Nowy kanał bez zapisanego ID - tylko zapamiętujemy, bez wysyłania
                    self.last_yt_ids[yt_channel] = video_id
                    self.save_yt_ids()
                    print(f"[Feed] YouTube ({yt_channel}): Initialized with video ID: {video_id}")
                elif last_id != video_id:
                    # Nowe wideo opublikowane po starcie bota!
                    self.last_yt_ids[yt_channel] = video_id
                    self.save_yt_ids()

                    desc = f"**[{title}]({video_url})**"
                    if latest_yt.get('date_obj'):
                        unix_ts = int(latest_yt['date_obj'].timestamp())
                        desc += f"\n\n🗓️ **Opublikowano:** <t:{unix_ts}:R> (<t:{unix_ts}:f>)"

                    embed = discord.Embed(
                        title="🎥 New YouTube Video!",
                        description=desc,
                        color=discord.Color.red()
                    )
                    embed.set_author(name=latest_yt.get('channel') or yt_channel)
                    embed.set_image(url=latest_yt['thumbnail'])
                    embed.set_footer(text="YouTube Notification")
                    embed.timestamp = discord.utils.utcnow()

                    await channel.send(content=f"🎥 **New video on YouTube!** <@&{FEED_PING_ROLE_ID}>\n{video_url}", embed=embed)
                    print(f"[Feed] Posted new YouTube video ({yt_channel}): {video_id}\n{title}")

            except Exception as e:
                print(f"[Feed] YouTube Check Error ({yt_channel}): {e}")

    @check_feeds.before_loop
    async def before_check(self):
        await self.bot.wait_until_ready()

    @app_commands.command(name="refresh-feeds", description="Manually refresh all feeds (TikTok, YouTube, Twitch)")
    @app_commands.default_permissions(administrator=True)
    @app_commands.checks.has_permissions(administrator=True)
    @app_commands.check(has_allowed_role)
    async def refresh_feeds(self, interaction: discord.Interaction):
        """Ręczne odświeżenie wszystkich feedów"""
        await interaction.response.defer()

        channel = self.bot.get_channel(FEED_CHANNEL_ID)
        if not channel:
            await interaction.followup.send("❌ Feed channel not found!", ephemeral=True)
            return

        embed_main = discord.Embed(
            title="🔄 Feed Refresh",
            description="Fetching latest posts from all platforms...",
            color=discord.Color.blurple()
        )
        await channel.send(embed=embed_main)

        results = {"tiktok": 0, "youtube": 0, "twitch": 0}

        # --- TIKTOK ---
        try:
            for username in list(self.sources["tiktok"]):
                latest_video = await asyncio.to_thread(self.get_latest_tiktok, username)
                if latest_video:
                    embed = discord.Embed(
                        title=f"🎵 Latest TikTok from @{username}",
                        description=f"[{latest_video['title']}]({latest_video['url']})",
                        color=discord.Color.from_rgb(254, 44, 85)
                    )
                    embed.set_author(name=f"@{username}", icon_url="https://www.tiktok.com/favicon.ico")
                    if latest_video.get('thumbnail'):
                        embed.set_image(url=latest_video['thumbnail'])
                    embed.set_footer(text="TikTok (Manual Refresh)")
                    embed.timestamp = discord.utils.utcnow()

                    await channel.send(content=f"🎵 **@{username}** - Latest TikTok\n<@&{FEED_PING_ROLE_ID}>\n{latest_video['url']}", embed=embed)
                    results["tiktok"] += 1
                    await asyncio.sleep(0.5)  # Rate limit
        except Exception as e:
            print(f"[Feed] Manual TikTok refresh error: {e}")

        # --- YOUTUBE ---
        try:
            yt_channels = list(self.sources["youtube"])
            per_channel = 3 if len(yt_channels) <= 1 else 1  # przy wielu kanałach tylko najnowszy film z każdego
            for yt_channel in yt_channels:
                yt_videos = await asyncio.to_thread(self.get_latest_youtube, yt_channel, limit=per_channel)
                for video in yt_videos:
                    desc = f"**[{video['title']}]({video['url']})**"
                    if video.get('date_obj'):
                        unix_ts = int(video['date_obj'].timestamp())
                        desc += f"\n\n🗓️ **Data wrzucenia:** <t:{unix_ts}:F> (<t:{unix_ts}:R>)"

                    embed = discord.Embed(
                        title="🎥 Latest YouTube Video",
                        description=desc,
                        color=discord.Color.red()
                    )
                    embed.set_author(name=video.get('channel') or yt_channel)
                    embed.set_image(url=video['thumbnail'])
                    embed.set_footer(text="YouTube (Manual Refresh)")

                    await channel.send(
                        content=f"🎥 **Latest YouTube Video** <@&{FEED_PING_ROLE_ID}>\n{video['url']}",
                        embed=embed
                    )
                    results["youtube"] += 1
                    await asyncio.sleep(0.5)
        except Exception as e:
            print(f"[Feed] Manual YouTube refresh error: {e}")

        # --- TWITCH (kanały, które są teraz live) ---
        try:
            twitch_channels = list(self.sources["twitch"])
            if twitch_channels and TWITCH_CLIENT_ID and TWITCH_CLIENT_SECRET:
                live = await asyncio.to_thread(self.get_twitch_streams, twitch_channels)
                for login in twitch_channels:
                    info = live.get(login.lower())
                    if info:
                        embed = self.build_twitch_embed(login, info)
                        embed.set_footer(text="Twitch (Manual Refresh)")
                        await channel.send(content=f"🔴 **{info['name']}** is live right now\nhttps://www.twitch.tv/{login}", embed=embed)
                        results["twitch"] += 1
                        await asyncio.sleep(0.5)
        except Exception as e:
            print(f"[Feed] Manual Twitch refresh error: {e}")

        # Podsumowanie
        summary_embed = discord.Embed(
            title="✅ Refresh Complete!",
            description=f"🎵 TikTok: {results['tiktok']}\n🎥 YouTube: {results['youtube']}\n📺 Twitch: {results['twitch']}",
            color=discord.Color.green()
        )
        summary_embed.timestamp = discord.utils.utcnow()
        await channel.send(embed=summary_embed)

        await interaction.followup.send(
            f"✅ Feed refreshed!\n🎵 TikTok: {results['tiktok']} | 🎥 YouTube: {results['youtube']} | 📺 Twitch: {results['twitch']}",
            ephemeral=True
        )
        print(f"[Feed] Manual refresh completed: {results}")

    @commands.Cog.listener()
    async def on_ready(self):
        print(f"[Feed] Ready as {self.bot.user.name}")
        print(f"[Feed] Monitoring: {self.sources}")


async def setup(bot: commands.Bot):
    await bot.add_cog(FeedCog(bot))