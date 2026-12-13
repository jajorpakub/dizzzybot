# -*- coding: utf-8 -*-
import re
import discord
from discord.ext import commands
import config

BASE_CHANNEL_ID = config.PERSONAL_VC_BASE_CHANNEL_ID
CATEGORY_ID = config.PERSONAL_VC_CATEGORY_ID
OWNER_ROLE_ID = config.PERSONAL_VC_OWNER_ROLE_ID


class RenameRoomModal(discord.ui.Modal, title="Rename private room"):
    def __init__(self, cog: "PersonalVCCog", voice_channel):
        super().__init__()
        self.cog = cog
        self.voice_channel = voice_channel

    new_name = discord.ui.TextInput(
        label="New room name",
        placeholder="e.g. Kamil's room",
        required=True,
        max_length=50,
    )

    async def on_submit(self, interaction: discord.Interaction):
        room_data = self.cog.private_rooms.get(self.voice_channel.id)
        if not room_data:
            await interaction.response.send_message("❌ Room not found.", ephemeral=True)
            return

        owner_id = room_data.get("owner_id")
        if interaction.user.id != owner_id and not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message("❌ Only the room owner can rename this room.", ephemeral=True)
            return

        name = self.new_name.value.strip()
        if not name:
            await interaction.response.send_message("❌ Name cannot be empty.", ephemeral=True)
            return

        try:
            await self.voice_channel.edit(name=name[:50])
            await interaction.response.send_message("✅ Room renamed.", ephemeral=True)
        except discord.Forbidden:
            await interaction.response.send_message("❌ I do not have permission to rename this channel.", ephemeral=True)


class LimitModal(discord.ui.Modal, title="Set room limit"):
    def __init__(self, cog: "PersonalVCCog", voice_channel):
        super().__init__()
        self.cog = cog
        self.voice_channel = voice_channel

    limit = discord.ui.TextInput(
        label="User limit",
        placeholder="0 = unlimited",
        required=True,
        max_length=2,
    )

    async def on_submit(self, interaction: discord.Interaction):
        room_data = self.cog.private_rooms.get(self.voice_channel.id)
        if not room_data:
            await interaction.response.send_message("❌ Room not found.", ephemeral=True)
            return

        owner_id = room_data.get("owner_id")
        if interaction.user.id != owner_id and not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message("❌ Only the room owner can change the limit.", ephemeral=True)
            return

        try:
            value = int(self.limit.value)
        except ValueError:
            await interaction.response.send_message("❌ Limit must be a number.", ephemeral=True)
            return

        value = max(0, min(value, 99))

        try:
            await self.voice_channel.edit(user_limit=value)
            await interaction.response.send_message(f"✅ Room limit set to {value}.", ephemeral=True)
        except discord.Forbidden:
            await interaction.response.send_message("❌ I do not have permission to edit this channel.", ephemeral=True)


def is_room_owner(cog: "PersonalVCCog", voice_channel, user) -> bool:
    room_data = cog.private_rooms.get(voice_channel.id)
    if not room_data:
        return False
    return user.id == room_data["owner_id"] or user.guild_permissions.administrator


class InviteUserView(discord.ui.View):
    def __init__(self, cog: "PersonalVCCog", voice_channel):
        super().__init__(timeout=60)
        self.cog = cog
        self.voice_channel = voice_channel

    @discord.ui.select(cls=discord.ui.UserSelect, placeholder="Select a user to invite", min_values=1, max_values=1)
    async def select_user(self, interaction: discord.Interaction, select: discord.ui.UserSelect):
        target = select.values[0]

        if target.bot:
            await interaction.response.send_message("❌ You cannot invite a bot.", ephemeral=True)
            return

        try:
            await self.voice_channel.set_permissions(target, view_channel=True, connect=True, speak=True)
            await interaction.response.send_message(f"✅ {target.mention} has been invited to the room.", ephemeral=True)
        except discord.Forbidden:
            await interaction.response.send_message("❌ I do not have permission to update this channel.", ephemeral=True)


class KickUserView(discord.ui.View):
    def __init__(self, cog: "PersonalVCCog", voice_channel):
        super().__init__(timeout=60)
        self.cog = cog
        self.voice_channel = voice_channel

    @discord.ui.select(cls=discord.ui.UserSelect, placeholder="Select a user to remove", min_values=1, max_values=1)
    async def select_user(self, interaction: discord.Interaction, select: discord.ui.UserSelect):
        target = select.values[0]
        room_data = self.cog.private_rooms.get(self.voice_channel.id)

        if room_data and target.id == room_data["owner_id"]:
            await interaction.response.send_message("❌ You cannot remove the room owner.", ephemeral=True)
            return

        try:
            await self.voice_channel.set_permissions(target, view_channel=False, connect=False)
        except discord.Forbidden:
            await interaction.response.send_message("❌ I do not have permission to update this channel.", ephemeral=True)
            return

        member = self.voice_channel.guild.get_member(target.id)
        if member and member.voice and member.voice.channel and member.voice.channel.id == self.voice_channel.id:
            try:
                await member.move_to(None)
            except discord.Forbidden:
                pass

        await interaction.response.send_message(f"✅ {target.mention} has been removed from the room.", ephemeral=True)


class TransferOwnershipView(discord.ui.View):
    def __init__(self, cog: "PersonalVCCog", voice_channel):
        super().__init__(timeout=60)
        self.cog = cog
        self.voice_channel = voice_channel

    @discord.ui.select(cls=discord.ui.UserSelect, placeholder="Select the new owner", min_values=1, max_values=1)
    async def select_user(self, interaction: discord.Interaction, select: discord.ui.UserSelect):
        target = select.values[0]

        if target.bot:
            await interaction.response.send_message("❌ You cannot transfer ownership to a bot.", ephemeral=True)
            return

        room_data = self.cog.private_rooms.get(self.voice_channel.id)
        if not room_data:
            await interaction.response.send_message("❌ Room not found.", ephemeral=True)
            return

        try:
            await self.voice_channel.set_permissions(
                target,
                view_channel=True,
                connect=True,
                speak=True,
                stream=True,
                move_members=True,
                manage_channels=True,
                send_messages=True,
                read_message_history=True,
                manage_messages=True,
            )
        except discord.Forbidden:
            await interaction.response.send_message("❌ I do not have permission to update this channel.", ephemeral=True)
            return

        room_data["owner_id"] = target.id
        await interaction.response.send_message(f"✅ {target.mention} is now the owner of this room.", ephemeral=True)


class RoomControlView(discord.ui.View):
    def __init__(self, cog: "PersonalVCCog", voice_channel):
        super().__init__(timeout=None)
        self.cog = cog
        self.voice_channel = voice_channel

    @discord.ui.button(label="Rename", style=discord.ButtonStyle.primary, emoji="✏️", row=0)
    async def rename_room(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not is_room_owner(self.cog, self.voice_channel, interaction.user):
            await interaction.response.send_message("❌ Only the room owner can rename it.", ephemeral=True)
            return

        await interaction.response.send_modal(RenameRoomModal(self.cog, self.voice_channel))

    @discord.ui.button(label="Limit", style=discord.ButtonStyle.secondary, emoji="👥", row=0)
    async def set_limit(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not is_room_owner(self.cog, self.voice_channel, interaction.user):
            await interaction.response.send_message("❌ Only the room owner can change the limit.", ephemeral=True)
            return

        await interaction.response.send_modal(LimitModal(self.cog, self.voice_channel))

    @discord.ui.button(label="Lock", style=discord.ButtonStyle.secondary, emoji="🔒", row=0)
    async def toggle_lock(self, interaction: discord.Interaction, button: discord.ui.Button):
        room_data = self.cog.private_rooms.get(self.voice_channel.id)
        if not room_data:
            await interaction.response.send_message("❌ Room not found.", ephemeral=True)
            return

        if not is_room_owner(self.cog, self.voice_channel, interaction.user):
            await interaction.response.send_message("❌ Only the room owner can lock/unlock the room.", ephemeral=True)
            return

        currently_public = room_data.get("public", True)
        new_public_state = not currently_public

        try:
            everyone_overwrite = self.voice_channel.overwrites_for(self.voice_channel.guild.default_role)
            everyone_overwrite.view_channel = True
            everyone_overwrite.connect = new_public_state
            await self.voice_channel.set_permissions(self.voice_channel.guild.default_role, overwrite=everyone_overwrite)
        except discord.Forbidden:
            await interaction.response.send_message("❌ I do not have permission to update this channel.", ephemeral=True)
            return

        room_data["public"] = new_public_state
        button.label = "Lock" if new_public_state else "Unlock"
        button.emoji = "🔒" if new_public_state else "🔓"

        state_text = "public 🔓 (anyone can join)" if new_public_state else "private 🔒 (invite only)"
        await interaction.response.edit_message(view=self)
        await interaction.followup.send(f"✅ Room is now {state_text}.", ephemeral=True)

    @discord.ui.button(label="Invite", style=discord.ButtonStyle.success, emoji="➕", row=1)
    async def invite_user(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not is_room_owner(self.cog, self.voice_channel, interaction.user):
            await interaction.response.send_message("❌ Only the room owner can invite users.", ephemeral=True)
            return

        await interaction.response.send_message(
            "Select a user to invite:", view=InviteUserView(self.cog, self.voice_channel), ephemeral=True
        )

    @discord.ui.button(label="Kick", style=discord.ButtonStyle.secondary, emoji="👢", row=1)
    async def kick_user(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not is_room_owner(self.cog, self.voice_channel, interaction.user):
            await interaction.response.send_message("❌ Only the room owner can remove users.", ephemeral=True)
            return

        await interaction.response.send_message(
            "Select a user to remove:", view=KickUserView(self.cog, self.voice_channel), ephemeral=True
        )

    @discord.ui.button(label="Transfer", style=discord.ButtonStyle.secondary, emoji="👑", row=1)
    async def transfer_ownership(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not is_room_owner(self.cog, self.voice_channel, interaction.user):
            await interaction.response.send_message("❌ Only the room owner can transfer ownership.", ephemeral=True)
            return

        await interaction.response.send_message(
            "Select the new owner:", view=TransferOwnershipView(self.cog, self.voice_channel), ephemeral=True
        )

    @discord.ui.button(label="Close", style=discord.ButtonStyle.danger, emoji="🗑️", row=1)
    async def close_room(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not is_room_owner(self.cog, self.voice_channel, interaction.user):
            await interaction.response.send_message("❌ Only the room owner can close it.", ephemeral=True)
            return

        await interaction.response.send_message("🗑️ Closing room...", ephemeral=True)
        await self.cog.delete_private_room(self.voice_channel)


class PersonalVCCog(commands.Cog):
    """Join-to-create private voice rooms (TempVoice-style)."""

    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.private_rooms = {}

    def clean_name(self, member: discord.Member) -> str:
        base = re.sub(r"[^a-zA-Z0-9 _-]", "", member.display_name).strip()
        return (base or "User")[:30]

    async def get_or_create_category(self, guild: discord.Guild) -> discord.CategoryChannel:
        if CATEGORY_ID:
            category = guild.get_channel(CATEGORY_ID)
            if isinstance(category, discord.CategoryChannel):
                return category

        category = discord.utils.get(guild.categories, name="Private Voice Rooms")
        if category:
            return category

        return await guild.create_category_channel("Private Voice Rooms")

    async def create_private_room(self, member: discord.Member):
        if not member.guild:
            return

        if not BASE_CHANNEL_ID:
            return

        if member.voice is None or member.voice.channel is None:
            return

        if member.voice.channel.id != BASE_CHANNEL_ID:
            return

        guild = member.guild
        category = await self.get_or_create_category(guild)
        room_name = f"{self.clean_name(member)}'s room"

        voice_overwrites = {
            guild.default_role: discord.PermissionOverwrite(view_channel=True, connect=True, speak=True),
            member: discord.PermissionOverwrite(
                view_channel=True,
                connect=True,
                speak=True,
                stream=True,
                move_members=True,
                manage_channels=True,
                send_messages=True,
                read_message_history=True,
                manage_messages=True,
            ),
            guild.me: discord.PermissionOverwrite(
                view_channel=True,
                connect=True,
                speak=True,
                move_members=True,
                manage_channels=True,
                send_messages=True,
                read_message_history=True,
                manage_messages=True,
            ),
        }

        if OWNER_ROLE_ID:
            owner_role = guild.get_role(OWNER_ROLE_ID)
            if owner_role:
                voice_overwrites[owner_role] = discord.PermissionOverwrite(view_channel=True, connect=True, speak=True)

        # Single voice channel with its own built-in text chat (Discord "voice channel chat" feature).
        # No separate text channel is created.
        voice_channel = await guild.create_voice_channel(
            name=room_name,
            category=category,
            bitrate=64000,
            user_limit=5,
            overwrites=voice_overwrites,
        )

        self.private_rooms[voice_channel.id] = {
            "owner_id": member.id,
            "public": True,
        }

        embed = discord.Embed(
            title="🏠 Private room",
            description="This is your private room. Use the panel below to manage it.",
            color=discord.Color.blurple(),
        )
        embed.add_field(name="Owner", value=member.mention, inline=False)
        embed.add_field(
            name="Options",
            value="Rename • Set limit • Lock/Unlock • Invite • Kick • Transfer ownership • Close room",
            inline=False,
        )

        try:
            # Send the control panel directly to the voice channel's own chat.
            await voice_channel.send(embed=embed, view=RoomControlView(self, voice_channel))
        except Exception:
            pass

        try:
            await member.move_to(voice_channel)
        except discord.Forbidden:
            await member.send("❌ I could not move you to your private room. Check bot permissions.")

    async def delete_private_room(self, voice_channel: discord.VoiceChannel):
        room_data = self.private_rooms.get(voice_channel.id)
        if not room_data:
            return

        try:
            await voice_channel.delete()
        except Exception:
            pass

        self.private_rooms.pop(voice_channel.id, None)

    @commands.Cog.listener()
    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
        if after.channel and after.channel.id == BASE_CHANNEL_ID:
            await self.create_private_room(member)

        if before.channel and before.channel.id != BASE_CHANNEL_ID and before.channel.id in self.private_rooms:
            room = before.channel
            if len(room.members) == 0:
                await self.delete_private_room(room)

    @commands.Cog.listener()
    async def on_ready(self):
        print(f"[VoiceMaster] Ready as {self.bot.user.name}")


async def setup(bot: commands.Bot):
    await bot.add_cog(PersonalVCCog(bot))
