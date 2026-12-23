"""Account transfer regressions against a temporary database with real workflows."""
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from v2.account_transfer import AccountTransfers
from v2.countries import player_countries, set_country
from v2.flag_requests import FlagRequests
from v2.lab_ratings import LabRatings
from v2.lab_store import LabError, LabStore
from v2.loss_reductions import LossReductions
from v2.member_sync import MemberSync
from v2.moderation import Moderation
from v2.mogi_queue import DROP_DELAY_SECONDS, REJOIN_DELAY_SECONDS, WARN_AFTER_SECONDS, WARNING_GRACE_SECONDS, MogiQueues
from v2.registry_import import apply_plan, make_plan
from v2.statistics import read_player_statistics


OLD, NEW, ACTOR = 12, 120, 900
LEGACY = 13
NAME = 'ねこ 🏁'
REASON = 'Verified replacement Discord account'
PROFILE = 'https://mkcentral.com/registry/players/profile?id='
EVIDENCE = 'https://discord.com/channels/1/2/3'


class AccountTransferTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = LabStore(Path(temp.name) / 'transfer.sqlite3')
        self.ratings = LabRatings(self.store)
        self.moderation = Moderation(self.store)
        self.member_sync = MemberSync(self.store, self.ratings, self.moderation, None, {})
        self.flags = FlagRequests(self.store)
        self.transfers = AccountTransfers(self.store)
        self.now = 100000
        self.queues = MogiQueues(self.store, clock=lambda: self.now,
                                shuffle=lambda roster: roster.reverse())
        self.verification = self.store.request_verify(OLD, PROFILE + '4712')
        self.store.review(self.verification, 901, True, NAME, mkc_country='JP')
        with self.store.connect() as db:
            db.executemany('INSERT INTO players(user_id,mkc_id,name,verified_by) VALUES (?,?,?,?)',
                           [(uid, uid, f'P{uid}', OLD if uid == 1 else 901) for uid in range(1, OLD)])
            db.executemany('INSERT INTO lab_seasons(name,started_by) VALUES (?,?)',
                           [('S8', 901), ('S9', 901)])
            db.execute("UPDATE lab_settings SET value='S9' WHERE key='current_season'")
            db.executemany("INSERT INTO season_ratings(season,user_id,mmr) VALUES ('S9',?,6000)",
                           [(uid,) for uid in range(1, OLD + 1)])
            db.execute("INSERT INTO season_ratings(season,user_id,mmr,revision) VALUES ('S8',?,5432,26)", (OLD,))

    def rows(self, sql, params=()):
        with self.store.connect() as db:
            return [tuple(row) for row in db.execute(sql, params)]

    def preview(self, old=OLD, new=NEW, *, replace=False, review_flags=False):
        return self.transfers.preview(old, new, ACTOR, REASON, replace_unused_profile=replace,
                                      review_flag_history=review_flags)

    def transfer(self, digest=None, *, old=OLD, new=NEW, replace=False, review_flags=False):
        if digest is None:
            digest = self.preview(old, new, replace=replace, review_flags=review_flags)['digest']
        return self.transfers.apply(old, new, ACTOR, REASON, digest, replace_unused_profile=replace,
                                    review_flag_history=review_flags)

    def seed_legacy_player(self):
        with self.store.connect() as db:
            db.execute("INSERT INTO players(user_id,name,verified_by) VALUES (?,'Legacy player',901)", (LEGACY,))
            db.execute("INSERT INTO season_ratings(season,user_id,mmr,revision) VALUES ('S9',?,5372,9)", (LEGACY,))

    def register_replacement(self, *, uid=NEW, mkc=9912, name='Replacement', country=''):
        request = self.store.request_verify(uid, PROFILE + str(mkc))
        self.store.review(request, 902, True, name, mkc_country=country)
        return request

    def submit_table(self, reporter=OLD):
        scores = [100, 100, 90, 90, 85, 85, 80, 80, 70, 70, 67, 67]
        return self.store.submit_table(reporter, 2,
                                       json.dumps([(NAME if i == OLD else f'P{i}', score)
                                                   for i, score in enumerate(scores, 1)]), evidence=EVIDENCE)

    def submit_fixture_table(self, last_player, *, penultimate_player='P11', replaces=None, reporter=904):
        names = [*(f'P{i}' for i in range(1, 11)), penultimate_player, last_player]
        scores = [100, 100, 90, 90, 85, 85, 80, 80, 70, 70, 67, 67]
        return self.store.submit_table(reporter, 2, json.dumps(list(zip(names, scores))),
                                       evidence=EVIDENCE, replaces_table_id=replaces)

    def submit_and_apply_fixture_table(self, last_player, *, penultimate_player='P11', replaces=None):
        table = self.submit_fixture_table(last_player, penultimate_player=penultimate_player, replaces=replaces)
        if replaces is not None:
            preview = self.ratings.review_preview(table)
            self.ratings.apply(table, 905, preview['digest'], review_pending=True)
        else:
            preview = self.ratings.preview(table, routine=True)
            self.ratings.apply(table, 904, preview['digest'], routine=True)
        return table

    def reverse_fixture_table(self, table):
        request = self.ratings.request_reversal(table, 905, 'Original submission listed the wrong account', EVIDENCE)
        self.ratings.approve_reversal(request, 906, self.ratings.reversal_preview(request)['digest'])
        return request

    def prepare_destination_correction(self, *, replay=True, country=''):
        self.seed_legacy_player()
        self.register_replacement(country=country)
        original = self.submit_and_apply_fixture_table('Replacement')
        request = self.reverse_fixture_table(original)
        if replay:
            self.submit_and_apply_fixture_table(NAME, replaces=original)
        return original, request

    def fill_room(self, channel, roster, *, vote_user):
        self.queues.start(channel, vote_user)
        for uid in roster:
            self.queues.join(channel, uid)
        self.queues.vote(channel, vote_user, 2, interaction_id=503)
        self.now += 60
        self.queues.finalize_due([channel])
        return self.queues.teams(channel)['id']

    def create_inactive_notice(self, channel, *, keep_waiter=None):
        joined = self.queues.join(channel, NEW)
        self.now += WARN_AFTER_SECONDS
        [(kind, warning)] = self.queues.finalize_due([channel])
        self.assertEqual((kind, warning['user_id']), ('reminder', NEW))
        self.queues.mark_delivered(warning, kind, message_id=501)
        if keep_waiter is not None:
            self.queues.join(channel, keep_waiter)
        self.now += WARNING_GRACE_SECONDS
        [(kind, notice)] = self.queues.finalize_due([channel])
        self.assertEqual((kind, notice['id'], notice['user_id']), ('inactive', joined['id'], NEW))
        return notice

    def test_transfers_history_and_closed_room_without_rewriting_actors_or_balances(self):
        table_id = self.submit_table()
        self.ratings.apply(table_id, OLD, self.ratings.preview(table_id, True)['digest'], True)
        disputed = self.store.flag_table(table_id, OLD, 'Double check the result')
        self.store.resolve_flag(disputed, 901, False, 'Evidence matches')
        refunds = LossReductions(self.store)
        refund = refunds.preview(table_id, OLD, 901, '1/2', 'Connection dropped')
        refunds.apply(table_id, OLD, 901, '1/2', 'Connection dropped', refund['digest'])

        self.queues.start(10, OLD)
        for uid in range(1, OLD + 1):
            self.queues.join(10, uid)
        self.queues.vote(10, OLD, 2, interaction_id=500)
        self.now += 60
        self.queues.finalize_due([10])
        room = self.queues.teams(10)
        self.queues.end(10, OLD, privileged=True)

        for i in range(3):
            self.moderation.strike(901, OLD, 20, f'Conduct issue {i}', f'strike-{i}')
        self.moderation.strike(OLD, 1, 10, 'Appeared on the wrong team', 'issued-by-original')
        old_stats = self.ratings.player_statistics(OLD)
        website = read_player_statistics(self.store, OLD)['player']
        old_ratings = self.rows('SELECT season,mmr,revision FROM season_ratings WHERE user_id=? ORDER BY season', (OLD,))
        old_strikes = self.moderation.player_strikes(OLD)
        old_restriction = self.moderation.member_state(OLD)
        old_event = self.rows('SELECT name,before_mmr,after_mmr,applied_delta FROM rating_events WHERE table_id=? AND user_id=?', (table_id, OLD))
        scores = self.rows('SELECT scores FROM tables WHERE id=?', (table_id,))
        preview = self.preview()
        self.assertEqual(preview['name'], NAME)
        self.assertTrue(preview['requires_loungeless'])
        self.assertEqual(self.rows('SELECT user_id FROM players WHERE mkc_id=4712'), [(OLD,)])
        audit_id = self.transfer(preview['digest'])

        self.assertEqual(self.rows('SELECT user_id,name,verified_by FROM players WHERE mkc_id=4712'), [(NEW, NAME, 901)])
        self.assertFalse(self.rows('SELECT 1 FROM players WHERE user_id=?', (OLD,)))
        self.assertEqual(self.rows('SELECT user_id,reviewer_id,status FROM requests WHERE id=?', (self.verification,)),
                         [(NEW, 901, 'approved')])
        with self.store.connect() as db:
            self.assertEqual(player_countries(db), {NEW: 'JP'})
        self.assertEqual(self.rows('SELECT user_id,actor_id,after_code FROM player_country_audit'), [(NEW, 901, 'JP')])
        self.assertEqual(self.rows('SELECT season,mmr,revision FROM season_ratings WHERE user_id=? ORDER BY season', (NEW,)), old_ratings)
        self.assertEqual(self.moderation.player_strikes(NEW), old_strikes)
        self.assertEqual(self.moderation.member_state(NEW), old_restriction)
        self.assertFalse(self.moderation.member_state(OLD)['managed'])
        self.assertEqual(self.ratings.player_statistics(NEW), old_stats)
        self.assertEqual(self.ratings.player_statistics(OLD)['tables'], 0)
        self.assertEqual(self.rows('SELECT name,before_mmr,after_mmr,applied_delta FROM rating_events WHERE table_id=? AND user_id=?', (table_id, NEW)), old_event)
        self.assertEqual(self.rows('SELECT user_id,actor_id,original_delta,retained_delta FROM loss_reductions WHERE table_id=?',
                                   (table_id,)), [(NEW, 901, -200, -100)])
        [(reporter, participants, stored_scores)] = self.rows('SELECT reporter_id,participant_ids,scores FROM tables WHERE id=?', (table_id,))
        self.assertEqual((reporter, json.loads(participants), stored_scores), (OLD, [*range(1, OLD), NEW], scores[0][0]))
        self.assertEqual(self.rows('SELECT actor_id FROM rating_applications WHERE table_id=?', (table_id,)), [(OLD,)])
        self.assertEqual(self.rows('SELECT actor_id FROM table_confirmations WHERE table_id=?', (table_id,)), [(OLD,)])
        self.assertEqual(self.rows('SELECT actor_id,reviewer_id FROM table_flags WHERE id=?', (disputed,)), [(OLD, 901)])
        self.assertEqual(self.rows('SELECT issuer_id FROM strikes WHERE user_id=1'), [(OLD,)])
        self.assertEqual(self.rows('SELECT verified_by FROM players WHERE user_id=1'), [(OLD,)])
        [(creator, new_teams, new_mmr)] = self.rows('SELECT created_by,teams,team_ratings FROM mogi_queues WHERE id=?', (room['id'],))
        self.assertEqual(creator, OLD)
        self.assertEqual(json.loads(new_teams), [[NEW if uid == OLD else uid for uid in team] for team in room['teams']])
        self.assertEqual({int(uid): mmr for uid, mmr in json.loads(new_mmr)['mmr'].items()},
                         {NEW if uid == OLD else uid: mmr for uid, mmr in room['team_mmr'].items()})
        self.assertEqual(self.rows('SELECT user_id,format_size,interaction_id FROM mogi_votes WHERE queue_id=?', (room['id'],)),
                         [(NEW, 2, 500)])
        self.assertEqual(self.rows('SELECT old_user_id,new_user_id,actor_id,reason,cleanup_pending FROM account_transfers WHERE id=?',
                                   (audit_id,)), [(OLD, NEW, ACTOR, REASON, 1)])
        self.assertEqual(self.rows('SELECT user_id,pending FROM member_sync_jobs WHERE user_id IN (?,?)', (OLD, NEW)),
                         [(NEW, 1)])
        new_website = read_player_statistics(self.store, NEW)['player']
        self.assertEqual(new_website, {**website, 'user_id': str(NEW),
                                      'history': [dict(row, user_id=str(NEW)) for row in website['history']]})
        with self.assertRaisesRegex(LabError, 'Identical table'):
            self.submit_table(reporter=901)
        self.assertEqual(self.rows('PRAGMA foreign_key_check'), [])

    def test_rejects_an_existing_or_retired_destination(self):
        with self.assertRaises(LabError):
            self.preview(new=1)
        self.transfer()
        with self.assertRaises(LabError):
            self.store.request_verify(OLD, PROFILE + '9912')
        with self.assertRaises(LabError):
            self.preview(old=11, new=OLD)
        with self.assertRaises(LabError):
            self.preview()

    def test_replaces_unused_registration_only_when_explicitly_confirmed(self):
        table_id = self.submit_table()
        self.ratings.apply(table_id, OLD, self.ratings.preview(table_id, True)['digest'], True)
        old_stats = self.ratings.player_statistics(OLD)
        with self.store.connect() as db:
            db.execute("INSERT INTO players(user_id,name,verified_by) VALUES (?,'Replacement',902)", (NEW,))
        with self.assertRaisesRegex(LabError, 'already has a Lounge profile'):
            self.preview()
        preview = self.preview(replace=True)
        self.assertEqual(preview['replacement']['name'], 'Replacement')
        self.assertEqual(preview['result_mkc_id'], 4712)
        with self.assertRaises(LabError):
            self.transfer(preview['digest'])
        self.assertEqual(self.rows('SELECT name FROM players WHERE user_id=?', (NEW,)), [('Replacement',)])
        self.assertEqual(self.rows('SELECT COUNT(*) FROM account_transfers'), [(0,)])

        self.transfer(preview['digest'], replace=True)
        self.assertEqual(self.rows('SELECT user_id,name,mkc_id FROM players WHERE user_id IN (?,?)', (OLD, NEW)),
                         [(NEW, NAME, 4712)])
        self.assertEqual(self.ratings.player_statistics(NEW), old_stats)
        self.assertEqual(self.rows('PRAGMA foreign_key_check'), [])

    def test_verified_replacement_preserves_link_flag_and_verification_audit(self):
        self.seed_legacy_player()
        rejected = self.store.request_verify(NEW, PROFILE + '9999')
        self.store.review(rejected, 903, False)
        verified = self.register_replacement(country='GB')
        preview = self.preview(old=LEGACY, replace=True)
        self.assertEqual(preview['replacement']['mkc_id'], 9912)
        self.assertEqual(preview['result_mkc_id'], 9912)

        audit = self.transfer(preview['digest'], old=LEGACY, replace=True)
        self.assertEqual(self.rows('SELECT name,mkc_id,verified_by FROM players WHERE user_id=?', (NEW,)),
                         [('Legacy player', 9912, 901)])
        self.assertEqual(self.rows('SELECT user_id,mmr,revision FROM season_ratings WHERE user_id=?', (NEW,)),
                         [(NEW, 5372, 9)])
        self.assertEqual(self.rows('SELECT id,status,reviewer_id FROM requests WHERE user_id=? ORDER BY id', (NEW,)),
                         [(rejected, 'rejected', 903), (verified, 'approved', 902)])
        with self.store.connect() as db:
            self.assertEqual(player_countries(db)[NEW], 'GB')
        self.assertEqual(self.rows('SELECT actor_id,after_code FROM player_country_audit WHERE user_id=?', (NEW,)),
                         [(902, 'GB')])
        archive = json.loads(self.rows('SELECT replaced_registration_json FROM account_transfers WHERE id=?', (audit,))[0][0])
        self.assertEqual((archive['user_id'], archive['name'], archive['mkc_id'], archive['verified_by']),
                         (NEW, 'Replacement', 9912, 902))
        self.assertEqual({request['id'] for request in archive['verification_requests']}, {rejected, verified})
        self.assertEqual(archive['country']['country_code'], 'GB')
        self.assertEqual(archive['country_audit'][0]['after_code'], 'GB')
        self.assertEqual(self.rows('PRAGMA foreign_key_check'), [])

    def test_resolved_wrong_account_placement_retains_evidence_and_source_statistics(self):
        reversed_table, reversal = self.prepare_destination_correction()
        source_table = self.submit_and_apply_fixture_table('Legacy player')
        queue_id = self.fill_room(10, [*range(1, OLD), NEW], vote_user=NEW)
        self.queues.end(10, 904, privileged=True)
        source_stats = read_player_statistics(self.store, LEGACY)['player']
        table_evidence = self.rows('SELECT * FROM tables WHERE id=?', (reversed_table,))
        reversal_evidence = self.rows('SELECT * FROM table_reversal_requests WHERE id=?', (reversal,))
        ledger = self.rows('SELECT * FROM rating_events WHERE table_id=? ORDER BY user_id', (reversed_table,))
        original_room = self.rows('SELECT * FROM mogi_queues WHERE id=?', (queue_id,))
        seats = self.rows('SELECT * FROM mogi_players WHERE queue_id=? ORDER BY position', (queue_id,))
        votes = self.rows('SELECT * FROM mogi_votes WHERE queue_id=?', (queue_id,))
        [unplaced] = self.rows('SELECT mmr,revision FROM season_ratings WHERE user_id=?', (NEW,))
        self.assertIsNone(unplaced[0])
        self.assertEqual(self.ratings.player_statistics(NEW)['tables'], 0)

        with self.assertRaisesRegex(LabError, 'already has a Lounge profile'):
            self.preview(old=LEGACY)
        plan = self.preview(old=LEGACY, replace=True)
        history = plan['replacement']['reversed_history']
        self.assertEqual(history['table_ids'], [reversed_table])
        self.assertEqual(history['queue_ids'], [queue_id])
        audit = self.transfer(plan['digest'], old=LEGACY, replace=True)

        self.assertEqual(self.rows('SELECT * FROM tables WHERE id=?', (reversed_table,)), table_evidence)
        self.assertEqual(self.rows('SELECT * FROM table_reversal_requests WHERE id=?', (reversal,)), reversal_evidence)
        self.assertEqual(self.rows('SELECT * FROM rating_events WHERE table_id=? ORDER BY user_id', (reversed_table,)), ledger)
        self.assertEqual(self.rows('SELECT * FROM mogi_queues WHERE id=?', (queue_id,)), original_room)
        self.assertEqual(self.rows('SELECT * FROM mogi_players WHERE queue_id=? ORDER BY position', (queue_id,)), seats)
        self.assertEqual(self.rows('SELECT * FROM mogi_votes WHERE queue_id=?', (queue_id,)), votes)
        current = read_player_statistics(self.store, NEW)['player']
        self.assertEqual(current, {**source_stats, 'user_id': str(NEW), 'mkc_id': 9912,
                                   'history': [dict(row, user_id=str(NEW)) for row in source_stats['history']]})
        self.assertEqual([row['table_id'] for row in current['history']], [source_table])
        saved = json.loads(self.rows('SELECT replaced_registration_json FROM account_transfers WHERE id=?', (audit,))[0][0])
        [archived_rating] = saved['reversed_history']['season_ratings']
        self.assertEqual((archived_rating['season'], archived_rating['user_id'], archived_rating['mmr'], archived_rating['revision']),
                         ('S9', NEW, *unplaced))
        self.assertEqual(self.rows('PRAGMA foreign_key_check'), [])

    def test_unfinished_correction_replay_cannot_qualify_the_destination(self):
        self.prepare_destination_correction(replay=False)
        with self.assertRaisesRegex(LabError, '(?i)correction|replay'):
            self.preview(old=LEGACY, replace=True)

    def test_destination_with_a_still_applied_placement_cannot_be_replaced(self):
        self.seed_legacy_player()
        self.register_replacement()
        self.submit_and_apply_fixture_table('Replacement')
        self.assertEqual(self.ratings.player_statistics(NEW)['tables'], 1)
        with self.assertRaises(LabError):
            self.preview(old=LEGACY, replace=True)

    def test_destination_with_resolved_reversal_but_nonnull_rating_cannot_be_replaced(self):
        self.prepare_destination_correction()
        with self.store.connect() as db:
            db.execute("UPDATE season_ratings SET mmr=4999 WHERE season='S9' AND user_id=?", (NEW,))
        with self.assertRaisesRegex(LabError, '(?i)rating|MMR'):
            self.preview(old=LEGACY, replace=True)

    def test_destination_in_active_queue_or_unfinished_handoff_must_wait(self):
        self.prepare_destination_correction()
        self.queues.join(10, NEW)
        with self.assertRaisesRegex(LabError, '(?i)queue|room'):
            self.preview(old=LEGACY, replace=True)

        for uid in range(1, OLD):
            self.queues.join(10, uid)
        self.now += 60
        self.queues.finalize_due([10])
        room_id = self.queues.teams(10)['id']
        self.queues.esn(10, 904, room_id)
        with self.assertRaisesRegex(LabError, '(?i)queue|room'):
            self.preview(old=LEGACY, replace=True)

        self.queues.finish(10, room_id, 904)
        self.assertEqual(self.preview(old=LEGACY, replace=True)['replacement']['reversed_history']['queue_ids'], [room_id])

    def test_new_closed_queue_requires_refreshing_transfer_preview(self):
        self.prepare_destination_correction()
        previously = self.preview(old=LEGACY, replace=True)
        self.queues.join(10, NEW)
        self.queues.end(10, 904, privileged=True)
        reviewed_again = self.preview(old=LEGACY, replace=True)
        self.assertNotEqual(reviewed_again['digest'], previously['digest'])
        with self.assertRaisesRegex(LabError, 'fresh transfer preview'):
            self.transfer(previously['digest'], old=LEGACY, replace=True)

    def test_closed_inactivity_notices_stay_with_their_discord_recipient(self):
        self.prepare_destination_correction()
        sent = self.create_inactive_notice(10, keep_waiter=LEGACY)
        self.queues.end(10, 904, privileged=True)
        self.queues.mark_delivered(sent, 'inactive')
        pending = self.create_inactive_notice(11)
        notices = self.rows('SELECT id,queue_id,user_id,delivered FROM mogi_inactive_removals ORDER BY id')
        self.assertEqual(notices, [(sent['removal_id'], sent['id'], NEW, 1),
                                   (pending['removal_id'], pending['id'], NEW, 0)])

        preview = self.preview(old=LEGACY, replace=True)
        audit = self.transfer(preview['digest'], old=LEGACY, replace=True)
        self.assertEqual(self.rows('SELECT id,queue_id,user_id,delivered FROM mogi_inactive_removals ORDER BY id'), notices)
        self.assertEqual(self.rows('SELECT queue_id,user_id FROM mogi_players'), [(sent['id'], NEW)])
        [archive] = self.rows('SELECT replaced_registration_json FROM account_transfers WHERE id=?', (audit,))
        history = json.loads(archive[0])['reversed_history']
        self.assertEqual(history['queue_ids'], [])  # The destination had notices and no seats in these queues.
        self.assertEqual(history['inactive_removal_ids'], [sent['removal_id'], pending['removal_id']])
        self.assertEqual(self.rows('PRAGMA foreign_key_check'), [])

    def test_inactivity_notice_without_a_seat_does_not_block_unrelated_active_room(self):
        self.prepare_destination_correction()
        notice = self.create_inactive_notice(10, keep_waiter=1)
        self.assertEqual(self.queues.lineup(10)['state'], 'open')
        open_history = self.preview(old=LEGACY, replace=True)['replacement']['reversed_history']
        self.assertEqual(open_history['inactive_removal_ids'], [notice['removal_id']])
        self.assertEqual(open_history['queue_ids'], [])

        for uid in range(2, OLD + 1):
            self.queues.join(10, uid)
        self.now += 60
        self.queues.finalize_due([10])
        self.queues.esn(10, 904, notice['id'])
        preview = self.preview(old=LEGACY, replace=True)
        self.assertEqual(preview['replacement']['reversed_history']['inactive_removal_ids'], [notice['removal_id']])
        self.transfer(preview['digest'], old=LEGACY, replace=True)
        self.assertEqual(self.queues.room(10, notice['id'])['state'], 'playing')
        self.assertEqual(self.rows('SELECT queue_id,user_id,delivered FROM mogi_inactive_removals'), [(notice['id'], NEW, 0)])

    def test_notice_delivery_does_not_stale_preview_but_another_notice_does(self):
        self.prepare_destination_correction()
        first = self.create_inactive_notice(10)
        approved = self.preview(old=LEGACY, replace=True)
        self.queues.mark_delivered(first, 'inactive')
        self.assertEqual(self.preview(old=LEGACY, replace=True)['digest'], approved['digest'])

        self.create_inactive_notice(11)
        with self.assertRaisesRegex(LabError, 'fresh transfer preview'):
            self.transfer(approved['digest'], old=LEGACY, replace=True)

    def test_registration_with_notice_history_alone_is_still_not_unused(self):
        self.seed_legacy_player()
        self.register_replacement()
        notice = self.create_inactive_notice(10)
        self.queues.mark_delivered(notice, 'inactive')
        with self.assertRaisesRegex(LabError, '(?i)queue|history'):
            self.preview(old=LEGACY, replace=True)

    def test_expired_destination_cooldown_is_archived_without_losing_sources_active_cooldown(self):
        self.prepare_destination_correction()
        select_mmr = "SELECT mmr FROM season_ratings WHERE season='S9' AND user_id=?"
        original_mmr = self.rows(select_mmr, (LEGACY,))
        self.queues.join(10, NEW)
        self.now += DROP_DELAY_SECONDS
        self.queues.drop(10, NEW)
        expired_at = self.now + REJOIN_DELAY_SECONDS
        with patch('v2.account_transfer.time') as clock:
            clock.time.side_effect = lambda: self.now
            with self.assertRaisesRegex(LabError, '(?i)rejoin cooldown'):
                self.preview(old=LEGACY, replace=True)
            self.queues.join(11, LEGACY)
            self.now = max(expired_at, self.now + DROP_DELAY_SECONDS)
            self.queues.drop(11, LEGACY)
            source_cooldown = self.now + REJOIN_DELAY_SECONDS
            audit = self.transfer(old=LEGACY, replace=True)

        self.assertEqual(self.rows('SELECT season,user_id,rejoin_after FROM mogi_rejoin_delays'), [('S9', NEW, source_cooldown)])
        self.assertEqual(self.rows(select_mmr, (NEW,)), original_mmr)
        [archive] = self.rows('SELECT replaced_registration_json FROM account_transfers WHERE id=?', (audit,))
        history = json.loads(archive[0])['reversed_history']
        self.assertEqual(history['expired_rejoin_delays'], [{'season': 'S9', 'user_id': NEW, 'rejoin_after': expired_at}])
        with self.assertRaisesRegex(LabError, 'Wait'):
            self.queues.join(11, NEW)

    def test_expired_cooldown_without_a_reversed_result_does_not_qualify_registration(self):
        self.seed_legacy_player()
        self.register_replacement()
        self.queues.join(10, NEW)
        self.now += DROP_DELAY_SECONDS
        self.queues.drop(10, NEW)
        self.now += REJOIN_DELAY_SECONDS
        with patch('v2.account_transfer.time') as clock:
            clock.time.side_effect = lambda: self.now
            with self.assertRaisesRegex(LabError, '(?i)history'):
                self.preview(old=LEGACY, replace=True)

    def test_destination_and_source_cannot_be_combined_if_they_share_a_finished_room(self):
        self.prepare_destination_correction()
        self.fill_room(10, [*range(1, 11), NEW, LEGACY], vote_user=NEW)
        self.queues.end(10, 904, privileged=True)
        with self.assertRaisesRegex(LabError, '(?i)room|queue'):
            self.preview(old=LEGACY, replace=True)

    def test_destination_and_source_cannot_be_combined_if_they_share_a_reversed_table(self):
        self.seed_legacy_player()
        self.register_replacement()
        original = self.submit_and_apply_fixture_table('Replacement', penultimate_player='Legacy player')
        self.reverse_fixture_table(original)
        self.submit_and_apply_fixture_table(NAME, replaces=original)
        with self.assertRaisesRegex(LabError, '(?i)table'):
            self.preview(old=LEGACY, replace=True)

    def test_pending_or_unproven_rejected_submission_does_not_qualify_as_cancelled(self):
        self.prepare_destination_correction()
        table = self.submit_fixture_table('Replacement')
        with self.assertRaisesRegex(LabError, '(?i)table'):
            self.preview(old=LEGACY, replace=True)

        self.assertEqual(self.store.review_table(table, 905, False), 'rejected')
        self.assertEqual(self.rows('SELECT 1 FROM table_cancellations WHERE table_id=?', (table,)), [])
        with self.assertRaisesRegex(LabError, '(?i)table'):
            self.preview(old=LEGACY, replace=True)

    def test_cancelled_submission_cannot_hide_a_shared_roster(self):
        self.prepare_destination_correction()
        table = self.submit_fixture_table('Replacement', penultimate_player='Legacy player')
        self.store.cancel_table(table, 904)
        with self.assertRaisesRegex(LabError, '(?i)table'):
            self.preview(old=LEGACY, replace=True)

    def test_own_cancelled_submission_still_counts_as_destination_reporting_history(self):
        self.prepare_destination_correction()
        submitted_by_destination = self.submit_fixture_table('Replacement', reporter=NEW)
        self.store.cancel_table(submitted_by_destination, NEW)
        with self.assertRaisesRegex(LabError, '(?i)reporter|reporting'):
            self.preview(old=LEGACY, replace=True)

    def test_cancelled_submission_alone_does_not_qualify_registration(self):
        self.seed_legacy_player()
        self.register_replacement()
        table = self.submit_fixture_table('Replacement')
        self.store.cancel_table(table, 904)
        with self.assertRaisesRegex(LabError, '(?i)table'):
            self.preview(old=LEGACY, replace=True)

    def test_changed_cancellation_evidence_requires_a_fresh_preview(self):
        self.prepare_destination_correction()
        table = self.submit_fixture_table('Replacement')
        self.store.cancel_table(table, 904)
        approved = self.preview(old=LEGACY, replace=True)
        with self.store.connect() as db:
            db.execute('UPDATE table_cancellations SET reason=? WHERE table_id=?', ('Corrected audit context', table))
        with self.assertRaisesRegex(LabError, 'fresh transfer preview'):
            self.transfer(approved['digest'], old=LEGACY, replace=True)

    def test_original_explicit_flag_clear_wins_over_automatic_replacement_flag(self):
        self.seed_legacy_player()
        set_country(self.store, LEGACY, '-', 901, 'Player chose to hide the flag')
        self.register_replacement(country='GB')
        audit = self.transfer(old=LEGACY, replace=True)
        with self.store.connect() as db:
            self.assertEqual(player_countries(db)[NEW], '')
        self.assertEqual(self.rows('SELECT actor_id,after_code FROM player_country_audit WHERE user_id=?', (NEW,)),
                         [(901, '')])
        archive = json.loads(self.rows('SELECT replaced_registration_json FROM account_transfers WHERE id=?', (audit,))[0][0])
        self.assertEqual(archive['country']['country_code'], 'GB')

    def test_reviewed_transfer_preserves_corrected_table_cancellation_and_flag_evidence(self):
        reversed_table, _ = self.prepare_destination_correction(country='GB')
        cancelled = self.submit_fixture_table('Replacement')
        self.store.cancel_table(cancelled, 904, 'Wrong account on unconfirmed submission')
        cancelled_row = self.rows('SELECT * FROM tables WHERE id=?', (cancelled,))
        cancellation = self.rows('SELECT * FROM table_cancellations WHERE table_id=?', (cancelled,))
        notice = self.create_inactive_notice(10, keep_waiter=1)
        set_country(self.store, LEGACY, '-', 901, 'Keep the original flag private')
        set_country(self.store, NEW, 'CA', 902, 'Staff corrected the replacement flag')
        with self.store.connect() as db:
            old_destination_country = dict(db.execute('SELECT * FROM player_countries WHERE user_id=?', (NEW,)).fetchone())
            old_destination_audit = [dict(row) for row in db.execute(
                'SELECT * FROM player_country_audit WHERE user_id=? ORDER BY id', (NEW,))]
        self.assertEqual(len(old_destination_audit), 2)
        with self.assertRaisesRegex(LabError, '(?i)flag history'):
            self.preview(old=LEGACY, replace=True)

        preview = self.preview(old=LEGACY, replace=True, review_flags=True)
        self.assertTrue(preview['replacement']['reviewed_flag_history'])
        self.assertEqual(preview['result_country'], '')
        self.assertEqual(preview['replacement']['retained_country_from'], 'source')
        history = preview['replacement']['reversed_history']
        self.assertEqual(history['table_ids'], [reversed_table])
        self.assertEqual(history['cancelled_table_ids'], [cancelled])
        audit = self.transfer(preview['digest'], old=LEGACY, replace=True, review_flags=True)

        with self.store.connect() as db:
            self.assertEqual(player_countries(db)[NEW], '')
        self.assertEqual(self.rows('SELECT actor_id,after_code FROM player_country_audit WHERE user_id=?', (NEW,)), [(901, '')])
        self.assertEqual(self.rows('SELECT mmr FROM season_ratings WHERE user_id=?', (NEW,)), [(5372,)])
        self.assertEqual(self.ratings.player_statistics(NEW)['tables'], 0)
        self.assertEqual(self.rows('SELECT * FROM tables WHERE id=?', (cancelled,)), cancelled_row)
        self.assertEqual(self.rows('SELECT * FROM table_cancellations WHERE table_id=?', (cancelled,)), cancellation)
        self.assertEqual(self.rows('SELECT 1 FROM rating_events WHERE table_id=?', (cancelled,)), [])
        self.assertEqual(self.rows('SELECT queue_id,user_id,delivered FROM mogi_inactive_removals'), [(notice['id'], NEW, 0)])
        [archive] = self.rows('SELECT replaced_registration_json FROM account_transfers WHERE id=?', (audit,))
        archive = json.loads(archive[0])
        self.assertEqual(archive['country'], old_destination_country)
        self.assertEqual(archive['country_audit'], old_destination_audit)
        self.assertEqual(archive['reversed_history']['cancelled_table_ids'], [cancelled])
        self.assertEqual(self.rows('PRAGMA foreign_key_check'), [])

    def test_reviewed_destination_flag_carries_when_source_has_no_preference(self):
        self.seed_legacy_player()
        self.register_replacement(country='GB')
        set_country(self.store, NEW, 'CA', 903, 'Staff confirmed the player flag')
        with self.assertRaisesRegex(LabError, 'replace_unused_profile'):
            self.preview(old=LEGACY, review_flags=True)
        preview = self.preview(old=LEGACY, replace=True, review_flags=True)
        self.assertEqual(preview['result_country'], 'CA')
        self.assertTrue(preview['carry_replacement_country'])
        self.assertEqual(preview['replacement']['retained_country_from'], 'replacement')
        with self.assertRaisesRegex(LabError, '(?i)flag history'):
            self.transfer(preview['digest'], old=LEGACY, replace=True)

        self.transfer(preview['digest'], old=LEGACY, replace=True, review_flags=True)
        with self.store.connect() as db:
            self.assertEqual(player_countries(db)[NEW], 'CA')
        self.assertEqual(self.rows('SELECT actor_id,after_code FROM player_country_audit WHERE user_id=? ORDER BY id', (NEW,)),
                         [(902, 'GB'), (903, 'CA')])

    def test_source_and_destination_flag_edits_make_reviewed_preview_stale(self):
        self.seed_legacy_player()
        self.register_replacement()
        set_country(self.store, NEW, 'CA', 902, 'Staff recorded flag preference')
        first = self.preview(old=LEGACY, replace=True, review_flags=True)
        set_country(self.store, LEGACY, 'JP', 901, 'Original player chose their display flag')
        with self.assertRaisesRegex(LabError, 'fresh transfer preview'):
            self.transfer(first['digest'], old=LEGACY, replace=True, review_flags=True)

        refreshed = self.preview(old=LEGACY, replace=True, review_flags=True)
        self.assertEqual(refreshed['result_country'], 'JP')
        set_country(self.store, NEW, 'NZ', 902, 'Corrected the replacement account flag again')
        with self.assertRaisesRegex(LabError, 'fresh transfer preview'):
            self.transfer(refreshed['digest'], old=LEGACY, replace=True, review_flags=True)
        self.assertEqual(self.preview(old=LEGACY, replace=True, review_flags=True)['result_country'], 'JP')
        self.assertEqual(self.rows('SELECT COUNT(*) FROM account_transfers'), [(0,)])

    def test_reviewed_flag_exception_respects_pending_requests_rating_and_mkc_identity(self):
        self.seed_legacy_player()
        self.register_replacement()
        set_country(self.store, NEW, 'CA', 902, 'Staff previously set a flag')
        self.flags.request(NEW, 'NZ')
        with self.assertRaisesRegex(LabError, '(?i)pending.*flag'):
            self.preview(old=LEGACY, replace=True, review_flags=True)

        rated = NEW + 1
        self.register_replacement(uid=rated, mkc=9913, name='Rated account')
        set_country(self.store, rated, 'GB', 902, 'Staff previously set a flag')
        self.submit_and_apply_fixture_table('Rated account')
        with self.assertRaisesRegex(LabError, '(?i)rating|history'):
            self.preview(old=LEGACY, new=rated, replace=True, review_flags=True)

        conflicting = NEW + 2
        self.register_replacement(uid=conflicting, mkc=9914, name='Conflicting account')
        set_country(self.store, conflicting, 'NZ', 902, 'Staff previously set a flag')
        with self.assertRaisesRegex(LabError, '(?i)MKCentral'):
            self.preview(old=OLD, new=conflicting, replace=True, review_flags=True)

    def test_reviewed_destination_audit_without_current_flag_is_archived_without_setting_flag(self):
        self.seed_legacy_player()
        self.register_replacement()
        set_country(self.store, NEW, 'CA', 902, 'Historical flag evidence')
        with self.store.connect() as db:
            db.execute('DELETE FROM player_countries WHERE user_id=?', (NEW,))
        preview = self.preview(old=LEGACY, replace=True, review_flags=True)
        self.assertEqual(preview['replacement']['retained_country_from'], 'none')
        self.assertEqual(preview['result_country'], '')
        audit = self.transfer(preview['digest'], old=LEGACY, replace=True, review_flags=True)
        self.assertEqual(self.rows('SELECT country_code FROM player_countries WHERE user_id=?', (NEW,)), [])
        [archive] = self.rows('SELECT replaced_registration_json FROM account_transfers WHERE id=?', (audit,))
        archive = json.loads(archive[0])
        self.assertIsNone(archive['country'])
        self.assertEqual([row['after_code'] for row in archive['country_audit']], ['CA'])

    def test_distinct_verified_mkc_links_require_staff_review(self):
        self.register_replacement()
        with self.assertRaisesRegex(LabError, 'MKCentral'):
            self.preview(replace=True)
        self.assertEqual(self.rows('SELECT user_id,mkc_id FROM players WHERE user_id IN (?,?) ORDER BY user_id', (OLD, NEW)),
                         [(OLD, 4712), (NEW, 9912)])

    def test_replacement_mkc_link_requires_matching_verification_evidence(self):
        self.seed_legacy_player()
        self.register_replacement()
        with self.store.connect() as db:
            db.execute('UPDATE players SET mkc_id=9932 WHERE user_id=?', (NEW,))
        with self.assertRaisesRegex(LabError, 'MKCentral.*matching approval'):
            self.preview(old=LEGACY, replace=True)

    def test_rejects_replacement_with_previous_season_rating_penalty_or_edited_flag(self):
        self.seed_legacy_player()
        for offset in range(3):
            self.register_replacement(uid=NEW + offset, mkc=9912 + offset, name=f'Replacement {offset}')
        with self.store.connect() as db:
            db.execute("INSERT INTO season_ratings(season,user_id,mmr) VALUES ('S8',?,4568)", (NEW,))
        self.moderation.strike(901, NEW + 1, 10, 'Conduct issue', 'prior-penalty')
        set_country(self.store, NEW + 2, 'GB', 901, 'Requested country change')
        for dest in range(NEW, NEW + 3):
            with self.subTest(destination=dest), self.assertRaises(LabError):
                self.preview(old=LEGACY, new=dest, replace=True)
        self.assertEqual(self.rows('SELECT COUNT(*) FROM account_transfers'), [(0,)])

    def test_replacement_change_after_preview_requires_new_confirmation(self):
        self.seed_legacy_player()
        self.register_replacement(country='GB')
        digest = self.preview(old=LEGACY, replace=True)['digest']
        with self.store.connect() as db:
            db.execute("UPDATE players SET name='Changed replacement' WHERE user_id=?", (NEW,))
        with self.assertRaisesRegex(LabError, 'fresh transfer preview'):
            self.transfer(digest, old=LEGACY, replace=True)
        self.assertEqual(self.rows('SELECT name FROM players WHERE user_id=?', (NEW,)), [('Changed replacement',)])
        self.assertNotEqual(self.preview(old=LEGACY, replace=True)['digest'], digest)

    def test_audit_failure_restores_both_profiles_including_automatic_flag(self):
        self.seed_legacy_player()
        self.register_replacement(country='GB')
        players = self.rows('SELECT * FROM players')
        countries = self.rows('SELECT * FROM player_countries')
        country_audit = self.rows('SELECT * FROM player_country_audit')
        with self.store.connect() as db:
            db.execute("""CREATE TRIGGER fail_transfer_audit BEFORE INSERT ON account_transfers
                          BEGIN SELECT RAISE(ABORT,'audit unavailable'); END""")
        with self.assertRaises((sqlite3.IntegrityError, LabError)):
            self.transfer(old=LEGACY, replace=True)
        self.assertEqual(self.rows('SELECT * FROM players'), players)
        self.assertEqual(self.rows('SELECT * FROM player_countries'), countries)
        self.assertEqual(self.rows('SELECT * FROM player_country_audit'), country_audit)
        self.assertEqual(self.rows('PRAGMA foreign_key_check'), [])

    def test_existing_transfer_audit_can_be_reopened_after_schema_upgrade(self):
        audit = self.transfer()
        with self.store.connect() as db:
            db.execute('ALTER TABLE account_transfers DROP COLUMN replaced_registration_json')

        for _ in range(2):
            AccountTransfers(self.store)
            self.assertEqual(self.rows('''SELECT id,old_user_id,new_user_id,actor_id,reason,cleanup_pending,
                                                  replaced_registration_json FROM account_transfers'''),
                             [(audit, OLD, NEW, ACTOR, REASON, 1, None)])
        with self.assertRaisesRegex(LabError, 'retired'):
            self.store.request_verify(OLD, PROFILE + '9912')

    def test_requests_on_either_account_must_be_closed_first(self):
        verification = self.store.request_verify(NEW, PROFILE + '9912')
        with self.assertRaises(LabError):
            self.preview()
        self.store.review(verification, 901, False)
        name = self.store.request_name(OLD, 'Name awaiting review')
        with self.assertRaises(LabError):
            self.preview()
        self.store.review(name, 901, False)
        flag = self.flags.request(OLD, 'GB')
        with self.assertRaises(LabError):
            self.preview()
        self.flags.review(flag, 901, False)
        self.assertEqual(self.preview()['name'], NAME)

    def test_open_queue_and_pending_table_block_transfer(self):
        self.queues.join(10, OLD)
        with self.assertRaises(LabError):
            self.preview()
        self.queues.end(10, 901, privileged=True)
        table = self.submit_table(reporter=901)
        with self.assertRaises(LabError):
            self.preview()
        self.store.cancel_table(table, 901)
        self.assertEqual(self.preview()['name'], NAME)

    def test_new_account_cannot_transfer_while_its_own_report_is_pending(self):
        # A Reporter need not be a registered racer on the submitted table.
        with self.store.connect() as db:
            db.execute("INSERT INTO players(user_id,name,verified_by) VALUES (13,'P13',901)")
        scores = 'P1 100 P2 100 P3 90 P4 90 P5 85 P6 85 P7 80 P8 80 P9 70 P10 70 P11 67 P13 67'
        table = self.store.submit_table(NEW, 2, scores, evidence=EVIDENCE)
        with self.assertRaisesRegex(LabError, 'pending table'):
            self.preview()
        self.store.cancel_table(table, NEW)
        self.assertEqual(self.preview()['name'], NAME)

    def test_imported_country_fallback_follows_player_without_rewriting_provenance(self):
        source = {'summary': {'approved_carry_forward_total': 1}, 'members': [
            {'discord_id': str(OLD), 'display_name': NAME, 'migration_group': 'rank_carry_forward',
             'all_role_ids': ['100'], 'historical_registration_records': [{'country_code': 'JP'}]},
        ]}
        path = self.store.path.with_name('imported.sqlite3')
        plan = make_plan(source)
        apply_plan(source, plan, path)
        imported = LabStore(path)
        transfers = AccountTransfers(imported)
        with imported.connect() as db:
            audit = tuple(db.execute('SELECT source_json,plan_digest,imported_at FROM registry_import_audit WHERE user_id=?', (OLD,)).fetchone())
            self.assertEqual(player_countries(db), {OLD: 'JP'})
        preview = transfers.preview(OLD, NEW, ACTOR, REASON)
        transfers.apply(OLD, NEW, ACTOR, REASON, preview['digest'])
        with imported.connect() as db:
            self.assertEqual(player_countries(db), {NEW: 'JP'})
            self.assertEqual(tuple(db.execute('SELECT user_id,source_json,plan_digest,imported_at FROM registry_import_audit').fetchone()),
                             (NEW, *audit))
            self.assertEqual(tuple(db.execute('SELECT user_id,mkc_id,name FROM players').fetchone()), (NEW, None, NAME))

    def test_stale_confirmation_leaves_change_and_original_account_intact(self):
        digest = self.preview()['digest']
        request = self.store.request_name(OLD, 'Reviewed name')
        self.store.review(request, 901, True)
        with self.assertRaises(LabError):
            self.transfer(digest)
        self.assertEqual(self.rows('SELECT user_id,name FROM players WHERE mkc_id=4712'), [(OLD, 'Reviewed name')])
        self.assertNotEqual(self.preview()['digest'], digest)

    def test_repeat_transfer_preserves_retirement_lineage_and_expired_moderation(self):
        for i in range(3):
            self.moderation.strike(901, OLD, 20, f'Conduct issue {i}', f'strike-{i}')
        self.assertTrue(self.preview()['requires_loungeless'])
        first = self.transfer()
        third = 130
        with self.assertRaises(LabError):
            self.preview(old=NEW, new=third)  # Previous Discord cleanup is still pending.
        with self.store.connect() as db:
            db.execute('UPDATE account_transfers SET cleanup_pending=0 WHERE id=?', (first,))
            db.execute("UPDATE member_restrictions SET until_at='2000-01-01' WHERE user_id=?", (NEW,))
            db.execute("UPDATE strikes SET expires_at='2000-01-01' WHERE user_id=?", (NEW,))
        moderation = self.moderation.member_state(NEW)
        strikes = self.store.strike_summary(NEW)
        preview = self.preview(old=NEW, new=third)
        self.assertFalse(preview['requires_loungeless'])
        self.transfers.apply(NEW, third, ACTOR, REASON, preview['digest'])
        self.assertEqual(self.moderation.member_state(third), moderation)
        self.assertEqual(self.store.strike_summary(third), strikes)
        self.assertEqual(self.rows("SELECT user_id,mmr,revision FROM season_ratings WHERE season='S9' AND user_id IN (?,?,?)",
                                   (OLD, NEW, third)), [(third, 5940, 3)])
        self.assertEqual(self.rows('SELECT old_user_id,new_user_id FROM account_transfers ORDER BY id'),
                         [(OLD, NEW), (NEW, third)])
        for retired in (OLD, NEW):
            with self.assertRaisesRegex(LabError, 'retired'):
                self.store.request_verify(retired, PROFILE + '9912')


if __name__ == '__main__':
    unittest.main()
