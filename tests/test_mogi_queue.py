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

    def make_queue(self, **options):
        return MogiQueues(self.store,clock=lambda:self.now,shuffle=lambda roster:roster.reverse(),**options)

    def fill(self, default=2, count=12):
        started=self.queues.start(10,1,default)
        self.assertEqual(started['players'],[])
        for user in range(1,count+1):
            self.queues.join(10,user)
        return self.queues.lineup(10)

    def draw_teams(self, count=12):
        self.fill(count=count)
        self.now += 60
        self.queues.finalize_due([10])
        return self.queues.teams(10)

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
        with self.assertRaisesRegex(LabError,'standby spots'):self.queues.join(10,16)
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
        self.now+=15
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

    def test_drop_wait_is_persistent_exact_and_chat_does_not_reset_it(self):
        self.now+=0.25
        self.fill(count=2)
        with self.assertRaisesRegex(LabError,'Wait 15 more seconds'):
            self.queues.drop(10,1)
        self.queues=self.make_queue()
        self.now+=14.75
        self.assertTrue(self.queues.record_chat(10,1,posted_at=self.now))
        with self.assertRaisesRegex(LabError,'Wait 1 more second'):
            self.queues.drop_all([10],1)
        self.now+=0.25
        self.queues.drop(10,1)
        self.queues.join(10,3)
        self.queues.remove(10,3)
        self.assertEqual([p['user_id'] for p in self.queues.lineup(10)['players']],[2])

    def test_migration_does_not_add_a_drop_wait_to_an_existing_seat(self):
        self.fill(count=2)
        with self.store.connect() as db:
            db.execute('ALTER TABLE mogi_players DROP COLUMN drop_after')
        self.queues=self.make_queue()
        self.assertEqual([p['user_id'] for p in self.queues.drop(10,1)['players']],[2])

    def test_queue_buttons_cannot_change_another_queue_even_in_the_same_channel(self):
        self.fill(count=2)
        old=self.queues.lineup(10)['id']
        self.queues.end(10,18,privileged=True)
        with self.assertRaisesRegex(LabError,'older mogi'):
            self.queues.lineup(10,expected_queue_id=old)
        new=self.queues.start(10,18)['id']
        self.queues.join(10,1,expected_queue_id=new)
        with self.assertRaisesRegex(LabError,'older mogi'):
            self.queues.join(10,3,expected_queue_id=old,can_host=True)
        self.now+=15
        with self.assertRaisesRegex(LabError,'older mogi'):
            self.queues.drop(10,1,expected_queue_id=old)
        self.assertEqual([p['user_id'] for p in self.queues.lineup(10)['players']],[1])

    def test_can_host_can_create_or_upgrade_a_seat_without_moving_it(self):
        q=self.queues.start(10,18)
        self.queues.join(10,1)
        host=self.queues.join(10,2,can_host=True)
        self.assertEqual(host['hosts'],[2])
        self.queues=self.make_queue()
        updated=self.queues.join(10,1,expected_queue_id=q['id'],can_host=True)
        self.assertTrue(updated['host_changed'])
        self.assertEqual(updated['hosts'],[1,2])
        self.assertEqual([p['user_id'] for p in updated['players']],[1,2])
        with self.assertRaisesRegex(LabError,'already volunteered'):
            self.queues.join(10,1,can_host=True)
        self.now+=15
        self.assertEqual(self.queues.drop(10,1)['hosts'],[2])

    def test_saved_room_choices_are_tier_scoped_and_show_finished_status(self):
        old=self.draw_teams()
        self.queues.esn(10,18,old['id'])
        self.assertEqual(self.queues.rooms(11),[])
        [current]=self.queues.rooms(10,playing_only=True)
        self.assertEqual(current['id'],old['id'])
        self.assertEqual(current['handed_off_at'],self.now)
        self.assertEqual(current['state'],'playing')
        self.queues.finish(10,old['id'],18)
        self.assertEqual(self.queues.rooms(10,playing_only=True),[])
        self.assertEqual(self.queues.rooms(10)[0]['state'],'closed')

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

    def test_vote_migration_preserves_and_versions_existing_votes(self):
        self.fill()
        self.assertTrue(self.queues.vote(10,1,2)['vote_recorded'])
        with self.store.connect() as db:
            db.execute('ALTER TABLE mogi_votes DROP COLUMN interaction_id')
        self.queues=self.make_queue()
        self.assertEqual(self.queues.lineup(10)['vote_counts'][2],1)
        self.assertTrue(self.queues.vote(10,1,3)['vote_recorded'])
        self.assertTrue(self.queues.vote(10,1,4,interaction_id=2**60)['vote_recorded'])
        self.queues=self.make_queue()
        stale=self.queues.vote(10,1,1)
        self.assertFalse(stale['vote_recorded'])
        self.assertEqual(stale['vote_counts'],{1:0,2:0,3:0,4:1})

    def test_live_vote_tally_message_and_switched_votes_survive_restart(self):
        self.fill()
        [(kind, full)] = self.queues.finalize_due([10])
        self.assertEqual(kind,'full')
        self.queues.mark_delivered(full,'full',message_id=False)
        self.assertEqual(self.queues.finalize_due([10])[0][0],'full')
        message_id = 2**60
        self.queues.mark_delivered(full,'full',message_id=message_id)
        self.queues.vote(10,1,1,interaction_id=message_id+2)
        self.queues.vote(10,1,4,interaction_id=message_id+3)
        self.queues.vote(10,2,2,interaction_id=message_id+4)

        self.queues = self.make_queue()
        [(kind,tally)] = self.queues.finalize_due([10])
        self.assertEqual(kind,'vote_tally')
        self.assertEqual(tally['vote_message_id'],message_id)
        self.assertEqual(tally['vote_counts'],{1:0,2:1,3:0,4:1})
        self.assertEqual(tally['full_sent'],full['vote_round'])
        self.queues.mark_delivered(tally,'vote_tally')
        self.assertEqual(self.queues.finalize_due([10]),[(kind,tally)])
        self.now = full['vote_deadline']
        [(kind, _)] = self.queues.finalize_due([10])
        self.assertEqual(kind,'teams')

    def test_live_vote_tally_column_migration_keeps_legacy_deliveries(self):
        full = self.fill()
        self.queues.mark_delivered(full,'full')
        self.queues.vote(10,1,3)
        with self.store.connect() as db:
            db.execute('ALTER TABLE mogi_queues DROP COLUMN vote_message_id')
        self.queues = self.make_queue()
        state = self.queues.lineup(10)
        self.assertEqual(state['vote_counts'][3],1)
        self.assertEqual(state['full_sent'],full['vote_round'])
        self.assertIsNone(state['vote_message_id'])
        self.assertEqual(self.queues.finalize_due([10]),[])

    def test_old_or_duplicate_full_delivery_cannot_relink_active_poll(self):
        first = self.fill(count=13)
        self.queues.mark_delivered(first,'full',message_id=501)
        second = self.queues.remove(10,1)
        self.assertEqual(second['vote_round'],first['vote_round']+1)
        self.assertIsNone(second['vote_message_id'])
        self.queues.mark_delivered(first,'full',message_id=502)
        [(kind,notice)] = self.queues.finalize_due([10])
        self.assertEqual(kind,'full')
        self.assertIsNone(notice['vote_message_id'])
        self.queues.mark_delivered(notice,'full',message_id=503)
        self.queues.mark_delivered(notice,'full',message_id=504)
        [(kind,tally)] = self.queues.finalize_due([10])
        self.assertEqual(kind,'vote_tally')
        self.assertEqual(tally['vote_message_id'],503)

    def test_vote_interaction_ids_ignore_duplicate_and_out_of_order_delivery(self):
        state=self.fill(count=13)
        context={'queue_id':state['id'],'vote_round':state['vote_round']}
        recent=2**60+2
        latest=self.queues.vote(10,1,3,interaction_id=recent,**context)
        self.assertTrue(latest['vote_recorded'])
        for duplicate_or_older in [recent,recent-1]:
            ignored=self.queues.vote(10,1,2,interaction_id=duplicate_or_older,**context)
            self.assertFalse(ignored['vote_recorded'])
            self.assertEqual(ignored['vote_counts'],{1:0,2:0,3:1,4:0})
        replacement=self.queues.vote(10,1,4,interaction_id=recent+1,**context)
        self.assertTrue(replacement['vote_recorded'])
        self.assertEqual(replacement['vote_counts'],{1:0,2:0,3:0,4:1})

    def test_versioned_votes_still_require_current_context_and_eligible_player(self):
        state=self.fill(count=13)
        context={'queue_id':state['id'],'vote_round':state['vote_round']}
        self.queues.vote(10,1,2,interaction_id=101,**context)
        for wrong in [{'queue_id':state['id']+1},{'vote_round':state['vote_round']-1}]:
            with self.assertRaisesRegex(LabError,'vote is no longer open'):
                self.queues.vote(10,1,3,interaction_id=102,**{**context,**wrong})
        with self.assertRaisesRegex(LabError,'first 12'):
            self.queues.vote(10,13,3,interaction_id=103,**context)
        self.now+=60
        with self.assertRaisesRegex(LabError,'vote is no longer open'):
            self.queues.vote(10,1,3,interaction_id=104,**context)
        self.assertEqual(self.queues.lineup(10)['vote_counts'],{1:0,2:1,3:0,4:0})

    def test_first_twelve_cannot_drop_once_the_vote_opens(self):
        waiting = self.fill(count=11)
        self.now += 15  # Existing starters were already eligible to drop.
        self.queues.join(10,12)
        self.queues.join(10,13)
        self.queues.vote(10,1,3)
        original = self.queues.lineup(10)
        self.assertEqual(original['state'],'full')
        self.assertIsNone(original['teams'])
        for drop in (lambda: self.queues.drop(10,1),
                     lambda: self.queues.drop(10,1,expected_queue_id=waiting['id']),
                     lambda: self.queues.drop_all([10,11],1),
                     lambda: self.queues.drop(10,12)):
            with self.assertRaisesRegex(LabError,'lineup is locked'):
                drop()
        self.assertEqual(self.queues.lineup(10),original)
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM mogi_rejoin_delays').fetchone()[0],0)

        self.now += 15
        standby_left = self.queues.drop(10,13)
        self.assertEqual([p['user_id'] for p in standby_left['players']],list(range(1,13)))
        for key in ('vote_round','vote_deadline','vote_counts'):
            self.assertEqual(standby_left[key],original[key])
        with self.assertRaisesRegex(LabError,'lineup is locked'):
            self.queues.drop(10,1)

    def test_operator_standby_promotion_invalidates_old_buttons_and_keeps_saved_teams(self):
        full=self.fill(count=15)
        self.queues.vote(10,1,1)
        self.now+=15
        promoted=self.queues.remove(10,1)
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

    def test_balanced_draw_uses_current_season_mmr_and_freezes_the_display_basis(self):
        queued=self.fill(count=13)
        baseline=self.queues.unplaced_mmr
        with self.store.connect() as db:
            db.executemany('INSERT INTO season_ratings VALUES (?,?,?,0)',
                           [(queued['season'],uid,8000 if uid<=6 else baseline) for uid in range(1,12)]
                           + [(queued['season'],13,9500)])
        self.now+=60
        [(kind,saved)]=self.queues.finalize_due([10])
        self.assertEqual(kind,'teams')
        self.assertEqual(saved['unplaced_mmr'],baseline)
        self.assertEqual(set(saved['team_mmr']),set(range(1,13)))
        self.assertIsNone(saved['team_mmr'][12])
        self.assertEqual([sum(baseline if saved['team_mmr'][uid] is None else saved['team_mmr'][uid]
                              for uid in team) for team in saved['teams']],[8000+baseline]*6)

        with self.store.connect() as db:
            db.execute('UPDATE season_ratings SET mmr=9100 WHERE user_id=2')
            db.execute('UPDATE season_ratings SET mmr=9600 WHERE user_id=13')
        self.queues=self.make_queue()
        resumed=self.queues.teams(10)
        self.assertEqual(resumed['team_mmr'],saved['team_mmr'])
        self.assertEqual(resumed['players'][1]['mmr'],9100)  # /list stays current.
        substituted=self.queues.remove(10,1)
        self.assertEqual(substituted['teams'],[[13 if uid==1 else uid for uid in team] for team in saved['teams']])
        self.assertEqual(substituted['team_mmr'],{uid:mmr for uid,mmr in saved['team_mmr'].items() if uid!=1}|{13:9600})

    def test_random_draw_ignores_balance_and_preserves_saved_teams_after_mode_change(self):
        self.queues=self.make_queue(team_draw='random')
        queued=self.fill(count=13)
        baseline=self.queues.unplaced_mmr
        ratings={uid:8000 if uid<=6 else 3000 for uid in range(1,12)}
        with self.store.connect() as db:
            db.executemany('INSERT INTO season_ratings VALUES (?,?,?,0)',
                           [(queued['season'],uid,mmr) for uid,mmr in ratings.items()]
                           + [(queued['season'],13,9500)])
        self.now+=60
        [(kind,saved)]=self.queues.finalize_due([10])
        self.assertEqual(kind,'teams')
        # The injected shuffle reverses the starting 12. The ranked pairs are
        # intentionally uneven; an MMR-balanced draw would split high and low.
        self.assertEqual(saved['teams'],[[12,11],[10,9],[8,7],[6,5],[4,3],[2,1]])
        self.assertEqual(saved['team_mmr'],ratings|{12:None})
        self.assertEqual(saved['unplaced_mmr'],baseline)
        self.assertEqual(saved['players'][-1]['user_id'],13)

        self.queues.mark_delivered(saved,kind)
        with self.store.connect() as db:
            db.execute('UPDATE season_ratings SET mmr=9100 WHERE user_id=2')
            db.execute('UPDATE season_ratings SET mmr=9600 WHERE user_id=13')
        self.queues=self.make_queue(team_draw='balanced')
        self.assertEqual(self.queues.finalize_due([10]),[])
        resumed=self.queues.teams(10)
        self.assertEqual(resumed['teams'],saved['teams'])
        self.assertEqual(resumed['team_mmr'],saved['team_mmr'])
        self.assertEqual(resumed['players'][1]['mmr'],9100)
        substituted=self.queues.remove(10,1)
        self.assertEqual(substituted['teams'],saved['teams'][:-1]+[[2,13]])
        self.assertEqual(substituted['team_mmr'],{uid:mmr for uid,mmr in saved['team_mmr'].items() if uid!=1}|{13:9600})

    def test_ffa_shuffles_the_players_in_either_team_draw_mode(self):
        for mode in ('balanced','random'):
            with self.subTest(team_draw=mode):
                self.queues=self.make_queue(team_draw=mode)
                self.fill(default=1,count=13)
                self.now+=60
                self.queues.finalize_due([10])
                state=self.queues.teams(10)
                self.assertEqual(state['teams'],[[uid] for uid in range(12,0,-1)])
                self.assertEqual(state['team_mmr'],dict.fromkeys(range(1,13)))
                self.queues.end(10,18,privileged=True)

    def test_rating_snapshot_upgrade_preserves_an_existing_draw(self):
        original=self.draw_teams()
        with self.store.connect() as db:
            db.execute('ALTER TABLE mogi_queues DROP COLUMN team_ratings')
            db.execute('INSERT INTO season_ratings VALUES (?,?,?,0)',(original['season'],1,7832))
        self.queues=self.make_queue()
        state=self.queues.teams(10)
        self.assertEqual(state['teams'],original['teams'])
        self.assertIsNone(state['team_mmr'])
        self.assertEqual(state['players'][0]['mmr'],7832)

    def test_operator_removal_without_sub_during_vote_reopens_and_rebuilds_vote(self):
        self.fill()
        self.now+=15
        dropped=self.queues.remove(10,1)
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

    def test_full_room_end_permissions(self):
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

    def test_esn_preserves_draw_and_bars_racers_until_explicitly_finished(self):
        old=self.draw_teams(count=15)
        with self.assertRaises(LabError):
            self.queues.esn(10,1,old['id'])
        with self.assertRaises(LabError):
            self.queues.esn(10,16,old['id']+1)
        self.assertEqual(self.queues.lineup(10)['id'],old['id'])
        new=self.queues.esn(10,13,old['id'])
        self.assertEqual(new['previous_id'],old['id'])
        self.assertEqual(new['players'],[])
        self.assertNotEqual(new['id'],old['id'])
        self.queues=self.make_queue()
        playing=self.queues.room(10,old['id'])
        self.assertEqual(playing['state'],'playing')
        self.assertEqual(playing['players'],old['players'])
        self.assertEqual(playing['teams'],old['teams'])
        self.assertEqual(self.queues.lineup(10)['id'],new['id'])
        self.queues.join(10,13)  # Old standbys are free to queue.
        self.queues.start(11,18)
        for channel in (10,11):
            with self.assertRaises(LabError):
                self.queues.join(channel,1)
        with self.assertRaisesRegex(LabError,'older mogi'):
            self.queues.drop(10,1,expected_queue_id=old['id'])
        with self.assertRaises(LabError):
            self.queues.drop(10,1)
        with self.assertRaises(LabError):
            self.queues.drop_all([10,11],1)
        self.assertEqual(self.queues.room(10,old['id']),playing)
        with self.assertRaises(LabError):
            self.queues.room(11,old['id'])
        with self.assertRaises(LabError):
            self.queues.finish(11,old['id'],16)
        self.queues.finish(10,old['id'],16)
        self.assertEqual(self.queues.room(10,old['id'])['state'],'closed')
        self.assertEqual(self.queues.room(10,old['id'])['teams'],old['teams'])
        self.assertEqual(self.queues.lineup(10)['id'],new['id'])
        self.assertEqual([row['user_id'] for row in self.queues.join(10,1)['players']],[13,1])

    def test_esn_only_rotates_one_finalized_room_under_concurrent_commands(self):
        old=self.fill()
        with self.assertRaises(LabError):
            self.queues.esn(10,16,old['id'])
        self.now+=60
        self.queues.finalize_due([10])

        def handoff(user_id):
            try:
                return self.queues.esn(10,user_id,old['id'])['id']
            except LabError:
                return None

        with ThreadPoolExecutor(2) as pool:
            results=list(pool.map(handoff,(16,17)))
        [new_id]=[value for value in results if value is not None]
        self.assertEqual(self.queues.lineup(10)['id'],new_id)
        self.assertEqual(self.queues.room(10,old['id'])['state'],'playing')
        self.queues.end(10,16,privileged=True)
        self.assertEqual(self.queues.room(10,old['id'])['state'],'playing')

    def test_recruit_cooldown_survives_queue_recreation_and_bot_restart(self):
        self.fill(count=2)
        self.assertEqual(self.queues.recruit(10,'tier-all')['needed'],10)
        self.queues.end(10,1,privileged=True)
        self.queues=self.make_queue()
        self.queues.start(10,1)
        self.queues.start(11,1)
        self.assertEqual(self.queues.recruit(11,'tier-c')['needed'],12)
        self.now+=299
        with self.assertRaises(LabError):
            self.queues.recruit(10,'tier-all')
        with self.assertRaises(LabError):
            self.queues.recruit(11,'tier-all')  # A tier's cooldown follows it if its channel changes.
        self.now+=1
        self.assertEqual(self.queues.recruit(10,'tier-all')['needed'],12)
        with self.assertRaises(LabError):
            self.queues.recruit(10,'tier-all')
        for uid in range(1,13):
            self.queues.join(10,uid)
        self.now+=300
        with self.assertRaises(LabError):
            self.queues.recruit(10,'tier-all')

    def test_first_join_starts_one_queue_even_with_concurrent_calls(self):
        with self.assertRaisesRegex(LabError,'Verify'):
            self.queues.join(10,999)
        self.assertEqual(self.queues.active([10]),[])
        with ThreadPoolExecutor(2) as pool:
            outcomes=list(pool.map(lambda uid:self.queues.join(10,uid),(1,2)))
        self.assertEqual(sum(result['auto_started'] for result in outcomes),1)
        self.assertEqual(len({result['id'] for result in outcomes}),1)
        [old]=self.queues.active([10])
        self.assertCountEqual([row['user_id'] for row in old['players']],[1,2])
        self.queues.end(10,18,privileged=True)
        with self.assertRaises(LabError):
            self.queues.join(10,3,expected_queue_id=old['id'])
        self.assertEqual(self.queues.active([10]),[])
        new=self.queues.join(10,3,can_host=True)
        self.assertTrue(new['auto_started'])
        self.assertNotEqual(new['id'],old['id'])
        self.assertEqual(new['hosts'],[3])

    def test_idle_warning_uses_only_the_waiting_players_own_tier_chat(self):
        self.fill(count=2)
        self.queues.start(11,18)
        self.now+=1499
        self.assertFalse(self.queues.record_chat(10,18,posted_at=self.now))
        self.assertFalse(self.queues.record_chat(11,1,posted_at=self.now))
        self.assertTrue(self.queues.record_chat(10,2,posted_at=self.now))
        self.assertEqual(self.queues.finalize_due([10,11]),[])
        self.assertEqual(len(self.queues.lineup(10)['players']),2)
        self.queues=self.make_queue()
        self.now+=1
        self.assertFalse(self.queues.record_chat(10,2,posted_at=self.now-2))
        [(kind,notice)]=self.queues.finalize_due([10,11])
        self.assertEqual((kind,notice['user_id']),('reminder',1))
        self.queues.mark_delivered(notice,kind,message_id=500)
        self.now+=299
        self.assertEqual(self.queues.finalize_due([10,11]),[])
        self.now+=1
        self.assertFalse(self.queues.record_chat(10,1,posted_at=self.now))
        [(kind,notice)]=self.queues.finalize_due([10,11])
        self.assertEqual((kind,notice['user_id']),('inactive',1))
        self.queues.mark_delivered(notice,kind)
        self.assertEqual([r['user_id'] for r in self.queues.lineup(10)['players']],[2])
        self.assertEqual(self.queues.lineup(11)['state'],'closed')
        self.now+=1199
        [(kind,notice)]=self.queues.finalize_due([10,11])
        self.assertEqual((kind,notice['user_id']),('reminder',2))
        self.queues.mark_delivered(notice,kind,message_id=501)
        self.now+=300
        [(kind,notice)]=self.queues.finalize_due([10,11])
        self.assertEqual((kind,notice['user_id']),('inactive',2))
        self.assertEqual(self.queues.active([10,11]),[])
        self.assertTrue(self.queues.join(10,1)['auto_started'])

    def test_chat_expiry_does_not_remove_starters_or_standbys_from_full_room(self):
        saved=self.draw_teams(count=15)
        self.queues.mark_delivered(saved,'teams')
        self.now+=1800
        self.assertFalse(self.queues.record_chat(10,1,posted_at=self.now))
        self.assertEqual(self.queues.finalize_due([10]),[])
        self.assertEqual(self.queues.lineup(10)['players'],saved['players'])
        self.assertEqual(self.queues.teams(10)['teams'],saved['teams'])

    def test_upgrade_timing_migration_preserves_existing_seats_once(self):
        original=self.fill(count=2)
        with self.store.connect() as db:
            db.execute('DROP TABLE mogi_schema_changes')  # Pre-upgrade database.
        self.now+=10*60
        self.queues=self.make_queue()
        self.assertEqual(self.queues.finalize_due([10]),[])
        self.assertEqual(self.queues.lineup(10)['players'],original['players'])
        self.now+=1499
        self.queues=self.make_queue()
        self.assertEqual(self.queues.finalize_due([10]),[])
        self.assertEqual(self.queues.lineup(10)['id'],original['id'])
        self.now+=1
        notices=self.queues.finalize_due([10])
        self.assertCountEqual([(kind,row['user_id']) for kind,row in notices],
                              [('reminder',1),('reminder',2)])
        for index,(kind,notice) in enumerate(notices):
            self.queues.mark_delivered(notice,kind,message_id=500+index)
        self.now+=300
        self.assertCountEqual([(kind,row['user_id']) for kind,row in self.queues.finalize_due([10])],
                              [('inactive',1),('inactive',2)])
        self.assertEqual(self.queues.active([10]),[])

    def test_thresholds_are_once_per_queue_and_survive_restart_and_roster_flapping(self):
        old=self.fill(count=5)
        self.assertEqual(self.queues.finalize_due([10]),[])
        self.queues.join(10,6)
        [(kind,half)]=self.queues.finalize_due([10])
        self.assertEqual((kind,half['needed']),('threshold',6))
        self.assertTrue(self.queues.threshold_current(half))
        self.queues=self.make_queue()
        [(kind,retried)]=self.queues.finalize_due([10])
        self.assertEqual((retried['id'],retried['needed']),(old['id'],6))
        self.queues.mark_delivered(retried,kind)
        self.queues=self.make_queue()
        self.now+=15
        self.queues.drop(10,6)
        self.now+=15
        self.queues.join(10,6)
        self.assertEqual(self.queues.finalize_due([10]),[])
        for uid in range(7,12):
            self.queues.join(10,uid)
        [(kind,almost)]=self.queues.finalize_due([10])
        self.assertEqual((kind,almost['needed']),('threshold',1))
        self.assertTrue(self.queues.threshold_current(almost))
        self.queues.join(10,12)
        self.assertFalse(self.queues.threshold_current(almost))
        self.queues.mark_delivered(almost,kind)
        self.assertEqual([kind for kind,_ in self.queues.finalize_due([10])],['full'])
        self.queues.end(10,18,privileged=True)
        for uid in range(1,7):
            self.queues.join(10,uid)
        [(kind,fresh)]=self.queues.finalize_due([10])
        self.assertEqual((kind,fresh['needed']),('threshold',6))
        self.assertNotEqual(fresh['id'],old['id'])

    def test_full_room_auto_closes_at_two_hours_and_releases_members(self):
        room=self.draw_teams(count=15)
        self.queues.mark_delivered(room,'teams')
        self.now=room['full_at']+120*60-1
        self.assertEqual(self.queues.finalize_due([10]),[])
        self.assertEqual(self.queues.lineup(10)['state'],'full')
        self.now+=1
        [(kind,notice)]=self.queues.finalize_due([10])
        self.assertEqual(kind,'closed')
        self.assertFalse(notice['was_playing'])
        self.assertEqual(self.queues.active([10]),[])
        self.assertEqual(self.queues.lineup(10)['teams'],room['teams'])
        self.queues=self.make_queue()
        self.assertEqual(self.queues.finalize_due([10])[0][1]['id'],room['id'])
        self.queues.mark_delivered(notice,kind)
        self.assertEqual(self.queues.finalize_due([10]),[])
        self.queues.start(10,1)
        self.assertEqual(len(self.queues.join(10,1)['players']),1)

    def test_parked_room_auto_close_does_not_close_the_new_queue(self):
        parked=self.draw_teams()
        self.queues.mark_delivered(parked,'teams')
        self.now=parked['full_at']+119*60
        new=self.queues.esn(10,16,parked['id'])
        self.queues.join(10,16)
        self.now+=60
        [(kind,notice)]=self.queues.finalize_due([10])
        self.assertEqual(kind,'closed')
        self.assertTrue(notice['was_playing'])
        self.assertEqual(notice['id'],parked['id'])
        self.assertEqual(self.queues.room(10,parked['id'])['state'],'closed')
        self.assertEqual(self.queues.lineup(10)['id'],new['id'])
        self.assertEqual([row['user_id'] for row in self.queues.join(10,1)['players']],[16,1])

    def test_stale_handoff_releases_racers_without_posting_to_a_disabled_route(self):
        old=self.draw_teams()
        self.queues.esn(10,18,old['id'])
        self.now=old['full_at']+120*60
        self.queues.start(11,18)
        self.assertEqual(self.queues.finalize_due([11]),[])
        self.assertEqual(self.queues.room(10,old['id'])['state'],'closed')
        self.assertEqual(self.queues.join(11,1)['players'][0]['user_id'],1)
