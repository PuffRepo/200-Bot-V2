"""Opt-in Discord tags for Mogi queues."""
import asyncio
from collections import defaultdict
import sqlite3

import discord

from v2.lab_store import LabError
from v2.mogi_queue import STARTERS


def register_mogi_alerts(bot, alerts, guild_id, routes, is_loungeless, *,
                         name='notifyme', cancel_name='unnotifyme', list_name='listnotifyme'):
    def valid_channel(ctx):
        return ctx.guild_id == guild_id and ctx.channel_id in routes

    @bot.slash_command(name=name, description='Get tagged when the next mogi queue starts or hits a player count',
                       guild_ids=[guild_id])
    async def notifyme(ctx: discord.ApplicationContext,
                       players: discord.Option(int, 'Optional player count; omit for the next new queue',
                                               min_value=1,max_value=STARTERS)=None):
        if not valid_channel(ctx):
            return await ctx.respond('Use this in an enabled Lounge queue channel.', ephemeral=True)
        if is_loungeless(ctx.author):
            return await ctx.respond('Mogi alerts are unavailable while you are Loungeless.', ephemeral=True)
        await ctx.defer(ephemeral=True)
        try:
            expires = await asyncio.to_thread(alerts.subscribe, ctx.channel_id, ctx.author.id, players)
        except LabError as error:
            return await ctx.followup.send(str(error), ephemeral=True)
        except sqlite3.Error:
            return await ctx.followup.send('I could not save your alert. Try again in a moment.', ephemeral=True)
        trigger = ('when the next queue opens' if players is None
                   else f'when the queue reaches **{players}** players')
        await ctx.followup.send(f'I’ll tag you here once {trigger}. This alert expires <t:{expires}:R>. '
                                f'Use `/{cancel_name}` here to cancel.', ephemeral=True)

    @bot.slash_command(name=cancel_name, description='Cancel your Mogi alert in this queue channel',
                       guild_ids=[guild_id])
    async def unnotifyme(ctx: discord.ApplicationContext):
        if not valid_channel(ctx):
            return await ctx.respond('Use this in an enabled Lounge queue channel.', ephemeral=True)
        await ctx.defer(ephemeral=True)
        try:
            removed = await asyncio.to_thread(alerts.unsubscribe, ctx.channel_id, ctx.author.id)
        except sqlite3.Error:
            return await ctx.followup.send('I could not cancel your alert. Try again in a moment.', ephemeral=True)
        text = 'Mogi alert canceled.' if removed else 'You don’t have an alert in this queue channel.'
        await ctx.followup.send(text, ephemeral=True)

    @bot.slash_command(name=list_name, description='See who signed up for Mogi alerts in this queue channel',
                       guild_ids=[guild_id])
    async def listnotifyme(ctx: discord.ApplicationContext):
        if not valid_channel(ctx):
            return await ctx.respond('Use this in an enabled Lounge queue channel.', ephemeral=True)
        if is_loungeless(ctx.author):
            return await ctx.respond('Mogi alerts are unavailable while you are Loungeless.', ephemeral=True)
        await ctx.defer(ephemeral=True)
        try:
            subscriptions = await asyncio.to_thread(alerts.subscriptions, ctx.channel_id)
        except sqlite3.Error:
            return await ctx.followup.send('I could not load the alert list. Try again in a moment.', ephemeral=True)
        if not subscriptions:
            return await ctx.followup.send('No one is subscribed to Mogi alerts in this channel.', ephemeral=True)
        page = '**Mogi alerts in this channel**'
        for subscriber in subscriptions:
            trigger = ('next queue opening' if subscriber.player_count is None
                       else f'{subscriber.player_count} players')
            line = f'\n<@{subscriber.user_id}> — {trigger}'
            if len(page)+len(line)>1900:
                await ctx.followup.send(page, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
                page = '**Mogi alerts (continued)**'
            page += line
        await ctx.followup.send(page, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    return [notifyme, unnotifyme, listnotifyme]


async def _tag_candidate(guild, channel, alerts, is_loungeless, alert):
    """Check current tier permissions, then consume before doing any public send."""
    try:
        member = await asyncio.wait_for(guild.fetch_member(alert.user_id), 10)
        if (member.bot or member.id != alert.user_id or member.guild.id != guild.id or is_loungeless(member)
                or not channel.permissions_for(member).view_channel):
            await asyncio.to_thread(alerts.finish, alert)
            return
    except (discord.Forbidden, discord.NotFound):
        await asyncio.to_thread(alerts.finish, alert)
        return
    except (discord.HTTPException, asyncio.TimeoutError):
        await asyncio.to_thread(alerts.finish, alert, retry=True)
        return
    count = await asyncio.to_thread(alerts.consume, alert)
    if count is not None:
        return alert


async def _tag_channel(bot, guild, alerts, channel_id, is_loungeless, batch, join_command):
    try:
        channel = guild.get_channel(channel_id) or await asyncio.wait_for(bot.fetch_channel(channel_id),10)
        if (not isinstance(channel, discord.TextChannel) or channel.id != channel_id
                or channel.guild.id != guild.id):
            for alert in batch:
                await asyncio.to_thread(alerts.finish, alert)
            return
    except (discord.Forbidden, discord.NotFound):
        for alert in batch:
            await asyncio.to_thread(alerts.finish, alert)
        return
    except (discord.HTTPException, asyncio.TimeoutError):
        for alert in batch:
            await asyncio.to_thread(alerts.finish, alert, retry=True)
        return
    candidates = await asyncio.gather(*(_tag_candidate(guild,channel,alerts,is_loungeless,alert) for alert in batch),
                                      return_exceptions=True)
    selected = []
    for candidate in candidates:
        if isinstance(candidate,Exception):
            print(f'MOGI ALERT: recipient check failed ({type(candidate).__name__}).',flush=True)
        elif candidate is not None:
            selected.append(candidate)
    if not selected:
        return
    starts = []
    counts = defaultdict(list)
    for alert in selected:
        mention = f'<@{alert.user_id}>'
        if alert.player_count is None:
            starts.append(mention)
        else:
            counts[alert.player_count].append(mention)
    lines = []
    if starts:
        lines.append('**A new Mogi queue is open!** '+' '.join(starts))
    for count, recipients in sorted(counts.items()):
        label = 'player' if count==1 else 'players'
        lines.append(f'**The Mogi queue reached {count} {label}.** '+' '.join(recipients))
    lines.append(f'Use `/{join_command}` to join if there’s a spot.')
    mentions = discord.AllowedMentions(everyone=False,roles=False,replied_user=False,
                                       users=[discord.Object(id=alert.user_id) for alert in selected])
    try:
        await asyncio.wait_for(channel.send('\n'.join(lines),allowed_mentions=mentions),10)
    except (discord.HTTPException, asyncio.TimeoutError):
        # A timeout may mean Discord accepted the tags; don't tag these players again.
        pass


async def deliver_mogi_alerts(bot, alerts, guild_id, routes, is_loungeless, batch, *, join_command='can'):
    guild = bot.get_guild(guild_id)
    if guild is None or guild.id != guild_id:
        return
    channels = defaultdict(list)
    for alert in batch:
        if alert.channel_id in routes:
            channels[alert.channel_id].append(alert)
    results = await asyncio.gather(*(_tag_channel(bot,guild,alerts,channel_id,is_loungeless,channel_batch,join_command)
                                     for channel_id,channel_batch in channels.items()),return_exceptions=True)
    for error in results:
        if isinstance(error,Exception):
            print(f'MOGI ALERT: delivery pending ({type(error).__name__}).',flush=True)
