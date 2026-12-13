"""
Cog: weekly reaction vote built straight from a forum channel.

How it works
  * People post in the forum as usual (a link in the first message).
  * Once a week (or on /suggestions start) the bot snapshots every post from the last
    WINDOW_DAYS days that hasn't been used yet and turns them into a ballot.
  * Members vote (confirm step included), the top TOP_N win.
  * Winners get a forum tag, everything that lost is removed from the forum (see LOSER_ACTION).

Requires: discord.py >= 2.1 (aiohttp ships with it)
Intents:  message_content must be enabled (the bot reads the first message of every post)
Perms:    View Channel + Read Message History on the forum, Manage Threads (tag / delete posts),
          Manage Channels only if you want the bot to create the winner tag itself.
Load:     await bot.load_extension("cogs.reakcje")   # adjust to your layout
Sync:     await bot.tree.sync()

State lives in SQLite (suggestions.db); Discord is only used for display.
"""
import asyncio
import json
import random
import re
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import parse_qs, urlparse

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands, tasks

# Weekly schedule runs in UTC so the restart time doesn't depend on the host's local time / DST.
TZ = timezone.utc

# ----------------------------------------------------------------- CONFIG ---
DB_PATH = "suggestions.db"
WINDOW_DAYS = 7             # forum posts from the last N days enter the ballot
WINDOW_GRACE_HOURS = 12     # extra slack so a post made "exactly 7 days ago" still counts
VOTES_PER_USER = 3          # votes each member gets per cycle
TOP_N = 3                   # how many posts win a cycle
ALLOW_SELF_VOTE = False     # may members vote for their own post?
DEFAULT_VOTING_MIN = 9720   # 6 days 18 hours: closes 6h before the weekly restart
DEFAULT_RELEASE_MIN = 360   # 6 hours: results stay up until the weekly restart

WINNER_TAG = "won"          # forum tag put on winning posts ("" = don't tag)
LOSER_ACTION = "delete"     # what happens to posts that lost: "delete" | "tag" | "none"
LOSER_TAG = "not selected"  # only used when LOSER_ACTION == "tag"

AUTO_START = True           # start a new cycle automatically every week
AUTO_START_WEEKDAY = 0      # 0 = Monday ... 6 = Sunday
AUTO_START_HOUR = 0         # UTC

ANNOUNCE_ROLE_ID = None     # e.g. 123456789 -> bot pings this role on phase changes
# -----------------------------------------------------------------------------

COLORS = {
    "voting": 0xF0B232,    # amber
    "release": 0x23A55A,   # green
    "finished": 0x80848E,  # grey
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS cycles(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    guild_id INTEGER NOT NULL,
    channel_id INTEGER NOT NULL,
    forum_id INTEGER NOT NULL,
    panel_message_id INTEGER,
    panel_ids TEXT,                      -- JSON list of panel message ids
    phase TEXT NOT NULL,                 -- voting | release | finished
    vote_min INTEGER NOT NULL,
    rel_min INTEGER NOT NULL,
    vote_end INTEGER,
    rel_end INTEGER,
    created_at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS submissions(
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    cycle_id INTEGER NOT NULL,
    thread_id INTEGER NOT NULL,
    thread_name TEXT,
    user_id INTEGER NOT NULL,
    url TEXT NOT NULL,
    dedupe_key TEXT NOT NULL,
    title TEXT,
    note TEXT,
    thumb TEXT,
    status TEXT NOT NULL DEFAULT 'active',  -- active | winner | lost | dup | removed
    created_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_sub_thread ON submissions(thread_id);
CREATE TABLE IF NOT EXISTS votes(
    cycle_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    submission_id INTEGER NOT NULL,
    PRIMARY KEY (cycle_id, user_id, submission_id)
);
CREATE TABLE IF NOT EXISTS settings(
    guild_id INTEGER PRIMARY KEY,
    channel_id INTEGER NOT NULL,
    forum_id INTEGER NOT NULL,
    vote_min INTEGER NOT NULL,
    rel_min INTEGER NOT NULL,
    last_auto_slot INTEGER NOT NULL DEFAULT 0
);
"""

YT_ID = re.compile(r"^[A-Za-z0-9_-]{11}$")
URL_RE = re.compile(r"https?://[^\s<>]+")
MEDALS = ["🥇", "🥈", "🥉"]


def trunc(text, n):
    text = text or ""
    return text if len(text) <= n else text[: n - 1] + "…"


def dots(used, total):
    return "●" * used + "○" * max(0, total - used)


def bar(value, maximum, width=8):
    if maximum <= 0:
        return "▱" * width
    filled = max(1, round(width * value / maximum)) if value else 0
    return "▰" * filled + "▱" * (width - filled)


def last_slot(now_ts: int) -> int:
    """Unix time of the most recent weekly auto-start slot (<= now)."""
    now = datetime.fromtimestamp(now_ts, TZ)
    slot = now.replace(hour=AUTO_START_HOUR, minute=0, second=0, microsecond=0)
    slot -= timedelta(days=(now.weekday() - AUTO_START_WEEKDAY) % 7)
    if slot > now:
        slot -= timedelta(days=7)
    return int(slot.timestamp())


def parse_link(raw: str):
    """Returns a dict with a dedupe key, or None if it isn't a link."""
    raw = raw.strip()
    if not re.match(r"^https?://", raw, re.I):
        return None
    u = urlparse(raw)
    host = (u.hostname or "").lower()
    for prefix in ("www.", "m."):
        if host.startswith(prefix):
            host = host[len(prefix):]
    if not host:
        return None

    vid = None
    if host == "youtu.be":
        vid = u.path.lstrip("/").split("/")[0]
    elif host in ("youtube.com", "music.youtube.com"):
        if u.path == "/watch":
            vid = parse_qs(u.query).get("v", [None])[0]
        else:
            m = re.match(r"^/(shorts|embed|live|v)/([^/?]+)", u.path)
            if m:
                vid = m.group(2)

    if vid and YT_ID.match(vid):
        return {
            "key": f"yt:{vid}",
            "url": f"https://www.youtube.com/watch?v={vid}",
            "thumb": f"https://img.youtube.com/vi/{vid}/hqdefault.jpg",
            "yt": True,
        }
    return {"key": f"url:{host}{u.path.rstrip('/')}", "url": raw, "thumb": None, "yt": False}


# ================================================================== VIEWS ====
class VoteEntryView(discord.ui.View):
    """Persistent: button under the panel during the voting phase."""

    def __init__(self, cog: "ReakcjeCog"):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Vote", emoji="🗳️", style=discord.ButtonStyle.success, custom_id="rk:vote")
    async def vote(self, interaction: discord.Interaction, button: discord.ui.Button):
        cycle = self.cog.active_cycle(interaction.guild_id)
        if not cycle or cycle["phase"] != "voting":
            return await interaction.response.send_message("Voting isn't open right now.", ephemeral=True)
        subs = list(self.cog.q(
            "SELECT * FROM submissions WHERE cycle_id=? AND status='active' ORDER BY id", (cycle["id"],)
        ))
        if not subs:
            return await interaction.response.send_message("There's nothing on the ballot.", ephemeral=True)
        # every member sees a different order, so the first entries don't get an unfair edge
        random.Random(interaction.user.id ^ cycle["id"]).shuffle(subs)
        pager = VotePager(self.cog, cycle["id"], interaction.user.id, subs)
        await interaction.response.send_message(embed=pager.current_embed(), view=pager, ephemeral=True)


class VotePager(discord.ui.View):
    """Ephemeral ballot: browse -> review -> confirm."""

    def __init__(self, cog: "ReakcjeCog", cycle_id: int, user_id: int, subs: list):
        super().__init__(timeout=900)
        self.cog, self.cycle_id, self.user_id, self.subs = cog, cycle_id, user_id, subs
        self.guild_id = cog.cycle(cycle_id)["guild_id"]
        self.idx = 0
        rows = cog.q("SELECT submission_id FROM votes WHERE cycle_id=? AND user_id=?", (cycle_id, user_id))
        self.saved = {r["submission_id"] for r in rows}     # confirmed votes (in the database)
        self.picks = set(self.saved)                         # working selection (not saved yet)
        self.mode = "done" if self.saved else "browse"
        self._build()

    # ---- embeds ----
    def current_embed(self) -> discord.Embed:
        return {"browse": self.browse_embed, "review": self.review_embed, "done": self.done_embed}[self.mode]()

    def browse_embed(self) -> discord.Embed:
        s = self.subs[self.idx]
        picked = s["id"] in self.picks
        e = discord.Embed(
            title=trunc(s["title"] or s["url"], 256),
            url=s["url"],
            description=f"> {trunc(s['note'], 300)}" if s["note"] else None,
            color=0x23A55A if picked else 0x5865F2,
        )
        e.set_author(name=f"Suggestion {self.idx + 1} of {len(self.subs)}")
        if s["thumb"]:
            e.set_image(url=s["thumb"])
        e.add_field(name="Posted by", value=self.cog.who(self.guild_id, s["user_id"]), inline=True)
        e.add_field(name="Forum post", value=f"[{trunc(s['thread_name'], 40)}]({self.cog.thread_url(self.guild_id, s['thread_id'])})", inline=True)
        e.add_field(name="Your pick", value="✅ Picked" if picked else "—", inline=True)
        note = " • unsaved changes" if self.picks != self.saved else ""
        e.set_footer(text=f"Your votes  {dots(len(self.picks), VOTES_PER_USER)}  {len(self.picks)}/{VOTES_PER_USER}{note}")
        return e

    def _pick_lines(self):
        chosen = [s for s in self.subs if s["id"] in self.picks]
        return "\n".join(f"**{i}.** [{trunc(s['title'] or s['url'], 70)}]({s['url']})" for i, s in enumerate(chosen, 1))

    def review_embed(self) -> discord.Embed:
        e = discord.Embed(title="Review your votes", color=0xF0B232)
        e.description = self._pick_lines() or "*You haven't picked anything — confirming will clear your votes.*"
        left = VOTES_PER_USER - len(self.picks)
        extra = f"  •  {left} unused" if left else ""
        e.set_footer(text=f"{len(self.picks)}/{VOTES_PER_USER} votes{extra}  •  Nothing is saved until you confirm")
        return e

    def done_embed(self) -> discord.Embed:
        e = discord.Embed(title="✅ Your votes are in", color=0x23A55A)
        e.description = self._pick_lines() or "*Your votes have been cleared.*"
        e.set_footer(text="You can change them any time until voting closes")
        return e

    # ---- buttons ----
    def _btn(self, label, style, callback, emoji=None, disabled=False, row=0):
        b = discord.ui.Button(label=label, style=style, emoji=emoji, disabled=disabled, row=row)
        b.callback = callback
        self.add_item(b)

    SELECT_MAX = 25  # Discord: at most 25 options per dropdown

    def _add_jump_menus(self) -> int:
        """Adds the 'jump to' dropdown (plus a page dropdown for long ballots). Returns the next free row."""
        page = self.idx // self.SELECT_MAX
        start = page * self.SELECT_MAX
        options = []
        for i in range(start, min(start + self.SELECT_MAX, len(self.subs))):
            s = self.subs[i]
            mine = not ALLOW_SELF_VOTE and s["user_id"] == self.user_id
            desc = f"by {self.cog.who(self.guild_id, s['user_id'])}" + ("  ·  your post" if mine else "")
            options.append(discord.SelectOption(
                label=trunc(f"{i + 1}. {s['title'] or s['thread_name']}", 100),
                value=str(i),
                description=trunc(desc, 100),
                emoji="✅" if s["id"] in self.picks else None,
                default=(i == self.idx),
            ))
        jump = discord.ui.Select(placeholder="Jump to a suggestion…", options=options, row=0)

        async def on_jump(interaction: discord.Interaction):
            self.idx = int(jump.values[0])
            await self._redraw(interaction)

        jump.callback = on_jump
        self.add_item(jump)
        row = 1

        pages = -(-len(self.subs) // self.SELECT_MAX)
        if pages > 1:
            page_opts = []
            for g in range(pages):
                lo, hi = g * self.SELECT_MAX + 1, min((g + 1) * self.SELECT_MAX, len(self.subs))
                page_opts.append(discord.SelectOption(label=f"Suggestions {lo}–{hi}", value=str(g), default=(g == page)))
            pager = discord.ui.Select(placeholder="Page…", options=page_opts, row=1)

            async def on_page(interaction: discord.Interaction):
                self.idx = int(pager.values[0]) * self.SELECT_MAX
                await self._redraw(interaction)

            pager.callback = on_page
            self.add_item(pager)
            row = 2
        return row

    def _build(self):
        self.clear_items()
        if self.mode == "browse":
            picked = self.subs[self.idx]["id"] in self.picks
            row = self._add_jump_menus()
            self._btn("◀", discord.ButtonStyle.secondary, self.on_prev, row=row)
            self._btn(
                "Remove pick" if picked else "Pick",
                discord.ButtonStyle.danger if picked else discord.ButtonStyle.success,
                self.on_toggle,
                emoji="❌" if picked else "✅",
                row=row,
            )
            self._btn("▶", discord.ButtonStyle.secondary, self.on_next, row=row)
            self._btn(
                f"Review & confirm ({len(self.picks)}/{VOTES_PER_USER})",
                discord.ButtonStyle.primary,
                self.on_review,
                emoji="📝",
                disabled=not self.picks and not self.saved,
                row=row + 1,
            )
        elif self.mode == "review":
            self._btn("Confirm votes", discord.ButtonStyle.success, self.on_confirm, emoji="✅")
            self._btn("Back", discord.ButtonStyle.secondary, self.on_back, emoji="↩️")
        else:
            self._btn("Change my votes", discord.ButtonStyle.secondary, self.on_edit, emoji="✏️")

    async def _redraw(self, interaction: discord.Interaction):
        self._build()
        await interaction.response.edit_message(embed=self.current_embed(), view=self)

    async def _voting_open(self, interaction: discord.Interaction) -> bool:
        c = self.cog.cycle(self.cycle_id)
        if c and c["phase"] == "voting":
            return True
        await interaction.response.send_message("Voting has already closed.", ephemeral=True)
        return False

    # ---- callbacks ----
    async def on_prev(self, interaction: discord.Interaction):
        self.idx = (self.idx - 1) % len(self.subs)
        await self._redraw(interaction)

    async def on_next(self, interaction: discord.Interaction):
        self.idx = (self.idx + 1) % len(self.subs)
        await self._redraw(interaction)

    async def on_toggle(self, interaction: discord.Interaction):
        if not await self._voting_open(interaction):
            return
        s = self.subs[self.idx]
        if s["id"] in self.picks:
            self.picks.discard(s["id"])
        else:
            if not ALLOW_SELF_VOTE and s["user_id"] == self.user_id:
                return await interaction.response.send_message("You can't vote for your own post.", ephemeral=True)
            if len(self.picks) >= VOTES_PER_USER:
                return await interaction.response.send_message(
                    f"You've used all {VOTES_PER_USER} votes. Remove a pick first.", ephemeral=True
                )
            self.picks.add(s["id"])
        await self._redraw(interaction)

    async def on_review(self, interaction: discord.Interaction):
        self.mode = "review"
        await self._redraw(interaction)

    async def on_back(self, interaction: discord.Interaction):
        self.mode = "browse"
        await self._redraw(interaction)

    async def on_edit(self, interaction: discord.Interaction):
        self.mode = "browse"
        await self._redraw(interaction)

    async def on_confirm(self, interaction: discord.Interaction):
        if not await self._voting_open(interaction):
            return
        valid = {
            r["id"]
            for r in self.cog.q("SELECT id FROM submissions WHERE cycle_id=? AND status='active'", (self.cycle_id,))
        }
        self.picks &= valid
        self.cog.db.execute("DELETE FROM votes WHERE cycle_id=? AND user_id=?", (self.cycle_id, self.user_id))
        for sid in self.picks:
            self.cog.db.execute(
                "INSERT OR IGNORE INTO votes(cycle_id,user_id,submission_id) VALUES(?,?,?)",
                (self.cycle_id, self.user_id, sid),
            )
        self.cog.db.commit()
        self.saved = set(self.picks)
        self.mode = "done"
        await self._redraw(interaction)
        await self.cog.refresh_panel(self.cycle_id)  # updates the "voters so far" counter


class ConfirmResetView(discord.ui.View):
    """Ephemeral yes/no prompt before rebuilding the ballot."""

    def __init__(self, cog: "ReakcjeCog", cycle_id: int):
        super().__init__(timeout=60)
        self.cog, self.cycle_id = cog, cycle_id

    @discord.ui.button(label="Yes, reset it", style=discord.ButtonStyle.danger, emoji="🗑️")
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.edit_message(content="Rebuilding the ballot from the forum…", view=None)
        res = await self.cog.reset_cycle(self.cycle_id)
        if res is None:
            text = "I can't reach the forum or the panel channel, so nothing was changed."
        elif res[0] is None:
            text = "No eligible forum posts were found, so nothing was changed.\n\n" + self.cog.format_report(res[3])
        else:
            text = (
                f"✅ Cycle #{self.cycle_id} was reset: all votes wiped, ballot rebuilt with "
                f"**{res[1]}** post{'s' if res[1] != 1 else ''}. Voting restarted.\n\n"
                + self.cog.format_report(res[3])
            )
        await interaction.edit_original_response(content=text)
        self.stop()

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.edit_message(content="Cancelled — nothing was changed.", view=None)
        self.stop()


# =================================================================== COG =====
class ReakcjeCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.db = sqlite3.connect(DB_PATH, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        cols = {r['name'] for r in self.db.execute('PRAGMA table_info(cycles)')}
        if 'panel_ids' not in cols:  # database created by an older version of this cog
            self.db.execute('ALTER TABLE cycles ADD COLUMN panel_ids TEXT')
        self.db.commit()
        self._sig = {}  # message id -> last rendered content, so unchanged messages aren't re-edited

    # ---- lifecycle ----
    async def cog_load(self):
        self.bot.add_view(VoteEntryView(self))
        self.phase_loop.start()

    async def cog_unload(self):
        self.phase_loop.cancel()
        self.db.close()

    # ---- db helpers ----
    def q(self, sql, args=()):
        return self.db.execute(sql, args).fetchall()

    def one(self, sql, args=()):
        return self.db.execute(sql, args).fetchone()

    def exe(self, sql, args=()):
        cur = self.db.execute(sql, args)
        self.db.commit()
        return cur

    def cycle(self, cycle_id):
        return self.one("SELECT * FROM cycles WHERE id=?", (cycle_id,))

    def active_cycle(self, guild_id):
        return self.one(
            "SELECT * FROM cycles WHERE guild_id=? AND phase!='finished' ORDER BY id DESC LIMIT 1",
            (guild_id,),
        )

    def ranking(self, cycle_id, status="active"):
        return self.q(
            """SELECT s.*, COUNT(v.user_id) AS votes
               FROM submissions s
               LEFT JOIN votes v ON v.submission_id = s.id AND v.cycle_id = ?
               WHERE s.cycle_id = ? AND s.status = ?
               GROUP BY s.id
               ORDER BY votes DESC, s.created_at ASC""",
            (cycle_id, cycle_id, status),
        )

    def who(self, guild_id, user_id):
        g = self.bot.get_guild(guild_id)
        m = g.get_member(user_id) if g else None
        return discord.utils.escape_markdown(m.display_name) if m else f"<@{user_id}>"

    @staticmethod
    def thread_url(guild_id, thread_id):
        return f"https://discord.com/channels/{guild_id}/{thread_id}"

    # ---- panel ----
    ITEMS_PER_LIST = 10      # posts per list embed
    MSG_CHAR_BUDGET = 5400   # Discord allows max 6000 characters of embeds per message
    MSG_EMBED_CAP = 10       # ...and max 10 embeds per message

    def list_embeds(self, title, rows, gid, color, with_votes=False, medals=False):
        """Splits rows into as many list embeds as needed (only the first one carries the title)."""
        rows = list(rows)
        if not rows:
            return [discord.Embed(title=title, description="*Nothing here.*", color=color)]
        top = max((r["votes"] for r in rows), default=0) if with_votes else 0
        out = []
        for start in range(0, len(rows), self.ITEMS_PER_LIST):
            lines = []
            for i, s in enumerate(rows[start:start + self.ITEMS_PER_LIST], start + 1):
                badge = MEDALS[i - 1] if medals and i <= len(MEDALS) else f"**{i}.**"
                line = (
                    f"{badge} [{trunc(s['title'] or s['thread_name'], 70)}]({self.thread_url(gid, s['thread_id'])})"
                    f"\n↳ {self.who(gid, s['user_id'])}"
                )
                if with_votes:
                    n = s["votes"]
                    line += f" · `{bar(n, top)}` **{n}** vote{'s' if n != 1 else ''}"
                lines.append(line)
            e = discord.Embed(description="\n".join(lines), color=color)
            if start == 0:
                e.title = title
            out.append(e)
        return out

    def pack(self, embeds):
        """Groups embeds into messages that respect Discord's per-message limits."""
        groups, cur, size = [], [], 0
        for e in embeds:
            n = len(e)
            if cur and (len(cur) >= self.MSG_EMBED_CAP or size + n > self.MSG_CHAR_BUDGET):
                groups.append(cur)
                cur, size = [], 0
            cur.append(e)
            size += n
        groups.append(cur)
        return groups

    def build_panel(self, c) -> tuple[list, discord.ui.View | None]:
        """Returns (messages, view): one list of embeds per message; the view goes on the last message."""
        phase, gid = c["phase"], c["guild_id"]
        head = discord.Embed(color=COLORS[phase])
        head.set_author(name=f"Reaction suggestions  ·  Cycle #{c['id']}")
        embeds, view = [head], None

        if phase == "voting":
            subs = list(self.q("SELECT * FROM submissions WHERE cycle_id=? AND status='active' ORDER BY id", (c["id"],)))
            voters = self.one("SELECT COUNT(DISTINCT user_id) AS n FROM votes WHERE cycle_id=?", (c["id"],))["n"]
            head.title = "🗳️ Voting is open"
            head.description = (
                f"This week's ballot comes straight from <#{c['forum_id']}> (posts from the last {WINDOW_DAYS} days).\n"
                f"Pick up to **{VOTES_PER_USER}**, then confirm your votes. You can change them until voting closes."
            )
            head.add_field(name="Closes", value=f"<t:{c['vote_end']}:R>", inline=True)
            head.add_field(name="Posts", value=str(len(subs)), inline=True)
            head.add_field(name="Voters so far", value=str(voters), inline=True)
            head.set_footer(text="Results stay hidden until voting ends")
            view = VoteEntryView(self)
            embeds += self.list_embeds(f"📋 On the ballot ({len(subs)})", subs, gid, COLORS[phase])

        else:  # release / finished
            winners = list(self.ranking(c["id"], "winner"))
            if phase == "release":
                head.title = "🎬 The results are in"
                head.description = f"Time to make these reactions happen — this window closes <t:{c['rel_end']}:R>."
            else:
                head.title = "✅ Cycle complete"
                head.description = "Thanks for taking part! The next cycle starts automatically."
            if winners:
                embeds += self.list_embeds("🏆 Winners", winners, gid, COLORS[phase], with_votes=True, medals=True)
            else:
                head.add_field(name="🏆 Winners", value="*Nobody voted this time.*", inline=False)
            rest = self.q(
                """SELECT s.*, COUNT(v.user_id) AS votes FROM submissions s
                   LEFT JOIN votes v ON v.submission_id=s.id AND v.cycle_id=?
                   WHERE s.cycle_id=? AND s.status='lost' GROUP BY s.id
                   ORDER BY votes DESC, s.created_at ASC""",
                (c["id"], c["id"]),
            )
            if rest:
                embeds += self.list_embeds("Not selected", rest, gid, 0x2B2D31, with_votes=True)

        return self.pack(embeds), view

    async def get_channel(self, c):
        ch = self.bot.get_channel(c["channel_id"])
        if ch is None:
            try:
                ch = await self.bot.fetch_channel(c["channel_id"])
            except discord.HTTPException:
                return None
        return ch

    async def refresh_panel(self, cycle_id):
        """Syncs the panel messages with the current state (edits what changed, adds/removes messages)."""
        c = self.cycle(cycle_id)
        ch = await self.get_channel(c)
        if ch is None:
            return
        groups, view = self.build_panel(c)
        if c["panel_ids"]:
            ids = json.loads(c["panel_ids"])
        elif c["panel_message_id"]:
            ids = [c["panel_message_id"]]
        else:
            ids = []

        new_ids = []
        for i, embeds in enumerate(groups):
            v = view if i == len(groups) - 1 else None
            sig = json.dumps([e.to_dict() for e in embeds], sort_keys=True) + ("|v" if v else "|-")
            mid = ids[i] if i < len(ids) else None
            if mid is not None:
                if self._sig.get(mid) == sig:      # nothing changed in this message
                    new_ids.append(mid)
                    continue
                try:
                    await ch.get_partial_message(mid).edit(embeds=embeds, view=v)
                    self._sig[mid] = sig
                    new_ids.append(mid)
                    continue
                except discord.NotFound:
                    pass                            # message was deleted by hand: post a new one
            msg = await ch.send(embeds=embeds, view=v)
            self._sig[msg.id] = sig
            new_ids.append(msg.id)

        for mid in ids[len(groups):]:               # panel got shorter: drop the leftover messages
            try:
                await ch.get_partial_message(mid).delete()
            except discord.HTTPException:
                pass
            self._sig.pop(mid, None)

        if new_ids != ids:
            self.exe(
                "UPDATE cycles SET panel_ids=?, panel_message_id=? WHERE id=?",
                (json.dumps(new_ids), new_ids[0], cycle_id),
            )

    async def announce(self, cycle_id, text):
        c = self.cycle(cycle_id)
        ch = await self.get_channel(c)
        if ch is None:
            return
        ping = f"<@&{ANNOUNCE_ROLE_ID}> " if ANNOUNCE_ROLE_ID else ""
        await ch.send(
            ping + text,
            allowed_mentions=discord.AllowedMentions(roles=bool(ANNOUNCE_ROLE_ID)),
        )

    # ---- reading the forum ----
    async def fetch_title(self, url):
        try:
            timeout = aiohttp.ClientTimeout(total=5)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(
                    "https://www.youtube.com/oembed", params={"url": url, "format": "json"}
                ) as r:
                    if r.status == 200:
                        return (await r.json()).get("title")
        except Exception:
            pass
        return None

    @staticmethod
    def _ago(delta: timedelta) -> str:
        days, hours = delta.days, delta.seconds // 3600
        return f"{days} d {hours} h" if days else f"{hours} h"

    async def snapshot(self, guild: discord.Guild, forum: discord.ForumChannel, exclude_cycle=0):
        """Reads forum posts from the last WINDOW_DAYS days that no cycle has used yet.
        Returns (entries, report); the report explains every post that was left out."""
        now = discord.utils.utcnow()
        since = now - timedelta(days=WINDOW_DAYS, hours=WINDOW_GRACE_HOURS)
        near = since - timedelta(days=2)  # only used to explain near-misses in the report

        known = {
            r["thread_id"]: r["cycle_id"]
            for r in self.q("SELECT thread_id, cycle_id FROM submissions WHERE cycle_id != ?", (exclude_cycle,))
        }
        taken = {
            r["dedupe_key"]: f"cycle #{r['cycle_id']}: {r['thread_name']}"
            for r in self.q(
                """SELECT s.dedupe_key, s.cycle_id, s.thread_name FROM submissions s JOIN cycles c ON c.id = s.cycle_id
                   WHERE c.guild_id=? AND s.cycle_id != ? AND s.status IN ('active','winner')""",
                (guild.id, exclude_cycle),
            )
        }

        warnings = []
        threads = {t.id: t for t in await guild.active_threads() if t.parent_id == forum.id}
        try:
            async for t in forum.archived_threads(limit=None):
                if t.archive_timestamp and t.archive_timestamp < near:
                    break
                threads.setdefault(t.id, t)
        except discord.Forbidden:
            warnings.append("I can't list archived posts (missing permissions), so older archived posts may be missing.")
        except discord.HTTPException as exc:
            warnings.append(f"Listing archived posts failed (HTTP {exc.status}).")

        fresh, skipped, in_window = [], [], 0
        for t in sorted(threads.values(), key=lambda t: t.created_at):
            if t.created_at < since:
                if t.created_at >= near:
                    skipped.append((t.name, f"posted {self._ago(now - t.created_at)} ago, just outside the window"))
                continue
            in_window += 1
            if t.id in known:
                skipped.append((t.name, f"already used in cycle #{known[t.id]}"))
            else:
                fresh.append(t)

        sem = asyncio.Semaphore(5)

        async def build(t: discord.Thread):
            async with sem:
                try:
                    msg = await t.fetch_message(t.id)  # forum starter message shares the thread's id
                except discord.HTTPException:
                    msg = None
                text = (msg.content if msg else "") or ""
                link = None
                m = URL_RE.search(text)
                if m:
                    link = parse_link(m.group(0).rstrip(".,;:!?)"))
                if not link and msg:
                    for emb in msg.embeds:
                        if emb.url:
                            link = parse_link(emb.url)
                            if link:
                                break
                note = URL_RE.sub("", text).strip()
                title = None
                if link and link["yt"]:
                    title = await self.fetch_title(link["url"])
                return {
                    "thread_id": t.id,
                    "thread_name": t.name,
                    "user_id": t.owner_id or (msg.author.id if msg else 0),
                    "url": link["url"] if link else self.thread_url(guild.id, t.id),
                    "key": link["key"] if link else f"thread:{t.id}",
                    "title": title or t.name,
                    "note": note or None,
                    "thumb": link["thumb"] if link else None,
                    "created_at": int(t.created_at.timestamp()),
                }

        entries = await asyncio.gather(*(build(t) for t in fresh))
        for e in entries:  # oldest post wins when two posts share the same video
            if e["key"] in taken:
                e["status"] = "dup"
                skipped.append((e["thread_name"], f"same video as \u201c{trunc(taken[e['key']], 50)}\u201d"))
            else:
                e["status"] = "active"
                taken[e["key"]] = e["thread_name"]
        return entries, {"in_window": in_window, "skipped": skipped, "warnings": warnings}

    def format_report(self, rep, limit=1500):
        """Human-readable explanation of what was (not) taken from the forum."""
        lines = [f"📊 Forum posts from the last {WINDOW_DAYS} days: **{rep['in_window']}**"]
        lines += [f"⚠️ {w}" for w in rep["warnings"]]
        if rep["skipped"]:
            lines.append("Left out:")
            for name, reason in rep["skipped"][:12]:
                lines.append(f"• *{discord.utils.escape_markdown(trunc(name, 45))}* — {reason}")
            if len(rep["skipped"]) > 12:
                lines.append(f"…and {len(rep['skipped']) - 12} more")
        return trunc("\n".join(lines), limit)

    async def begin_cycle(self, guild, panel_channel, forum, vote_min, rel_min, reuse=None):
        """Builds a ballot from the forum and opens voting.
        Returns (cycle_id, ballot_size, dup_count, report); cycle_id is None when there was nothing to vote on."""
        entries, report = await self.snapshot(guild, forum, exclude_cycle=reuse or 0)
        ballot = [e for e in entries if e["status"] == "active"]
        if not ballot:
            return None, 0, len(entries), report
        now = int(time.time())
        if reuse:
            cid = reuse
            self.db.execute("DELETE FROM votes WHERE cycle_id=?", (cid,))
            self.db.execute("DELETE FROM submissions WHERE cycle_id=?", (cid,))
            self.db.execute(
                "UPDATE cycles SET phase='voting', vote_end=?, rel_end=NULL WHERE id=?",
                (now + vote_min * 60, cid),
            )
        else:
            cur = self.db.execute(
                """INSERT INTO cycles(guild_id,channel_id,forum_id,phase,vote_min,rel_min,vote_end,created_at)
                   VALUES(?,?,?,?,?,?,?,?)""",
                (guild.id, panel_channel.id, forum.id, "voting", vote_min, rel_min, now + vote_min * 60, now),
            )
            cid = cur.lastrowid
        for e in entries:
            self.db.execute(
                """INSERT INTO submissions(cycle_id,thread_id,thread_name,user_id,url,dedupe_key,title,note,thumb,status,created_at)
                   VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                (cid, e["thread_id"], e["thread_name"], e["user_id"], e["url"], e["key"],
                 e["title"], e["note"], e["thumb"], e["status"], e["created_at"]),
            )
        self.db.commit()
        await self.refresh_panel(cid)
        c = self.cycle(cid)
        text = (
            f"🔄 **The ballot was rebuilt from the forum — voting restarted!** It ends <t:{c['vote_end']}:R>."
            if reuse
            else f"🗳️ **Voting has started!** {len(ballot)} posts on the ballot, ends <t:{c['vote_end']}:R>."
        )
        await self.announce(cid, text)
        return cid, len(ballot), len(entries) - len(ballot), report

    async def reset_cycle(self, cycle_id):
        c = self.cycle(cycle_id)
        guild = self.bot.get_guild(c["guild_id"])
        forum = guild.get_channel(c["forum_id"]) if guild else None
        channel = guild.get_channel(c["channel_id"]) if guild else None
        if not forum or not channel:
            return None
        return await self.begin_cycle(guild, channel, forum, c["vote_min"], c["rel_min"], reuse=cycle_id)

    # ---- forum tags / cleanup ----
    async def find_tag(self, forum, name):
        if not name or forum is None:
            return None
        for t in forum.available_tags:
            if t.name.lower() == name.lower():
                return t
        creator = getattr(forum, "create_tag", None)
        if creator:
            try:
                return await creator(name=name, reason="Reaction vote")
            except discord.HTTPException as exc:
                print(f"[reakcje] couldn't create forum tag {name!r}: {exc!r}")
        return None

    async def apply_tag(self, thread: discord.Thread, tag) -> bool:
        tags = list(thread.applied_tags)
        if any(t.id == tag.id for t in tags):
            return True
        if len(tags) >= 5:
            return False
        try:
            await thread.edit(applied_tags=tags + [tag])
        except discord.HTTPException:
            try:
                await thread.edit(archived=False, applied_tags=tags + [tag])
            except discord.HTTPException as exc:
                print(f"[reakcje] couldn't tag thread {thread.id}: {exc!r}")
                return False
        return True

    async def get_thread(self, guild, thread_id):
        t = guild.get_thread(thread_id)
        if t:
            return t
        try:
            ch = await self.bot.fetch_channel(thread_id)
        except discord.HTTPException:
            return None  # already gone or not reachable
        return ch if isinstance(ch, discord.Thread) else None

    async def apply_thread_actions(self, c, winners, others):
        """Tags winners and handles everything that didn't win. Returns the number of failures."""
        guild = self.bot.get_guild(c["guild_id"])
        forum = guild.get_channel(c["forum_id"]) if guild else None
        if guild is None or forum is None:
            return 0
        failed = 0

        win_tag = await self.find_tag(forum, WINNER_TAG)
        if WINNER_TAG and win_tag is None and winners:
            failed += len(winners)
        for s in winners:
            if win_tag is None:
                break
            t = await self.get_thread(guild, s["thread_id"])
            if t and not await self.apply_tag(t, win_tag):
                failed += 1

        if LOSER_ACTION == "delete":
            for s in others:
                t = await self.get_thread(guild, s["thread_id"])
                if t is None:
                    continue
                try:
                    await t.delete(reason="Reaction vote: not selected")
                except discord.HTTPException as exc:
                    failed += 1
                    print(f"[reakcje] couldn't delete thread {s['thread_id']}: {exc!r}")
        elif LOSER_ACTION == "tag":
            lose_tag = await self.find_tag(forum, LOSER_TAG)
            if lose_tag is None and others:
                failed += len(others)
            for s in others:
                if lose_tag is None:
                    break
                t = await self.get_thread(guild, s["thread_id"])
                if t and not await self.apply_tag(t, lose_tag):
                    failed += 1
        return failed

    # ---- phase transitions ----
    async def go_release(self, cycle_id):
        c = self.cycle(cycle_id)
        now = int(time.time())
        ranked = list(self.ranking(cycle_id, "active"))
        dups = list(self.q("SELECT * FROM submissions WHERE cycle_id=? AND status='dup'", (cycle_id,)))
        total_votes = self.one("SELECT COUNT(*) AS n FROM votes WHERE cycle_id=?", (cycle_id,))["n"]

        failed = 0
        if total_votes == 0:
            # nobody voted: don't touch the forum, free the posts for the next cycle
            self.db.execute("DELETE FROM submissions WHERE cycle_id=?", (cycle_id,))
            winners = losers = []
        else:
            winners = [s for s in ranked if s["votes"] > 0][:TOP_N]
            ids = {s["id"] for s in winners}
            losers = [s for s in ranked if s["id"] not in ids]
            for s in ranked:
                self.db.execute(
                    "UPDATE submissions SET status=? WHERE id=?", ("winner" if s["id"] in ids else "lost", s["id"])
                )
        self.db.execute(
            "UPDATE cycles SET phase='release', rel_end=? WHERE id=?", (now + c["rel_min"] * 60, cycle_id)
        )
        self.db.commit()

        if total_votes:
            failed = await self.apply_thread_actions(c, winners, losers + dups)
        await self.refresh_panel(cycle_id)

        if total_votes == 0:
            text = "🎬 **Voting has ended, but nobody voted.** Nothing was changed on the forum."
        else:
            text = "🎬 **Voting has ended!** Check the panel above for the results."
        if failed:
            text += f"\n⚠️ {failed} forum action{'s' if failed != 1 else ''} failed — check my permissions (Manage Threads) and the forum tags."
        await self.announce(cycle_id, text)

    async def go_finish(self, cycle_id):
        self.exe("UPDATE cycles SET phase='finished' WHERE id=?", (cycle_id,))
        await self.refresh_panel(cycle_id)
        await self.announce(cycle_id, f"✅ Cycle #{cycle_id} is complete.")

    async def auto_start(self, st, now):
        if self.active_cycle(st["guild_id"]):
            return
        slot = last_slot(now)
        if slot <= (st["last_auto_slot"] or 0):
            return
        self.exe("UPDATE settings SET last_auto_slot=? WHERE guild_id=?", (slot, st["guild_id"]))
        guild = self.bot.get_guild(st["guild_id"])
        if guild is None:
            return
        channel, forum = guild.get_channel(st["channel_id"]), guild.get_channel(st["forum_id"])
        if channel is None or forum is None:
            return
        res = await self.begin_cycle(guild, channel, forum, st["vote_min"], st["rel_min"])
        if res[0] is None:
            print(f"[reakcje] weekly start skipped for guild {guild.id}: no eligible forum posts")

    @tasks.loop(seconds=60)
    async def phase_loop(self):
        now = int(time.time())
        for c in self.q("SELECT * FROM cycles WHERE phase!='finished'"):
            try:
                if c["phase"] == "voting" and c["vote_end"] <= now:
                    await self.go_release(c["id"])
                elif c["phase"] == "release" and c["rel_end"] <= now:
                    await self.go_finish(c["id"])
            except Exception as exc:  # one broken cycle must not kill the loop
                print(f"[reakcje] error in cycle {c['id']}: {exc!r}")
        if AUTO_START:
            for st in self.q("SELECT * FROM settings"):
                try:
                    await self.auto_start(st, now)
                except Exception as exc:
                    print(f"[reakcje] auto-start error for guild {st['guild_id']}: {exc!r}")

    @phase_loop.before_loop
    async def _wait(self):
        await self.bot.wait_until_ready()

    # ---- admin commands ----
    reactions = app_commands.Group(
        name="suggestions",
        description="Manage the weekly reaction vote",
        guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True),
    )

    @reactions.command(name="start", description="Build a ballot from the forum and start voting now")
    @app_commands.describe(
        forum="Forum channel with the suggestions",
        channel="Text channel where the bot posts the voting panel",
        voting_min="Length of voting in minutes (default: 3 days)",
        release_min="Length of the release phase in minutes (default: 1 day)",
    )
    async def start(
        self,
        interaction: discord.Interaction,
        forum: discord.ForumChannel,
        channel: discord.TextChannel,
        voting_min: app_commands.Range[int, 1, 20160] = DEFAULT_VOTING_MIN,
        release_min: app_commands.Range[int, 1, 20160] = DEFAULT_RELEASE_MIN,
    ):
        if self.active_cycle(interaction.guild_id):
            return await interaction.response.send_message(
                "There's already an active cycle. Use `/suggestions finish` before starting a new one.",
                ephemeral=True,
            )
        await interaction.response.defer(ephemeral=True)
        # remember the setup so the weekly auto-start can reuse it
        self.exe(
            "INSERT OR REPLACE INTO settings(guild_id,channel_id,forum_id,vote_min,rel_min,last_auto_slot) VALUES(?,?,?,?,?,?)",
            (interaction.guild_id, channel.id, forum.id, voting_min, release_min, last_slot(int(time.time()))),
        )
        res = await self.begin_cycle(interaction.guild, channel, forum, voting_min, release_min)
        cid, n, dups, rep = res
        report = self.format_report(rep)
        if cid is None:
            return await interaction.followup.send(
                f"No eligible posts in {forum.mention}. Nothing was started.\n\n{report}", ephemeral=True
            )
        await interaction.followup.send(
            f"Cycle #{cid} started in {channel.mention} with **{n}** post{'s' if n != 1 else ''} on the ballot.\n\n{report}",
            ephemeral=True,
        )

    @reactions.command(name="close_voting", description="End voting now and announce the results")
    async def close_voting(self, interaction: discord.Interaction):
        c = self.active_cycle(interaction.guild_id)
        if not c or c["phase"] != "voting":
            return await interaction.response.send_message("There's no voting phase running.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        await self.go_release(c["id"])
        await interaction.followup.send("Voting closed and the results are posted.", ephemeral=True)

    @reactions.command(name="finish", description="End the current cycle so a new one can be started")
    async def finish(self, interaction: discord.Interaction):
        c = self.active_cycle(interaction.guild_id)
        if not c:
            return await interaction.response.send_message("There's no active cycle.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        if c["phase"] == "voting":
            # aborting mid-vote: nothing wins and the forum stays untouched; the posts are free again
            self.exe("DELETE FROM votes WHERE cycle_id=?", (c["id"],))
            self.exe("DELETE FROM submissions WHERE cycle_id=?", (c["id"],))
        await self.go_finish(c["id"])
        await interaction.followup.send("Cycle finished.", ephemeral=True)

    @reactions.command(name="reset", description="Wipe all votes and rebuild the ballot from the forum")
    async def reset(self, interaction: discord.Interaction):
        c = self.active_cycle(interaction.guild_id)
        if not c:
            return await interaction.response.send_message(
                "There's no active cycle to reset. Use `/suggestions start`.", ephemeral=True
            )
        if c["phase"] != "voting":
            return await interaction.response.send_message(
                "The results were already applied to the forum. Use `/suggestions finish` and then `/suggestions start`.",
                ephemeral=True,
            )
        voters = self.one("SELECT COUNT(DISTINCT user_id) AS n FROM votes WHERE cycle_id=?", (c["id"],))["n"]
        await interaction.response.send_message(
            f"⚠️ This deletes every vote ({voters} voter{'s' if voters != 1 else ''}), rebuilds the ballot from the "
            f"forum's last {WINDOW_DAYS} days and restarts voting with a fresh {c['vote_min']}-minute timer. Continue?",
            view=ConfirmResetView(self, c["id"]),
            ephemeral=True,
        )

    @reactions.command(
        name="resend",
        description="Repost the panel messages fresh (e.g. after fixing channel perms), without touching the cycle",
    )
    async def resend(self, interaction: discord.Interaction):
        c = self.active_cycle(interaction.guild_id)
        if not c:
            return await interaction.response.send_message("There's no active cycle.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        ch = await self.get_channel(c)
        if ch is None:
            return await interaction.followup.send("I can't find the panel channel anymore.", ephemeral=True)
        ids = json.loads(c["panel_ids"]) if c["panel_ids"] else ([c["panel_message_id"]] if c["panel_message_id"] else [])
        for mid in ids:
            try:
                await ch.get_partial_message(mid).delete()
            except discord.HTTPException:
                pass
            self._sig.pop(mid, None)
        # clear the stored ids so refresh_panel posts brand new messages instead of editing old ones
        self.exe("UPDATE cycles SET panel_ids=NULL, panel_message_id=NULL WHERE id=?", (c["id"],))
        await self.refresh_panel(c["id"])
        await interaction.followup.send(
            "Panel messages reposted. The cycle, timers and votes are unchanged.", ephemeral=True
        )

    @reactions.command(name="preview", description="Show which forum posts would make it onto a ballot right now (changes nothing)")
    @app_commands.describe(forum="Forum channel (defaults to the one from the last /suggestions start)")
    async def preview(self, interaction: discord.Interaction, forum: Optional[discord.ForumChannel] = None):
        if forum is None:
            st = self.one("SELECT forum_id FROM settings WHERE guild_id=?", (interaction.guild_id,))
            forum = interaction.guild.get_channel(st["forum_id"]) if st else None
            if forum is None:
                return await interaction.response.send_message("Pick a forum channel to preview.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        c = self.active_cycle(interaction.guild_id)
        entries, rep = await self.snapshot(interaction.guild, forum, exclude_cycle=c["id"] if c else 0)
        n = sum(1 for e in entries if e["status"] == "active")
        await interaction.followup.send(
            f"A ballot built right now would contain **{n}** post{'s' if n != 1 else ''}.\n\n{self.format_report(rep)}",
            ephemeral=True,
        )

    @reactions.command(name="status", description="Show the state of the current cycle")
    async def status(self, interaction: discord.Interaction):
        c = self.active_cycle(interaction.guild_id)
        st = self.one("SELECT * FROM settings WHERE guild_id=?", (interaction.guild_id,))
        nxt = ""
        if AUTO_START and st:
            ts = last_slot(int(time.time())) + 7 * 86400
            nxt = f"\nNext automatic start: <t:{ts}:f> (<t:{ts}:R>)"
        if not c:
            return await interaction.response.send_message(f"There's no active cycle.{nxt}", ephemeral=True)
        ballot = self.one("SELECT COUNT(*) AS n FROM submissions WHERE cycle_id=? AND status='active'", (c["id"],))["n"]
        voters = self.one("SELECT COUNT(DISTINCT user_id) AS n FROM votes WHERE cycle_id=?", (c["id"],))["n"]
        end = c["vote_end"] if c["phase"] == "voting" else c["rel_end"]
        phase = "Voting" if c["phase"] == "voting" else "Release"
        ranking_status = "active" if c["phase"] == "voting" else "winner"
        leaders = self.ranking(c["id"], ranking_status)[:TOP_N]
        standings = "\n".join(
            f"**{i}.** {trunc(row['title'] or row['thread_name'], 70)} — "
            f"**{row['votes']}** vote{'s' if row['votes'] != 1 else ''}"
            for i, row in enumerate(leaders, 1)
        )
        if not standings:
            standings = "No votes have been cast yet."
        await interaction.response.send_message(
            f"**Cycle #{c['id']}** — {phase}\n"
            f"Phase ends: <t:{end}:f> (<t:{end}:R>)\n"
            f"On the ballot: {ballot} • Voters: {voters}\n"
            f"**{'Current leaders' if c['phase'] == 'voting' else 'Winners'} (top {TOP_N}):**\n{standings}{nxt}",
            ephemeral=True,
        )

    @reactions.command(name="remove", description="Take a post off the ballot (the forum post itself is left alone)")
    @app_commands.describe(suggestion="Start typing to search the current ballot")
    async def remove(self, interaction: discord.Interaction, suggestion: int):
        s = self.one(
            """SELECT s.* FROM submissions s JOIN cycles c ON c.id=s.cycle_id
               WHERE s.id=? AND c.guild_id=? AND s.status='active'""",
            (suggestion, interaction.guild_id),
        )
        if not s:
            return await interaction.response.send_message("I can't find that suggestion on the ballot.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        self.exe("UPDATE submissions SET status='removed' WHERE id=?", (suggestion,))
        self.exe("DELETE FROM votes WHERE submission_id=?", (suggestion,))
        await self.refresh_panel(s["cycle_id"])
        await interaction.followup.send(f"Removed **{trunc(s['title'] or s['url'], 100)}** from the ballot.", ephemeral=True)

    @remove.autocomplete("suggestion")
    async def remove_autocomplete(self, interaction: discord.Interaction, current: str):
        c = self.active_cycle(interaction.guild_id)
        if not c:
            return []
        rows = self.q(
            "SELECT id,title,url FROM submissions WHERE cycle_id=? AND status='active' ORDER BY id", (c["id"],)
        )
        cur = current.lower()
        out = []
        for r in rows:
            label = trunc(r["title"] or r["url"], 90)
            if cur in label.lower():
                out.append(app_commands.Choice(name=label, value=r["id"]))
        return out[:25]


async def setup(bot: commands.Bot):
    await bot.add_cog(ReakcjeCog(bot))
    print("[Suggestie] Cog loaded successfully")