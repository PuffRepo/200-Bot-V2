"""Durable one-shot queue alerts. Discord sends take place outside SQLite."""
from dataclasses import dataclass
import time
from uuid import uuid4

from v2.lab_store import LabError
from v2.mogi_queue import STARTERS, STALE_FULL_SECONDS, WARNING_GRACE_SECONDS, _EXPIRED_WAIT


ALERT_TTL_SECONDS = 24 * 60 * 60
RETRY_SECONDS = 5 * 60
MAX_BATCH = 20

_SCHEMA = '''CREATE TABLE IF NOT EXISTS mogi_alerts (
    season TEXT NOT NULL,
    channel_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    player_count INTEGER CHECK(player_count BETWEEN 1 AND 12),
    after_queue_id INTEGER CHECK(after_queue_id>=0),
    expires_at INTEGER NOT NULL,
    version TEXT NOT NULL,
    next_attempt INTEGER NOT NULL,
    audience TEXT NOT NULL DEFAULT 'channel' CHECK(audience IN ('channel','private')),
    CHECK((player_count IS NULL)=(after_queue_id IS NOT NULL)),
    PRIMARY KEY(season,channel_id,user_id)
)'''


@dataclass(frozen=True)
class MogiSubscription:
    season: str
    channel_id: int
    user_id: int
    player_count: int | None
    expires_at: int


@dataclass(frozen=True)
class MogiAlert(MogiSubscription):
    version: str
    next_attempt: int


class MogiAlerts:
    def __init__(self, store, *, clock=time.time):
        self.store = store
        self.clock = clock
        with store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            # No player FK: a transfer must not redirect a personal subscription.
            columns = {row['name'] for row in db.execute('PRAGMA table_info(mogi_alerts)')}
            if columns and 'after_queue_id' not in columns:
                db.execute('ALTER TABLE mogi_alerts RENAME TO mogi_alerts_private')
                db.execute(_SCHEMA)
                # A private preview opt-in does not authorize a visible channel tag.
                db.execute('''INSERT INTO mogi_alerts(season,channel_id,user_id,player_count,expires_at,
                              version,next_attempt,audience)
                              SELECT season,channel_id,user_id,player_count,expires_at,version,
                              next_attempt,'private' FROM mogi_alerts_private''')
                db.execute('DROP TABLE mogi_alerts_private')
            else:
                db.execute(_SCHEMA)

    @staticmethod
    def _season(db):
        return db.execute("SELECT value FROM lab_settings WHERE key='current_season'").fetchone()[0]

    def subscribe(self, channel_id, user_id, player_count=None):
        if player_count is not None and (type(player_count) is not int or not 1 <= player_count <= STARTERS):
            raise LabError('Choose a player count from 1 to 12.')
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if not db.execute('SELECT 1 FROM players WHERE user_id=?', (user_id,)).fetchone():
                raise LabError('Verify with the Lounge bot before subscribing to Mogi alerts.')
            season = self._season(db)
            now = int(self.clock())
            expires_at = now + ALERT_TTL_SECONDS
            after_queue_id = (db.execute('SELECT COALESCE(MAX(id),0) FROM mogi_queues WHERE season=? AND channel_id=?',
                                         (season, channel_id)).fetchone()[0] if player_count is None else None)
            db.execute('''INSERT INTO mogi_alerts(season,channel_id,user_id,player_count,after_queue_id,
                              expires_at,version,next_attempt,audience)
                          VALUES (?,?,?,?,?,?,?,?,'channel')
                          ON CONFLICT(season,channel_id,user_id) DO UPDATE SET
                              player_count=excluded.player_count,after_queue_id=excluded.after_queue_id,
                              expires_at=excluded.expires_at,version=excluded.version,
                              next_attempt=excluded.next_attempt,audience='channel' ''',
                       (season, channel_id, user_id, player_count, after_queue_id, expires_at, uuid4().hex, now))
            return expires_at

    def unsubscribe(self, channel_id, user_id):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            return bool(db.execute('DELETE FROM mogi_alerts WHERE season=? AND channel_id=? AND user_id=?',
                                   (self._season(db), channel_id, user_id)).rowcount)

    def subscriptions(self, channel_id):
        """List current opted-in accounts, grouped by trigger and ordered by user ID."""
        with self.store.connect() as db:
            db.execute('BEGIN')
            rows = db.execute('''SELECT a.season, a.channel_id,
                a.user_id, a.player_count, a.expires_at FROM mogi_alerts a
                JOIN players p ON p.user_id=a.user_id WHERE a.season=? AND a.channel_id=?
                    AND a.expires_at>? AND a.audience='channel' ORDER BY a.player_count,a.user_id''',
                (self._season(db), channel_id, int(self.clock())))
            return [MogiSubscription(*row) for row in rows]

    @staticmethod
    def _eligible(db, season, now, selector, params, limit):
        cutoff = now - WARNING_GRACE_SECONDS
        # Expired waiting seats do not contribute to count alerts. Any opted-in
        # player may be tagged; their own participation does not cancel a watch.
        return db.execute(f'''SELECT * FROM (
            SELECT a.*, q.id AS queue_id, min({STARTERS}, (SELECT COUNT(*) FROM mogi_players m
                WHERE m.queue_id=q.id AND (q.state!='open' OR NOT {_EXPIRED_WAIT}))) AS current_count
            FROM mogi_alerts a
            JOIN players subscriber ON subscriber.user_id=a.user_id
            JOIN mogi_queues q ON q.season=a.season AND q.channel_id=a.channel_id AND q.state!='closed'
            WHERE (q.state='open' OR q.full_at>?)
              AND a.season=? AND a.expires_at>? AND a.next_attempt<=? AND a.audience='channel' AND ({selector})
            ) WHERE current_count>=player_count OR queue_id>after_queue_id
            ORDER BY next_attempt,expires_at,channel_id,user_id LIMIT ?''',
            (cutoff, now - STALE_FULL_SECONDS, season, now, now, *params, limit))

    def due(self, channel_ids, limit=MAX_BATCH):
        """Preview a bounded batch; only current configured routes can produce tags."""
        channels = tuple(dict.fromkeys(channel_ids))
        limit = min(limit, MAX_BATCH)
        if not channels or limit <= 0:
            return []
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            season = self._season(db)
            now = int(self.clock())
            db.execute('''DELETE FROM mogi_alerts WHERE season!=? OR expires_at<=?
                          OR NOT EXISTS (SELECT 1 FROM players p WHERE p.user_id=mogi_alerts.user_id)''',
                       (season, now))
            channels_sql = ','.join('?' for _ in channels)
            rows = self._eligible(db, season, now, f'a.channel_id IN ({channels_sql})', channels, limit)
            return [MogiAlert(row['season'], row['channel_id'], row['user_id'], row['player_count'],
                              row['expires_at'], row['version'], row['next_attempt'])
                    for row in rows]

    @staticmethod
    def _key(alert):
        return alert.season, alert.channel_id, alert.user_id, alert.version

    def consume(self, alert):
        """Recheck and remove one shot before posting. An empty new queue returns 0."""
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            row = self._eligible(db, self._season(db), int(self.clock()), '''a.season=? AND a.channel_id=?
                AND a.user_id=? AND a.version=? AND a.next_attempt=?''',
                (*self._key(alert), alert.next_attempt), 1).fetchone()
            if row is None:
                return None
            db.execute('DELETE FROM mogi_alerts WHERE season=? AND channel_id=? AND user_id=? AND version=?',
                       self._key(alert))
            return row['current_count']

    def finish(self, alert, *, retry=False):
        """Discard an undeliverable alert or throttle a transient check failure."""
        # A stale check cannot modify a replacement watch or cancel a newer retry.
        condition = 'WHERE season=? AND channel_id=? AND user_id=? AND version=? AND next_attempt=?'
        params = (*self._key(alert), alert.next_attempt)
        with self.store.connect() as db:
            if retry:
                result = db.execute('UPDATE mogi_alerts SET next_attempt=? ' + condition,
                                    (int(self.clock()) + RETRY_SECONDS, *params))
            else:
                result = db.execute('DELETE FROM mogi_alerts ' + condition, params)
            return bool(result.rowcount)
