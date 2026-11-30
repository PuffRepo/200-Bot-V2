"""Discord controls for the built-in Lounge queue; ratings stay in /table."""

import asyncio
from io import BytesIO
import json
import time

import discord

from v2.lab_store import LabError


FORMAT_NAMES = {1: 'FFA', 2: '2v2', 3: '3v3', 4: '4v4'}
ROOM_SIZE = 12


def _safe(text):
    return discord.utils.escape_mentions(discord.utils.escape_markdown(text))


def _lineup(state):
    players = state['players']
    status = {'closed': ' · closed', 'playing': ' · racing'}.get(state['state'], '')
    lines = [f"Mogi #{state['id']} · {min(len(players), ROOM_SIZE)}/{ROOM_SIZE} starters{status}"]
    for position, player in enumerate(players, 1):
        if position == ROOM_SIZE + 1:
            lines.append('**Standby, in join order**')
        rating = player['mmr']
        lines.append(f"{position}. {_safe(player['name'])} — {rating if rating is not None else 'Unplaced'}")
    if state['state'] == 'full' and state.get('vote_deadline'):
        lines.append(f"Format vote ends <t:{state['vote_deadline']}:R>.")
    return '\n'.join(lines)


def _teams(state, submission_channel_id, table_command='table'):
    players = {row['user_id']: row for row in state['players']}
    size = state['team_size']
    lines = [f"**Mogi #{state['id']} · {FORMAT_NAMES[size]}**"]
    scores = []
    for index, team in enumerate(state['teams'], 1):
        names = [players[uid]['name'] for uid in team]
        if size == 1:
            lines.append(f"{index}. {_safe(names[0])}")
        else:
            lines.append(f"Team {index}: "+' / '.join(_safe(name) for name in names))
        scores.extend((name, 0) for name in names)
    if state['state'] == 'playing':
        lines.append('This room is still racing. Use the saved roster to report its results.')
    elif state['state'] == 'closed':
        lines.append('This mogi is closed. Use the saved roster to report its results.')
    else:
        lines.append('Choose a host from the starters. Host, share your room details in this channel.')
    # Use JSON to preserve exact registered names, including whitespace and quotes.
    # Escape every backtick in the JSON text to keep arbitrary names in the code block.
    template = json.dumps(scores, ensure_ascii=False, separators=(',', ':'))
    lines.append(f'Reporter: run `/{table_command}` in <#{submission_channel_id}> with '
                 f'`format_size:{size}`. Replace the zeros with race totals (984 combined); keep the team order.')
    body = '\n'.join(lines)
    inline = body+'\n```json\n'+template.replace('`', '\\u0060')+'\n```'
    # Count UTF-16 units conservatively for Discord's 2,000 character limit.
    if len(inline.encode('utf-16-le')) <= 4000:
        return inline, {}
    return body+' The score template is attached.', {
        'file': discord.File(BytesIO(template.encode('utf-8')), filename=f"mogi-{state['id']}-scores.json")
    }



def _user_mentions(ids):
    return (' '.join(f'<@{uid}>' for uid in ids),
            discord.AllowedMentions(everyone=False, roles=False, users=[discord.Object(id=uid) for uid in ids],
                                    replied_user=False))


def _player_mentions(players):
    return _user_mentions([row['user_id'] for row in players[:ROOM_SIZE]])


class VoteButtons(discord.ui.View):
    def __init__(self, queues, guild_id, state, restricted):
        super().__init__(timeout=max(1, state['vote_deadline']-time.time()))
        queue_id, round_id, channel_id = state['id'], state['vote_round'], state['channel_id']

        def vote_callback(size):
            async def on_vote(interaction):
                if (interaction.guild_id != guild_id or interaction.channel_id != channel_id
                        or restricted(interaction.user)):
                    return await interaction.response.send_message(
                        'Use the Lounge queue with unrestricted access.', ephemeral=True)
                await interaction.response.defer(ephemeral=True)
                try:
                    await asyncio.to_thread(queues.vote, channel_id, interaction.user.id, size,
                                            queue_id=queue_id, vote_round=round_id)
                except LabError as error:
                    return await interaction.followup.send(str(error), ephemeral=True)
                await interaction.followup.send(f'Vote recorded: {FORMAT_NAMES[size]}.', ephemeral=True)
            return on_vote

        for size, label in FORMAT_NAMES.items():
            button = discord.ui.Button(label=label, style=discord.ButtonStyle.primary,
                                       custom_id=f'mogi-vote:{queue_id}:{round_id}:{size}')
            button.callback = vote_callback(size)
            self.add_item(button)


async def publish_mogi_update(bot, guild_id, routes, queues, state, kind, restricted=lambda _:False,
                              table_command='table'):
    """Deliver a worker-claimed update; the worker records the returned message ID."""
    channel_id = state['channel_id']
    route = routes.get(channel_id)
    if not route:
        raise LabError('Mogi queue destination is no longer configured.')
    channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
    if not isinstance(channel, discord.TextChannel) or channel.guild.id != guild_id:
        raise LabError('Mogi queue destination must be a text channel in the configured Lounge guild.')
    if kind == 'warning':
        targets = await asyncio.to_thread(queues.warning_targets, state)
        if not targets:
            return None
        users, mentions = _user_mentions(targets)
        mogi = 'v2mogi' if table_command == 'v2table' else 'mogi'
        message = await channel.send(
            f"{users} — still waiting for mogi #{state['id']}? "
            f"Use `/{mogi} touch` within five minutes to keep your spot.",
            allowed_mentions=mentions,
        )
        return message.id
    if kind == 'closed':
        what = 'racing room' if state['was_playing'] else 'queue'
        message = await channel.send(
            f"Mogi #{state['id']} {what} closed automatically after two hours. "
            'Reporters can still submit the result normally.',
            allowed_mentions=discord.AllowedMentions.none(),
        )
        return message.id
    if kind not in ('full','teams'):
        raise ValueError('Unknown mogi update kind')
    latest = await asyncio.to_thread(queues.lineup, channel_id)
    revision = 'vote_round' if kind == 'full' else 'team_revision'
    if (latest['id'] != state['id'] or latest['state'] != 'full'
            or latest[revision] != state[revision]
            or (kind == 'full' and (not latest['vote_deadline'] or latest['vote_deadline'] <= time.time()))):
        return None  # The room changed before delivery; the worker will pick up any newer update.
    state = latest
    if kind == 'full':
        if state['vote_deadline'] is None:
            raise LabError('Mogi vote deadline is missing.')
        names, mentions = _player_mentions(state['players'])
        vote_command = 'v2mogi' if table_command == 'v2table' else 'mogi'
        text = (f"**Mogi #{state['id']} is full.** {names}\n"
                f"Vote for a format before <t:{state['vote_deadline']}:t>. "
                f"Only the 12 starters can vote. Use the buttons or `/{vote_command} vote`.")
        options = {}
        if state['vote_deadline'] > time.time():
            options['view'] = VoteButtons(queues, guild_id, state, restricted)
        message = await channel.send(text, allowed_mentions=mentions, **options)
    else:
        text, options = _teams(state, route['submission_channel_id'], table_command)
        message = await channel.send(text, allowed_mentions=discord.AllowedMentions.none(), **options)
    return message.id


def register_mogi(bot, queues, guild_id, routes, restricted, can_manage, *, name='mogi'):
    """Register a guild-scoped command group plus familiar queue shortcuts."""
    group = discord.SlashCommandGroup(name, 'Organize Lounge mogis', guild_ids=[guild_id])
    table_command = 'v2table' if name == 'v2mogi' else 'table'

    async def authorize(ctx, manage=False):
        if ctx.guild_id != guild_id or ctx.channel_id not in routes:
            await ctx.respond('Use this in a configured Lounge queue channel.', ephemeral=True)
            return False
        if restricted(ctx.author):
            await ctx.respond('Your Lounge access is restricted.', ephemeral=True)
            return False
        if manage and not can_manage(ctx):
            await ctx.respond('Reporter or staff permission required.', ephemeral=True)
            return False
        return True

    async def execute(ctx, call, *args, manage=False, public=False):
        if not await authorize(ctx, manage):
            return None
        await ctx.defer(ephemeral=not public)
        try:
            return await asyncio.to_thread(call, ctx.channel_id, *args)
        except LabError as error:
            await ctx.followup.send(str(error), ephemeral=True)
            return None

    async def send(ctx, text, *, public=False, mentions=None, **options):
        await ctx.followup.send(text, ephemeral=not public,
                                allowed_mentions=mentions or discord.AllowedMentions.none(), **options)

    async def start(ctx, format_size):
        state = await execute(ctx, queues.start, ctx.author.id, format_size, public=True)
        if state is not None:
            await send(ctx, f"**Mogi #{state['id']} started.** Join with `/{name} join` or leave "
                            f"with `/{name} drop`. Use `/{name} touch` if you’re still waiting after a while. "
                            "The format vote opens at 12 starters.", public=True)

    async def join(ctx):
        state = await execute(ctx, queues.join, ctx.author.id)
        if state is not None:
            players = state['players']
            position = next((i for i, player in enumerate(players, 1) if player['user_id'] == ctx.author.id), 0)
            if position == 0:
                return await send(ctx, _lineup(state))
            if position <= ROOM_SIZE:
                text = f"You're in mogi #{state['id']}: {min(len(players), ROOM_SIZE)}/{ROOM_SIZE} starters."
                if state.get('full_now'):
                    text += ' The format vote is opening.'
            else:
                text = f"You're standby #{position-ROOM_SIZE} for mogi #{state['id']}."
            await send(ctx, text)

    async def drop(ctx):
        state = await execute(ctx, queues.drop, ctx.author.id, public=True)
        if state is not None:
            await send(ctx, f"Dropped from mogi #{state['id']}. "+_queue_change(state), public=True)

    def _queue_change(state):
        starters = min(len(state['players']), ROOM_SIZE)
        standby = max(0, len(state['players'])-ROOM_SIZE)
        tail = (f' ({standby} standby)' if standby else '')
        note = f"{starters}/{ROOM_SIZE} starters{tail}."
        if state.get('promoted'):
            note += f" <@{state['promoted']}> moved up from standby."
        if state.get('reopened'):
            note += ' Queue reopened; a new format vote will start when it is full.'
        elif state.get('full_now'):
            note += ' A new vote is opening for the changed lineup.'
        elif state.get('teams_changed'):
            note += ' Teams updated; check the new lineup before racing.'
        return note

    async def lineup(ctx):
        state = await execute(ctx, queues.lineup)
        if state is not None:
            await send(ctx, _lineup(state))

    @group.command(name='start', description='Open a queue in this channel')
    async def start_command(ctx: discord.ApplicationContext,
                            format_size: discord.Option(int, 'Fallback format: 1=FFA, 2=2v2, 3=3v3, 4=4v4', choices=[1,2,3,4])=2):
        await start(ctx, format_size)

    @group.command(name='join', description='Join the active queue or its standby list')
    async def join_command(ctx: discord.ApplicationContext):
        await join(ctx)

    @group.command(name='drop', description='Leave the active mogi queue')
    async def drop_command(ctx: discord.ApplicationContext):
        await drop(ctx)

    @group.command(name='dropall', description='Leave your active queue across the enabled tiers')
    async def drop_all_command(ctx: discord.ApplicationContext):
        if not await authorize(ctx):
            return
        await ctx.defer(ephemeral=True)
        try:
            await asyncio.to_thread(queues.drop_all,tuple(routes),ctx.author.id)
        except LabError as error:
            return await send(ctx,str(error))
        await send(ctx,'You left your active mogi queue.')

    @group.command(name='touch', description='Check in to keep your waiting spot')
    async def touch_command(ctx: discord.ApplicationContext):
        state = await execute(ctx, queues.touch, ctx.author.id)
        if state is not None:
            await send(ctx, f"Checked in for mogi #{state['id']}. Your place in line is unchanged.")

    @group.command(name='lineup', description='Show starters, standby players and current MMR')
    async def lineup_command(ctx: discord.ApplicationContext):
        await lineup(ctx)

    @group.command(name='remove', description='Remove a player from this mogi queue')
    async def remove_command(ctx: discord.ApplicationContext, member: discord.Member):
        state = await execute(ctx, queues.remove, member.id, manage=True, public=True)
        if state is not None:
            await send(ctx, f"Removed <@{member.id}> from mogi #{state['id']}. "+_queue_change(state), public=True)

    @group.command(name='notify', description='Ping up to 12 queued starters (Reporter or staff)')
    async def notify_command(ctx: discord.ApplicationContext,
                             message: discord.Option(str, 'Optional message to starters', max_length=400)=''):
        state = await execute(ctx, queues.notify, manage=True, public=True)
        if state is not None:
            names, mentions = _player_mentions(state['players'])
            note = ': '+_safe(message) if message.strip() else ''
            await send(ctx, f"Mogi #{state['id']} · {names}{note}", public=True, mentions=mentions)

    @group.command(name='end', description='Close this queue')
    async def end_command(ctx: discord.ApplicationContext):
        if not await authorize(ctx):
            return
        await ctx.defer()
        try:
            state = await asyncio.to_thread(queues.end, ctx.channel_id, ctx.author.id, privileged=can_manage(ctx))
        except LabError as error:
            return await send(ctx, str(error))
        await send(ctx, f"Closed mogi #{state['id']}. Any results still use the normal Reporter submission.", public=True)

    @group.command(name='esn', description='Open the next queue after race eight (Reporter or staff)')
    async def esn_command(ctx: discord.ApplicationContext,
                          mogi_id: discord.Option(int, 'Current racing mogi number', min_value=1),
                          race_eight_complete: discord.Option(bool, 'Confirm that at least eight races are complete')):
        if not await authorize(ctx, manage=True):
            return
        if race_eight_complete is not True:
            return await ctx.respond('After race eight, ask a Reporter or staff member who is not racing in this room '
                                     'to open the next queue.', ephemeral=True)
        await ctx.defer(ephemeral=True)
        try:
            state = await asyncio.to_thread(queues.esn, ctx.channel_id, ctx.author.id, mogi_id)
        except LabError as error:
            return await send(ctx, str(error))
        join_hint = '/can' if name == 'mogi' else f'/{name} join'
        previous_id = state['previous_id']
        summary = (f"**Mogi #{state['id']} is open.** Players not racing can use `{join_hint}` to queue.\n"
                   f'Mogi #{previous_id} is still racing. Its roster is saved in `/{name} room mogi_id:{previous_id}`. '
                   'Its starters cannot join another queue until a Reporter or staff member runs '
                   f'`/{name} finish mogi_id:{previous_id}`.')
        try:
            await ctx.channel.send(summary, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException:
            return await send(ctx, f"Mogi #{state['id']} is open, but I could not post the announcement.")
        await send(ctx, f"Opened mogi #{state['id']}. Mogi #{previous_id} remains active.")

    @group.command(name='room', description='Show a saved racing lineup and its Reporter score template')
    async def room_command(ctx: discord.ApplicationContext,
                           mogi_id: discord.Option(int, 'Mogi number from the team draw', min_value=1)):
        state = await execute(ctx, queues.room, mogi_id)
        if state is not None:
            body, options = _teams(state, routes[ctx.channel_id]['submission_channel_id'], table_command)
            await send(ctx, body, **options)

    @group.command(name='finish', description='Release the racers of a completed room (Reporter or staff)')
    async def finish_command(ctx: discord.ApplicationContext,
                             mogi_id: discord.Option(int, 'Finished racing mogi number', min_value=1)):
        state = await execute(ctx, queues.finish, mogi_id, ctx.author.id, manage=True, public=True)
        if state is not None:
            await send(ctx, f"Mogi #{state['id']} finished. Its racers can queue again. "
                            'Reporters can still submit the result normally.', public=True)

    @group.command(name='recruit', description='Ping the tier’s configured role to fill the open queue')
    async def recruit_command(ctx: discord.ApplicationContext):
        if not await authorize(ctx, manage=True):
            return
        route = routes[ctx.channel_id]
        role_id = route.get('recruitment_role_id')
        if not role_id:
            return await ctx.respond('Recruitment pings are disabled for this tier.', ephemeral=True)
        role = ctx.guild.get_role(role_id)
        if role is None or role.id == ctx.guild_id:
            return await ctx.respond('The configured recruitment role is invalid. Ask staff to update the tier settings.',
                                     ephemeral=True)
        if not role.mentionable and not ctx.channel.permissions_for(ctx.guild.me).mention_everyone:
            return await ctx.respond('I cannot ping the configured recruitment role in this channel.', ephemeral=True)
        await ctx.defer(ephemeral=True)
        try:
            state = await asyncio.to_thread(queues.recruit, ctx.channel_id, route['tier'])
        except LabError as error:
            return await send(ctx, str(error))
        needed = state['needed']
        noun = 'player' if needed == 1 else 'players'
        join_hint = '/can' if name == 'mogi' else f'/{name} join'
        mentions = discord.AllowedMentions(everyone=False, users=False, roles=[role], replied_user=False)
        try:
            await ctx.channel.send(f"<@&{role.id}> Mogi #{state['id']} needs **{needed} more {noun}**. "
                                   f"Use `{join_hint}` to join.", allowed_mentions=mentions)
        except discord.HTTPException:
            return await send(ctx, 'I could not post the recruitment ping. The tier cooldown still applies.')
        await send(ctx, f"Recruitment ping posted for mogi #{state['id']}.")

    def visible_channels(ctx):
        return [channel_id for channel_id in routes
                if (channel:=ctx.guild.get_channel(channel_id)) is not None
                and channel.permissions_for(ctx.author).view_channel]

    async def active_list(ctx, *, with_rosters=False):
        if not await authorize(ctx):
            return
        await ctx.defer(ephemeral=True)
        destinations = visible_channels(ctx)
        states = await asyncio.to_thread(queues.active, destinations)
        if not states:
            return await send(ctx, 'There are no active queues you can view.')
        if with_rosters:
            for row in states:
                await send(ctx, f"<#{row['channel_id']}>\n"+_lineup(row))
        else:
            lines = [f"<#{row['channel_id']}>: {min(len(row['players']), ROOM_SIZE)}/{ROOM_SIZE}"
                     f"{' · full' if row['state']=='full' else ''}" for row in states]
            await send(ctx, '\n'.join(lines))

    @group.command(name='list', description='Summarize active queues in Lounge channels you can view')
    async def list_command(ctx: discord.ApplicationContext):
        await active_list(ctx)

    @group.command(name='lineups', description='Show active rosters in Lounge channels you can view')
    async def lineups_command(ctx: discord.ApplicationContext):
        await active_list(ctx, with_rosters=True)

    @group.command(name='votes', description='Show the current format vote tally')
    async def votes_command(ctx: discord.ApplicationContext):
        state = await execute(ctx, queues.lineup)
        if state is None:
            return
        if state['state']!='full' or (state['vote_deadline'] is None and state['team_size'] is None):
            return await send(ctx, 'There is no format vote for this lineup yet.')
        if state['team_size'] is not None:
            return await send(ctx, f"Voting ended for mogi #{state['id']}. Final format: {FORMAT_NAMES[state['team_size']]}.")
        counts = state['vote_counts']
        tally = '\n'.join(f"{label}: {counts[size]}" for size,label in FORMAT_NAMES.items())
        await send(ctx,f"**Mogi #{state['id']} format vote**\n{tally}\nVote closes <t:{state['vote_deadline']}:R>.")

    @group.command(name='vote', description='Vote for the format once 12 starters are queued')
    async def vote_command(ctx: discord.ApplicationContext,
                           format_size: discord.Option(int, '1=FFA, 2=2v2, 3=3v3, 4=4v4', choices=[1,2,3,4])):
        state = await execute(ctx, queues.vote, ctx.author.id, format_size)
        if state is not None:
            await send(ctx, f'Vote recorded: {FORMAT_NAMES[format_size]}.')

    @group.command(name='teams', description='Show finalized teams and the Reporter score template')
    async def teams_command(ctx: discord.ApplicationContext):
        state = await execute(ctx, queues.teams)
        if state is not None:
            if not state.get('teams'):
                return await send(ctx, 'Teams will appear once the format vote closes.')
            text, options = _teams(state, routes[ctx.channel_id]['submission_channel_id'], table_command)
            await send(ctx, text, **options)

    bot.add_application_command(group)
    commands = [group]
    if name == 'mogi':
        aliases = (
            (('start',), start_command),
            (('can','c'), join_command),
            (('drop','d'), drop_command),
            (('dropall','da'), drop_all_command),
            (('list','l','s','lu','lineup','mmrlu','lrlu'), lineup_command),
            (('mogilist','ml'), list_command),
            (('mogilistlineup','mllu'), lineups_command),
            (('votes',), votes_command),
            (('teams',), teams_command),
            (('end',), end_command),
            (('esn',), esn_command),
            (('p','next'), recruit_command),
            (('notify',), notify_command),
            (('remove','r'), remove_command),
        )
        for names, source in aliases:
            for alias in names:
                commands.append(bot.slash_command(name=alias, description=source.description,
                                                  guild_ids=[guild_id])(source.callback))
    return commands
