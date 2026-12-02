import importlib.util
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch

from v2.lab_ratings import LabRatings
from v2.lab_store import LabStore
from v2.mogi_queue import MogiQueues


class MogiInactivityTest(unittest.TestCase):
    def setUp(self):
        directory=TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store=LabStore(Path(directory.name)/'queue.sqlite3')
        LabRatings(self.store)
        with self.store.connect() as db:
            db.executemany('INSERT INTO players(user_id,name,verified_by) VALUES (?,?,900)',
                           [(i,f'Player {i}') for i in range(1,13)])
        self.now=10000
        self.queues=self.make_queues()

    def make_queues(self):
        return MogiQueues(self.store,clock=lambda:self.now)

    def test_reminder_retries_until_delivered_and_resets_on_the_players_own_chat(self):
        self.queues.join(10,1)
        self.now+=1499
        self.assertEqual(self.queues.finalize_due([10]),[])
        self.now+=1
        [(kind,notice)]=self.queues.finalize_due([10])
        self.assertEqual((kind,notice['user_id'],notice['touched_at']),('reminder',1,10000))
        self.assertNotIn('idle_deadline',notice)
        self.queues=self.make_queues()
        self.assertEqual(self.queues.finalize_due([10]),[(kind,notice)])
        self.assertTrue(self.queues.reminder_current(notice))
        self.queues.mark_delivered(notice,kind,message_id=500)
        self.assertEqual(self.queues.finalize_due([10]),[])
        self.now+=10
        self.assertTrue(self.queues.record_chat(10,1,posted_at=self.now))
        self.now+=1499
        self.assertEqual(self.queues.finalize_due([10]),[])
        self.now+=1
        [(kind,new)]=self.queues.finalize_due([10])
        self.assertEqual((kind,new['touched_at']),('reminder',11510))
        self.assertFalse(self.queues.reminder_current(notice))
        self.assertTrue(self.queues.reminder_current(new))
        self.now+=1
        self.assertTrue(self.queues.record_chat(10,1,posted_at=self.now))
        self.assertFalse(self.queues.reminder_current(new))

    def test_removal_recorded_by_a_join_survives_restart_and_is_routed_once(self):
        original=self.queues.join(10,1)
        self.now+=1500
        [(kind,reminder)]=self.queues.finalize_due([10])
        self.assertEqual(kind,'reminder')
        self.queues.mark_delivered(reminder,kind,message_id=500)
        self.now+=300
        replacement=self.queues.join(10,2)
        self.assertNotEqual(original['id'],replacement['id'])
        self.queues=self.make_queues()
        self.assertEqual(self.queues.finalize_due([11]),[])
        [(kind,notice)]=self.queues.finalize_due([10])
        self.assertEqual((kind,notice['id'],notice['user_id']),('inactive',original['id'],1))
        self.assertFalse(self.queues.rejoined_after_inactivity(notice))
        self.queues.join(10,1)
        self.assertTrue(self.queues.rejoined_after_inactivity(notice))
        self.queues.mark_delivered(notice,kind)
        self.assertEqual(self.queues.finalize_due([10]),[])
        self.assertEqual([p['user_id'] for p in self.queues.lineup(10)['players']],[2,1])

    def test_a_pending_reminder_is_suppressed_when_the_queue_fills(self):
        self.queues.join(10,1)
        self.now+=1500
        [(_,notice)]=self.queues.finalize_due([10])
        for user in range(2,13):
            self.queues.join(10,user)
        self.assertFalse(self.queues.reminder_current(notice))
        self.now+=59
        self.assertEqual([kind for kind,_ in self.queues.finalize_due([10])],['full'])

    def test_no_removal_until_warning_is_posted_and_five_more_minutes_pass(self):
        original=self.queues.join(10,1)
        self.now+=1500
        [(kind,reminder)]=self.queues.finalize_due([10])
        self.assertEqual(kind,'reminder')
        self.now+=600  # The bot could not post the warning until well after 30m.
        self.queues=self.make_queues()
        self.assertEqual(self.queues.join(10,2)['id'],original['id'])
        self.assertEqual(self.queues.recruit(10,'tier-all')['needed'],10)
        self.queues.mark_delivered(reminder,kind)
        self.queues.mark_delivered(reminder,kind,message_id=0)
        self.assertEqual(self.queues.finalize_due([10]),[(kind,reminder)])
        self.queues.mark_delivered(reminder,kind,message_id=500)
        self.now+=299
        self.queues=self.make_queues()
        self.assertEqual(self.queues.finalize_due([10]),[])
        self.assertEqual([p['user_id'] for p in self.queues.lineup(10)['players']],[1,2])
        self.queues.mark_delivered(reminder,kind,message_id=501)  # A retry cannot prolong grace.
        self.now+=1
        [(kind,notice)]=self.queues.finalize_due([10])
        self.assertEqual((kind,notice['user_id']),('inactive',1))
        self.assertEqual([p['user_id'] for p in self.queues.lineup(10)['players']],[2])

    def test_legacy_reminder_without_delivery_time_does_not_remove_a_player(self):
        old=self.queues.join(10,1)
        with self.store.connect() as db:
            db.execute('ALTER TABLE mogi_inactivity_reminders DROP COLUMN sent_at')
            db.execute('INSERT INTO mogi_inactivity_reminders(queue_id,user_id,touched_at) VALUES (?,?,?)',
                       (old['id'],1,self.now))
        self.now+=1800
        self.queues=self.make_queues()
        [(kind,notice)]=self.queues.finalize_due([10])
        self.assertEqual((kind,notice['user_id']),('reminder',1))
        self.assertEqual(self.queues.lineup(10)['players'],old['players'])
        self.queues.mark_delivered(notice,kind,message_id=500)
        self.now+=300
        [(kind,removed)]=self.queues.finalize_due([10])
        self.assertEqual((kind,removed['user_id']),('inactive',1))

    def test_chat_during_grace_from_a_late_warning_keeps_the_same_seat(self):
        old=self.queues.join(10,1)
        self.now+=2100
        [(kind,reminder)]=self.queues.finalize_due([10])
        self.assertEqual(kind,'reminder')
        self.queues.mark_delivered(reminder,kind,message_id=500)
        self.now+=299
        self.assertTrue(self.queues.record_chat(10,1,posted_at=self.now))
        self.now+=1
        self.assertEqual(self.queues.finalize_due([10]),[])
        self.assertEqual(self.queues.lineup(10)['id'],old['id'])
        self.assertEqual(self.queues.lineup(10)['players'],old['players'])


@unittest.skipUnless(importlib.util.find_spec('discord'), 'Install Pycord to check inactivity pings')
class MogiInactivityPublishTest(unittest.IsolatedAsyncioTestCase):
    async def test_reminder_and_removal_tag_only_the_affected_player(self):
        from v2.mogi_discord import publish_mogi_update

        channel=SimpleNamespace(guild=SimpleNamespace(id=100),send=AsyncMock())
        channel.send.return_value=SimpleNamespace(id=500)
        bot=SimpleNamespace(get_channel=Mock(return_value=channel))
        queues=SimpleNamespace(reminder_current=Mock(return_value=True),rejoined_after_inactivity=Mock(return_value=False))
        state={'id':11,'channel_id':200,'user_id':222,'touched_at':10000}
        with patch('v2.mogi_discord.discord.TextChannel',SimpleNamespace):
            for kind,text in (
                ('reminder','<@222> Post in this channel within 5 minutes to keep your spot in the mogi.'),
                ('inactive','<@222> has been removed due to inactivity'),
            ):
                self.assertEqual(await publish_mogi_update(bot,100,{200:{'tier':'tier-all'}},queues,state,kind),500)
                args=channel.send.await_args
                self.assertEqual(args.args,(text,))
                self.assertEqual(args.kwargs['allowed_mentions'].to_dict(),{'parse':[],'users':[222]})
            queues.reminder_current.return_value=False
            self.assertEqual(await publish_mogi_update(bot,100,{200:{'tier':'tier-all'}},queues,state,'reminder'),0)
            self.assertEqual(channel.send.await_count,2)
            queues.rejoined_after_inactivity.return_value=True
            await publish_mogi_update(bot,100,{200:{'tier':'tier-all'}},queues,state,'inactive')
            self.assertIn('already rejoined',channel.send.await_args.args[0])
