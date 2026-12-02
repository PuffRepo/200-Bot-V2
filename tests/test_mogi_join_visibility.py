"""Exercise the actual Mogi slash-command callbacks without Discord network calls."""

import importlib.util
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock

from v2.lab_store import LabError


@unittest.skipUnless(importlib.util.find_spec('discord'), 'Install Pycord to check the Discord queue UI')
class MogiJoinVisibilityTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import discord
        from v2.mogi_discord import register_mogi

        bot = discord.Bot()
        self.addAsyncCleanup(bot.close)
        self.state = {
            'id': 11,
            'channel_id': 200,
            'state': 'open',
            'players': [{'user_id': 101, 'name': 'Beltran900', 'mmr': 900}],
        }
        self.queues = SimpleNamespace(join=Mock(return_value=self.state),
                                      drop=Mock(),
                                      lineup=Mock(return_value=self.state),
                                      teams=Mock())
        self.original = AsyncMock()
        self.public = AsyncMock()
        self.ctx = SimpleNamespace(
            author=SimpleNamespace(id=101, display_name='Different Discord Name'),
            guild_id=100, channel_id=200, channel=SimpleNamespace(send=self.public),
            respond=AsyncMock(), defer=AsyncMock(), followup=SimpleNamespace(send=AsyncMock()),
            interaction=SimpleNamespace(delete_original_response=self.original),
        )
        commands = register_mogi(bot, self.queues, 100,
                                 {200: {'tier': 'tier-all', 'submission_channel_id': 200}},
                                 lambda _: False, lambda _: False)
        self.commands = {command.name: command.callback for command in commands}

    async def test_can_posts_registered_name_count_and_drop_wait_in_the_channel(self):
        self.assertIs(self.commands['can'], self.commands['c'])
        await self.commands['can'](self.ctx)

        self.queues.join.assert_called_once_with(200, 101)
        self.public.assert_awaited_once()
        message = self.public.await_args.args[0]
        self.assertEqual(message, 'Beltran900 has joined the mogi -- 1 player\nYou can `/d` in 15 seconds.')
        self.original.assert_awaited_once()
        self.ctx.followup.send.assert_not_awaited()
        self.assertNotIn(self.ctx.author.display_name, message)
        self.assertEqual(self.public.await_args.kwargs['allowed_mentions'].to_dict()['parse'], [])

    async def test_public_join_does_not_render_a_players_name_as_markup_or_ping(self):
        self.state['players'][0]['name'] = '@everyone **Racer**'
        await self.commands['c'](self.ctx)

        message = self.public.await_args.args[0]
        self.assertIn('Racer', message)
        self.assertNotIn('**Racer**', message)
        self.assertNotIn('@everyone', message)
        self.assertEqual(self.public.await_args.kwargs['allowed_mentions'].to_dict()['parse'], [])

    async def test_failed_join_stays_private_and_does_not_post_to_the_channel(self):
        self.queues.join.side_effect = LabError('This mogi is full')
        await self.commands['c'](self.ctx)

        self.public.assert_not_awaited()
        self.ctx.defer.assert_awaited_once_with(ephemeral=True)
        self.ctx.followup.send.assert_awaited_once()
        args = self.ctx.followup.send.await_args
        self.assertIn('This mogi is full', args.args[0])
        self.assertTrue(args.kwargs['ephemeral'])

    async def test_drop_uses_registered_name_count_and_rejoin_delay_in_the_channel(self):
        self.assertIs(self.commands['drop'], self.commands['d'])
        self.queues.drop.return_value = {**self.state,
                                        'dropped': self.state['players'][0],
                                        'players': [{'user_id': uid} for uid in range(102,106)]}
        await self.commands['d'](self.ctx)

        self.queues.drop.assert_called_once_with(200, 101)
        self.public.assert_awaited_once()
        self.assertEqual(self.public.await_args.args[0],
                         'Beltran900 has dropped from the mogi -- 4 players\nYou can `/c` in 15 seconds.')
        self.assertEqual(self.public.await_args.kwargs['allowed_mentions'].to_dict()['parse'], [])

    async def test_first_can_and_canhost_announce_the_new_queue_with_buttons(self):
        self.state['auto_started'] = True
        for name, kwargs in (('can', {}), ('canhost', {'can_host': True})):
            with self.subTest(command=name):
                self.queues.join.reset_mock()
                await self.commands[name](self.ctx)

                self.queues.join.assert_called_once_with(200, 101, **kwargs)
                notice = self.public.await_args
                self.assertIn('Beltran900 has joined the mogi', notice.args[0])
                view = notice.kwargs['view']
                self.addCleanup(view.stop)
                self.assertEqual({button.label for button in view.children},
                                 {'Can', 'Can Host', 'Drop', 'Lineup'})

    async def test_list_labels_mmr_and_does_not_treat_unplaced_as_a_rating(self):
        self.state['players'].append({'user_id': 102, 'name': 'Fresh Racer', 'mmr': None})
        self.assertIs(self.commands['list'], self.commands['l'])
        await self.commands['l'](self.ctx)

        self.queues.lineup.assert_called_once_with(200)
        message = self.public.await_args.args[0]
        self.assertIn('`Mogi List` · 2/12 players', message)
        self.assertIn('`1.` Beltran900 — 900 MMR', message)
        self.assertIn('`2.` Fresh Racer — Unplaced', message)
        self.assertNotIn('Unplaced MMR', message)
        self.assertNotIn('#11', message)
        self.assertEqual(self.public.await_args.kwargs['allowed_mentions'].to_dict()['parse'], [])
        self.ctx.followup.send.assert_not_awaited()

    async def test_missing_lineup_and_unready_teams_stay_private(self):
        self.queues.lineup.side_effect = LabError('No active mogi')
        await self.commands['list'](self.ctx)
        self.assertIn('No active mogi', self.ctx.followup.send.await_args.args[0])
        self.assertTrue(self.ctx.followup.send.await_args.kwargs['ephemeral'])
        self.queues.teams.return_value = {'teams': []}
        await self.commands['teams'](self.ctx)
        self.assertIn('format vote closes', self.ctx.followup.send.await_args.args[0])
        self.assertTrue(self.ctx.followup.send.await_args.kwargs['ephemeral'])
        self.public.assert_not_awaited()

    async def test_ready_teams_are_public(self):
        self.queues.teams.return_value = {
            **self.state, 'state': 'full', 'team_size': 1, 'teams': [[101]],
        }
        await self.commands['teams'](self.ctx)

        self.queues.teams.assert_called_once_with(200)
        self.assertIn('`Mogi Teams` · FFA\n`1.` Beltran900', self.public.await_args.args[0])
        self.ctx.followup.send.assert_not_awaited()
