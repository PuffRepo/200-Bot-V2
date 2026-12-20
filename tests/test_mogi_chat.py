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
        for invalid in ('', 'Nice,nice', '@everyone', 'nice,', 'nice\nsecond line', 'http://example.com'):
            with self.subTest(invalid=invalid), self.assertRaises(LabError):
                approved_phrases(invalid)

    async def test_relay_only_approved_words_with_private_errors_and_per_player_cooldown(self):
        import discord
        from v2.mogi_chat import approved_phrases, register_mogi_chat

        bot = discord.Bot(intents=discord.Intents.none())
        self.addAsyncCleanup(bot.close)
        queues = SimpleNamespace(active_chat_name=Mock(return_value='**P** @everyone'), record_chat=Mock())
        now = 500
        command = register_mogi_chat(bot, queues, 3, {7: {}}, lambda m: m.banned,
                                     lambda m: m.restricted, approved_phrases(), clock=lambda: now)
        ctx = SimpleNamespace(guild_id=3, channel_id=7,
                              author=SimpleNamespace(id=1, restricted=True, banned=False),
                              respond=AsyncMock(), defer=AsyncMock(),
                              followup=SimpleNamespace(send=AsyncMock()), channel=SimpleNamespace(send=AsyncMock()))
        for bad in ('nice @everyone', 'nice MC', 'nіce', 'nIce https://example.com'):
            await command.callback(ctx, bad)
        for attr, value in (('restricted', False), ('banned', True)):
            original = getattr(ctx.author, attr)
            setattr(ctx.author, attr, value)
            await command.callback(ctx, 'nice')
            setattr(ctx.author, attr, original)
        ctx.channel_id = 8
        await command.callback(ctx, 'nice')
        ctx.channel_id = 7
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
        queues.record_chat.assert_called_once_with(7, 1, posted_at=1234)

        await command.callback(ctx, 'nice')
        self.assertEqual(ctx.channel.send.await_count, 1)
        self.assertIn('Wait 10s', ctx.followup.send.await_args.args[0])
        ctx.author.id = 2
        await command.callback(ctx, 'nice')
        self.assertEqual(ctx.channel.send.await_count, 2)
        ctx.author.id = 1
        now += 10
        await command.callback(ctx, 'nice')
        self.assertEqual(ctx.channel.send.await_count, 3)
