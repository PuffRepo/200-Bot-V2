"""Durable one-shot queue alerts. Discord sends take place outside SQLite."""
from dataclasses import dataclass
import time
from uuid import uuid4

from v2.lab_store import LabError
from v2.mogi_queue import STARTERS, STALE_FULL_SECONDS, WARNING_GRACE_SECONDS, _EXPIRED_WAIT


ALERT_TTL_SECONDS = 24 * 60 * 60
RETRY_SECONDS = 5 * 60
MAX_BATCH = 20


@dataclass(frozen=True)
class MogiAlert:
    season: str
    channel_id: int
    user_id: int
    player_count: int
    expires_at: int
    version: str
    previous_lease: str | None
    next_attempt: int
    lease: str


class MogiAlerts:
    def __init__(self, store, *, clock=time.time):
        self.store = store
        self.clock = clock
        with store.connect() as db:
            # No player FK: retirement/replacement must not redirect a Discord DM.
            db.execute('''CREATE TABLE IF NOT EXISTS mogi_alerts (
                season TEXT NOT NULL,
                channel_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                player_count INTEGER NOT NULL CHECK(player_count BETWEEN 1 AND 12),
                expires_at INTEGER NOT NULL,
                version TEXT NOT NULL,
                next_attempt INTEGER NOT NULL,
                lease TEXT,
                PRIMARY KEY(season,channel_id,user_id)
            )''')

    @staticmethod
    def _season(db):
        return db.execute("SELECT value FROM lab_settings WHERE key='current_season'").fetchone()[0]

    def subscribe(self, channel_id, user_id, player_count=10):
        if type(player_count) is not int or not 1 <= player_count <= STARTERS:
            raise LabError('Choose a player count from 1 to 12.')
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if not db.execute('SELECT 1 FROM players WHERE user_id=?', (user_id,)).fetchone():
                raise LabError('Verify with the Lounge bot before subscribing to Mogi alerts.')
            now = int(self.clock())
            expires_at = now + ALERT_TTL_SECONDS
            db.execute('''INSERT INTO mogi_alerts(season,channel_id,user_id,player_count,expires_at,version,next_attempt)
                          VALUES (?,?,?,?,?,?,?)
                          ON CONFLICT(season,channel_id,user_id) DO UPDATE SET
                              player_count=excluded.player_count,expires_at=excluded.expires_at,
                              version=excluded.version,next_attempt=excluded.next_attempt,lease=NULL''',
                       (self._season(db), channel_id, user_id, player_count, expires_at, uuid4().hex, now))
            return expires_at

    def unsubscribe(self, channel_id, user_id):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            return bool(db.execute('DELETE FROM mogi_alerts WHERE season=? AND channel_id=? AND user_id=?',
                                   (self._season(db), channel_id, user_id)).rowcount)

    @staticmethod
    def _eligible(db, season, now, selector, params, limit):
        cutoff = now - WARNING_GRACE_SECONDS
        # Parked rooms keep the first twelve committed, but release standbys.
        # Expired waiting seats neither contribute to the threshold nor block delivery.
        return db.execute(f'''SELECT * FROM (
            SELECT a.*, min({STARTERS}, (SELECT COUNT(*) FROM mogi_players m
                WHERE m.queue_id=q.id AND (q.state!='open' OR NOT {_EXPIRED_WAIT}))) AS current_count
            FROM mogi_alerts a
            JOIN players subscriber ON subscriber.user_id=a.user_id
            JOIN mogi_queues q ON q.season=a.season AND q.channel_id=a.channel_id AND q.state!='closed'
            WHERE (q.state='open' OR q.full_at>?)
              AND a.season=? AND a.expires_at>? AND a.next_attempt<=? AND ({selector})
              AND NOT EXISTS (
                  SELECT 1 FROM mogi_players m
                  JOIN mogi_queues occupied ON occupied.id=m.queue_id
                  LEFT JOIN mogi_room_handoffs h ON h.queue_id=occupied.id
                  WHERE m.user_id=a.user_id AND occupied.season=a.season AND (
                      occupied.state='full'
                      OR (occupied.state='open' AND NOT {_EXPIRED_WAIT})
                      OR (h.queue_id IS NOT NULL AND h.finished_at IS NULL AND (
                          SELECT count(*) FROM mogi_players ahead
                          WHERE ahead.queue_id=m.queue_id AND ahead.position<m.position
                      )<{STARTERS})
                  )
              )
            ) WHERE current_count>=player_count
            ORDER BY next_attempt,expires_at,channel_id,user_id LIMIT ?''',
            (cutoff, now - STALE_FULL_SECONDS, season, now, now, *params, cutoff, limit))

    def due(self, channel_ids, limit=MAX_BATCH):
        """Preview a bounded batch; only current configured routes can produce DMs."""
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
                              row['expires_at'], row['version'], row['lease'], row['next_attempt'], uuid4().hex)
                    for row in rows]

    @staticmethod
    def _key(alert):
        return alert.season, alert.channel_id, alert.user_id, alert.version

    def claim(self, alert):
        """Acquire a delivery lease and return the newly verified queue count."""
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            now = int(self.clock())
            row = self._eligible(db, self._season(db), now, '''a.season=? AND a.channel_id=?
                AND a.user_id=? AND a.version=? AND a.next_attempt=? AND a.lease IS ?''',
                (*self._key(alert), alert.next_attempt, alert.previous_lease), 1).fetchone()
            if row is None:
                return None
            db.execute('''UPDATE mogi_alerts SET next_attempt=?,lease=?
                          WHERE season=? AND channel_id=? AND user_id=? AND version=?''',
                       (now + RETRY_SECONDS, alert.lease, *self._key(alert)))
            return row['current_count']

    def finish(self, alert, *, retry=False):
        """Complete a delivery or throttle a transient failure; never extend its lifetime."""
        # Match our lease after claim, or the unchanged prior observation for a
        # member lookup failure that occurred before claim. Stale workers are ignored.
        condition = '''WHERE season=? AND channel_id=? AND user_id=? AND version=?
                         AND (lease=? OR (lease IS ? AND next_attempt=?))'''
        params = (*self._key(alert), alert.lease, alert.previous_lease, alert.next_attempt)
        with self.store.connect() as db:
            if retry:
                result = db.execute('UPDATE mogi_alerts SET next_attempt=?,lease=NULL ' + condition,
                                    (int(self.clock()) + RETRY_SECONDS, *params))
            else:
                result = db.execute('DELETE FROM mogi_alerts ' + condition, params)
            return bool(result.rowcount)
