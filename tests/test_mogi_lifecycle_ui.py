"""Mogi lifecycle command and notification checks without a Discord connection."""

import importlib.util
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, PropertyMock, patch

from v2.lab_store import LabError


@unittest.skipUnless(importlib.util.find_spec('discord'), 'Install Pycord to check the Discord queue UI')
class MogiLifecycleUITest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        import discord
        from v2.mogi_discord import register_mogi

        self.bot = discord.Bot()
        self.addAsyncCleanup(self.bot.close)
        self.queues = SimpleNamespace(
            esn=Mock(return_value={'id': 12, 'previous_id': 11, 'channel_id': 200}),
            finish=Mock(return_value={'id': 11}),
            lineup=Mock(return_value={'id': 11}),
            room=Mock(return_value={'id': 11, 'state': 'playing', 'team_size': 2,
                                    'teams': [[222, 333]], 'players': [
                                        {'user_id': 222, 'name': 'Racer A'},
                                        {'user_id': 333, 'name': 'Racer B'},
                                    ]}),
            recruit=Mock(return_value={'id': 12, 'needed': 4}),
            threshold_current=Mock(return_value=True),
        )
        self.queues.rooms = Mock(return_value=[
            {**self.queues.room.return_value, 'handed_off_at': 0},
        ])
        self.route = {'tier': 'tier-all', 'submission_channel_id': 200, 'recruitment_role_id': 400}
        self.routes = {200: self.route}
        self.role = SimpleNamespace(id=400, mentionable=True)
        self.channel = AsyncMock()
        self.channel.send.return_value = SimpleNamespace(id=500)
        self.channel.permissions_for = Mock(return_value=SimpleNamespace(mention_everyone=False))
        self.ctx = SimpleNamespace(
            author=SimpleNamespace(id=101, restricted=False, reporter=True),
            guild_id=100, channel_id=200, channel=self.channel,
            guild=SimpleNamespace(id=100, me=object(), get_role=Mock(return_value=self.role)),
            respond=AsyncMock(), defer=AsyncMock(), followup=SimpleNamespace(send=AsyncMock()),
        )
        commands = register_mogi(self.bot, self.queues, 100, self.routes,
                                 lambda actor: actor.restricted, lambda ctx: ctx.author.reporter)
        self.aliases = {command.name: command.callback for command in commands}

    async def test_production_registers_only_flat_commands_and_lab_only_the_group(self):
        import discord
        from v2.mogi_discord import register_mogi

        expected = {'start', 'can', 'c', 'canhost', 'ch', 'drop', 'd', 'dropall', 'da',
                    'list', 'l', 'queues', 'ml', 'lineups', 'mllu', 'vote', 'votes', 'teams',
                    'end', 'nextqueue', 'esn', 'room', 'finish', 'recruit', 'p', 'notify', 'remove', 'r', 'checkin'}
        self.assertEqual(set(self.aliases), expected)
        self.assertEqual({command.name for command in self.bot.pending_application_commands}, expected)
        lab = discord.Bot()
        self.addAsyncCleanup(lab.close)
        group, = register_mogi(lab, self.queues, 100, self.routes, lambda _: False, lambda _: False, name='v2mogi')
        self.assertEqual(list(lab.pending_application_commands), [group])
        expected_group = expected - {'c', 'ch', 'd', 'da', 'l', 'ml', 'mllu', 'esn', 'p', 'r'}
        self.assertEqual({command.name for command in group.subcommands}, expected_group)

    async def test_esn_needs_permission_and_explicit_race_eight_confirmation(self):
        self.assertIs(self.aliases['esn'], self.aliases['nextqueue'])
        self.ctx.author.reporter = False
        await self.aliases['esn'](self.ctx, True)
        self.ctx.author.reporter = True
        await self.aliases['esn'](self.ctx, False)
        self.queues.lineup.assert_not_called()
        self.queues.esn.assert_not_called()
        self.channel.send.assert_not_awaited()

        await self.aliases['esn'](self.ctx, True)
        self.queues.lineup.assert_called_once_with(200)
        self.queues.esn.assert_called_once_with(200, 101, 11)
        arguments = self.channel.send.await_args
        self.assertIn('The next mogi is open', arguments.args[0])
        self.assertIn('The previous room is still racing', arguments.args[0])
        self.assertIn('`/room`', arguments.args[0])
        self.assertIn('`/finish`', arguments.args[0])
        self.assertNotRegex(arguments.args[0], r'#\d+')
        self.assertEqual(arguments.kwargs['allowed_mentions'].to_dict()['parse'], [])
        self.assertTrue(self.ctx.followup.send.await_args.kwargs['ephemeral'])

    async def test_room_and_finish_target_old_mogi_with_current_channel_gates(self):
        self.ctx.author.reporter = False
        await self.aliases['room'](self.ctx)
        self.queues.rooms.assert_called_once_with(200, playing_only=False)
        self.queues.room.assert_called_once_with(200, 11)
        message = self.ctx.followup.send.await_args.args[0]
        self.assertIn('Racer A / Racer B', message)
        self.assertIn('Reporter: run `/table`', message)
        self.assertNotRegex(message, r'(?<!<)#\d+')
        self.assertTrue(self.ctx.followup.send.await_args.kwargs['ephemeral'])

        await self.aliases['finish'](self.ctx)
        self.queues.finish.assert_not_called()
        self.ctx.author.reporter = True
        self.ctx.channel_id = 201
        await self.aliases['finish'](self.ctx)
        self.queues.finish.assert_not_called()
        self.ctx.channel_id = 200
        await self.aliases['finish'](self.ctx)
        self.queues.rooms.assert_called_with(200, playing_only=True)
        self.queues.finish.assert_called_once_with(200, 11, 101)
        self.assertIn('A racing room is finished', self.channel.send.await_args.args[0])
        self.assertNotRegex(self.channel.send.await_args.args[0], r'#\d+')
        self.assertIn('Room finished', self.ctx.followup.send.await_args.args[0])
        self.assertTrue(self.ctx.followup.send.await_args.kwargs['ephemeral'])

    async def test_finish_uses_a_private_named_picker_when_multiple_rooms_are_racing(self):
        self.queues.rooms.return_value.append({
            **self.queues.rooms.return_value[0], 'id': 27, 'handed_off_at': 3600,
        })
        await self.aliases['finish'](self.ctx)
        self.queues.finish.assert_not_called()
        reply = self.ctx.followup.send.await_args
        self.assertEqual(reply.args[0], 'Choose a racing room to finish.')
        self.assertTrue(reply.kwargs['ephemeral'])
        view = reply.kwargs['view']
        self.addCleanup(view.stop)
        selected = view.select.options[1]
        self.assertEqual(selected.label, '2v2 · Jan 01, 01:00 UTC')
        self.assertNotEqual(selected.value, '27')
        interaction = SimpleNamespace(
            guild_id=100, channel_id=201, user=self.ctx.author,
            response=SimpleNamespace(defer=AsyncMock(), send_message=AsyncMock()),
            followup=SimpleNamespace(send=AsyncMock()),
        )
        with patch.object(type(view.select), 'values', new_callable=PropertyMock,
                          return_value=[selected.value]):
            await view.select.callback(interaction)
            interaction.response.send_message.assert_awaited_once()
            self.queues.finish.assert_not_called()
            interaction.channel_id = 200
            await view.select.callback(interaction)
        self.queues.finish.assert_called_once_with(200, 27, 101)
        interaction.response.defer.assert_awaited_once_with(ephemeral=True)
        self.assertTrue(interaction.followup.send.await_args.kwargs['ephemeral'])
        self.assertNotRegex(self.channel.send.await_args.args[0], r'#\d+')

    async def test_recruit_validates_permission_and_role_before_consuming_shared_cooldown(self):
        self.assertIs(self.aliases['p'], self.aliases['recruit'])
        self.ctx.author.reporter = False
        await self.aliases['p'](self.ctx)
        self.ctx.author.reporter = True
        self.route['recruitment_role_id'] = None
        await self.aliases['p'](self.ctx)
        self.route['recruitment_role_id'] = 400
        self.ctx.guild.get_role.return_value = None
        await self.aliases['p'](self.ctx)
        self.ctx.guild.get_role.return_value = SimpleNamespace(id=100, mentionable=True)
        await self.aliases['p'](self.ctx)
        self.ctx.guild.get_role.return_value = self.role
        self.role.mentionable = False
        await self.aliases['p'](self.ctx)
        self.queues.recruit.assert_not_called()
        self.channel.send.assert_not_awaited()

        self.channel.permissions_for.return_value.mention_everyone = True
        await self.aliases['recruit'](self.ctx)
        self.queues.recruit.assert_called_once_with(200, 'tier-all')
        arguments = self.channel.send.await_args
        self.assertIn('<@&400>', arguments.args[0])
        self.assertIn('4 more players', arguments.args[0])
        self.assertEqual(arguments.kwargs['allowed_mentions'].to_dict(),
                         {'roles': [400], 'parse': []})

        self.queues.recruit.side_effect = LabError('Cooldown active')
        await self.aliases['p'](self.ctx)
        self.channel.send.assert_awaited_once()
        self.assertIn('Cooldown active', self.ctx.followup.send.await_args.args[0])

    async def test_threshold_notices_ping_here_only_if_current_and_permitted(self):
        from v2.mogi_discord import publish_mogi_update

        permission = SimpleNamespace(mention_everyone=False)
        channel = SimpleNamespace(id=200, guild=SimpleNamespace(id=100, me=object()), send=AsyncMock(),
                                  permissions_for=Mock(return_value=permission))
        channel.send.return_value = SimpleNamespace(id=500)
        bot = SimpleNamespace(get_channel=Mock(return_value=channel))
        state = {'channel_id': 200, 'id': 11, 'needed': 6}
        with patch('v2.mogi_discord.discord.TextChannel', SimpleNamespace):
            result = await publish_mogi_update(bot, 100, self.routes, self.queues, state, 'threshold')
            self.assertEqual(result, 500)
            self.queues.threshold_current.assert_called_once_with(state)
            arguments = channel.send.await_args
            self.assertEqual(arguments.args[0], '+6 — spots open')
            self.assertEqual(arguments.kwargs['allowed_mentions'].to_dict()['parse'], [])
            permission.mention_everyone = True
            result = await publish_mogi_update(bot, 100, self.routes, self.queues,
                                               {**state, 'needed': 1}, 'threshold')
            self.assertEqual(result, 500)
            arguments = channel.send.await_args
            self.assertEqual(arguments.args[0], '@here +1')
            self.assertEqual(arguments.kwargs['allowed_mentions'].to_dict(), {'parse': ['everyone']})

            channel.send.reset_mock()
            self.queues.threshold_current.return_value = False
            result = await publish_mogi_update(bot, 100, self.routes, self.queues, state, 'threshold')
            self.assertEqual(result, 0)
            channel.send.assert_not_awaited()

    async def test_maintenance_closure_pings_nobody(self):
        from v2.mogi_discord import publish_mogi_update

        channel = SimpleNamespace(id=200, guild=SimpleNamespace(id=100), send=AsyncMock())
        channel.send.return_value = SimpleNamespace(id=500)
        bot = SimpleNamespace(get_channel=Mock(return_value=channel))
        with patch('v2.mogi_discord.discord.TextChannel', SimpleNamespace):
            result = await publish_mogi_update(bot, 100, self.routes, self.queues,
                                               {'id': 11, 'channel_id': 200, 'was_playing': True}, 'closed')
            self.assertEqual(result, 500)
            arguments = channel.send.await_args
            self.assertIn('racing room closed automatically', arguments.args[0])
            self.assertEqual(arguments.kwargs['allowed_mentions'].to_dict()['parse'], [])
