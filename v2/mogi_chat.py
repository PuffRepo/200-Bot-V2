"""Relay only approved phrases for chat-restricted Mogi participants."""
import asyncio
from collections import OrderedDict
import math
import re
import sqlite3
import time

import discord

from v2.lab_store import LabError
from v2.track_codes import TRACK_CODES


PHRASE_COOLDOWN_SECONDS = 10
PHRASE_LENGTH = 40


def approved_phrases(setting=None):
    if setting is None:
        entries = ('nice', *TRACK_CODES)
    else:
        entries = tuple(part.strip() for part in setting.split(','))
    if (not 1 <= len(entries) <= 256 or any(
        re.fullmatch(r'[a-zA-Z0-9]+(?: [a-zA-Z0-9]+)*', entry) is None
        or len(entry) > PHRASE_LENGTH for entry in entries
    )):
        raise LabError('Expected comma-separated approved phrases of 1–40 ASCII letters, numbers and spaces.')
    phrases = {entry.lower(): entry for entry in entries}
    if len(phrases) != len(entries):
        raise LabError('Approved phrases must be unique, ignoring capitalization.')
    return phrases


def register_mogi_chat(bot, queues, guild_id, routes, is_loungeless, chat_restricted,
                       phrases, *, name='say', clock=time.monotonic):
    recent = OrderedDict()

    async def autocomplete(ctx):
        value = (ctx.value or '').strip().lower()
        if not value.isascii():
            return []
        return [phrase for key, phrase in phrases.items() if key.startswith(value)][:25]

    @bot.slash_command(name=name, description='Say an approved phrase in your mogi while chat restricted',
                       guild_ids=[guild_id])
    async def say(ctx: discord.ApplicationContext,
                  phrase: discord.Option(str, 'Choose an approved phrase or track code',
                                         autocomplete=autocomplete, max_length=PHRASE_LENGTH)):
        if ctx.guild_id != guild_id or ctx.channel_id not in routes:
            return await ctx.respond('Use this in your configured Lounge queue channel.', ephemeral=True)
        if is_loungeless(ctx.author) or not chat_restricted(ctx.author):
            return await ctx.respond('This command is for players with Restricted chat who can still play.',
                                     ephemeral=True)
        value = phrase.strip()
        approved = phrases.get(value.lower()) if value.isascii() else None
        if approved is None:
            return await ctx.respond('Choose one phrase or track code from the approved list.', ephemeral=True)
        await ctx.defer(ephemeral=True)
        uid = ctx.author.id
        try:
            player = await asyncio.to_thread(queues.active_chat_name, ctx.channel_id, uid)
        except sqlite3.Error as error:
            print(f'MOGI QUEUE: approved phrase seat check failed ({type(error).__name__}).', flush=True)
            return await ctx.followup.send('I could not check your mogi spot. Try again in a moment.', ephemeral=True)
        if player is None:
            return await ctx.followup.send('You must be queued or playing in a mogi in this channel.', ephemeral=True)
        now = clock()
        while recent and next(iter(recent.values())) <= now:
            recent.popitem(last=False)
        if uid in recent:
            wait = math.ceil(recent[uid] - now)
            return await ctx.followup.send(f'Wait {wait}s before sending another phrase.', ephemeral=True)
        recent[uid] = now + PHRASE_COOLDOWN_SECONDS
        label = discord.utils.escape_mentions(discord.utils.escape_markdown(player))
        try:
            await ctx.channel.send(f'**{label}:** {approved}', allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            return await ctx.followup.send('I could not send that phrase in this channel.', ephemeral=True)
        try:
            await asyncio.to_thread(queues.record_chat, ctx.channel_id, uid, posted_at=time.time())
        except sqlite3.Error as error:
            print(f'MOGI QUEUE: approved phrase check-in failed ({type(error).__name__}).', flush=True)
            return await ctx.followup.send('Phrase sent. Use the private check-in to keep your spot.', ephemeral=True)
        await ctx.followup.send('Phrase sent.', ephemeral=True)

    return say
