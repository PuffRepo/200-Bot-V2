"""Relay only approved phrases for chat-restricted Mogi participants."""
import asyncio
from collections import OrderedDict
import math
import re
import sqlite3
import time

import discord

from v2.lab_store import LabError
from v2.track_codes import TRACK_ALIASES, TRACK_CODES, TRACKS_BY_CODE


PHRASE_COOLDOWN_SECONDS = 10
PHRASE_LENGTH = 40


def _canonical_key(value):
    key = value.casefold()
    return TRACK_ALIASES.get(key, key)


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
    phrases = {}
    for entry in entries:
        key = _canonical_key(entry)
        track = TRACKS_BY_CODE.get(key)
        phrases[key] = track.code if track else entry
    if len(phrases) != len(entries):
        raise LabError('Approved phrases must be unique, ignoring capitalization and track aliases.')
    return phrases


def _words(text):
    return tuple(re.findall(r'\w+', text.casefold().replace("'", "").replace('’', '')))


def _phrase_index(phrases):
    """Index only enabled values; full names are search labels, not relay input."""
    rows = []
    for key, phrase in phrases.items():
        track = TRACKS_BY_CODE.get(key)
        keys = (key, *(alias for alias, target in TRACK_ALIASES.items() if target == key))
        name = track.name if track else phrase
        label = f'{phrase} — {name}' if track else phrase
        rows.append((keys, _words(name), discord.OptionChoice(name=label, value=phrase)))
    return rows


def _phrase_choices(query, rows):
    query = query.strip().casefold()
    if not query:
        return [row[2] for row in rows[:25]]
    words = _words(query)
    if not words:
        return []
    matches = []
    for position, (keys, names, choice) in enumerate(rows):
        if query in keys:
            rank = 0
        elif words == names:
            rank = 1
        elif any(key.startswith(query) for key in keys):
            rank = 2
        elif all(any(name.startswith(word) for name in names) for word in words):
            rank = 3
        elif all(any(word in name for name in names) for word in words):
            rank = 4
        else:
            continue
        matches.append((rank, position, choice))
    matches.sort(key=lambda match: match[:2])
    return [match[2] for match in matches[:25]]


async def _send_phrase(ctx, label, phrase, track):
    content = f'**{label}:** {phrase}'
    mentions = discord.AllowedMentions.none()
    if track is None:
        return await ctx.channel.send(content, allowed_mentions=mentions)
    bot_member = getattr(getattr(ctx, 'guild', None), 'me', None)
    permissions_for = getattr(ctx.channel, 'permissions_for', None)
    if bot_member is None or permissions_for is None or permissions_for(bot_member).embed_links:
        embed = discord.Embed(title=track.name)
        embed.set_thumbnail(url=track.icon_url)
        try:
            return await ctx.channel.send(content, embed=embed, allowed_mentions=mentions)
        except discord.Forbidden:
            # The channel permissions may have changed since we checked them.
            pass
    return await ctx.channel.send(f'{content} — {track.name}', allowed_mentions=mentions)


def register_mogi_chat(bot, queues, guild_id, routes, is_loungeless, chat_restricted,
                       phrases, *, name='say', aliases=('s',), clock=time.monotonic):
    recent = OrderedDict()
    search_index = _phrase_index(phrases)

    async def autocomplete(ctx):
        return _phrase_choices(ctx.value or '', search_index)

    async def say(ctx: discord.ApplicationContext,
                  phrase: discord.Option(str, 'Find an approved phrase or track by name or code',
                                         autocomplete=autocomplete, max_length=PHRASE_LENGTH)):
        if ctx.guild_id != guild_id or ctx.channel_id not in routes:
            return await ctx.respond('Use this in your configured Lounge queue channel.', ephemeral=True)
        if is_loungeless(ctx.author) or not chat_restricted(ctx.author):
            return await ctx.respond('This command is for players with Restricted chat who can still play.',
                                     ephemeral=True)
        value = phrase.strip()
        key = _canonical_key(value) if value.isascii() else None
        approved = phrases.get(key)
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
            await _send_phrase(ctx, label, approved, TRACKS_BY_CODE.get(key))
        except discord.HTTPException:
            return await ctx.followup.send('I could not send that phrase in this channel.', ephemeral=True)
        try:
            await asyncio.to_thread(queues.record_chat, ctx.channel_id, uid, posted_at=time.time())
        except sqlite3.Error as error:
            print(f'MOGI QUEUE: approved phrase check-in failed ({type(error).__name__}).', flush=True)
            return await ctx.followup.send('Phrase sent. Use the private check-in to keep your spot.', ephemeral=True)
        await ctx.followup.send('Phrase sent.', ephemeral=True)

    return [bot.slash_command(name=command_name, guild_ids=[guild_id],
                              description='Say an approved phrase in your mogi while chat restricted')(say)
            for command_name in (name,*aliases)]
