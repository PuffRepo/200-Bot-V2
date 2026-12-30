"""Discord controls for the built-in Lounge queue; ratings stay in /table."""

import asyncio
from contextlib import suppress
from dataclasses import dataclass
from io import BytesIO
import json
import time
from types import SimpleNamespace

import discord

from v2.lab_store import LabError
from v2.mogi_queue import DROP_DELAY_SECONDS, REJOIN_DELAY_SECONDS
from v2.mogi_room_picker import MogiRoomPicker


FORMAT_NAMES = {1: 'FFA', 2: '2v2', 3: '3v3', 4: '4v4'}
ROOM_SIZE = 12


def _safe(text):
    return discord.utils.escape_mentions(discord.utils.escape_markdown(text))


def _lineup(state):
    players = state['players']
    status = {'closed': ' · closed', 'playing': ' · racing'}.get(state['state'], '')
    lines = [f"`Mogi List` · {min(len(players), ROOM_SIZE)}/{ROOM_SIZE} players{status}"]
    hosts = set(state.get('hosts', ()))
    for position, player in enumerate(players, 1):
        if position == ROOM_SIZE + 1:
            lines.append('**Standby, in join order**')
        rating = player['mmr']
        mmr = f'{rating} MMR' if rating is not None else 'Unplaced'
        host = ' · Can Host' if player['user_id'] in hosts else ''
        lines.append(f"`{position}.` {_safe(player['name'])} — {mmr}{host}")
    if state['state'] == 'full' and state.get('vote_deadline'):
        lines.append(f"Format vote ends <t:{state['vote_deadline']}:R>.")
    return '\n'.join(lines)


def _teams(state, submission_channel_id, table_command='table'):
    players = {row['user_id']: row for row in state['players']}
    snapshot = state.get('team_mmr') or {}
    size = state['team_size']
    placement_mmr = state.get('unplaced_mmr')
    lines = [f"`Mogi Teams` · {FORMAT_NAMES[size]}"]
    seeded = []
    scores = []
    uses_placement_estimate = False
    for team in state['teams']:
        names = [players[uid]['name'] for uid in team]
        # Keep result submission in draw order; rating rounding can depend on it.
        scores.extend((name, 0) for name in names)
        ratings = [snapshot.get(uid, players[uid].get('mmr')) for uid in team]
        if size == 1:
            seed = ratings[0]
            label = f'{seed} MMR' if seed is not None else 'Unplaced'
        elif None in ratings and placement_mmr is None:
            seed = None
            label = 'Average MMR unavailable'
        else:
            uses_placement_estimate |= None in ratings
            # Equal-size teams can be ranked by the exact total without rounding ties.
            seed = sum(placement_mmr if rating is None else rating for rating in ratings)
            display_average = f'{seed / size:.2f}'.rstrip('0').rstrip('.')
            label = f'{display_average} average MMR'
        seeded.append((seed, names, label))
    # Preserve the saved order for equal seeds and leave teammate membership and order intact.
    seeded.sort(key=lambda row: (row[0] is not None, row[0] or 0), reverse=True)
    for index, (_, names, label) in enumerate(seeded, 1):
        lines.append(f"`{index}.` "+' / '.join(_safe(name) for name in names)+f' — {label}')
    if uses_placement_estimate:
        lines.append(f'Team averages count unplaced players at {placement_mmr} MMR (placement estimate).')
    if state.get('state') == 'playing':
        lines.append('This room is still racing. Use the saved roster to report its results.')
    elif state.get('state') == 'closed':
        lines.append('This mogi is closed. Use the saved roster to report its results.')
    else:
        starters = {uid for team in state['teams'] for uid in team}
        volunteers = [_safe(players[uid]['name']) for uid in state.get('hosts', ()) if uid in starters]
        if volunteers:
            label = ', '.join(volunteers[:3])
            more = f' and {len(volunteers)-3} more (see Lineup)' if len(volunteers)>3 else ''
            lines.append('Host volunteers: '+label+more+'.')
        lines.append('Choose a host from the first 12 players. Host, share the room code in this channel.')
    # Use JSON to preserve exact registered names, including whitespace and quotes.
    # Escape every backtick in the JSON text to keep arbitrary names in the code block.
    template = json.dumps(scores, ensure_ascii=False, separators=(',', ':'))
    lines.append(f'Reporter: run `/{table_command}` in <#{submission_channel_id}> with '
                 f'`format_size:{size}`. Enter race totals by name (984 combined). Keep the template order.')
    body = '\n'.join(lines)
    inline = body+'\n```json\n'+template.replace('`', '\\u0060')+'\n```'
    # Count UTF-16 units conservatively for Discord's 2,000 character limit.
    if len(inline.encode('utf-16-le')) <= 4000:
        return inline, {}
    return body+' The score template is attached.', {
        'file': discord.File(BytesIO(template.encode('utf-8')), filename="mogi-scores.json")
    }



def _user_mentions(ids):
    return (' '.join(f'<@{uid}>' for uid in ids),
            discord.AllowedMentions(everyone=False, roles=False, users=[discord.Object(id=uid) for uid in ids],
                                    replied_user=False))


def _player_mentions(players):
    return _user_mentions([row['user_id'] for row in players[:ROOM_SIZE]])


def _vote_receipt(state, size):
    return (f'Vote recorded: {FORMAT_NAMES[size]}.' if state['vote_recorded']
            else 'Your latest vote is already recorded.')


def _vote_tally(state):
    counts=state.get('vote_counts', {})
    return tuple(counts.get(size, 0) for size in FORMAT_NAMES)


class VoteButtons(discord.ui.View):
    def __init__(self, queues, guild_id, state, restricted):
        super().__init__(timeout=max(1, state['vote_deadline']-time.time()))
        queue_id, round_id, channel_id = state['id'], state['vote_round'], state['channel_id']

        def vote_callback(size):
            async def on_vote(interaction):
                eligible = (interaction.guild_id == guild_id and interaction.channel_id == channel_id
                            and not restricted(interaction.user))
                age_ms = max(0, round((time.time()-interaction.created_at.timestamp())*1000))
                ack_start = time.monotonic()
                ack_expired = False
                try:
                    if not eligible:
                        return await interaction.response.send_message(
                            'Use the Lounge queue with unrestricted access.', ephemeral=True)
                    await interaction.response.defer()
                except discord.NotFound as error:
                    if error.code != 10062:
                        raise
                    ack_expired = True
                ack_ms = round((time.monotonic()-ack_start)*1000)

                def report_unavailable(stage, code, result):
                    print(f'MOGI VOTE: {stage} unavailable ({code}); queue={queue_id} round={round_id} '
                          f'age_ms={age_ms} ack_ms={ack_ms} vote={result}', flush=True)

                if not eligible:
                    report_unavailable('ack',10062,'rejected')
                    return
                # Discord already delivered the signed-in player's click over the gateway.
                # An expired reply token need not discard it. The DB still checks the
                # deadline and exact round, and a later click or /vote takes precedence.
                try:
                    vote = await asyncio.to_thread(queues.vote, channel_id, interaction.user.id, size,
                                                   queue_id=queue_id, vote_round=round_id,
                                                   interaction_id=interaction.id)
                except LabError as error:
                    result, reply = 'rejected', str(error)
                else:
                    result = 'recorded' if vote['vote_recorded'] else 'already-current'
                    reply = _vote_receipt(vote,size)
                if ack_expired:
                    report_unavailable('ack',10062,result)
                    return
                try:
                    await interaction.followup.send(reply, ephemeral=True)
                except discord.HTTPException as error:
                    if error.code not in (10015, 10062, 50027):
                        raise
                    report_unavailable('confirmation',error.code,result)
            return on_vote

        for (size,label), count in zip(FORMAT_NAMES.items(), _vote_tally(state)):
            button = discord.ui.Button(label=f'{label} ({count})', style=discord.ButtonStyle.primary,
                                       custom_id=f'mogi-vote:{queue_id}:{round_id}:{size}')
            button.callback = vote_callback(size)
            self.add_item(button)

    def update_tally(self, tally):
        for label, button, count in zip(FORMAT_NAMES.values(), self.children, tally):
            button.label=f'{label} ({count})'


@dataclass
class _VoteDisplay:
    key: tuple[int,int,int]
    tally: tuple[int,...] | None
    view: VoteButtons | None
    missing: bool = False


async def _refresh_vote_buttons(queues, guild_id, channel, state, restricted, vote_boards):
    key=(state['id'],state['vote_round'],state['vote_message_id'])
    previous=vote_boards.get(channel.id)
    previous=previous if previous and previous.key==key else None
    if previous and (previous.missing or previous.tally==_vote_tally(state)):
        return 0  # Missing poll or no change since the last successful edit.
    try:
        latest=await asyncio.to_thread(queues.lineup,channel.id)
    except LabError:
        return None  # The queue closed before this poll could be refreshed.
    if (latest['id'],latest['vote_round'],latest.get('vote_message_id'))!=key or (
            latest['state']!='full' or not latest['vote_deadline'] or latest['vote_deadline']<=time.time()):
        return None
    tally=_vote_tally(latest)
    if previous and previous.tally==tally:
        return 0
    view=previous.view if previous and previous.view and not previous.view.is_finished() else VoteButtons(
        queues,guild_id,latest,restricted)
    view.timeout=max(1,latest['vote_deadline']-time.time())
    view.update_tally(tally)
    # After a timeout the server may have accepted the edit. Recheck even if
    # the next tally matches the one displayed before the attempted update.
    vote_boards[channel.id]=_VoteDisplay(key,None,view)
    try:
        await channel.get_partial_message(key[2]).edit(view=view)
    except discord.NotFound:
        vote_boards[channel.id]=_VoteDisplay(key,None,None,missing=True)
        return 0  # Do not repost a poll that a moderator deleted; /vote still works.
    vote_boards[channel.id]=_VoteDisplay(key,tally,view)
    return 0


async def publish_mogi_update(bot, guild_id, routes, queues, state, kind, restricted=lambda _:False,
                              table_command='table', checkin_command=None, vote_boards=None):
    """Deliver a worker-claimed update; the worker records the returned message ID."""
    channel_id = state['channel_id']
    route = routes.get(channel_id)
    if not route:
        raise LabError('Mogi queue destination is no longer configured.')
    channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
    if not isinstance(channel, discord.TextChannel) or channel.guild.id != guild_id:
        raise LabError('Mogi queue destination must be a text channel in the configured Lounge guild.')
    if kind == 'vote_tally':
        return await _refresh_vote_buttons(queues,guild_id,channel,state,restricted,
                                           vote_boards if vote_boards is not None else {})
    if kind == 'reminder':
        if not await asyncio.to_thread(queues.reminder_current,state):
            return 0
        player, mentions = _user_mentions([state['user_id']])
        checkin_command = checkin_command or ('v2mogi checkin' if table_command=='v2table' else 'checkin')
        message = await channel.send(f"{player} Post in this channel within 5 minutes to keep your spot in the mogi. "
                                     f"If chat is restricted, use `/{checkin_command}`.",
                                     allowed_mentions=mentions)
        return message.id
    if kind == 'inactive':
        player, mentions = _user_mentions([state['user_id']])
        text = f"{player} has been removed due to inactivity"
        if await asyncio.to_thread(queues.rejoined_after_inactivity,state):
            text += ' from their previous spot. They have already rejoined.'
        message = await channel.send(text, allowed_mentions=mentions)
        return message.id
    if kind == 'threshold':
        if not await asyncio.to_thread(queues.threshold_current, state):
            return 0  # A change in the lineup superseded this notice.
        needed = state['needed']
        ping = channel.permissions_for(channel.guild.me).mention_everyone
        body = f'@here +{needed}' if ping else f'+{needed} — spots open'
        mentions = discord.AllowedMentions(everyone=ping, users=False, roles=False, replied_user=False)
        message = await channel.send(body, allowed_mentions=mentions)
        return message.id
    if kind == 'closed':
        what = 'racing room' if state['was_playing'] else 'queue'
        message = await channel.send(
            f"A mogi {what} closed automatically after two hours. "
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
        vote_command = 'v2mogi vote' if table_command == 'v2table' else 'vote'
        text = (f"**The mogi is full.** {names}\n"
                f"Vote for a format before <t:{state['vote_deadline']}:t>. "
                f"Only the 12 queued players can vote. If a button fails, use `/{vote_command}`.")
        options = {}
        if state['vote_deadline'] > time.time():
            options['view'] = VoteButtons(queues, guild_id, state, restricted)
        message = await channel.send(text, allowed_mentions=mentions, **options)
        if vote_boards is not None and 'view' in options:
            key=(state['id'],state['vote_round'],message.id)
            vote_boards[channel_id]=_VoteDisplay(key,_vote_tally(state),options['view'])
    else:
        text, options = _teams(state, route['submission_channel_id'], table_command)
        message = await channel.send(text, allowed_mentions=discord.AllowedMentions.none(), **options)
    return message.id


def register_mogi(bot, queues, guild_id, routes, restricted, can_manage, *, name='mogi',
                  chat_restricted=lambda _:False):
    """Register flat guild commands in production and a namespaced group in the lab."""
    group = discord.SlashCommandGroup(name, 'Organize Lounge mogis', guild_ids=[guild_id])
    lab = name != 'mogi'
    command_prefix = f'{name} ' if lab else ''
    table_command = 'v2table' if lab else 'table'

    async def authorize(ctx, manage=False, *, requires_chat=None):
        if ctx.guild_id != guild_id or ctx.channel_id not in routes:
            await ctx.respond('Use this in a configured Lounge queue channel.', ephemeral=True)
            return False
        if restricted(ctx.author):
            await ctx.respond('Your Lounge access is restricted.', ephemeral=True)
            return False
        if manage and not can_manage(ctx):
            await ctx.respond('Reporter or staff permission required.', ephemeral=True)
            return False
        if requires_chat and chat_restricted(ctx.author):
            await ctx.respond(requires_chat, ephemeral=True)
            return False
        return True

    async def execute(ctx, call, *args, manage=False, public=False, component=False, requires_chat=None, **kwargs):
        if not await authorize(ctx, manage, requires_chat=requires_chat):
            return None
        defer_options = {'invisible':False} if component else {}
        await ctx.defer(ephemeral=not public,**defer_options)
        try:
            return await asyncio.to_thread(call, ctx.channel_id, *args, **kwargs)
        except LabError as error:
            await ctx.followup.send(str(error), ephemeral=True)
            return None

    async def send(ctx, text, *, public=False, mentions=None, **options):
        await ctx.followup.send(text, ephemeral=not public,
                                allowed_mentions=mentions or discord.AllowedMentions.none(), **options)

    async def announce(ctx, text, fallback, **options):
        try:
            await ctx.channel.send(text, allowed_mentions=discord.AllowedMentions.none(), **options)
        except discord.HTTPException:
            return await send(ctx, fallback)
        with suppress(discord.HTTPException):
            await ctx.interaction.delete_original_response()

    def queue_buttons(state):
        view = discord.ui.View(timeout=2*60*60)

        def callback(action, options):
            async def run(interaction):
                if interaction.guild_id!=guild_id or interaction.channel_id!=state['channel_id']:
                    return await interaction.response.send_message('Use these buttons in their original queue channel.',ephemeral=True)
                ctx=discord.ApplicationContext(bot,interaction)
                await action(ctx,expected_queue_id=state['id'],component=True,**options)
            return run

        for label, style, action, options in (
            ('Can',discord.ButtonStyle.success,join,{}),
            ('Can Host',discord.ButtonStyle.primary,join,{'can_host':True}),
            ('Drop',discord.ButtonStyle.danger,drop,{}),
            ('Lineup',discord.ButtonStyle.secondary,lineup,{}),
        ):
            button=discord.ui.Button(label=label,style=style)
            button.callback=callback(action,options)
            view.add_item(button)
        return view

    async def start(ctx, format_size):
        state = await execute(ctx, queues.start, ctx.author.id, format_size, public=True)
        if state is not None:
            await send(ctx, f"**Mogi started.** Use **Can** or **Can Host** to take a spot. "
                            "The format vote opens at 12 players.", public=True, view=queue_buttons(state))

    async def join(ctx, *, expected_queue_id=None, can_host=False, component=False):
        # Keep errors private, but announce a committed can in the queue channel.
        kwargs = {'expected_queue_id':expected_queue_id} if expected_queue_id is not None else {}
        if can_host:
            kwargs['can_host']=True
            kwargs['requires_chat']=('While chat is restricted, use Can and let another player host '
                                     'and share the room code.')
        state = await execute(ctx, queues.join, ctx.author.id,component=component,**kwargs)
        if state is None:
            return
        players = state['players']
        seat = next(((index, p) for index, p in enumerate(players) if p['user_id']==ctx.author.id), None)
        if seat is None:
            return await send(ctx, _lineup(state))
        index, player = seat
        player_name = _safe(player['name'])
        if state.get('host_changed'):
            standby_note = ' if moved up from standby' if index>=ROOM_SIZE else ''
            return await announce(ctx,f'{player_name} can host{standby_note}.',
                                  'You’re marked as a host volunteer, but I could not post the announcement.')
        host_note = ' as a host volunteer' if can_host else ''
        if index < ROOM_SIZE:
            count = min(len(players), ROOM_SIZE)
            unit = 'player' if count==1 else 'players'
            text = f"{player_name} has joined the mogi{host_note} -- {count} {unit}"
        else:
            standby = len(players)-ROOM_SIZE
            text = f"{player_name} has joined the standby list{host_note} -- {standby} waiting"
        drop_command = f'/{command_prefix}drop' if lab else '/d'
        if index < ROOM_SIZE and state['state']=='full':
            text += '\nThe lineup is now locked. Ask a Reporter or staff member to arrange a substitute.'
        elif index < ROOM_SIZE:
            text += f"\nYou can `{drop_command}` in {DROP_DELAY_SECONDS} seconds if the queue is still open."
        else:
            text += f"\nYou can `{drop_command}` in {DROP_DELAY_SECONDS} seconds."
        options = {'view':queue_buttons(state)} if state.get('auto_started') else {}
        await announce(ctx, text, 'You’re queued, but I could not post the announcement.', **options)

    async def drop(ctx, *, expected_queue_id=None, component=False):
        kwargs = {'expected_queue_id':expected_queue_id} if expected_queue_id is not None else {}
        state = await execute(ctx, queues.drop, ctx.author.id,component=component,**kwargs)
        if state is not None:
            player_name = _safe(state['dropped']['name'])
            count = min(len(state['players']), ROOM_SIZE)
            unit = 'player' if count==1 else 'players'
            join_command = f'/{command_prefix}can' if lab else '/c'
            text = (f"{player_name} has dropped from the mogi -- {count} {unit}\n"
                    f"You can `{join_command}` in {REJOIN_DELAY_SECONDS} seconds.")
            await announce(ctx, text,
                           f'You dropped and can rejoin in {REJOIN_DELAY_SECONDS} seconds, but I could not post the announcement.')

    def _queue_change(state):
        starters = min(len(state['players']), ROOM_SIZE)
        standby = max(0, len(state['players'])-ROOM_SIZE)
        tail = (f' ({standby} standby)' if standby else '')
        note = f"{starters}/{ROOM_SIZE} players{tail}."
        if state.get('promoted'):
            note += f" <@{state['promoted']}> moved up from standby."
        if state.get('reopened'):
            note += ' Queue reopened; a new format vote will start when it is full.'
        elif state.get('full_now'):
            note += ' A new vote is opening for the changed lineup.'
        elif state.get('teams_changed'):
            note += ' Teams updated; check the new lineup before racing.'
        return note

    async def lineup(ctx, *, expected_queue_id=None, component=False):
        kwargs = {'expected_queue_id':expected_queue_id} if expected_queue_id is not None else {}
        state = await execute(ctx, queues.lineup,component=component,**kwargs)
        if state is not None:
            text = _lineup(state)
            await announce(ctx, text, text)

    @group.command(name='start', description='Open a queue in this channel')
    async def start_command(ctx: discord.ApplicationContext,
                            format_size: discord.Option(int, 'Fallback format: 1=FFA, 2=2v2, 3=3v3, 4=4v4', choices=[1,2,3,4])=2):
        await start(ctx, format_size)

    @group.command(name='can', description='Can into the active mogi or start a queue')
    async def join_command(ctx: discord.ApplicationContext):
        await join(ctx)

    @group.command(name='canhost', description='Can and volunteer to host, or volunteer from your current spot')
    async def can_host_command(ctx: discord.ApplicationContext):
        await join(ctx,can_host=True)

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
        await send(ctx,f'You left your active mogi queue. You can rejoin in {REJOIN_DELAY_SECONDS} seconds.')

    @group.command(name='checkin', description='Keep your waiting spot while chat is restricted')
    async def checkin_command(ctx: discord.ApplicationContext):
        if not await authorize(ctx):
            return
        if not chat_restricted(ctx.author):
            return await ctx.respond('Post in the queue channel to keep your spot. Check-in is for players with restricted chat.',
                                     ephemeral=True)
        await ctx.defer(ephemeral=True)
        try:
            await asyncio.to_thread(queues.checkin,ctx.channel_id,ctx.author.id)
        except LabError as error:
            return await send(ctx,str(error))
        await send(ctx,'Checked in. Your waiting spot is unchanged.')

    @group.command(name='list', description='Show queued players, standby players and current MMR')
    async def lineup_command(ctx: discord.ApplicationContext):
        await lineup(ctx)

    @group.command(name='remove', description='Remove a player from this mogi queue')
    async def remove_command(ctx: discord.ApplicationContext, member: discord.Member):
        state = await execute(ctx, queues.remove, member.id, manage=True, public=True)
        if state is not None:
            await send(ctx, f"Removed <@{member.id}> from the mogi. "+_queue_change(state), public=True)

    @group.command(name='notify', description='Ping up to 12 queued players (Reporter or staff)')
    async def notify_command(ctx: discord.ApplicationContext,
                             message: discord.Option(str, 'Optional message to queued players', max_length=400)=''):
        requires_chat = ('Use notify without a custom message while chat is restricted.' if message.strip() else None)
        state = await execute(ctx, queues.notify, manage=True, public=True, requires_chat=requires_chat)
        if state is not None:
            names, mentions = _player_mentions(state['players'])
            note = ': '+_safe(message) if message.strip() else ''
            await send(ctx, f"Mogi players · {names}{note}", public=True, mentions=mentions)

    @group.command(name='end', description='Close this queue')
    async def end_command(ctx: discord.ApplicationContext):
        if not await authorize(ctx):
            return
        await ctx.defer()
        try:
            state = await asyncio.to_thread(queues.end, ctx.channel_id, ctx.author.id, privileged=can_manage(ctx))
        except LabError as error:
            return await send(ctx, str(error))
        await send(ctx, "Closed the mogi. Any results still use the normal Reporter submission.", public=True)

    @group.command(name='nextqueue', description='Open the next queue after race eight (Reporter or staff)')
    async def esn_command(ctx: discord.ApplicationContext,
                          race_eight_complete: discord.Option(bool, 'Confirm that at least eight races are complete')):
        if not await authorize(ctx, manage=True):
            return
        if race_eight_complete is not True:
            return await ctx.respond('After race eight, ask a Reporter or staff member who is not racing in this room '
                                     'to open the next queue.', ephemeral=True)
        await ctx.defer(ephemeral=True)
        try:
            current = await asyncio.to_thread(queues.lineup, ctx.channel_id)
            state = await asyncio.to_thread(queues.esn, ctx.channel_id, ctx.author.id, current['id'])
        except LabError as error:
            return await send(ctx, str(error))
        join_hint = f'/{command_prefix}can'
        summary = (f"**The next mogi is open.** Players not racing can use the buttons or `{join_hint}` to can.\n"
                   f'The previous room is still racing. Its roster is saved under `/{command_prefix}room`. '
                   'Its players cannot join another queue until a Reporter or staff member runs '
                   f'`/{command_prefix}finish`.')
        try:
            await ctx.channel.send(summary, allowed_mentions=discord.AllowedMentions.none(),view=queue_buttons(state))
        except discord.HTTPException:
            return await send(ctx, 'The next mogi is open, but I could not post the announcement.')
        await send(ctx, 'Opened the next mogi. The previous room remains active.')

    async def pick_room(ctx, *, finish=False):
        if not await authorize(ctx, manage=finish):
            return
        await ctx.defer(ephemeral=True)
        rooms = await asyncio.to_thread(queues.rooms, ctx.channel_id, playing_only=finish)
        if not rooms:
            return await send(ctx, 'There are no previous rooms still racing.' if finish else 'There are no saved rooms in this tier.')

        async def show_room(room_id, reply):
            room = await asyncio.to_thread(queues.room, ctx.channel_id, room_id)
            body, options = _teams(room, routes[ctx.channel_id]['submission_channel_id'], table_command)
            await reply(body, **options)

        async def finish_room(room_id, actor_id, reply):
            await asyncio.to_thread(queues.finish, ctx.channel_id, room_id, actor_id)
            announcement = 'A racing room is finished. Its racers can queue again. Reporters can still submit the result normally.'
            try:
                await ctx.channel.send(announcement, allowed_mentions=discord.AllowedMentions.none())
            except discord.HTTPException:
                return await reply('Room finished. Racers can queue again, but I could not post the announcement.')
            await reply('Room finished. Racers can queue again.')

        async def act(room_id, actor_id, reply):
            if finish:
                await finish_room(room_id, actor_id, reply)
            else:
                await show_room(room_id, reply)

        if len(rooms)==1:
            try:
                return await act(rooms[0]['id'],ctx.author.id,lambda text,**kw:send(ctx,text,**kw))
            except LabError as error:
                return await send(ctx,str(error))

        def allowed(interaction):
            return (interaction.guild_id==guild_id and interaction.channel_id==ctx.channel_id
                    and ctx.channel_id in routes and not restricted(interaction.user)
                    and (not finish or can_manage(SimpleNamespace(guild_id=interaction.guild_id,
                                                                  channel_id=interaction.channel_id,author=interaction.user))))

        async def choose(interaction, room_id):
            async def reply(text, **kw):
                await interaction.followup.send(text,ephemeral=True,allowed_mentions=discord.AllowedMentions.none(),**kw)
            await act(room_id,interaction.user.id,reply)

        view = MogiRoomPicker(ctx.author.id,rooms,allowed=allowed,choose=choose)
        await send(ctx,'Choose a racing room to finish.' if finish else 'Choose a saved room.',view=view)

    @group.command(name='room', description='Show a saved racing lineup and its Reporter score template')
    async def room_command(ctx: discord.ApplicationContext):
        await pick_room(ctx)

    @group.command(name='finish', description='Release the racers of a completed room (Reporter or staff)')
    async def finish_command(ctx: discord.ApplicationContext):
        await pick_room(ctx, finish=True)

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
        join_hint = f'/{command_prefix}can'
        mentions = discord.AllowedMentions(everyone=False, users=False, roles=[role], replied_user=False)
        try:
            await ctx.channel.send(f"<@&{role.id}> The mogi needs **{needed} more {noun}**. "
                                   f"Use `{join_hint}` to can.", allowed_mentions=mentions)
        except discord.HTTPException:
            return await send(ctx, 'I could not post the recruitment ping. The tier cooldown still applies.')
        await send(ctx, "Recruitment ping posted for this tier.")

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

    @group.command(name='queues', description='Summarize active queues in Lounge channels you can view')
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
            return await send(ctx, f"Voting ended. Final format: {FORMAT_NAMES[state['team_size']]}.")
        counts = state['vote_counts']
        tally = '\n'.join(f"{label}: {counts[size]}" for size,label in FORMAT_NAMES.items())
        await send(ctx,f"**Mogi format vote**\n{tally}\nVote closes <t:{state['vote_deadline']}:R>.")

    @group.command(name='vote', description='Vote for the format once 12 players are queued')
    async def vote_command(ctx: discord.ApplicationContext,
                           format_size: discord.Option(int, '1=FFA, 2=2v2, 3=3v3, 4=4v4', choices=[1,2,3,4])):
        state = await execute(ctx, queues.vote, ctx.author.id, format_size, interaction_id=ctx.interaction.id)
        if state is not None:
            await send(ctx, _vote_receipt(state,format_size))

    @group.command(name='teams', description='Show finalized teams and the Reporter score template')
    async def teams_command(ctx: discord.ApplicationContext):
        state = await execute(ctx, queues.teams)
        if state is not None:
            if not state.get('teams'):
                return await send(ctx, 'Teams will appear once the format vote closes.')
            text, options = _teams(state, routes[ctx.channel_id]['submission_channel_id'], table_command)
            await announce(ctx, text, 'The teams are ready, but I could not post them in this channel.', **options)

    if lab:
        bot.add_application_command(group)
        return [group]
    aliases = (
        (('start',), start_command),
        (('can','c'), join_command),
        (('canhost','ch'), can_host_command),
        (('drop','d'), drop_command),
        (('dropall','da'), drop_all_command),
        (('checkin',), checkin_command),
        (('list','l'), lineup_command),
        (('queues','ml'), list_command),
        (('lineups','mllu'), lineups_command),
        (('vote',), vote_command),
        (('votes',), votes_command),
        (('teams',), teams_command),
        (('end',), end_command),
        (('nextqueue','esn'), esn_command),
        (('room',), room_command),
        (('finish',), finish_command),
        (('recruit','p'), recruit_command),
        (('notify',), notify_command),
        (('remove','r'), remove_command),
    )
    commands = []
    for names, source in aliases:
        for alias in names:
            commands.append(bot.slash_command(name=alias, description=source.description,
                                              guild_ids=[guild_id])(source.callback))
    return commands
