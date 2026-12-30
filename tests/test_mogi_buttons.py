"""Exercise queue and vote buttons using real Pycord components and fake Discord I/O."""

from datetime import datetime, timezone
import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

from v2.lab_store import LabError


@unittest.skipUnless(importlib.util.find_spec('discord'), 'Install Pycord to check Discord queue buttons')
class MogiButtonsTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import discord
        from v2.mogi_discord import register_mogi

        self.bot = discord.Bot()
        self.addAsyncCleanup(self.bot.close)
        self.open_mogi = {'id': 11, 'channel_id': 200, 'state': 'open', 'players': []}
        self.joined_mogi = {
            **self.open_mogi,
            'players': [{'user_id': 101, 'name': 'Beltran900', 'mmr': 900}],
        }
        self.queues = SimpleNamespace(
            start=Mock(return_value=self.open_mogi),
            join=Mock(return_value=self.joined_mogi),
            drop=Mock(return_value={**self.open_mogi, 'dropped':self.joined_mogi['players'][0]}),
            lineup=Mock(return_value=self.joined_mogi),
            vote=Mock(return_value={'vote_recorded':True}),
        )
        self.channel = SimpleNamespace(id=200, send=AsyncMock())
        self.actor = SimpleNamespace(id=101, restricted=False)
        self.interaction = self.make_interaction()
        self.ctx = SimpleNamespace(
            author=self.actor, guild_id=100, channel_id=200, channel=self.channel,
            respond=AsyncMock(), defer=AsyncMock(), interaction=self.interaction,
            followup=SimpleNamespace(send=AsyncMock(return_value=SimpleNamespace(id=700, edit=AsyncMock()))),
        )
        self.routes = {200: {'tier': 'tier-all', 'submission_channel_id': 200}}
        commands = register_mogi(self.bot, self.queues, 100, self.routes,
                                 lambda actor: actor.restricted, lambda _: False)
        self.aliases = {command.name: command.callback for command in commands}

    def make_interaction(self, *, guild_id=100, channel_id=200, user=None):
        return SimpleNamespace(
            id=1200000000000000001, created_at=datetime.now(timezone.utc),
            guild_id=guild_id, channel_id=channel_id, user=self.actor if user is None else user,
            response=SimpleNamespace(send_message=AsyncMock(), defer=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()), delete_original_response=AsyncMock(),
        )

    def vote_view(self):
        from v2.mogi_discord import VoteButtons

        state = {'id': 11, 'channel_id': 200, 'vote_round': 4, 'vote_deadline': time.time()+60}
        view = VoteButtons(self.queues, 100, state, lambda actor: actor.restricted)
        self.addCleanup(view.stop)
        return view

    async def test_team_post_asks_the_host_to_share_the_room_code(self):
        from v2.mogi_discord import _teams

        text,_ = _teams({'state':'full','team_size':2,'teams':[[101,102]],'hosts':[101],
                         'players':[{'user_id':101,'name':'Host'},{'user_id':102,'name':'Racer'}]},200)
        self.assertIn('`Mogi Teams` · 2v2\n`1.` Host / Racer',text)
        self.assertIn('share the room code',text)
        self.assertNotIn('friend code',text.lower())

    async def test_four_clickable_format_options_send_private_votes_for_the_exact_room_and_round(self):
        view = self.vote_view()
        by_label = {button.label: button for button in view.children}
        self.assertEqual(set(by_label), {'FFA (0)', '2v2 (0)', '3v3 (0)', '4v4 (0)'})
        self.assertEqual(len({button.custom_id for button in view.children}), 4)
        for label, size in (('FFA', 1), ('2v2', 2), ('3v3', 3), ('4v4', 4)):
            with self.subTest(format=label):
                interaction = self.make_interaction()
                await by_label[f'{label} (0)'].callback(interaction)
                self.queues.vote.assert_called_with(200, self.actor.id, size, queue_id=11, vote_round=4,
                                                    interaction_id=interaction.id)
                interaction.response.defer.assert_awaited_once_with()
                interaction.followup.send.assert_awaited_once_with(f'Vote recorded: {label}.', ephemeral=True)
        self.assertEqual(self.queues.vote.call_count, 4)

    def live_vote(self):
        from v2.lab_ratings import LabRatings
        from v2.lab_store import LabStore
        from v2.mogi_queue import MogiQueues

        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        store = LabStore(Path(directory.name) / 'live-vote.sqlite3')
        LabRatings(store)
        queues = MogiQueues(store)
        with store.connect() as db:
            db.executemany('INSERT INTO players(user_id,name,verified_by) VALUES (?,?,900)',
                           [(uid, f'Player {uid}') for uid in range(101,113)])
        for uid in range(101,113):
            queues.join(200, uid)
        full_state = queues.lineup(200)
        message = SimpleNamespace(id=500, edit=AsyncMock())
        channel = SimpleNamespace(id=200, guild=SimpleNamespace(id=100), send=AsyncMock(return_value=message),
                                  get_partial_message=Mock(return_value=message))
        return queues, full_state, channel, message

    async def publish_vote(self, queues, channel, state, kind, boards):
        from v2.mogi_discord import publish_mogi_update

        bot = SimpleNamespace(get_channel=Mock(return_value=channel))
        with patch('v2.mogi_discord.discord.TextChannel', SimpleNamespace):
            return await publish_mogi_update(bot,100,self.routes,queues,state,kind,
                                             restricted=lambda user: user.restricted, vote_boards=boards)

    def vote_labels(self, view):
        self.addCleanup(view.stop)
        return [button.label for button in view.children]

    async def test_live_tally_edits_original_post_after_button_and_slash_votes(self):
        import discord
        from v2.mogi_discord import register_mogi

        queues, stale_full, channel, message = self.live_vote()
        boards = {}
        # A fast player can run /vote before Discord has the full notice.
        queues.vote(200,101,2,interaction_id=1)
        self.assertEqual(await self.publish_vote(queues,channel,stale_full,'full',boards),message.id)
        original = channel.send.await_args.kwargs['view']
        button_ids = [button.custom_id for button in original.children]
        self.assertEqual(self.vote_labels(original), ['FFA (0)','2v2 (1)','3v3 (0)','4v4 (0)'])
        queues.mark_delivered(stale_full,'full',message_id=message.id)

        await original.children[0].callback(self.interaction)
        [(kind, tally)] = queues.finalize_due([200])
        self.assertEqual(kind,'vote_tally')
        self.assertEqual(tally['vote_message_id'],message.id)
        # Another vote lands between the worker's read and the edit.
        queues.vote(200,102,3,interaction_id=2)
        await self.publish_vote(queues,channel,tally,kind,boards)
        updated = message.edit.await_args.kwargs['view']
        self.assertEqual(self.vote_labels(updated), ['FFA (1)','2v2 (0)','3v3 (1)','4v4 (0)'])
        self.assertEqual([button.custom_id for button in updated.children],button_ids)
        self.assertTrue(self.interaction.followup.send.await_args.kwargs['ephemeral'])

        bot = discord.Bot()
        self.addAsyncCleanup(bot.close)
        commands = register_mogi(bot,queues,100,self.routes,lambda user:user.restricted,lambda _:False)
        slash_vote = next(command.callback for command in commands if command.name=='vote')
        self.interaction.id += 1
        await slash_vote(self.ctx,4)
        await self.publish_vote(queues,channel,queues.lineup(200),'vote_tally',boards)
        self.assertEqual(self.vote_labels(message.edit.await_args.kwargs['view']),
                         ['FFA (0)','2v2 (0)','3v3 (1)','4v4 (1)'])
        self.interaction.id += 1
        await slash_vote(self.ctx,4)
        await self.publish_vote(queues,channel,queues.lineup(200),'vote_tally',boards)
        self.assertEqual(message.edit.await_count,2)
        channel.send.assert_awaited_once()

    async def test_vote_tally_after_restart_respects_round_and_message_and_never_reposts_on_404(self):
        queues, full, channel, message = self.live_vote()
        await self.publish_vote(queues,channel,full,'full',{})
        self.vote_labels(channel.send.await_args.kwargs['view'])
        queues.mark_delivered(full,'full',message_id=message.id)
        queues.vote(200,101,3,interaction_id=1)
        tally = queues.lineup(200)
        restarted = {}

        for field in ('id','vote_round','vote_message_id'):
            with self.subTest(stale=field):
                await self.publish_vote(queues,channel,{**tally,field:tally[field]+1},'vote_tally',restarted)
        message.edit.assert_not_awaited()

        await self.publish_vote(queues,channel,tally,'vote_tally',restarted)
        channel.get_partial_message.assert_called_with(message.id)
        self.assertEqual(self.vote_labels(message.edit.await_args.kwargs['view']),
                         ['FFA (0)','2v2 (0)','3v3 (1)','4v4 (0)'])
        queues.vote(200,101,4,interaction_id=2)
        message.edit.side_effect = self.discord_not_found(10008)
        await self.publish_vote(queues,channel,queues.lineup(200),'vote_tally',restarted)
        queues.vote(200,101,2,interaction_id=3)
        await self.publish_vote(queues,channel,queues.lineup(200),'vote_tally',restarted)
        self.assertEqual(message.edit.await_count,2)
        channel.send.assert_awaited_once()

    async def test_vote_button_rejects_wrong_guild_wrong_channel_and_restricted_players(self):
        button = self.vote_view().children[0]
        for interaction in (
            self.make_interaction(guild_id=999),
            self.make_interaction(channel_id=201),
            self.make_interaction(user=SimpleNamespace(id=101, restricted=True)),
        ):
            await button.callback(interaction)
            interaction.response.send_message.assert_awaited_once()
            self.assertTrue(interaction.response.send_message.await_args.kwargs['ephemeral'])
            interaction.response.defer.assert_not_awaited()
        self.queues.vote.assert_not_called()

    def discord_not_found(self, code):
        import discord

        return discord.NotFound(SimpleNamespace(status=404, reason='Not Found'), {'code':code, 'message':'Unknown'})

    async def test_expired_ack_still_processes_valid_click_once_without_reusing_token(self):
        button = self.vote_view().children[1]
        interaction = self.make_interaction()
        interaction.response.defer.side_effect = self.discord_not_found(10062)
        with patch('builtins.print') as log:
            await button.callback(interaction)
        self.queues.vote.assert_called_once_with(200, self.actor.id, 2, queue_id=11, vote_round=4,
                                                 interaction_id=interaction.id)
        interaction.response.defer.assert_awaited_once()
        interaction.followup.send.assert_not_awaited()
        self.assertIn('ack unavailable (10062)',log.call_args.args[0])
        self.assertIn('age_ms=',log.call_args.args[0])
        self.assertIn('vote=recorded',log.call_args.args[0])

    async def test_expired_ack_does_not_bypass_round_validation_or_authorization(self):
        button = self.vote_view().children[1]
        interaction = self.make_interaction()
        interaction.response.defer.side_effect = self.discord_not_found(10062)
        self.queues.vote.side_effect = LabError('This format vote is no longer open.')
        with patch('builtins.print') as log:
            await button.callback(interaction)
        interaction.followup.send.assert_not_awaited()
        self.assertIn('vote=rejected',log.call_args.args[0])
        self.queues.vote.reset_mock()

        blocked = self.make_interaction(user=SimpleNamespace(id=101, restricted=True))
        blocked.response.send_message.side_effect = self.discord_not_found(10062)
        with patch('builtins.print'):
            await button.callback(blocked)
        self.queues.vote.assert_not_called()
        blocked.followup.send.assert_not_awaited()

    async def test_lost_confirmation_does_not_repeat_a_vote(self):
        button = self.vote_view().children[0]
        interaction = self.make_interaction()
        interaction.followup.send.side_effect = self.discord_not_found(10015)
        with patch('builtins.print') as log:
            await button.callback(interaction)
        self.queues.vote.assert_called_once()
        self.assertIn('confirmation unavailable (10015)', log.call_args.args[0])
        self.assertIn('vote=recorded', log.call_args.args[0])

    async def test_slash_vote_supplies_the_same_ordering_key_as_buttons(self):
        self.queues.vote.return_value={'vote_recorded':False}
        await self.aliases['vote'](self.ctx, 2)
        self.queues.vote.assert_called_once_with(200, self.actor.id, 2, interaction_id=self.ctx.interaction.id)
        self.ctx.followup.send.assert_awaited_once()
        reply = self.ctx.followup.send.await_args
        self.assertEqual(reply.args[0], 'Your latest vote is already recorded.')
        self.assertTrue(reply.kwargs['ephemeral'])

    async def start_view(self):
        await self.aliases['start'](self.ctx)
        args = self.ctx.followup.send.await_args
        self.assertFalse(args.kwargs['ephemeral'])
        self.assertNotIn('#11', args.args[0])
        view = args.kwargs['view']
        self.addCleanup(view.stop)
        return view

    async def test_start_panel_buttons_operate_on_the_started_queue(self):
        view = await self.start_view()
        buttons = {button.label.lower(): button for button in view.children}
        self.assertEqual(set(buttons), {'can', 'can host', 'drop', 'lineup'})

        with patch('v2.mogi_discord.discord.ApplicationContext', return_value=self.ctx):
            await buttons['can'].callback(self.interaction)
            self.queues.join.assert_called_once_with(200, 101, expected_queue_id=11)
            join_notice = self.channel.send.await_args.args[0]
            self.assertIn('Beltran900 has joined the mogi -- 1 player', join_notice)
            self.assertNotIn('#11', join_notice)

            await buttons['lineup'].callback(self.interaction)
            self.queues.lineup.assert_called_once_with(200, expected_queue_id=11)
            lineup_reply = self.channel.send.await_args
            self.assertIn('900 MMR', lineup_reply.args[0])
            self.assertEqual(lineup_reply.kwargs['allowed_mentions'].to_dict()['parse'], [])

            await buttons['drop'].callback(self.interaction)
            self.queues.drop.assert_called_once_with(200, 101, expected_queue_id=11)
            self.assertEqual(self.channel.send.await_args.args[0],
                             'Beltran900 has dropped from the mogi -- 0 players\nYou can `/c` in 15 seconds.')

    async def test_can_host_button_records_host_intent_for_its_queue(self):
        self.queues.start.return_value = {**self.open_mogi, 'id': 12}
        self.queues.join.return_value = {**self.joined_mogi, 'id': 12, 'hosts': [101]}
        view = await self.start_view()
        button = next(b for b in view.children if b.label.lower()=='can host')
        with patch('v2.mogi_discord.discord.ApplicationContext', return_value=self.ctx):
            await button.callback(self.interaction)

        self.queues.join.assert_called_once_with(200, 101, expected_queue_id=12, can_host=True)
        self.channel.send.assert_awaited_once()

    async def test_canhost_and_ch_share_the_host_join_behavior(self):
        self.assertIs(self.aliases['canhost'], self.aliases['ch'])
        await self.aliases['ch'](self.ctx)

        self.queues.join.assert_called_once_with(200, 101, can_host=True)
        self.channel.send.assert_awaited_once()

    async def test_stale_join_button_is_private_and_never_broadcasts_an_entry(self):
        view = await self.start_view()
        button = next(b for b in view.children if b.label.lower()=='can')
        self.queues.join.side_effect = LabError('This is not the current queue.')
        with patch('v2.mogi_discord.discord.ApplicationContext', return_value=self.ctx):
            await button.callback(self.interaction)

        self.queues.join.assert_called_once_with(200, 101, expected_queue_id=11)
        self.channel.send.assert_not_awaited()
        error = self.ctx.followup.send.await_args
        self.assertTrue(error.kwargs['ephemeral'])
        self.assertIn('not the current queue', error.args[0])
