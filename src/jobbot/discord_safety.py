"""Shared Discord authorization, bounded safe text and URL rendering."""
from urllib.parse import urlsplit
import discord


def safe_text(value, limit=1000):
    text = str(value or '').replace('\x00', '')
    return discord.utils.escape_markdown(discord.utils.escape_mentions(text))[:limit]


def safe_url(value):
    if not isinstance(value, str) or len(value) > 2000 or any(c.isspace() or ord(c) < 32 or c in '<>\"' for c in value):
        return None
    try:
        parts = urlsplit(value)
        if parts.scheme not in {'https','http'} or not parts.hostname or parts.username or parts.password:
            return None
        _ = parts.port
    except ValueError:
        return None
    return value


def guild_allowed(interaction, settings):
    return settings.discord_guild_id is not None and interaction.guild_id == settings.discord_guild_id


def admin_allowed(interaction, settings):
    if not guild_allowed(interaction, settings):
        return False
    user = interaction.user
    if settings.discord_admin_user_ids:
        return user.id in settings.discord_admin_user_ids
    guild = interaction.guild
    return guild is not None and (user.id == getattr(guild, 'owner_id', None) or
        getattr(getattr(user, 'guild_permissions', None), 'administrator', False) is True)


async def respond(interaction, text='', **kwargs):
    kwargs.update(ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
    sender = interaction.followup.send if interaction.response.is_done() else interaction.response.send_message
    await sender(content=safe_text(text,1900), **kwargs)


async def authorize(interaction, settings, *, admin=False):
    valid = admin_allowed(interaction, settings) if admin else guild_allowed(interaction,settings)
    if admin and settings.discord_control_channel_id:
        valid = valid and interaction.channel_id == settings.discord_control_channel_id
    if not valid:
        await respond(interaction, 'Access denied: use the configured guild and authorized administrator/control channel.')
    return valid
