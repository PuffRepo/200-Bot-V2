"""One-shot Mogi DM subscriptions against the real SQLite queue schema."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from v2.account_transfer import AccountTransfers
from v2.lab_ratings import LabRatings
from v2.lab_store import LabError, LabStore
from v2.mogi_alerts import ALERT_TTL_SECONDS, MAX_BATCH, RETRY_SECONDS, MogiAlerts
from v2.mogi_queue import MogiQueues, VOTE_SECONDS, WARNING_GRACE_SECONDS, WARN_AFTER_SECONDS


class MogiAlertsStoreTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = LabStore(Path(directory.name) / 'alerts.sqlite3')
        LabRatings(self.store)
        self.now = 100000
        self.queues = MogiQueues(self.store, clock=lambda: self.now)
        self.alerts = self.restart_alerts()
        with self.store.connect() as db:
            db.executemany('INSERT INTO players(user_id,name,verified_by) VALUES (?,?,999)',
                           [(uid, f'Player {uid}') for uid in range(1, 45)])

    def restart_alerts(self):
        return MogiAlerts(self.store, clock=lambda: self.now)

    def fill(self, channel_id, user_ids):
        for uid in user_ids:
            self.queues.join(channel_id, uid)

    def test_subscription_before_queue_exists_is_persistent_scoped_and_one_shot(self):
        expires = self.alerts.subscribe(10, 40, 3)
        self.assertEqual(expires, self.now + ALERT_TTL_SECONDS)
        self.alerts = self.restart_alerts()
        self.assertEqual(self.alerts.due([10]), [])
        self.fill(11, [4, 5, 6, 7])
        self.fill(10, [1, 2])
        self.assertEqual(self.alerts.due([10, 11]), [])
        self.queues.join(10, 3)
        self.assertEqual(self.alerts.due([11]), [])
        [alert] = self.alerts.due([10, 11])
        self.assertEqual((alert.channel_id, alert.user_id, alert.player_count, alert.expires_at), (10, 40, 3, expires))
        self.assertEqual(self.alerts.claim(alert), 3)
        self.assertTrue(self.alerts.finish(alert))
        self.assertEqual(self.restart_alerts().due([10, 11]), [])

    def test_unregistered_players_invalid_thresholds_and_expiry(self):
        with self.assertRaisesRegex(LabError, 'Verify'):
            self.alerts.subscribe(10, 99)
        for count in (0, 13, -1, 1.5, True):
            with self.subTest(count=count), self.assertRaises(LabError):
                self.alerts.subscribe(10, 40, count)
        expires = self.alerts.subscribe(10, 40)
        self.now = expires - 1
        self.fill(10, range(1, 11))
        [alert] = self.alerts.due([10])
        self.assertEqual(alert.player_count, 10)
        self.now = expires
        self.assertIsNone(self.alerts.claim(alert))
        self.assertEqual(self.alerts.due([10]), [])
        self.assertFalse(self.alerts.unsubscribe(10, 40))

    def test_claim_checks_threshold_and_live_participation_again(self):
        self.alerts.subscribe(10, 40, 2)
        self.fill(10, [1, 2])
        [alert] = self.alerts.due([10])
        self.queues.remove(10, 2)
        self.assertIsNone(self.alerts.claim(alert))
        self.queues.join(10, 2)
        self.queues.join(11, 40)
        self.assertIsNone(self.alerts.claim(alert))
        self.assertEqual(self.alerts.due([10, 11]), [])
        self.queues.end(11, 40, privileged=True)
        self.queues.join(10, 3)
        self.assertEqual(self.alerts.claim(alert), 3)

    def test_active_racers_and_standbys_do_not_get_dms_but_handoff_releases_standby(self):
        self.fill(10, range(1, 14))
        self.fill(11, [20, 21])
        for uid in (1, 13):
            self.alerts.subscribe(11, uid, 2)
        self.assertEqual(self.alerts.due([10, 11]), [])
        self.now += VOTE_SECONDS
        self.queues.finalize_due([10, 11])
        room = self.queues.teams(10)['id']
        self.queues.esn(10, 14, room)
        self.assertEqual([a.user_id for a in self.alerts.due([11])], [13])
        self.queues.finish(10, room, 14)
        self.assertEqual([a.user_id for a in self.alerts.due([11])], [1, 13])

    def test_full_threshold_and_expired_waiting_seats_are_counted_accurately(self):
        self.alerts.subscribe(10, 40, 12)
        self.fill(10, range(1, 12))
        self.assertEqual(self.alerts.due([10]), [])
        self.queues.join(10, 12)
        self.queues.join(10, 13)
        [full] = self.alerts.due([10])
        self.assertEqual(self.alerts.claim(full), 12)

        self.alerts.subscribe(11, 41, 2)
        self.queues.join(11, 14)
        self.now += WARN_AFTER_SECONDS
        [warning] = [state for kind, state in self.queues.finalize_due([11]) if kind == 'reminder']
        self.queues.mark_delivered(warning, 'reminder', message_id=900)
        self.queues.join(11, 15)
        [waiting] = self.alerts.due([11])
        self.now += WARNING_GRACE_SECONDS
        self.assertIsNone(self.alerts.claim(waiting))
        self.assertEqual(self.alerts.due([11]), [])

    def test_batch_is_bounded_and_losing_a_claim_cannot_finish_the_winning_lease(self):
        for uid in range(2, MAX_BATCH + 6):
            self.alerts.subscribe(10, uid, 1)
        self.queues.join(10, 1)
        self.assertEqual(len(self.alerts.due([10], MAX_BATCH + 100)), MAX_BATCH)
        [first] = self.alerts.due([10], 1)
        [second] = self.alerts.due([10], 1)
        with ThreadPoolExecutor(2) as pool:
            claimed = list(pool.map(self.alerts.claim, (first, second)))
        self.assertCountEqual(claimed, [1, None])
        winner, loser = (first, second) if claimed[0] else (second, first)
        self.assertFalse(self.alerts.finish(loser, retry=True))
        self.assertFalse(self.alerts.finish(loser))
        self.assertTrue(self.alerts.finish(winner))
        self.assertNotIn(winner.user_id, [a.user_id for a in self.alerts.due([10])])

    def test_transient_failure_throttling_survives_restart_without_extending_expiry(self):
        expires = self.alerts.subscribe(10, 40, 1)
        self.queues.join(10, 1)
        [first] = self.alerts.due([10])
        self.assertTrue(self.alerts.finish(first, retry=True))  # Failure before claim.
        self.alerts = self.restart_alerts()
        self.now += RETRY_SECONDS - 1
        self.assertEqual(self.alerts.due([10]), [])
        self.now += 1
        [second] = self.alerts.due([10])
        self.assertEqual(second.expires_at, expires)
        self.assertIsNone(self.alerts.claim(first))
        self.assertEqual(self.alerts.claim(second), 1)
        self.assertTrue(self.alerts.finish(second, retry=True))
        self.now += RETRY_SECONDS
        [third] = self.alerts.due([10])
        self.assertEqual(third.expires_at, expires)
        self.assertFalse(self.alerts.finish(second))
        self.assertEqual(self.alerts.claim(third), 1)

    def test_unsubscribe_or_resubscribe_prevents_stale_callbacks(self):
        self.alerts.subscribe(10, 40, 1)
        self.alerts.subscribe(11, 40, 1)
        self.fill(10, [1])
        self.fill(11, [2])
        [previous] = self.alerts.due([10])
        self.assertEqual(self.alerts.claim(previous), 1)
        self.alerts.subscribe(10, 40, 2)
        self.assertFalse(self.alerts.finish(previous))
        self.queues.join(10, 3)
        [current] = self.alerts.due([10])
        self.assertEqual(current.player_count, 2)
        self.assertTrue(self.alerts.unsubscribe(10, 40))
        self.assertFalse(self.alerts.unsubscribe(10, 40))
        self.assertIsNone(self.alerts.claim(current))
        self.assertEqual([a.channel_id for a in self.alerts.due([10, 11])], [11])

    def test_stale_season_and_retired_accounts_cannot_receive_alerts(self):
        self.alerts.subscribe(10, 40, 1)
        self.queues.join(10, 1)
        [old_season] = self.alerts.due([10])
        self.store.start_lab_season('LAB-S9', 999)
        self.queues.join(10, 1)
        self.assertIsNone(self.alerts.claim(old_season))
        self.assertEqual(self.alerts.due([10]), [])

        self.alerts.subscribe(10, 40, 1)
        [old_account] = self.alerts.due([10])
        transfers = AccountTransfers(self.store)
        p = transfers.preview(40, 100, 999, 'Verified replacement account')
        transfers.apply(40, 100, 999, 'Verified replacement account', p['digest'])
        self.assertIsNone(self.alerts.claim(old_account))
        self.assertEqual(self.alerts.due([10]), [])
        with self.assertRaisesRegex(LabError, 'Verify'):
            self.alerts.subscribe(10, 40, 1)
        self.alerts.subscribe(10, 100, 1)
        self.assertEqual([a.user_id for a in self.alerts.due([10])], [100])


if __name__ == '__main__':
    unittest.main()
