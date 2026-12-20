"""Private, opt-in Discord notifications for Mogi queues."""
import asyncio
import sqlite3

import discord

from v2.lab_store import LabError
from v2.mogi_queue import STARTERS


def register_mogi_alerts(bot, alerts, guild_id, routes, is_loungeless, *,
                         name='notifyme', cancel_name='unnotifyme'):
    def valid_channel(ctx):
        return ctx.guild_id == guild_id and ctx.channel_id in routes

    @bot.slash_command(name=name, description='Get one private alert when this mogi queue reaches your player count',
                       guild_ids=[guild_id])
    async def notifyme(ctx: discord.ApplicationContext,
                       players: discord.Option(int, 'Notify me at this many players', min_value=1,
                                               max_value=STARTERS)=10):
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
        await ctx.followup.send(f'You’ll get one DM when this queue has at least **{players}** players and you’re '
                                f'free to join. This alert expires <t:{expires}:R>. Keep DMs from server members '
                                f'open, or use `/{cancel_name}` here to cancel.', ephemeral=True)

    @bot.slash_command(name=cancel_name, description='Cancel your private Mogi alert in this queue channel',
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

    return [notifyme, unnotifyme]


async def deliver_mogi_alert(bot, alerts, guild_id, routes, is_loungeless, alert, *, join_command='can'):
    """Recheck channel access and queue size immediately before sending the DM."""
    if alert.channel_id not in routes:
        return
    guild = bot.get_guild(guild_id)
    if guild is None:
        return
    try:
        channel = guild.get_channel(alert.channel_id) or await asyncio.wait_for(bot.fetch_channel(alert.channel_id), 10)
        if (not isinstance(channel, discord.TextChannel) or channel.id != alert.channel_id
                or channel.guild.id != guild_id):
            await asyncio.to_thread(alerts.finish, alert)
            return
        member = await asyncio.wait_for(guild.fetch_member(alert.user_id), 10)
        if (member.bot or member.id != alert.user_id or member.guild.id != guild_id or is_loungeless(member)
                or not channel.permissions_for(member).view_channel):
            await asyncio.to_thread(alerts.finish, alert)
            return
    except (discord.Forbidden, discord.NotFound):
        # The user left or lost access. Never fall back to a public ping.
        await asyncio.to_thread(alerts.finish, alert)
        return
    except (discord.HTTPException, asyncio.TimeoutError):
        await asyncio.to_thread(alerts.finish, alert, retry=True)
        return
    count = await asyncio.to_thread(alerts.claim, alert)
    if count is None or not await asyncio.to_thread(alerts.finish, alert):
        return
    url = f'https://discord.com/channels/{guild_id}/{channel.id}'
    hint = (f' Use `/{join_command}` there to join.' if count < STARTERS
            else ' The lineup is full; the queue may have standby spots.')
    try:
        await asyncio.wait_for(member.send(
            f'**Mogi alert:** There are {count}/{STARTERS} players in [your queue]({url}).{hint}',
            allowed_mentions=discord.AllowedMentions.none()),10)
    except (discord.HTTPException, asyncio.TimeoutError):
        # A timed-out send may already have been accepted; never send a second DM.
        pass
