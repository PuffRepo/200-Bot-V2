import json
import tempfile
import unittest
from pathlib import Path

from v2.lab_store import LabError, LabStore, mkc_id, parse_scores


class LabStoreTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.db = LabStore(Path(self.temp.name) / 'lab.sqlite3')

    def test_verification_review_is_atomic_and_prevents_duplicate_identity(self):
        with self.assertRaises(LabError):
            mkc_id('https://mkcentral.com.attacker.example/registry/players/profile?id=17')
        request = self.db.request_verify(101, 'https://mkcentral.com/en-us/registry/players/profile?id=17')
        with self.assertRaises(LabError):
            self.db.review(request, 101, True, 'First')
        with self.assertRaises(LabError):
            self.db.review(request, 202, True, 'bad\nname')
        with self.db.connect() as db:
            self.assertEqual(db.execute('SELECT status FROM requests WHERE id=?',(request,)).fetchone()[0], 'pending')
        self.assertEqual(self.db.review(request,202,True,'First'), 'approved')
        with self.assertRaises(LabError):
            self.db.request_verify(303,'https://mkcentral.com/registry/players/profile?id=17')
        with self.assertRaises(LabError):
            self.db.review(request,202,True,'First')

    def test_name_strike_and_table_are_isolated_from_mmr(self):
        for user, name in ((101,'First'),(102,'Second')):
            req=self.db.request_verify(user,f'https://mkcentral.com/registry/players/profile?id={user}')
            self.db.review(req,999,True,name)
        req=self.db.request_name(101,'Changed')
        with self.assertRaises(LabError):
            self.db.request_name(101,'Again')
        self.db.review(req,999,True)
        scores=' '.join(f'{name} 82' for name in ['Changed','Second']+[f'P{i}' for i in range(10)])
        with self.assertRaises(LabError):
            self.db.submit_table(999,2,scores)
        for i in range(10):
            req=self.db.request_verify(i+500,f'https://mkcentral.com/registry/players/profile?id={i+500}')
            self.db.review(req,999,True,f'P{i}')
        table=self.db.submit_table(999,2,scores)
        strike=self.db.strike(999,101,'Staff reviewed',0)
        with self.db.connect() as db:
            self.assertEqual(db.execute('SELECT status FROM tables WHERE id=?',(table,)).fetchone()[0],'pending')
            self.assertEqual(db.execute('SELECT mmr_penalty FROM strikes WHERE id=?',(strike,)).fetchone()[0],0)
            self.assertEqual([r[1] for r in db.execute('PRAGMA table_info(players)')],
                             ['user_id','mkc_id','name','verified_by','verified_at'])
        with self.assertRaises(LabError):
            parse_scores(scores.replace('Second 82','Second 81'),2)

    def test_wrong_submission_total_identifies_actual_expected_and_difference(self):
        players = [(f'Player {i:02}', 82) for i in range(1,13)]
        low = json.dumps([('Player 01',81), *players[1:]])
        high = '\n'.join(f'{name}\t{score}' for name,score in [('Player 01',85), *players[1:]])
        for raw, format_size, error in (
            (low,1,r'983; expected 984 \(1 point short\)'),
            (high,4,r'987; expected 984 \(3 points over\)'),
        ):
            with self.subTest(format_size=format_size), self.assertRaisesRegex(LabError,error):
                self.db.submit_table(999,format_size,raw)
        with self.db.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM tables').fetchone()[0],0)

    def test_score_layout_and_individual_errors_are_separate_from_total(self):
        good = [(f'Player {i:02}', 82) for i in range(1,13)]
        malformed = (good[:11], [('Player 01',181), *good[1:]], [('Player 01',-1), *good[1:]])
        for pairs, error in zip(malformed, ('12 name/score pairs','0 to 180','nonnegative whole numbers')):
            with self.subTest(error=error), self.assertRaisesRegex(LabError,error):
                parse_scores(json.dumps(pairs),2)

    def test_mmr_deduction_proposal_has_no_strike_or_rating_side_effect(self):
        req = self.db.request_verify(101, 'https://mkcentral.com/registry/players/profile?id=101')
        self.db.review(req, 999, True, 'First')
        with self.assertRaises(LabError):
            self.db.propose_mmr_deduction(999, 101, 0, 'test')
        with self.assertRaises(LabError):
            self.db.propose_mmr_deduction(999, 404, 50, 'test')
        adjustment_id = self.db.propose_mmr_deduction(999, 101, 50, 'Test adjustment')
        with self.db.connect() as db:
            record = db.execute('SELECT amount,reason,status FROM mmr_adjustments WHERE id=?',
                                (adjustment_id,)).fetchone()
            self.assertEqual(tuple(record), (-50, 'Test adjustment', 'proposed'))
            self.assertEqual(db.execute('SELECT count(*) FROM strikes').fetchone()[0], 0)

    def test_table_review_requires_other_staff_and_prevents_duplicate(self):
        for i in range(12):
            req = self.db.request_verify(100+i, f'https://mkcentral.com/registry/players/profile?id={100+i}')
            self.db.review(req, 999, True, f'LAB{i:02d}')
        scores = ' '.join(f'LAB{i:02d} 82' for i in range(12))
        table_id = self.db.submit_table(999, 2, scores)
        with self.assertRaises(LabError):
            self.db.submit_table(888, 2, scores.lower())
        with self.assertRaises(LabError):
            self.db.review_table(table_id, 999, True)
        self.assertEqual(self.db.review_table(table_id, 888, True), 'validated')
        with self.assertRaises(LabError):
            self.db.review_table(table_id, 777, False)
        with self.db.connect() as db:
            row = db.execute('SELECT status FROM tables WHERE id=?',(table_id,)).fetchone()
            review = db.execute('SELECT reviewer_id,decision FROM table_reviews WHERE table_id=?',
                                (table_id,)).fetchone()
            self.assertEqual(row[0], 'validated')
            self.assertEqual(tuple(review), (888, 'validated'))
            self.assertEqual(db.execute('SELECT count(*) FROM mmr_adjustments').fetchone()[0], 0)
        rejected_id = self.db.submit_table(999, 2, scores.replace('LAB00 82 LAB01 82', 'LAB00 83 LAB01 81'))
        self.assertEqual(self.db.review_table(rejected_id, 888, False), 'rejected')
        self.assertIsInstance(self.db.submit_table(999, 2, scores.replace('LAB00 82 LAB01 82', 'LAB00 83 LAB01 81')), int)


if __name__ == '__main__':
    unittest.main()
