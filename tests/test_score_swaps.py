"""Applied table score corrections must preserve team and rating history."""
from concurrent.futures import ThreadPoolExecutor
import copy
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

from v2.lab_ratings import LabRatings
from v2.lab_store import LabError, LabStore, parse_scores
from v2.score_swaps import ScoreSwaps
from v2.statistics import snapshot


REPORTER = 101
STAFF = 202
EVIDENCE = 'https://discord.com/channels/111/222/333'
REASON = 'Score image assigned these scores to the other teammate.'


class ScoreSwapsTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.store = LabStore(Path(self.temp.name) / 'lab.sqlite3')
        self.ratings = LabRatings(self.store)
        self.names = ['マリオ "M"', 'Zoë 🏁', *[f'Player {i}' for i in range(3, 13)]]
        with self.store.connect() as db:
            db.execute("INSERT INTO lab_seasons (name,started_by) VALUES ('S9',?)", (STAFF,))
            db.execute("UPDATE lab_settings SET value='S9' WHERE key='current_season'")
            for user, name in enumerate(self.names, 1):
                db.execute('INSERT INTO players(user_id,mkc_id,name,verified_by) VALUES (?,?,?,?)',
                           (user, user, name, STAFF))
                db.execute("INSERT INTO season_ratings(season,user_id,mmr) VALUES ('S9',?,6000)", (user,))
            db.execute('''CREATE TABLE table_publications(
                table_id INTEGER PRIMARY KEY, channel_id INTEGER NOT NULL,
                results_id INTEGER, mmr_id INTEGER, results_state TEXT NOT NULL DEFAULT 'new',
                mmr_state TEXT NOT NULL DEFAULT 'new', results_started TEXT, mmr_started TEXT)''')
        self.swaps = ScoreSwaps(self.store)

    def table(self, pair=(100, 90), format_size=2, *, unplaced=(), applied=True, published=True):
        scores = [*pair, *[82]*9, 984 - sum(pair) - 82*9]
        with self.store.connect() as db:
            for uid in unplaced:
                db.execute("DELETE FROM season_ratings WHERE season='S9' AND user_id=?", (uid,))
        table = self.store.submit_table(REPORTER, format_size,
                                        json.dumps(list(zip(self.names, scores)), ensure_ascii=False),
                                        evidence=EVIDENCE)
        if applied:
            self.ratings.apply(table, REPORTER, self.ratings.preview(table, True)['digest'], True)
        if published:
            with self.store.connect() as db:
                db.execute("INSERT INTO table_publications VALUES (?,222,333,444,'sent','sent',NULL,NULL)",
                           (table,))
        return table

    def inspect(self, table):
        with self.store.connect() as db:
            row = dict(db.execute('SELECT * FROM tables WHERE id=?', (table,)).fetchone())
            job = dict(db.execute('SELECT * FROM table_publications WHERE table_id=?', (table,)).fetchone())
            audit = [tuple(r) for r in db.execute('SELECT * FROM table_score_swaps')]
            ledger = {relation: [tuple(r) for r in db.execute('SELECT * FROM ' + relation + ' ORDER BY rowid')]
                      for relation in ('season_ratings', 'rating_events', 'rating_applications',
                                       'application_sequence', 'table_confirmations')}
        return row, job, audit, ledger

    def preview(self, table, actor=REPORTER, pair=None, reason=REASON, **kwargs):
        return self.swaps.preview(table, actor, *(pair or self.names[:2]), reason, **kwargs)

    def apply(self, table, digest, actor=REPORTER, pair=None, reason=REASON, **kwargs):
        return self.swaps.apply(table, actor, *(pair or self.names[:2]), reason, digest, **kwargs)

    def test_applied_teammate_scores_swap_with_audit_and_publication_refresh_but_no_rating_change(self):
        table = self.table()
        original = self.inspect(table)
        preview = self.preview(table)
        self.assertEqual(preview['tier'], 'tier-all')
        self.assertEqual(len(preview['changes']), 2)
        self.assertEqual(self.inspect(table), original)
        self.apply(table, preview['digest'])
        row, job, audit, ledger = self.inspect(table)
        self.assertEqual({k:v for k,v in row.items() if k != 'scores'},
                         {k:v for k,v in original[0].items() if k != 'scores'})
        self.assertEqual(parse_scores(row['scores'], 2)[:3],
                         [(self.names[0], 90), (self.names[1], 100), (self.names[2], 82)])
        self.assertIsNotNone(job['results_started'])
        self.assertEqual(job, dict(original[1], results_state='refresh',
                                   results_started=job['results_started']))
        self.assertEqual(len(audit), 1)
        self.assertIn(REASON, audit[0])
        self.assertEqual(ledger, original[3])
        with self.store.connect() as db:
            rows = snapshot(db)['tables'][0]['rows']
        self.assertEqual([(r['score'], r['team']) for r in rows[:3]], [(90, 0), (100, 0), (82, 1)])

    def test_original_and_corrected_scores_both_remain_duplicate_submissions(self):
        table = self.table()
        original = self.inspect(table)[0]['scores']
        self.apply(table, self.preview(table)['digest'])
        corrected = self.inspect(table)[0]['scores']
        for scores in (original, corrected):
            with self.subTest(scores=scores), self.assertRaisesRegex(LabError, 'Identical table'):
                self.store.submit_table(REPORTER, 2, scores)

    def test_swap_between_players_not_on_same_team_or_in_ffa_is_blocked(self):
        team_table = self.table()
        for pair in ([self.names[0], self.names[2]], [self.names[0]]*2, [self.names[0], 'Unknown']):
            with self.subTest(pair=pair), self.assertRaises(LabError):
                self.preview(team_table, pair=pair)
        ffa = self.table(format_size=1, published=False)
        with self.store.connect() as db:
            db.execute("INSERT INTO table_publications VALUES (?,222,335,446,'sent','sent',NULL,NULL)", (ffa,))
        with self.assertRaises(LabError):
            self.preview(ffa)
        self.assertEqual(self.inspect(team_table)[2], [])

    def test_placing_teammates_can_swap_within_their_historical_bracket(self):
        table = self.table((90, 82), unplaced=(1, 2))
        original = self.inspect(table)
        # An active policy may change after the table was rated.
        self.ratings.policy = copy.deepcopy(self.ratings.policy)
        self.ratings.policy['placements']['default'].insert(3, {'minimum_score': 90, 'mmr': 4000})
        self.apply(table, self.preview(table)['digest'])
        self.assertEqual(self.inspect(table)[3], original[3])

    def test_a_swap_that_changes_an_original_placement_must_use_the_correction_flow(self):
        table = self.table((110, 79), unplaced=(1,))
        original = self.inspect(table)
        with self.assertRaises(LabError):
            self.preview(table)
        self.assertEqual(self.inspect(table), original)

    def test_reporter_ownership_staff_override_and_confirmation_binding(self):
        table = self.table()
        with self.assertRaises(LabError):
            self.preview(table, actor=STAFF)
        preview = self.preview(table)
        with self.assertRaises(LabError):
            self.apply(table, preview['digest'], actor=STAFF, allow_other=True)
        with self.assertRaises(LabError):
            self.apply(table, preview['digest'], reason='A different explanation')
        staff_preview = self.preview(table, actor=STAFF, allow_other=True)
        self.apply(table, staff_preview['digest'], actor=STAFF, allow_other=True)
        self.assertEqual(len(self.inspect(table)[2]), 1)

    def test_names_are_matched_exactly_to_the_original_table_after_rename(self):
        table = self.table()
        with self.store.connect() as db:
            db.execute("UPDATE players SET name='Another name' WHERE user_id=1")
        for pair in ([self.names[1], 'Another name'], [self.names[0], self.names[1].lower()]):
            with self.subTest(pair=pair), self.assertRaises(LabError):
                self.preview(table, pair=pair)
        self.apply(table, self.preview(table)['digest'])
        self.assertEqual(parse_scores(self.inspect(table)[0]['scores'], 2)[:2],
                         [(self.names[0], 90), (self.names[1], 100)])

    def test_disputes_and_pending_reversals_block_swap_and_existing_preview(self):
        table = self.table()
        preview = self.preview(table)
        reversal = self.ratings.request_reversal(table, REPORTER, 'Review the screenshot', EVIDENCE)
        with self.assertRaises(LabError):
            self.apply(table, preview['digest'])
        self.ratings.reject_reversal(reversal, STAFF)
        self.store.flag_table(table, STAFF, 'Conflicting evidence')
        with self.assertRaises(LabError):
            self.preview(table)
        self.assertEqual(self.inspect(table)[2], [])

    def test_preview_rejects_unpublished_unapplied_or_other_season_tables(self):
        pending = self.table(applied=False, published=False)
        with self.assertRaises(LabError):
            self.preview(pending)
        self.ratings.apply(pending, REPORTER, self.ratings.preview(pending, True)['digest'], True)
        with self.assertRaises(LabError):
            self.preview(pending)
        with self.store.connect() as db:
            db.execute("INSERT INTO table_publications VALUES (?,222,333,444,'sent','sent',NULL,NULL)",
                       (pending,))
            db.execute("UPDATE lab_settings SET value='LAB-INITIAL' WHERE key='current_season'")
        with self.assertRaises(LabError):
            self.preview(pending)

    def test_identical_concurrent_confirmations_apply_only_once_and_stale_preview_stays_stale(self):
        table = self.table()
        digest = self.preview(table)['digest']

        def confirm(_):
            try:
                self.apply(table, digest)
                return True
            except LabError:
                return False

        with ThreadPoolExecutor(max_workers=2) as workers:
            self.assertEqual(sum(workers.map(confirm, range(2))), 1)
        with self.store.connect() as db:
            db.execute("UPDATE table_publications SET results_state='sent' WHERE table_id=?", (table,))
        with self.assertRaises(LabError):
            self.apply(table, digest)
        self.assertEqual(len(self.inspect(table)[2]), 1)

    def test_failed_refresh_queue_rolls_back_scores_and_audit_atomically(self):
        table = self.table()
        preview = self.preview(table)
        original = self.inspect(table)
        with self.store.connect() as db:
            db.execute("""CREATE TRIGGER reject_refresh BEFORE UPDATE OF results_state ON table_publications
                         WHEN NEW.results_state='refresh' BEGIN SELECT RAISE(ABORT,'test failure'); END""")
        with self.assertRaises(sqlite3.IntegrityError):
            self.apply(table, preview['digest'])
        self.assertEqual(self.inspect(table), original)
