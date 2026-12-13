# -*- coding: utf-8 -*-
import os
from dotenv import load_dotenv
import discord

# Wczytanie zmiennych środowiskowych z pliku .env
load_dotenv()


def _get_int(name: str, default) -> int:
    """Read an int env var, falling back to default if unset OR empty string."""
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return int(default)
    return int(value)


# --- DISCORD ---
BOT_TOKEN = os.getenv("BOT_TOKEN")
GUILD_ID = discord.Object(id=_get_int("GUILD_ID", 1423417329076670487))
TARGET_CHANNEL_ID = _get_int("TARGET_CHANNEL_ID", 1507057797232328864)
DISCORD_COUNTER_CHANNEL_ID = _get_int("DISCORD_COUNTER_CHANNEL_ID", 1504239077271273584)
YT_COUNTER_CHANNEL_ID = _get_int("YT_COUNTER_CHANNEL_ID", 0)  # 0 = disabled (YT counter currently off)
STREAM_STATUS_CHANNEL_ID = _get_int("STREAM_STATUS_CHANNEL_ID", 1504268626113593415)
FEED_CHANNEL_ID = _get_int("FEED_CHANNEL_ID", 1504436197508907130)
FEED_PING_ROLE_ID = _get_int("FEED_PING_ROLE_ID", 1502684884680835143)
QA_CHANNEL_ID = _get_int("QA_CHANNEL_ID", 1507062446135836802)
DAILY_MUSIC_CHANNEL_ID = _get_int("DAILY_MUSIC_CHANNEL_ID", 1553800623101575289)
APPINFO_CHANNEL_ID = _get_int("APPINFO_CHANNEL_ID", 1553800623101575289)
PERSONAL_VC_TEMPLATE_ID = _get_int("PERSONAL_VC_TEMPLATE_ID", 0)
PERSONAL_VC_BASE_CHANNEL_ID = _get_int("PERSONAL_VC_BASE_CHANNEL_ID", 0)
PERSONAL_VC_CATEGORY_ID = _get_int("PERSONAL_VC_CATEGORY_ID", 0)
PERSONAL_VC_MESSAGE_CHANNEL_ID = _get_int("PERSONAL_VC_MESSAGE_CHANNEL_ID", TARGET_CHANNEL_ID)
PERSONAL_VC_OWNER_ROLE_ID = _get_int("PERSONAL_VC_OWNER_ROLE_ID", 0)

# --- YOUTUBE ---
YT_API_KEY = os.getenv("YT_API_KEY")
YT_CHANNEL_ID = os.getenv("YT_CHANNEL_ID")

# --- TWITCH ---
TWITCH_CLIENT_ID = os.getenv("TWITCH_CLIENT_ID")
TWITCH_CLIENT_SECRET = os.getenv("TWITCH_CLIENT_SECRET")
TWITCH_CHANNEL_NAME = os.getenv("TWITCH_CHANNEL_NAME")

# --- TIKTOK ---
TIKTOK_USERS = os.getenv("TIKTOK_USERS", "dizzyfof,laskowskipac").split(",")

# --- ALLOWED ROLES FOR COMMANDS ---
ALLOWED_COMMAND_ROLES = [int(role_id) for role_id in os.getenv("ALLOWED_COMMAND_ROLES", "").split(",") if role_id.strip()]

# --- SONG CONTEST ---
CONTEST_CHANNEL_ID = _get_int("CONTEST_CHANNEL_ID", 0)
CONTEST_ANNOUNCE_CHANNEL_ID = _get_int("CONTEST_ANNOUNCE_CHANNEL_ID", 0)
CONTEST_WINNER_ROLE_ID = _get_int("CONTEST_WINNER_ROLE_ID", 0)

# --- AUX SING TOURNAMENT ---
AUX_SING_CHANNEL_ID = _get_int("AUX_SING_CHANNEL_ID", 1553241747809771601)

