"""Voluntary-drop rejoin cooldown against a real isolated SQLite store."""
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from v2.lab_ratings import LabRatings
from v2.lab_store import LabError, LabStore
from v2.mogi_queue import MogiQueues


class MogiDropCooldownTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = LabStore(Path(directory.name)/'test.sqlite3')
        LabRatings(self.store)
        with self.store.connect() as db:
            db.executemany('INSERT INTO players(user_id,name,verified_by) VALUES (?,?,900)',
                           [(1,'Canonical'),(2,'Another player')])
        self.now = 100000.25
        self.queues = self._boot()

    def _boot(self):
        return MogiQueues(self.store,clock=lambda:self.now)

    def test_drop_has_persistent_exact_cross_tier_rejoin_delay(self):
        first = self.queues.join(10,1)
        self.now += 15
        result = self.queues.drop(10,1,expected_queue_id=first['id'])
        self.assertEqual(result['dropped'],{'user_id':1,'name':'Canonical'})
        self.assertEqual(result['players'],[])
        with self.assertRaisesRegex(LabError,'Wait 15 more seconds before joining'):
            self.queues.join(10,1)
        with self.assertRaisesRegex(LabError,'Wait 15 more seconds before joining'):
            self.queues.join(10,1,expected_queue_id=first['id'],can_host=True)
        self.queues = self._boot()
        self.now += 14.75
        with self.assertRaisesRegex(LabError,'Wait 1 more second before joining'):
            self.queues.join(11,1,can_host=True)
        self.assertEqual(self.queues.active([11]),[])
        self.assertTrue(self.queues.join(11,2)['auto_started'])
        self.now += 0.25
        result = self.queues.join(11,1,can_host=True)
        self.assertEqual([p['user_id'] for p in result['players']],[2,1])
        self.assertEqual(result['hosts'],[1])

    def test_drop_all_bars_rejoin_even_if_a_different_queue_is_opened(self):
        original = self.queues.join(10,1)
        self.now += 15
        dropped = self.queues.drop_all([10,11],1)
        self.assertEqual(dropped['dropped'],{'user_id':1,'name':'Canonical'})
        self.queues.end(10,2,privileged=True)
        new = self.queues.start(10,2)
        self.assertNotEqual(original['id'],new['id'])
        with self.assertRaisesRegex(LabError,'before joining'):
            self.queues.join(10,1,expected_queue_id=new['id'])
        self.assertEqual(self.queues.lineup(10)['players'],[])
        self.now += 15
        self.assertEqual(self.queues.join(10,1)['players'][0]['user_id'],1)

    def test_staff_removal_and_inactivity_do_not_impose_a_rejoin_delay(self):
        self.queues.join(10,1)
        result = self.queues.remove(10,1)
        self.assertEqual(result['dropped'],{'user_id':1,'name':'Canonical'})
        self.assertEqual(self.queues.join(11,1)['players'][0]['user_id'],1)
        self.now += 1500
        [(kind,notice)] = self.queues.finalize_due([10,11])
        self.assertEqual(kind,'reminder')
        self.queues.mark_delivered(notice,kind,message_id=500)
        self.now += 301  # Reminder timestamps round up to grant the full grace period.
        self.queues.finalize_due([10,11])
        self.assertEqual(self.queues.join(10,1)['players'][0]['user_id'],1)

    def test_failed_drop_does_not_create_a_rejoin_delay(self):
        self.queues.join(10,1)
        with self.assertRaisesRegex(LabError,'Wait 15 more seconds before dropping'):
            self.queues.drop(10,1)
        self.queues.end(10,2,privileged=True)
        self.assertEqual(self.queues.join(11,1)['players'][0]['user_id'],1)
