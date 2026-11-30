"""Queue lifecycle against an isolated copy of the real V2 schema."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from v2.lab_ratings import LabRatings
from v2.lab_store import LabError, LabStore
from v2.mogi_queue import MogiQueues


class MogiQueueTest(unittest.TestCase):
    def setUp(self):
        directory=TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store=LabStore(Path(directory.name)/'test.sqlite3')
        LabRatings(self.store)
        with self.store.connect() as db:
            db.executemany('INSERT INTO players(user_id,name,verified_by) VALUES (?,?,900)',
                           [(i,'Player '+str(i)) for i in range(1,19)])
        self.now=100000
        self.queues=self.make_queue()

    def make_queue(self):
        return MogiQueues(self.store,clock=lambda:self.now,shuffle=lambda roster:roster.reverse())

    def fill(self, default=2, count=12):
        started=self.queues.start(10,1,default)
        self.assertEqual(started['players'],[])
        for user in range(1,count+1):
            self.queues.join(10,user)
        return self.queues.lineup(10)

    def test_fifo_capacity_and_live_mmr_exact_identity(self):
        self.fill(count=15)
        with self.store.connect() as db:
            season=db.execute("SELECT value FROM lab_settings WHERE key='current_season'").fetchone()[0]
            db.execute('INSERT INTO season_ratings VALUES (?,?,?,0)',(season,2,8791))
            db.execute("UPDATE players SET name='猫 kart' WHERE user_id=2")
        self.queues=self.make_queue()  # simulated restart
        lineup=self.queues.lineup(10)
        self.assertEqual([p['user_id'] for p in lineup['players']],list(range(1,16)))
        self.assertEqual(lineup['players'][1],dict(user_id=2,name='猫 kart',mmr=8791))
        self.assertIsNone(lineup['players'][0]['mmr'])
        with self.assertRaisesRegex(LabError,'standby slots'):self.queues.join(10,16)
        with self.assertRaisesRegex(LabError,'Verify'):self.queues.join(10,999)

    def test_only_one_active_queue_per_user_under_concurrent_joins(self):
        self.queues.start(10,1)
        self.queues.start(11,2)
        def join(channel):
            try:return self.queues.join(channel,3)['id']
            except LabError:return None
        with ThreadPoolExecutor(2) as pool:
            results=list(pool.map(join,(10,11)))
        self.assertEqual(sum(r is not None for r in results),1)
        with self.assertRaisesRegex(LabError,'active mogi'):self.queues.start(10,2)

    def test_dropall_leaves_the_callers_own_seat_across_enabled_tiers(self):
        self.fill(count=2)
        self.queues.start(11,1)
        with self.assertRaisesRegex(LabError,'not in an active queue'):
            self.queues.drop_all([11],1)
        self.assertEqual(self.queues.drop_all([10,11],1)['channel_id'],10)
        self.assertEqual([r['user_id'] for r in self.queues.lineup(10)['players']],[2])
        self.assertEqual(self.queues.lineup(11)['players'],[])
        with self.assertRaisesRegex(LabError,'not in an active queue'):
            self.queues.drop_all([10,11],1)

    def test_dropall_cannot_drop_a_finalized_starter_but_standby_can_leave(self):
        self.fill(count=13)
        self.now+=60
        self.queues.finalize_due([10])
        before=self.queues.teams(10)['teams']
        with self.assertRaisesRegex(LabError,'arrange a substitute'):
            self.queues.drop_all([10],1)
        self.assertEqual(len(self.queues.drop_all([10],13)['players']),12)
        self.assertEqual(self.queues.teams(10)['teams'],before)

    def test_full_notice_vote_deadline_change_vote_and_restart(self):
        state=self.fill(default=4,count=13)
        self.assertEqual(self.queues.finalize_due([10])[0][0],'full')
        self.queues.mark_delivered(state,'full')
        self.assertEqual(self.queues.finalize_due([10]),[])
        with self.assertRaisesRegex(LabError,'first 12'):self.queues.vote(10,13,3)
        self.queues.vote(10,1,2)
        self.queues.vote(10,1,4)
        self.queues.vote(10,2,3)
        self.now+=60
        with self.assertRaisesRegex(LabError,'no longer'):self.queues.vote(10,2,4)
        self.queues=self.make_queue()
        [(kind,result)]=self.queues.finalize_due([10])
        self.assertEqual(kind,'teams')
        self.assertEqual(result['team_size'],4)
        self.assertEqual(result['teams'],[[12,11,10,9],[8,7,6,5],[4,3,2,1]])
        self.assertEqual(self.queues.finalize_due([10])[0][1]['teams'],result['teams'])
        self.queues.mark_delivered(result,'teams')
        self.assertEqual(self.queues.finalize_due([10]),[])
        with self.store.connect() as db:
            for table in ('tables','rating_events','season_ratings'):
                self.assertEqual(db.execute(f'SELECT count(*) FROM {table}').fetchone()[0],0)

    def test_standby_promotion_invalidates_old_buttons_and_keeps_saved_teams(self):
        full=self.fill(count=15)
        self.queues.vote(10,1,1)
        promoted=self.queues.drop(10,1)
        self.assertEqual(promoted['promoted'],13)
        self.assertEqual(sum(promoted['vote_counts'].values()),0)
        with self.assertRaisesRegex(LabError,'no longer'):
            self.queues.vote(10,2,2,queue_id=full['id'],vote_round=full['vote_round'])
        self.queues.vote(10,13,3)
        self.now+=60
        self.queues.finalize_due([10])
        before=self.queues.teams(10)
        after=self.queues.remove(10,2)
        self.assertEqual(after['promoted'],14)
        self.assertEqual(after['teams'],[[14 if uid==2 else uid for uid in team] for team in before['teams']])
        self.assertEqual(self.queues.finalize_due([10])[0][0],'teams')

    def test_starter_departure_without_sub_reopens_and_rebuilds_vote(self):
        self.fill()
        dropped=self.queues.drop(10,1)
        self.assertTrue(dropped['reopened'])
        self.assertEqual(dropped['state'],'open')
        self.assertIsNone(dropped['teams'])
        again=self.queues.join(10,14)
        self.assertTrue(again['full_now'])
        self.assertGreater(again['vote_round'],1)

    def test_finalized_room_cannot_be_rerolled_by_starter_drop_or_remove_without_sub(self):
        self.fill()
        self.now+=60
        self.queues.finalize_due([10])
        before=self.queues.teams(10)['teams']
        with self.assertRaisesRegex(LabError,'arrange a substitute'):self.queues.drop(10,1)
        with self.assertRaisesRegex(LabError,'No standby'):self.queues.remove(10,1)
        self.assertEqual(self.queues.teams(10)['teams'],before)

    def test_waiting_expiry_and_checkin_and_full_room_end_permissions(self):
        self.fill(count=2)
        self.now+=29*60
        self.queues.touch(10,2)
        self.now+=60
        self.queues.finalize_due([10])
        self.assertEqual([r['user_id'] for r in self.queues.lineup(10)['players']],[2])
        self.now+=30*60
        self.queues.finalize_due([10])
        self.assertEqual(self.queues.active([10]),[])
        self.fill()
        with self.assertRaisesRegex(LabError,'40 minutes'):self.queues.end(10,1)
        self.now+=40*60
        with self.assertRaisesRegex(LabError,'40 minutes'):self.queues.end(10,18)
        self.assertEqual(self.queues.end(10,1)['state'],'closed')
        self.assertEqual(len(self.queues.lineup(10)['players']),12)
        self.queues.start(11,1)
        self.queues.join(11,1)

    def test_closed_and_stale_seasons_do_not_leak_into_new_queues(self):
        self.fill(count=2)
        self.store.start_lab_season('LAB-S2',900)
        self.assertEqual(self.queues.active([10]),[])
        with self.assertRaisesRegex(LabError,'No active'):self.queues.lineup(10)
        self.queues.start(10,1)
        self.assertEqual(len(self.queues.join(10,1)['players']),1)
