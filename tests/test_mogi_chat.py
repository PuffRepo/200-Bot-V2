import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from v2.lab_ratings import LabRatings
from v2.lab_store import LabError, LabStore
from v2.mogi_queue import MogiQueues, VOTE_SECONDS, WARN_AFTER_SECONDS, WARNING_GRACE_SECONDS


class EligibleMogiChatTest(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = LabStore(Path(folder.name) / 'lounge.sqlite3')
        LabRatings(self.store)
        with self.store.connect() as db:
            db.executemany('INSERT INTO players(user_id,name,verified_by) VALUES (?,?,1)',
                           [(uid, f'Player {uid}') for uid in range(1, 16)])
        self.now = 100000
        self.queues = MogiQueues(self.store, clock=lambda: self.now)

    def test_only_live_members_can_relay_chat_in_their_tier(self):
        self.queues.join(100, 1)
        self.assertEqual(self.queues.active_chat_name(100, 1), 'Player 1')
        self.assertIsNone(self.queues.active_chat_name(101, 1))
        self.assertIsNone(self.queues.active_chat_name(100, 2))
        for uid in range(2, 14):
            self.queues.join(100, uid)
        self.assertEqual(self.queues.active_chat_name(100, 12), 'Player 12')
        self.assertEqual(self.queues.active_chat_name(100, 13), 'Player 13')
        self.now += VOTE_SECONDS
        self.queues.finalize_due([100])
        old_room = self.queues.lineup(100)['id']
        self.queues.esn(100, 15, old_room)
        self.assertEqual(self.queues.active_chat_name(100, 12), 'Player 12')
        self.assertIsNone(self.queues.active_chat_name(100, 13))
        self.queues.finish(100, old_room, 15)
        self.assertIsNone(self.queues.active_chat_name(100, 12))

    def test_does_not_relay_for_a_waiting_seat_with_an_expired_warning(self):
        self.queues.join(100, 1)
        self.now += WARN_AFTER_SECONDS
        warning = next(state for kind, state in self.queues.finalize_due([100]) if kind == 'reminder')
        self.queues.mark_delivered(warning, 'reminder', message_id=2)
        self.now += WARNING_GRACE_SECONDS
        self.assertIsNone(self.queues.active_chat_name(100, 1))


@unittest.skipUnless(importlib.util.find_spec('discord'), 'Install Pycord to test the relay')
class ApprovedPhraseTest(unittest.IsolatedAsyncioTestCase):
    async def test_default_track_codes_and_staff_override_are_exact_choices(self):
        from v2.mogi_chat import approved_phrases

        default = approved_phrases()
        self.assertEqual(len(default), 97)
        self.assertEqual({k: default[k] for k in ('nice', 'rmc', 'batd')},
                         {'nice': 'nice', 'rmc': 'rMC', 'batd': 'bAtD'})
        self.assertEqual(approved_phrases('Good game, MC'), {'good game': 'Good game', 'mc': 'MC'})
        self.assertEqual(approved_phrases('Good game, bRR'), {'good game': 'Good game', 'brr7': 'bRR7'})
        for invalid in ('', 'Nice,nice', '@everyone', 'nice,', 'nice\nsecond line', 'http://example.com', 'bRR,bRR7'):
            with self.subTest(invalid=invalid), self.assertRaises(LabError):
                approved_phrases(invalid)

    async def test_autocomplete_shows_full_names_but_submits_only_enabled_values(self):
        import discord
        from v2.mogi_chat import approved_phrases, register_mogi_chat

        bot = discord.Bot(intents=discord.Intents.none())
        self.addAsyncCleanup(bot.close)
        commands = register_mogi_chat(bot, None, 3, {7: {}}, lambda m: m.banned,
                                      approved_phrases())
        self.assertEqual([command.name for command in commands], ['say', 's'])
        self.assertIs(commands[0].callback, commands[1].callback)
        autocomplete = commands[0].options[0].autocomplete
        self.assertIs(autocomplete, commands[1].options[0].autocomplete)
        for query, expected in (
            ('mks', ('MKS — Mario Kart Stadium', 'MKS')),
            ('mount wario', ('MW — Mount Wario', 'MW')),
            ('tick tock', ('rTTC — DS Tick-Tock Clock', 'rTTC')),
            ('n64 rainbow', ('rRRd — N64 Rainbow Road', 'rRRd')),
            ('Athens', ('bAtD — Tour Athens Dash', 'bAtD')),
            ('bRR', ('bRR7 — 3DS Rainbow Road', 'bRR7')),
            ('nice', ('nice', 'nice')),
        ):
            with self.subTest(query=query):
                choices = await autocomplete(SimpleNamespace(value=query))
                self.assertEqual((choices[0].name, choices[0].value), expected)
        self.assertEqual(len(await autocomplete(SimpleNamespace(value=''))), 25)

        [lab] = register_mogi_chat(bot, None, 3, {7: {}}, lambda m: m.banned,
                                  approved_phrases('Good game, MW'), name='v2say', aliases=())
        self.assertEqual(lab.name, 'v2say')
        self.assertEqual(await lab.options[0].autocomplete(SimpleNamespace(value='Athens')), [])
        self.assertEqual(await lab.options[0].autocomplete(SimpleNamespace(value='bRR')), [])
        choices = await lab.options[0].autocomplete(SimpleNamespace(value=''))
        self.assertEqual([choice.value for choice in choices], ['Good game', 'MW'])

    async def test_relay_for_eligible_players_with_or_without_chat_restrictions(self):
        import discord
        from v2.mogi_chat import approved_phrases, register_mogi_chat
        from v2.track_codes import TRACKS_BY_CODE

        bot = discord.Bot(intents=discord.Intents.none())
        self.addAsyncCleanup(bot.close)
        queues = SimpleNamespace(active_chat_name=Mock(return_value='**P** @everyone'), record_chat=Mock())
        now = 500
        command, alias = register_mogi_chat(bot, queues, 3, {7: {}}, lambda m: m.banned,
                                            approved_phrases(), clock=lambda: now)
        ctx = SimpleNamespace(guild_id=3, channel_id=7,
                              author=SimpleNamespace(id=1, restricted=True, banned=False),
                              respond=AsyncMock(), defer=AsyncMock(),
                              followup=SimpleNamespace(send=AsyncMock()), channel=SimpleNamespace(send=AsyncMock()))
        for bad in ('nice @everyone', 'nice MC', 'nіce', 'nIce https://example.com', 'Mount Wario'):
            await command.callback(ctx, bad)
        ctx.author.banned = True
        await alias.callback(ctx, 'nice')
        self.assertIn('Loungeless',ctx.respond.await_args.args[0])
        ctx.author.banned = False
        ctx.channel_id = 8
        await command.callback(ctx, 'nice')
        ctx.channel_id = 7
        ctx.guild_id = 4
        await alias.callback(ctx, 'nice')
        ctx.guild_id = 3
        queues.active_chat_name.assert_not_called()
        ctx.channel.send.assert_not_awaited()
        self.assertTrue(all(call.kwargs['ephemeral'] for call in ctx.respond.await_args_list))

        queues.active_chat_name.return_value = None
        await command.callback(ctx, 'nice')
        ctx.channel.send.assert_not_awaited()
        queues.active_chat_name.return_value = '**P** @everyone'
        with patch('v2.mogi_chat.time.time', return_value=1234):
            await command.callback(ctx, ' bAtd ')
        args, kwargs = ctx.channel.send.await_args
        self.assertTrue(args[0].endswith(':** bAtD'))
        self.assertIn('\\*\\*P\\*\\*', args[0])
        self.assertNotIn('@everyone', args[0])
        self.assertEqual(kwargs['allowed_mentions'].to_dict(), {'parse': []})
        self.assertEqual(kwargs['embed'].title, 'Tour Athens Dash')
        self.assertEqual(kwargs['embed'].thumbnail.url, TRACKS_BY_CODE['batd'].icon_url)
        queues.record_chat.assert_called_once_with(7, 1, posted_at=1234)

        await alias.callback(ctx, 'nice')
        self.assertEqual(ctx.channel.send.await_count, 1)
        self.assertIn('Wait 10s', ctx.followup.send.await_args.args[0])
        ctx.author.id = 2
        ctx.author.restricted = False
        await alias.callback(ctx, 'nice')
        self.assertEqual(ctx.channel.send.await_count, 2)
        self.assertTrue(ctx.channel.send.await_args.args[0].endswith(':** nice'))
        self.assertNotIn('embed', ctx.channel.send.await_args.kwargs)
        ctx.author.id = 1
        now += 10
        await alias.callback(ctx, 'brr')
        self.assertEqual(ctx.channel.send.await_count, 3)
        self.assertTrue(ctx.channel.send.await_args.args[0].endswith(':** bRR7'))
        self.assertEqual(ctx.channel.send.await_args.kwargs['embed'].title, '3DS Rainbow Road')
        queues.active_chat_name.return_value = None
        ctx.author.id = 3
        await command.callback(ctx, 'nice')
        self.assertIn('queued or playing',ctx.followup.send.await_args.args[0])
        self.assertEqual(ctx.channel.send.await_count, 3)

    async def test_track_can_fall_back_to_plain_text_without_embed_links(self):
        import discord
        from v2.mogi_chat import approved_phrases, register_mogi_chat

        bot = discord.Bot(intents=discord.Intents.none())
        self.addAsyncCleanup(bot.close)
        queues = SimpleNamespace(active_chat_name=Mock(return_value='Player'), record_chat=Mock())
        command, _ = register_mogi_chat(bot, queues, 3, {7: {}}, lambda _: False, approved_phrases())
        channel = SimpleNamespace(send=AsyncMock(), permissions_for=Mock(return_value=SimpleNamespace(embed_links=False)))
        ctx = SimpleNamespace(guild_id=3, channel_id=7, guild=SimpleNamespace(me=object()),
                              author=SimpleNamespace(id=1), channel=channel,
                              defer=AsyncMock(), followup=SimpleNamespace(send=AsyncMock()))
        await command.callback(ctx, 'MKS')
        ctx.channel.send.assert_awaited_once()
        self.assertEqual(ctx.channel.send.await_args.args[0], '**Player:** MKS — Mario Kart Stadium')
        self.assertNotIn('embed', ctx.channel.send.await_args.kwargs)
        self.assertEqual(ctx.channel.send.await_args.kwargs['allowed_mentions'].to_dict(), {'parse': []})

        ctx.author.id = 2
        channel.permissions_for.return_value.embed_links = True
        channel.send.reset_mock()
        channel.send.side_effect = [discord.Forbidden(SimpleNamespace(status=403, reason='Forbidden'), 'No embeds'), None]
        await command.callback(ctx, 'MW')
        self.assertEqual(channel.send.await_count, 2)
        self.assertEqual(channel.send.await_args_list[0].kwargs['embed'].title, 'Mount Wario')
        self.assertEqual(channel.send.await_args.args[0], '**Player:** MW — Mount Wario')
        self.assertEqual(queues.record_chat.call_count, 2)
