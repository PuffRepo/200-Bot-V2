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
        self.assertEqual(self.alerts.consume(alert), 3)
        self.assertIsNone(self.alerts.consume(alert))
        self.assertEqual(self.restart_alerts().due([10, 11]), [])

    def test_default_waits_for_next_queue_in_tier_even_if_it_opens_empty(self):
        self.queues.join(10, 1)
        first = self.queues.lineup(10)
        expires = self.alerts.subscribe(10, 40)
        [watch] = self.alerts.subscriptions(10)
        self.assertIsNone(watch.player_count)
        self.assertEqual(watch.expires_at, expires)
        self.alerts = self.restart_alerts()
        self.queues.join(10, 2)
        self.queues.start(11, 41)
        self.assertEqual(self.alerts.due([10, 11]), [])
        self.queues.end(10, 1, privileged=True)
        self.alerts.subscribe(10, 41)
        self.assertEqual(self.alerts.due([10]), [])
        second = self.queues.start(10, 1)
        self.assertGreater(second['id'], first['id'])
        self.assertEqual(second['players'], [])
        a, b = self.alerts.due([10, 11])
        self.assertEqual((a.user_id, b.user_id), (40, 41))
        self.assertEqual([self.alerts.consume(a), self.alerts.consume(b)], [0, 0])
        self.assertEqual(self.alerts.subscriptions(10), [])

    def test_default_notifies_subscriber_when_they_auto_start_queue(self):
        self.alerts.subscribe(10, 40)
        self.assertTrue(self.queues.join(10, 40)['auto_started'])
        [alert] = self.alerts.due([10])
        self.assertEqual(self.alerts.consume(alert), 1)

    def test_unregistered_players_invalid_thresholds_and_expiry(self):
        with self.assertRaisesRegex(LabError, 'Verify'):
            self.alerts.subscribe(10, 99)
        for count in (0, 13, -1, 1.5, True):
            with self.subTest(count=count), self.assertRaises(LabError):
                self.alerts.subscribe(10, 40, count)
        expires = self.alerts.subscribe(10, 40, 10)
        self.now = expires - 1
        self.fill(10, range(1, 11))
        [alert] = self.alerts.due([10])
        self.assertEqual(alert.player_count, 10)
        self.now = expires
        self.assertIsNone(self.alerts.consume(alert))
        self.assertEqual(self.alerts.subscriptions(10), [])
        self.assertEqual(self.alerts.due([10]), [])
        self.assertFalse(self.alerts.unsubscribe(10, 40))

    def test_consume_rechecks_current_queue_count_and_allows_queued_subscriber(self):
        self.alerts.subscribe(10, 40, 2)
        self.fill(10, [1, 2])
        [alert] = self.alerts.due([10])
        self.queues.remove(10, 2)
        self.assertIsNone(self.alerts.consume(alert))
        self.queues.join(10, 40)
        self.assertEqual(self.alerts.consume(alert), 2)

    def test_handoff_opens_a_new_queue_and_active_racers_remain_subscribed(self):
        self.fill(10, range(1, 14))
        self.fill(11, [20, 21])
        self.alerts.subscribe(10, 1)
        self.alerts.subscribe(11, 1, 2)
        [explicit] = self.alerts.due([10, 11])
        self.assertEqual((explicit.channel_id, self.alerts.consume(explicit)), (11, 2))
        self.now += VOTE_SECONDS
        self.queues.finalize_due([10, 11])
        room = self.queues.teams(10)['id']
        self.queues.esn(10, 14, room)
        [opened] = self.alerts.due([10, 11])
        self.assertEqual((opened.channel_id, opened.user_id, self.alerts.consume(opened)), (10, 1, 0))

    def test_full_threshold_and_expired_waiting_seats_are_counted_accurately(self):
        self.alerts.subscribe(10, 40, 12)
        self.fill(10, range(1, 12))
        self.assertEqual(self.alerts.due([10]), [])
        self.queues.join(10, 12)
        self.queues.join(10, 13)
        [full] = self.alerts.due([10])
        self.assertEqual(self.alerts.consume(full), 12)

        self.alerts.subscribe(11, 41, 2)
        self.queues.join(11, 14)
        self.now += WARN_AFTER_SECONDS
        [warning] = [state for kind, state in self.queues.finalize_due([11]) if kind == 'reminder']
        self.queues.mark_delivered(warning, 'reminder', message_id=900)
        self.queues.join(11, 15)
        [waiting] = self.alerts.due([11])
        self.now += WARNING_GRACE_SECONDS
        self.assertIsNone(self.alerts.consume(waiting))
        self.assertEqual(self.alerts.due([11]), [])

    def test_batch_is_bounded_and_concurrent_workers_consume_each_alert_only_once(self):
        for uid in range(2, MAX_BATCH + 6):
            self.alerts.subscribe(10, uid, 1)
        self.queues.join(10, 1)
        self.assertEqual(len(self.alerts.due([10], MAX_BATCH + 100)), MAX_BATCH)
        [first] = self.alerts.due([10], 1)
        [second] = self.alerts.due([10], 1)
        with ThreadPoolExecutor(2) as pool:
            consumed = list(pool.map(self.alerts.consume, (first, second)))
        self.assertCountEqual(consumed, [1, None])
        self.assertFalse(self.alerts.finish(first, retry=True))
        self.assertNotIn(first.user_id, [a.user_id for a in self.alerts.due([10])])

    def test_transient_failure_throttling_survives_restart_without_extending_expiry(self):
        expires = self.alerts.subscribe(10, 40, 1)
        self.queues.join(10, 1)
        [first] = self.alerts.due([10])
        self.assertTrue(self.alerts.finish(first, retry=True))
        self.alerts = self.restart_alerts()
        self.now += RETRY_SECONDS - 1
        self.assertEqual(self.alerts.due([10]), [])
        self.now += 1
        [second] = self.alerts.due([10])
        self.assertEqual(second.expires_at, expires)
        self.assertIsNone(self.alerts.consume(first))
        self.assertTrue(self.alerts.finish(second, retry=True))
        self.now += RETRY_SECONDS
        [third] = self.alerts.due([10])
        self.assertEqual(third.expires_at, expires)
        self.assertFalse(self.alerts.finish(second))
        self.assertEqual(self.alerts.consume(third), 1)

    def test_unsubscribe_or_resubscribe_prevents_stale_callbacks(self):
        self.alerts.subscribe(10, 40, 1)
        self.alerts.subscribe(11, 40, 1)
        self.fill(10, [1])
        self.fill(11, [2])
        [previous] = self.alerts.due([10])
        self.alerts.subscribe(10, 40, 2)
        self.assertIsNone(self.alerts.consume(previous))
        self.assertFalse(self.alerts.finish(previous))
        self.queues.join(10, 3)
        [current] = self.alerts.due([10])
        self.assertEqual(current.player_count, 2)
        self.assertTrue(self.alerts.unsubscribe(10, 40))
        self.assertFalse(self.alerts.unsubscribe(10, 40))
        self.assertIsNone(self.alerts.consume(current))
        self.assertEqual([a.channel_id for a in self.alerts.due([10, 11])], [11])

    def test_stale_season_and_retired_accounts_cannot_receive_alerts(self):
        self.alerts.subscribe(10, 40, 1)
        self.queues.join(10, 1)
        [old_season] = self.alerts.due([10])
        self.store.start_lab_season('LAB-S9', 999)
        self.queues.join(10, 1)
        self.assertIsNone(self.alerts.consume(old_season))
        self.assertEqual(self.alerts.subscriptions(10), [])
        self.assertEqual(self.alerts.due([10]), [])

        self.alerts.subscribe(10, 40, 1)
        [old_account] = self.alerts.due([10])
        transfers = AccountTransfers(self.store)
        p = transfers.preview(40, 100, 999, 'Verified replacement account')
        transfers.apply(40, 100, 999, 'Verified replacement account', p['digest'])
        self.assertIsNone(self.alerts.consume(old_account))
        self.assertEqual(self.alerts.subscriptions(10), [])
        self.assertEqual(self.alerts.due([10]), [])
        with self.assertRaisesRegex(LabError, 'Verify'):
            self.alerts.subscribe(10, 40, 1)
        self.alerts.subscribe(10, 100, 1)
        self.assertEqual([a.user_id for a in self.alerts.due([10])], [100])

    def test_list_is_grouped_by_trigger_and_excludes_other_tiers_and_unsubscribed(self):
        for uid, count in [(1, 12), (2, 2), (3, None), (4, 2), (5, None), (6, 3)]:
            self.alerts.subscribe(10, uid, count)
        self.alerts.subscribe(11, 7)
        self.alerts.unsubscribe(10, 6)
        self.assertEqual([(a.user_id, a.player_count) for a in self.alerts.subscriptions(10)],
                         [(3, None), (5, None), (2, 2), (4, 2), (1, 12)])

    def test_previous_private_subscriptions_are_neither_pinged_nor_listed(self):
        with self.store.connect() as db:
            db.execute('DROP TABLE mogi_alerts')
            db.execute('''CREATE TABLE mogi_alerts(season TEXT NOT NULL,channel_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,player_count INTEGER NOT NULL CHECK(player_count BETWEEN 1 AND 12),
                expires_at INTEGER NOT NULL,version TEXT NOT NULL,next_attempt INTEGER NOT NULL,lease TEXT,
                PRIMARY KEY(season,channel_id,user_id))''')
            db.execute('INSERT INTO mogi_alerts VALUES (?,?,?,?,?,?,?,NULL)',
                       ('LAB-INITIAL',10,40,1,self.now+100,'private-preview',self.now))
        self.alerts = self.restart_alerts()
        self.queues.join(10, 1)
        self.assertEqual(self.alerts.subscriptions(10), [])
        self.assertEqual(self.alerts.due([10]), [])
        self.alerts.subscribe(10, 40, 1)
        [alert] = self.alerts.due([10])
        self.assertEqual(self.alerts.consume(alert), 1)


if __name__ == '__main__':
    unittest.main()
