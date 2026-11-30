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
            'state': 'open',
            'players': [{'user_id': 101, 'name': 'Beltran900', 'mmr': 900}],
        }
        self.queues = SimpleNamespace(join=Mock(return_value=self.state),
                                      lineup=Mock(return_value=self.state))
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
        self.commands = {command.name: command.callback for command in commands[1:]}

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
        self.queues.join.side_effect = LabError('No active mogi')
        await self.commands['c'](self.ctx)

        self.public.assert_not_awaited()
        self.ctx.defer.assert_awaited_once_with(ephemeral=True)
        self.ctx.followup.send.assert_awaited_once()
        args = self.ctx.followup.send.await_args
        self.assertIn('No active mogi', args.args[0])
        self.assertTrue(args.kwargs['ephemeral'])

    async def test_list_labels_mmr_and_does_not_treat_unplaced_as_a_rating(self):
        self.state['players'].append({'user_id': 102, 'name': 'Fresh Racer', 'mmr': None})
        self.assertIs(self.commands['list'], self.commands['l'])
        self.assertIs(self.commands['list'], self.commands['mmrlu'])
        await self.commands['l'](self.ctx)

        self.queues.lineup.assert_called_once_with(200)
        message = self.ctx.followup.send.await_args.args[0]
        self.assertIn('Beltran900 — 900 MMR', message)
        self.assertIn('Fresh Racer — Unplaced', message)
        self.assertNotIn('Unplaced MMR', message)
        self.assertNotIn('#11', message)
        self.assertTrue(self.ctx.followup.send.await_args.kwargs['ephemeral'])
        self.public.assert_not_awaited()
