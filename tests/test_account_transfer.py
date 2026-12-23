"""Account transfer regressions against a temporary database with real workflows."""
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from v2.account_transfer import AccountTransfers
from v2.countries import player_countries, set_country
from v2.flag_requests import FlagRequests
from v2.lab_ratings import LabRatings
from v2.lab_store import LabError, LabStore
from v2.loss_reductions import LossReductions
from v2.member_sync import MemberSync
from v2.moderation import Moderation
from v2.mogi_queue import MogiQueues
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

    def preview(self, old=OLD, new=NEW, *, replace=False):
        if replace:
            return self.transfers.preview(old, new, ACTOR, REASON, replace_unused_profile=True)
        return self.transfers.preview(old, new, ACTOR, REASON)

    def transfer(self, digest=None, *, old=OLD, new=NEW, replace=False):
        if digest is None:
            digest = self.preview(old, new, replace=replace)['digest']
        if replace:
            return self.transfers.apply(old, new, ACTOR, REASON, digest, replace_unused_profile=True)
        return self.transfers.apply(old, new, ACTOR, REASON, digest)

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
