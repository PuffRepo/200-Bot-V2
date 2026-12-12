"""Account transfers preserve historical author IDs without bypassing review."""
from pathlib import Path
import tempfile
import unittest

from v2.account_identity import is_retired, same_player
from v2.correction_policy import assert_replacement_reviewer, assert_reversal_reviewer
from v2.flag_requests import FlagRequests
from v2.lab_ratings import LabRatings
from v2.lab_store import LabError, LabStore
from v2.loss_reductions import LossReductions
from v2.moderation import Moderation


class AccountIdentityTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = LabStore(Path(folder.name) / 'lab.sqlite3')
        self.ratings = LabRatings(self.store)
        self.moderation = Moderation(self.store)
        with self.store.connect() as db:
            db.executemany('INSERT INTO players(user_id,name,verified_by) VALUES (?,?,-1)',
                           ((300+i,f'Player{i:02}') for i in range(1,13)))
        self.score_text = ' '.join(f'Player{i:02} 82' for i in range(1,13))

    def links(self):
        with self.store.connect() as db:
            db.executescript('''
                CREATE TABLE account_transfers(old_user_id INTEGER PRIMARY KEY,new_user_id INTEGER NOT NULL UNIQUE);
                INSERT INTO account_transfers VALUES (101,201),(201,301),(102,302),(103,303);
            ''')

    def test_exact_ids_without_transfer_table_and_later_lineage(self):
        with self.store.connect() as db:
            self.assertTrue(same_player(db,101,101))
            self.assertFalse(same_player(db,101,301))
            self.assertFalse(is_retired(db,101))
        self.links()
        with self.store.connect() as db:
            self.assertTrue(same_player(db,101,301))
            self.assertTrue(same_player(db,301,101))
            self.assertTrue(same_player(db,201,301))
            self.assertFalse(same_player(db,301,302))
            self.assertFalse(same_player(db,None,301))
            self.assertTrue(is_retired(db,101))
            self.assertTrue(is_retired(db,201))
            self.assertFalse(is_retired(db,301))

    def test_retired_account_cannot_reregister_or_use_a_stale_request(self):
        profile = 'https://mkcentral.com/registry/players/profile?id=100'
        pending = self.store.request_verify(101,profile)
        self.links()
        with self.assertRaisesRegex(LabError,'retired'):
            self.store.request_verify(201,profile)
        with self.assertRaisesRegex(LabError,'retired'):
            self.store.review(pending,990,True,'Unclaimed')
        with self.store.connect() as db:
            self.assertIsNone(db.execute('SELECT 1 FROM players WHERE user_id=101').fetchone())
            self.assertEqual(db.execute('SELECT status FROM requests WHERE id=?',(pending,)).fetchone()[0],'pending')
        self.assertEqual(self.store.review(pending,990,False),'rejected')

    def test_name_and_country_requests_cannot_be_self_approved_from_previous_id(self):
        self.links()
        rename = self.store.request_name(301,'Different')
        with self.assertRaisesRegex(LabError,'own request'):
            self.store.review(rename,101,True)
        flags = FlagRequests(self.store)
        country = flags.request(301,'US')
        with self.assertRaisesRegex(LabError,'different staff'):
            flags.preview(country,201)
        with self.assertRaisesRegex(LabError,'different staff'):
            flags.review(country,101,True)
        independent = flags.preview(country,990)
        self.assertEqual(flags.review(country,990,True,independent['digest']),'approved')

    def test_flag_and_correction_review_consider_prior_accounts(self):
        self.links()
        table = self.store.submit_table(101,2,self.score_text)
        applied = self.ratings.preview(table,True)
        self.ratings.apply(table,101,applied['digest'],True)
        flag = self.store.flag_table(table,102,'Review posted score')
        for actor in (301,302):
            with self.subTest(actor=actor), self.assertRaisesRegex(LabError,'independent'):
                self.store.resolve_flag(flag,actor,True,'Needs a correction')
        self.assertEqual(self.store.resolve_flag(flag,990,True,'Needs a correction'),'upheld')

        request_id = self.ratings.request_reversal(table,103,'Correct the posted score','https://discord.com/channels/1/2/3')
        preview = self.ratings.reversal_preview(request_id)
        for actor in (301,302,303):
            with self.subTest(actor=actor), self.store.connect() as db:
                row = db.execute('SELECT * FROM table_reversal_requests WHERE id=?',(request_id,)).fetchone()
                with self.assertRaisesRegex(LabError,'independent'):
                    assert_reversal_reviewer(db,row,actor)
            with self.assertRaisesRegex(LabError,'independent'):
                self.ratings.reject_reversal(request_id,actor)
        self.ratings.approve_reversal(request_id,990,preview['digest'])
        corrected = self.store.submit_table(401,2,self.score_text,
                                            evidence='https://discord.com/channels/1/2/3',replaces_table_id=table)
        for actor in (301,302,303):
            with self.subTest(actor=actor), self.store.connect() as db:
                with self.assertRaisesRegex(LabError,'independent'):
                    assert_replacement_reviewer(db,corrected,actor)
        self.assertEqual(self.store.review_table(corrected,990,True),'validated')
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT reporter_id FROM tables WHERE id=?',(table,)).fetchone()[0],101)
            self.assertEqual(db.execute('SELECT actor_id FROM table_flags WHERE id=?',(flag,)).fetchone()[0],102)
            self.assertEqual(db.execute('SELECT requester_id FROM table_reversal_requests WHERE id=?',(request_id,)).fetchone()[0],103)

    def test_no_self_refunds_across_transfers(self):
        self.links()
        strike = self.store.strike(990,301,'Strike reason',5)
        with self.assertRaisesRegex(LabError,'own strike'):
            self.moderation.unstrike(101,strike,'Review','unstrike:1')
        reductions = LossReductions(self.store)
        with self.assertRaisesRegex(LabError,'own loss'):
            reductions.preview(1,301,201,'1/2','Review')
        with self.store.connect() as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM strike_removals').fetchone()[0],0)
            self.assertEqual(db.execute('SELECT COUNT(*) FROM loss_reductions').fetchone()[0],0)


if __name__ == '__main__':
    unittest.main()
