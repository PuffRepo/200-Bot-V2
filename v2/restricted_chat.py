"""Remove ordinary messages from Restricted members without reading their text."""
from collections import OrderedDict
import logging
import time

import discord


_LOG = logging.getLogger(__name__)
_WARNING_INTERVAL = 60.0
_MAX_WARNING_CHANNELS = 256


class RestrictedChat:
    """Process guild message metadata; application commands are unaffected."""

    def __init__(self, guild_id, role_id):
        self.guild_id = guild_id
        self.role_id = role_id
        self._warned_at = OrderedDict()

    def _warn(self, channel_id, status):
        now = time.monotonic()
        if now - self._warned_at.get(channel_id, -float('inf')) < _WARNING_INTERVAL:
            return
        self._warned_at[channel_id] = now
        self._warned_at.move_to_end(channel_id)
        if len(self._warned_at) > _MAX_WARNING_CHANNELS:
            self._warned_at.popitem(last=False)
        _LOG.warning('Restricted chat deletion failed (channel=%s status=%s).',channel_id,status)

    async def handle(self, message):
        """Return True for matched messages, including unsuccessful deletions."""
        if (message.guild is None or message.guild.id != self.guild_id
                or message.type not in (discord.MessageType.default, discord.MessageType.reply)
                or message.webhook_id is not None or message.author.bot
                or not any(role.id == self.role_id for role in getattr(message.author,'roles',()))):
            return False
        try:
            await message.delete()
        except discord.NotFound:
            pass  # Someone already removed the message.
        except discord.HTTPException as error:
            self._warn(message.channel.id,error.status)
        return True
