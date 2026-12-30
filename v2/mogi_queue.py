"""Persistent 12-player tier queues. This module never writes to the ratings ledger."""
from contextlib import contextmanager
import json
import math
import random
import time

from v2.lab_ratings import POLICY_PATH
from v2.lab_store import LabError
from v2.mogi_balance import balanced_teams
from v2.season_policy import load_policy

STARTERS = 12
CAPACITY = 15
DROP_DELAY_SECONDS = 15
REJOIN_DELAY_SECONDS = 15
FORMATS = (1, 2, 3, 4)
DEFAULT_TEAM_DRAW = 'balanced'
VOTE_SECONDS = 60
WARN_AFTER_SECONDS = 25 * 60
WARNING_GRACE_SECONDS = 5 * 60
WAIT_SECONDS = WARN_AFTER_SECONDS + WARNING_GRACE_SECONDS
THRESHOLD_COUNTS = (6, 11)
STALE_FULL_SECONDS = 120 * 60
RECRUIT_COOLDOWN_SECONDS = 5 * 60
PLAYER_END_SECONDS = 40 * 60

# A seat is eligible for idle removal only after a sent warning for its
# current activity timestamp. Callers provide the cutoff for the sent time.
_EXPIRED_WAIT = '''EXISTS (SELECT 1 FROM mogi_inactivity_reminders r
                          WHERE r.queue_id=m.queue_id AND r.user_id=m.user_id
                            AND r.touched_at=m.touched_at AND r.sent_at<=?)'''


def parse_team_draw(value: str | None) -> str:
    mode = (value or '').strip().casefold() or DEFAULT_TEAM_DRAW
    if mode not in ('balanced', 'random'):
        raise LabError('LOUNGE_MOGI_TEAM_DRAW must be balanced or random.')
    return mode


class MogiQueues:
    def __init__(self, store, *, clock=time.time, shuffle=None, unplaced_mmr=None, team_draw=DEFAULT_TEAM_DRAW):
        self.team_draw = parse_team_draw(team_draw)
        self.store = store
        self.clock = clock
        self.shuffle = shuffle or random.SystemRandom().shuffle
        self.unplaced_mmr = load_policy(POLICY_PATH)['unplaced_mmr'] if unplaced_mmr is None else unplaced_mmr
        with store.connect() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS mogi_queues (
                    id INTEGER PRIMARY KEY,
                    season TEXT NOT NULL, channel_id INTEGER NOT NULL,
                    created_by INTEGER NOT NULL, created_at INTEGER NOT NULL,
                    activity INTEGER NOT NULL, format_size INTEGER NOT NULL,
                    state TEXT NOT NULL CHECK(state IN ('open','full','closed')),
                    full_at INTEGER, vote_deadline INTEGER,
                    vote_round INTEGER NOT NULL DEFAULT 0,
                    full_sent INTEGER NOT NULL DEFAULT 0,
                    vote_message_id INTEGER,
                    team_size INTEGER, teams TEXT, team_ratings TEXT,
                    team_revision INTEGER NOT NULL DEFAULT 0,
                    teams_sent INTEGER NOT NULL DEFAULT 0,
                    last_notify INTEGER, close_reason TEXT
                );
                CREATE UNIQUE INDEX IF NOT EXISTS one_active_mogi_per_tier
                    ON mogi_queues(season,channel_id) WHERE state!='closed';
                CREATE TABLE IF NOT EXISTS mogi_players (
                    queue_id INTEGER NOT NULL REFERENCES mogi_queues(id),
                    user_id INTEGER NOT NULL REFERENCES players(user_id),
                    position INTEGER NOT NULL, touched_at INTEGER NOT NULL,
                    PRIMARY KEY(queue_id,user_id), UNIQUE(queue_id,position)
                );
                CREATE INDEX IF NOT EXISTS mogi_player_queues ON mogi_players(user_id);
                CREATE TABLE IF NOT EXISTS mogi_votes (
                    queue_id INTEGER NOT NULL, user_id INTEGER NOT NULL, format_size INTEGER NOT NULL,
                    interaction_id INTEGER,
                    PRIMARY KEY(queue_id,user_id),
                    FOREIGN KEY(queue_id,user_id) REFERENCES mogi_players(queue_id,user_id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS mogi_room_handoffs (
                    queue_id INTEGER PRIMARY KEY REFERENCES mogi_queues(id),
                    next_queue_id INTEGER NOT NULL UNIQUE REFERENCES mogi_queues(id),
                    handed_off_at INTEGER NOT NULL, handed_off_by INTEGER NOT NULL,
                    finished_at INTEGER, finished_by INTEGER
                );
                CREATE TABLE IF NOT EXISTS mogi_recruitment (
                    season TEXT NOT NULL, tier TEXT NOT NULL, last_ping INTEGER NOT NULL,
                    PRIMARY KEY(season,tier)
                );
                CREATE TABLE IF NOT EXISTS mogi_auto_closures (
                    queue_id INTEGER PRIMARY KEY REFERENCES mogi_queues(id),
                    was_playing INTEGER NOT NULL, delivered INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS mogi_inactive_removals (
                    id INTEGER PRIMARY KEY, queue_id INTEGER NOT NULL REFERENCES mogi_queues(id),
                    user_id INTEGER NOT NULL,
                    delivered INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS mogi_pending_inactive_removals
                    ON mogi_inactive_removals(queue_id) WHERE delivered=0;
                CREATE TABLE IF NOT EXISTS mogi_inactivity_reminders (
                    queue_id INTEGER NOT NULL, user_id INTEGER NOT NULL, touched_at INTEGER NOT NULL,
                    sent_at INTEGER,
                    PRIMARY KEY(queue_id,user_id), FOREIGN KEY(queue_id,user_id)
                        REFERENCES mogi_players(queue_id,user_id) ON DELETE CASCADE
                );
                CREATE TABLE IF NOT EXISTS mogi_thresholds (
                    queue_id INTEGER NOT NULL REFERENCES mogi_queues(id),
                    needed INTEGER NOT NULL CHECK(needed IN (6,1)),
                    delivered INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY(queue_id,needed)
                );
                CREATE TABLE IF NOT EXISTS mogi_rejoin_delays (
                    season TEXT NOT NULL, user_id INTEGER NOT NULL REFERENCES players(user_id),
                    rejoin_after REAL NOT NULL, PRIMARY KEY(season,user_id)
                );
                CREATE TABLE IF NOT EXISTS mogi_schema_changes (name TEXT PRIMARY KEY);

            """)
            # Preserve existing waiting entries when deploying over an earlier queue schema.
            db.execute('BEGIN IMMEDIATE')
            queue_columns = {r['name'] for r in db.execute('PRAGMA table_info(mogi_queues)')}
            if 'team_ratings' not in queue_columns:
                db.execute('ALTER TABLE mogi_queues ADD COLUMN team_ratings TEXT')
            if 'vote_message_id' not in queue_columns:
                db.execute('ALTER TABLE mogi_queues ADD COLUMN vote_message_id INTEGER')
            if 'interaction_id' not in {r['name'] for r in db.execute('PRAGMA table_info(mogi_votes)')}:
                db.execute('ALTER TABLE mogi_votes ADD COLUMN interaction_id INTEGER')
            if 'sent_at' not in {r['name'] for r in db.execute('PRAGMA table_info(mogi_inactivity_reminders)')}:
                # Old acknowledgements don't prove when a warning was posted.
                db.execute('ALTER TABLE mogi_inactivity_reminders ADD COLUMN sent_at INTEGER')
            columns={r['name'] for r in db.execute('PRAGMA table_info(mogi_players)')}
            if 'drop_after' not in columns:
                db.execute('ALTER TABLE mogi_players ADD COLUMN drop_after REAL NOT NULL DEFAULT 0')
            if 'host_volunteer' not in columns:
                db.execute('ALTER TABLE mogi_players ADD COLUMN host_volunteer INTEGER NOT NULL DEFAULT 0')
            # On the first upgrade only, do not apply the shorter timer retroactively.
            if db.execute("INSERT OR IGNORE INTO mogi_schema_changes VALUES ('five-minute-chat')").rowcount:
                now = int(self.clock())
                db.execute("""UPDATE mogi_players SET touched_at=MAX(touched_at,?)
                    WHERE queue_id IN (SELECT id FROM mogi_queues WHERE state='open')
                    """,(now,))
                db.execute("UPDATE mogi_queues SET activity=MAX(activity,?) WHERE state='open'",(now,))

    @contextmanager
    def _transaction(self):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            yield db, int(self.clock())

    @staticmethod
    def _season(db):
        return db.execute("SELECT value FROM lab_settings WHERE key='current_season'").fetchone()[0]

    def _queue(self, db, channel, *, active=True, expected_queue_id=None, allow_missing=False):
        sql = 'SELECT * FROM mogi_queues WHERE season=? AND channel_id=?'
        if active:
            sql += " AND state!='closed'"
        row = db.execute(sql+' ORDER BY id DESC LIMIT 1', (self._season(db), channel)).fetchone()
        if expected_queue_id is not None and (row is None or row['id']!=expected_queue_id or row['state']=='closed'):
            raise LabError('These buttons are for an older mogi. Use the current queue post or a slash command.')
        if row is None and not allow_missing:
            raise LabError('No active mogi in this channel. Use /can to open one and take a spot.')
        return row

    @staticmethod
    def _registered(db, user):
        if not db.execute('SELECT 1 FROM players WHERE user_id=?', (user,)).fetchone():
            raise LabError('Verify with the Lounge bot before joining or starting a mogi.')

    @staticmethod
    def _ordered(db, queue_id):
        return db.execute('SELECT user_id,position FROM mogi_players WHERE queue_id=? ORDER BY position',
                          (queue_id,)).fetchall()

    def _state(self, db, queue_id, **extra):
        queue = dict(db.execute('SELECT * FROM mogi_queues WHERE id=?', (queue_id,)).fetchone())
        queue['players'] = [dict(r) for r in db.execute("""
            SELECT p.user_id,p.name,r.mmr,m.host_volunteer FROM mogi_players m
            JOIN players p ON p.user_id=m.user_id
            LEFT JOIN season_ratings r ON r.user_id=p.user_id AND r.season=?
            WHERE m.queue_id=? ORDER BY m.position
        """, (queue['season'],queue_id))]
        queue['hosts'] = [p['user_id'] for p in queue['players'] if p.pop('host_volunteer')]
        queue['teams'] = json.loads(queue['teams']) if queue['teams'] else None
        snapshot = queue.pop('team_ratings')
        stored = json.loads(snapshot) if snapshot is not None else None
        queue['team_mmr'] = {int(uid):mmr for uid,mmr in stored['mmr'].items()} if stored is not None else None
        queue['unplaced_mmr'] = stored['unplaced_mmr'] if stored is not None else self.unplaced_mmr
        queue['vote_counts'] = dict.fromkeys(FORMATS, 0)
        queue['vote_counts'].update(dict(db.execute(
            'SELECT format_size,count(*) FROM mogi_votes WHERE queue_id=? GROUP BY format_size',
            (queue_id,))))
        return dict(queue, **extra)

    @staticmethod
    def _check_format(size):
        if type(size) is not int or size not in FORMATS:
            raise LabError('Choose FFA, 2v2, 3v3 or 4v4.')

    @staticmethod
    def _new_queue(db, season, channel_id, user_id, now, format_size):
        return db.execute("""
            INSERT INTO mogi_queues(season,channel_id,created_by,created_at,activity,format_size,state)
            VALUES (?,?,?,?,?,?,'open')
        """, (season,channel_id,user_id,now,now,format_size)).lastrowid

    def start(self, channel_id, user_id, format_size=2):
        self._check_format(format_size)
        with self._transaction() as (db, now):
            self._registered(db, user_id)
            season = self._season(db)
            if db.execute("SELECT 1 FROM mogi_queues WHERE season=? AND channel_id=? AND state!='closed'",
                          (season,channel_id)).fetchone():
                raise LabError('This channel already has an active mogi. Check the lineup with /list.')
            queue_id = self._new_queue(db,season,channel_id,user_id,now,format_size)
            return self._state(db,queue_id)

    @staticmethod
    def _start_vote(db, queue_id, now):
        db.execute('DELETE FROM mogi_votes WHERE queue_id=?', (queue_id,))
        db.execute("""UPDATE mogi_queues SET state='full',full_at=?,vote_deadline=?,vote_round=vote_round+1,
                      vote_message_id=NULL,team_size=NULL,teams=NULL,team_ratings=NULL,activity=? WHERE id=?""",
                   (now,now+VOTE_SECONDS,now,queue_id))

    def join(self, channel_id, user_id, *, expected_queue_id=None, can_host=False):
        with self._transaction() as (db, now):
            self._registered(db,user_id)
            season = self._season(db)
            q = self._queue(db,channel_id,expected_queue_id=expected_queue_id,allow_missing=True)
            wait = db.execute('SELECT rejoin_after FROM mogi_rejoin_delays WHERE season=? AND user_id=?',
                              (season,user_id)).fetchone()
            if wait is not None:
                remaining = math.ceil(wait['rejoin_after']-self.clock())
                if remaining>0:
                    unit = 'second' if remaining==1 else 'seconds'
                    raise LabError(f'Wait {remaining} more {unit} before joining a mogi.')
            if q is not None and q['state']=='open':
                self._expire_entries(db,q['id'],now)
                if self._close_inactive(db,q,now):
                    if expected_queue_id is not None:
                        raise LabError('This queue expired. Use /can to start a new one.')
                    q = None
            if can_host and q is not None:
                seat = db.execute('SELECT host_volunteer FROM mogi_players WHERE queue_id=? AND user_id=?',
                                  (q['id'],user_id)).fetchone()
                if seat:
                    if seat['host_volunteer']:
                        raise LabError('You already volunteered to host this mogi.')
                    db.execute('UPDATE mogi_players SET host_volunteer=1 WHERE queue_id=? AND user_id=?',(q['id'],user_id))
                    return self._state(db,q['id'],host_changed=True)
            waiting = db.execute("""SELECT p.queue_id FROM mogi_players p JOIN mogi_queues q ON q.id=p.queue_id
                                WHERE p.user_id=? AND q.season=? AND q.state='open'""",
                                 (user_id,season)).fetchall()
            for row in waiting:
                self._expire_entries(db,row['queue_id'],now)
            if db.execute("""SELECT 1 FROM mogi_players p JOIN mogi_queues q ON q.id=p.queue_id
                             WHERE p.user_id=? AND q.season=? AND q.state!='closed'""",
                          (user_id,season)).fetchone():
                raise LabError('You are already in an active mogi or standby list. Drop from it first.')
            for old in db.execute("""SELECT h.queue_id FROM mogi_room_handoffs h
                                      JOIN mogi_queues old ON old.id=h.queue_id
                                      JOIN mogi_players p ON p.queue_id=h.queue_id
                                      WHERE p.user_id=? AND old.season=? AND h.finished_at IS NULL""",
                                  (user_id,season)):
                if any(r['user_id']==user_id for r in self._ordered(db,old['queue_id'])[:STARTERS]):
                    raise LabError('You are still in a playing room. A Reporter or staff member must finish it before you can join again.')
            auto_started = q is None
            queue_id = self._new_queue(db,season,channel_id,user_id,now,2) if auto_started else q['id']
            ordered = self._ordered(db,queue_id)
            if len(ordered) >= CAPACITY:
                raise LabError('All 12 player spots and 3 standby spots are filled.')
            position = ordered[-1]['position']+1 if ordered else 1
            db.execute("""INSERT INTO mogi_players(queue_id,user_id,position,touched_at,drop_after,host_volunteer)
                          VALUES (?,?,?,?,?,?)""",
                       (queue_id,user_id,position,now,self.clock()+DROP_DELAY_SECONDS,int(can_host)))
            if wait is not None:
                db.execute('DELETE FROM mogi_rejoin_delays WHERE season=? AND user_id=?',(season,user_id))
            db.execute('UPDATE mogi_queues SET activity=? WHERE id=?',(now,queue_id))
            count = len(ordered)+1
            full_now = count==STARTERS
            if full_now:
                self._start_vote(db,queue_id,now)
            elif count in THRESHOLD_COUNTS:
                db.execute('INSERT OR IGNORE INTO mogi_thresholds(queue_id,needed) VALUES (?,?)',
                           (queue_id,STARTERS-count))
            return self._state(db,queue_id,full_now=full_now,auto_started=auto_started)

    def drop(self, channel_id, user_id, *, expected_queue_id=None):
        return self._remove(channel_id,user_id,False,expected_queue_id=expected_queue_id)

    def remove(self, channel_id, user_id):
        return self._remove(channel_id,user_id,True)

    def drop_all(self, channel_ids, user_id):
        """Leave the caller's one active seat anywhere among the enabled tier queues."""
        channels = set(channel_ids)
        with self._transaction() as (db, now):
            q = db.execute("""SELECT q.* FROM mogi_queues q JOIN mogi_players p ON q.id=p.queue_id
                              WHERE p.user_id=? AND q.season=? AND q.state!='closed'""",
                           (user_id,self._season(db))).fetchone()
            if q is None or q['channel_id'] not in channels:
                raise LabError('You are not in an active queue.')
            return self._remove_player(db, now, q, user_id, False)

    def _remove(self, channel_id, user_id, operator, *, expected_queue_id=None):
        with self._transaction() as (db, now):
            q=self._queue(db,channel_id,expected_queue_id=expected_queue_id)
            return self._remove_player(db, now, q, user_id, operator)

    def _remove_player(self, db, now, q, user_id, operator):
        ordered = self._ordered(db,q['id'])
        roster = [r['user_id'] for r in ordered]
        if user_id not in roster:
            raise LabError('That player is not in this queue.')
        starter = roster.index(user_id)<STARTERS
        # The first twelve spots lock as soon as the format vote opens.
        if starter and q['state']=='full' and not operator:
            raise LabError('The lineup is locked. Ask a Reporter or staff member to arrange a substitute.')
        if starter and q['teams'] and len(roster)==STARTERS:
            raise LabError('No standby is available. Have a substitute join the queue first, or close the mogi.')
        dropped = dict(db.execute('SELECT user_id,name FROM players WHERE user_id=?',(user_id,)).fetchone())
        if not operator:
            deadline=db.execute('SELECT drop_after FROM mogi_players WHERE queue_id=? AND user_id=?',
                                (q['id'],user_id)).fetchone()[0]
            dropped_at=self.clock()
            remaining=math.ceil(deadline-dropped_at)
            if remaining>0:
                unit='second' if remaining==1 else 'seconds'
                raise LabError(f'Wait {remaining} more {unit} before dropping.')
            db.execute("""INSERT INTO mogi_rejoin_delays(season,user_id,rejoin_after) VALUES (?,?,?)
                          ON CONFLICT(season,user_id) DO UPDATE SET rejoin_after=excluded.rejoin_after""",
                       (q['season'],user_id,dropped_at+REJOIN_DELAY_SECONDS))
        db.execute('DELETE FROM mogi_players WHERE queue_id=? AND user_id=?',(q['id'],user_id))
        db.execute('UPDATE mogi_queues SET activity=? WHERE id=?',(now,q['id']))
        promoted = None
        reopened = False
        full_now = False
        teams_changed = False
        if q['state']=='full' and starter:
            if len(roster)>STARTERS:
                promoted = roster[STARTERS]
                db.execute('UPDATE mogi_players SET position=? WHERE queue_id=? AND user_id=?',
                           (ordered[roster.index(user_id)]['position'],q['id'],promoted))
                if q['teams']:
                    teams = [[promoted if uid==user_id else uid for uid in team] for team in json.loads(q['teams'])]
                    snapshot = q['team_ratings']
                    if snapshot is not None:
                        stored = json.loads(snapshot)
                        rating = db.execute('SELECT mmr FROM season_ratings WHERE season=? AND user_id=?',
                                            (q['season'],promoted)).fetchone()
                        del stored['mmr'][str(user_id)]
                        stored['mmr'][str(promoted)] = rating['mmr'] if rating else None
                        snapshot = json.dumps(stored)
                    db.execute('UPDATE mogi_queues SET teams=?,team_ratings=?,team_revision=team_revision+1 WHERE id=?',
                               (json.dumps(teams),snapshot,q['id']))
                    teams_changed = True
                else:
                    self._start_vote(db,q['id'],now)
                    full_now = True
            else:
                db.execute('DELETE FROM mogi_votes WHERE queue_id=?',(q['id'],))
                db.execute("""UPDATE mogi_queues SET state='open',full_at=NULL,vote_deadline=NULL,
                              team_size=NULL,teams=NULL,team_ratings=NULL WHERE id=?""",(q['id'],))
                db.execute('UPDATE mogi_players SET touched_at=? WHERE queue_id=?',(now,q['id']))
                reopened = True
        return self._state(db,q['id'],promoted=promoted,reopened=reopened,full_now=full_now,
                           teams_changed=teams_changed,dropped=dropped)

    def record_chat(self, channel_id, user_id, *, posted_at):
        """Refresh a waiting seat from message metadata without retaining message content."""
        posted_at = int(posted_at)
        with self._transaction() as (db, now):
            posted = min(now, posted_at)
            if posted<=now-WAIT_SECONDS:
                return False
            q = self._queue(db,channel_id,allow_missing=True)
            if q is None or q['state']!='open':
                return False
            changed = db.execute(f"""UPDATE mogi_players AS m SET touched_at=?
                                     WHERE m.queue_id=? AND m.user_id=? AND m.touched_at<?
                                       AND NOT {_EXPIRED_WAIT}""",
                                 (posted,q['id'],user_id,posted,posted-WARNING_GRACE_SECONDS)).rowcount
            if changed:
                db.execute('UPDATE mogi_queues SET activity=MAX(activity,?) WHERE id=?',(posted,q['id']))
            return bool(changed)

    def checkin(self, channel_id, user_id):
        """Renew the caller's existing, unexpired waiting spot without posting chat."""
        with self._transaction() as (db, now):
            q = self._queue(db,channel_id,allow_missing=True)
            if q is None or q['state']!='open':
                raise LabError('You do not have an open waiting spot in this queue.')
            renewed = db.execute(f"""UPDATE mogi_players AS m SET touched_at=MAX(m.touched_at,?)
                                      WHERE m.queue_id=? AND m.user_id=? AND NOT {_EXPIRED_WAIT}""",
                                 (now,q['id'],user_id,now-WARNING_GRACE_SECONDS)).rowcount
            if not renewed:
                raise LabError('You do not have an unexpired waiting spot in this queue.')
            db.execute('UPDATE mogi_queues SET activity=MAX(activity,?) WHERE id=?',(now,q['id']))

    def end(self, channel_id, user_id, privileged=False):
        with self._transaction() as (db, now):
            q = self._queue(db,channel_id)
            roster = self._ordered(db,q['id'])
            if not privileged and not (
                q['full_at'] is not None and now-q['full_at']>=PLAYER_END_SECONDS
                and user_id in [r['user_id'] for r in roster[:STARTERS]]
            ):
                raise LabError('Staff or Reporters can end a mogi. One of the 12 players can end it after it has been full for 40 minutes.')
            db.execute("UPDATE mogi_queues SET state='closed',close_reason='ended' WHERE id=?",(q['id'],))
            return self._state(db,q['id'])

    def esn(self, channel_id, actor_id, expected_queue_id):
        """Authorized operator attests race eight; atomically park the old room and open a new queue."""
        with self._transaction() as (db, now):
            q = self._queue(db,channel_id)
            if q['id']!=expected_queue_id:
                raise LabError('That is no longer the current mogi. Check the lineup before opening another queue.')
            if (q['state']!='full' or not q['teams'] or q['full_at'] is None
                    or now-q['full_at']>=STALE_FULL_SECONDS):
                raise LabError('A current full room with finalized teams is required to start the next mogi.')
            if any(r['user_id']==actor_id for r in self._ordered(db,q['id'])[:STARTERS]):
                raise LabError('Ask a Reporter or staff member who is not racing in this room to open the next queue.')
            db.execute("UPDATE mogi_queues SET state='closed',close_reason='handoff' WHERE id=?",(q['id'],))
            next_id = self._new_queue(db,q['season'],channel_id,actor_id,now,q['format_size'])
            db.execute('INSERT INTO mogi_room_handoffs(queue_id,next_queue_id,handed_off_at,handed_off_by) VALUES (?,?,?,?)',
                       (q['id'],next_id,now,actor_id))
            return self._state(db,next_id,previous_id=q['id'])

    def _room(self, db, channel_id, mogi_id):
        room = db.execute("""SELECT h.* FROM mogi_room_handoffs h JOIN mogi_queues q ON q.id=h.queue_id
                            WHERE q.id=? AND q.channel_id=? AND q.season=?""",
                          (mogi_id,channel_id,self._season(db))).fetchone()
        if room is None:
            raise LabError('That handed-off room was not found in this tier.')
        return room

    def room(self, channel_id, mogi_id):
        with self.store.connect() as db:
            db.execute('BEGIN')
            room = self._room(db,channel_id,mogi_id)
            return self._state(db,mogi_id,state='playing' if room['finished_at'] is None else 'closed',
                               finished_at=room['finished_at'])

    def rooms(self, channel_id, *, playing_only=False):
        """Recent saved rooms for a private selector, scoped to one tier and season."""
        with self.store.connect() as db:
            db.execute('BEGIN')
            rows=db.execute("""SELECT h.queue_id,h.handed_off_at,h.finished_at FROM mogi_room_handoffs h
                               JOIN mogi_queues q ON q.id=h.queue_id WHERE q.season=? AND q.channel_id=?
                               AND (?=0 OR h.finished_at IS NULL)
                               ORDER BY (h.finished_at IS NULL) DESC,h.handed_off_at DESC,h.queue_id DESC LIMIT 25""",
                            (self._season(db),channel_id,int(playing_only))).fetchall()
            return [self._state(db,r['queue_id'],handed_off_at=r['handed_off_at'],
                                state='playing' if r['finished_at'] is None else 'closed') for r in rows]

    def finish(self, channel_id, mogi_id, actor_id):
        with self._transaction() as (db, now):
            room = self._room(db,channel_id,mogi_id)
            if room['finished_at'] is not None:
                raise LabError('That room is already finished.')
            db.execute('UPDATE mogi_room_handoffs SET finished_at=?,finished_by=? WHERE queue_id=?',
                       (now,actor_id,mogi_id))
            return self._state(db,mogi_id,finished_at=now)

    def recruit(self, channel_id, tier):
        with self._transaction() as (db, now):
            q = self._queue(db,channel_id)
            if q['state']!='open':
                raise LabError('Recruitment is only for an open queue that still needs players.')
            last = db.execute('SELECT last_ping FROM mogi_recruitment WHERE season=? AND tier=?',
                              (q['season'],tier)).fetchone()
            if last and now-last['last_ping']<RECRUIT_COOLDOWN_SECONDS:
                remaining = RECRUIT_COOLDOWN_SECONDS-(now-last['last_ping'])
                raise LabError(f'This tier was pinged recently. Try again in {remaining} seconds.')
            self._expire_entries(db,q['id'],now)
            db.execute("""INSERT INTO mogi_recruitment VALUES (?,?,?)
                          ON CONFLICT(season,tier) DO UPDATE SET last_ping=excluded.last_ping""",
                       (q['season'],tier,now))
            needed = STARTERS-len(self._ordered(db,q['id']))
            return self._state(db,q['id'],needed=needed)

    def lineup(self, channel_id, *, expected_queue_id=None):
        with self.store.connect() as db:
            db.execute('BEGIN')
            q = self._queue(db,channel_id,active=False,expected_queue_id=expected_queue_id)
            return self._state(db,q['id'])

    def active(self, channel_ids):
        channels = set(channel_ids)
        with self.store.connect() as db:
            db.execute('BEGIN')
            return [self._state(db,r['id']) for r in db.execute(
                "SELECT id,channel_id FROM mogi_queues WHERE state!='closed' AND season=? ORDER BY id",
                (self._season(db),)) if r['channel_id'] in channels]

    def active_chat_name(self, channel_id, user_id):
        """Return the registered name only for a live seat in this channel."""
        now = int(self.clock())
        with self.store.connect() as db:
            row = db.execute(f"""SELECT p.name FROM mogi_players m
                       JOIN players p ON p.user_id=m.user_id
                       JOIN mogi_queues q ON q.id=m.queue_id
                       LEFT JOIN mogi_room_handoffs h ON h.queue_id=q.id
                       WHERE m.user_id=? AND q.channel_id=?
                         AND q.season=(SELECT value FROM lab_settings WHERE key='current_season')
                         AND ((q.state='open' AND NOT {_EXPIRED_WAIT})
                              OR (q.full_at>? AND (q.state='full' OR
                                  (h.queue_id IS NOT NULL AND h.finished_at IS NULL AND
                                   (SELECT COUNT(*) FROM mogi_players ahead
                                    WHERE ahead.queue_id=q.id AND ahead.position<m.position)<?))))
                       LIMIT 1""", (user_id, channel_id, now-WARNING_GRACE_SECONDS,
                                     now-STALE_FULL_SECONDS, STARTERS)).fetchone()
            return row['name'] if row else None

    def notify(self, channel_id):
        with self._transaction() as (db, now):
            q = self._queue(db,channel_id)
            if q['state']!='full':
                raise LabError('A full lineup is required to notify players.')
            if q['last_notify'] is not None and now-q['last_notify']<120:
                raise LabError('Players were notified recently. Wait two minutes between notifications.')
            db.execute('UPDATE mogi_queues SET last_notify=? WHERE id=?',(now,q['id']))
            return self._state(db,q['id'])

    def vote(self, channel_id, user_id, format_size, *, queue_id=None, vote_round=None, interaction_id=None):
        self._check_format(format_size)
        with self._transaction() as (db, now):
            q = self._queue(db,channel_id)
            if (q['state']!='full' or q['vote_deadline'] is None or now>=q['vote_deadline']
                    or (queue_id is not None and q['id']!=queue_id)
                    or (vote_round is not None and q['vote_round']!=vote_round)):
                raise LabError('This format vote is no longer open.')
            if user_id not in [r['user_id'] for r in self._ordered(db,q['id'])[:STARTERS]]:
                raise LabError('Only the first 12 players can vote on the format.')
            if interaction_id is not None and (type(interaction_id) is not int or not 0<interaction_id<2**63):
                raise LabError('Invalid Discord vote interaction.')
            # Discord handlers may finish out of order. Legacy unversioned votes
            # remain editable until an interaction ID establishes their order.
            result = db.execute("""INSERT INTO mogi_votes(queue_id,user_id,format_size,interaction_id)
                                   VALUES (?,?,?,?)
                                   ON CONFLICT(queue_id,user_id) DO UPDATE SET
                                       format_size=excluded.format_size, interaction_id=excluded.interaction_id
                                   WHERE mogi_votes.interaction_id IS NULL
                                       OR excluded.interaction_id>mogi_votes.interaction_id""",
                                (q['id'],user_id,format_size,interaction_id))
            return self._state(db,q['id'],vote_recorded=bool(result.rowcount))

    def teams(self, channel_id):
        state = self.lineup(channel_id)
        if not state['teams']:
            raise LabError('Teams are drawn once a full lineup completes its format vote.')
        return state

    @staticmethod
    def _expire_entries(db, queue_id, now):
        # A slash command can expire a seat before the maintenance worker gets there.
        # Record the notice in the same transaction so it survives either path.
        cutoff = now-WARNING_GRACE_SECONDS
        db.execute(f'''INSERT INTO mogi_inactive_removals(queue_id,user_id)
                    SELECT m.queue_id,m.user_id FROM mogi_players m
                    WHERE m.queue_id=? AND {_EXPIRED_WAIT} ORDER BY m.position''', (queue_id,cutoff))
        db.execute(f'DELETE FROM mogi_players AS m WHERE m.queue_id=? AND {_EXPIRED_WAIT}',
                   (queue_id,cutoff))

    def _close_inactive(self, db, q, now):
        if now-q['activity']>=WAIT_SECONDS and not self._ordered(db,q['id']):
            db.execute("UPDATE mogi_queues SET state='closed',close_reason='inactive' WHERE id=?",(q['id'],))
            return True
        return False

    def threshold_current(self, state):
        """Do not post a recruitment count that is no longer accurate."""
        with self.store.connect() as db:
            db.execute('BEGIN')
            q = self._queue(db,state['channel_id'],allow_missing=True)
            if q is None or q['id']!=state['id'] or q['state']!='open':
                return False
            count = db.execute(f'SELECT COUNT(*) FROM mogi_players m WHERE m.queue_id=? AND NOT {_EXPIRED_WAIT}',
                               (q['id'],int(self.clock())-WARNING_GRACE_SECONDS)).fetchone()[0]
            return count==STARTERS-state['needed']

    def _due_reminders(self, db, queue_id, now, user_id=None):
        return db.execute('''SELECT m.user_id,m.touched_at FROM mogi_players m
                             LEFT JOIN mogi_inactivity_reminders r
                               ON r.queue_id=m.queue_id AND r.user_id=m.user_id AND r.touched_at=m.touched_at
                             WHERE m.queue_id=? AND m.touched_at<=? AND r.sent_at IS NULL
                               AND (? IS NULL OR m.user_id=?) ORDER BY m.position''',
                          (queue_id,now-WARN_AFTER_SECONDS,user_id,user_id))

    def reminder_current(self, state):
        """A player's chat or a full queue can supersede a pending reminder."""
        with self.store.connect() as db:
            db.execute('BEGIN')
            q = self._queue(db,state['channel_id'],allow_missing=True)
            if q is None or q['id']!=state['id'] or q['state']!='open':
                return False
            row = self._due_reminders(db,q['id'],int(self.clock()),state['user_id']).fetchone()
            return row is not None and row['touched_at']==state['touched_at']

    def rejoined_after_inactivity(self, state):
        # A new /can can take a spot before the removal post goes out.
        # Keep the removal notice accurate about which spot was lost.
        with self.store.connect() as db:
            row = db.execute(f'''SELECT 1 FROM mogi_players m JOIN mogi_queues q ON q.id=m.queue_id
                                 WHERE q.season=? AND q.channel_id=? AND m.user_id=?
                                   AND (q.state='full' OR (q.state='open' AND NOT {_EXPIRED_WAIT}))''',
                             (self._season(db),state['channel_id'],state['user_id'],
                              int(self.clock())-WARNING_GRACE_SECONDS)).fetchone()
            return row is not None

    def finalize_due(self, channel_ids):
        """Expire open seats and finalize votes. Pending notices survive crashes and restarts."""
        channels = set(channel_ids)
        with self._transaction() as (db, now):
            season = self._season(db)
            pending = []
            rows = db.execute("SELECT * FROM mogi_queues WHERE season=? AND state!='closed'", (season,)).fetchall()
            for q in rows:
                # A stale room must stop blocking its players even if its route was disabled.
                if q['state']=='full' and q['full_at'] is not None and now-q['full_at']>=STALE_FULL_SECONDS:
                    db.execute("UPDATE mogi_queues SET state='closed',close_reason='stale_full' WHERE id=?",(q['id'],))
                    db.execute('INSERT OR IGNORE INTO mogi_auto_closures(queue_id,was_playing) VALUES (?,0)',(q['id'],))
                    continue
                if q['channel_id'] not in channels:
                    continue
                if q['state']=='open':
                    self._expire_entries(db,q['id'],now)
                    if not self._close_inactive(db,q,now):
                        for row in self._due_reminders(db,q['id'],now):
                            pending.append(('reminder', {**dict(row),'id':q['id'],'channel_id':q['channel_id']}))
                        count = len(self._ordered(db,q['id']))
                        needed = STARTERS-count
                        if count in THRESHOLD_COUNTS and db.execute(
                            'SELECT 1 FROM mogi_thresholds WHERE queue_id=? AND needed=? AND delivered=0',
                            (q['id'],needed)
                        ).fetchone():
                            pending.append(('threshold',self._state(db,q['id'],needed=needed)))
                elif q['vote_deadline'] is not None and now>=q['vote_deadline']:
                    state = self._state(db,q['id'])
                    mmrs = {p['user_id']:p['mmr'] for p in state['players'][:STARTERS]}
                    roster = list(mmrs)
                    counts = state['vote_counts']
                    tied = [size for size in FORMATS if counts[size]==max(counts.values())]
                    winner = q['format_size'] if q['format_size'] in tied else tied[0]
                    self.shuffle(roster)
                    if winner>1 and self.team_draw=='balanced':
                        effective = {uid:self.unplaced_mmr if mmr is None else mmr for uid,mmr in mmrs.items()}
                        teams = balanced_teams(roster,winner,effective)
                    else:
                        teams = [roster[index:index+winner] for index in range(0,len(roster),winner)]
                    snapshot = {'unplaced_mmr':self.unplaced_mmr,'mmr':mmrs}
                    db.execute("""UPDATE mogi_queues SET vote_deadline=NULL,team_size=?,teams=?,team_ratings=?,
                                  team_revision=team_revision+1 WHERE id=?""",
                               (winner,json.dumps(teams),json.dumps(snapshot),q['id']))
            old_rooms=db.execute("""SELECT q.id FROM mogi_room_handoffs h
                                    JOIN mogi_queues q ON q.id=h.queue_id WHERE q.season=?
                                    AND q.full_at<=? AND h.finished_at IS NULL""",
                                 (season,now-STALE_FULL_SECONDS)).fetchall()
            for room in old_rooms:
                db.execute('UPDATE mogi_room_handoffs SET finished_at=? WHERE queue_id=?',(now,room['id']))
                db.execute('INSERT OR IGNORE INTO mogi_auto_closures(queue_id,was_playing) VALUES (?,1)',(room['id'],))
            for row in db.execute("""SELECT c.*,q.channel_id FROM mogi_auto_closures c JOIN mogi_queues q
                                    ON q.id=c.queue_id WHERE q.season=? AND c.delivered=0 ORDER BY q.id""",(season,)):
                if row['channel_id'] in channels:
                    pending.append(('closed',self._state(db,row['queue_id'],was_playing=bool(row['was_playing']))))
            for row in db.execute('''SELECT r.id AS removal_id,r.queue_id AS id,r.user_id,q.channel_id
                                    FROM mogi_inactive_removals r JOIN mogi_queues q ON q.id=r.queue_id
                                    WHERE q.season=? AND r.delivered=0 ORDER BY r.id''',(season,)):
                if row['channel_id'] in channels:
                    pending.append(('inactive',dict(row)))
            for q in db.execute("SELECT * FROM mogi_queues WHERE season=? AND state='full' ORDER BY id", (season,)):
                if q['channel_id'] not in channels:
                    continue
                if q['vote_deadline'] is not None and q['vote_deadline'] > now:
                    if q['full_sent'] < q['vote_round']:
                        pending.append(('full',self._state(db,q['id'])))
                    elif q['vote_message_id'] is not None:
                        pending.append(('vote_tally',self._state(db,q['id'])))
                elif q['teams'] and q['teams_sent'] < q['team_revision']:
                    pending.append(('teams',self._state(db,q['id'])))
            return pending

    def mark_delivered(self, state, kind, *, message_id=None):
        if kind=='reminder' and (type(message_id) is not int or message_id<=0):
            return  # A skipped or failed send must not start the grace period.
        if kind=='vote_tally':
            return  # Refreshing labels has no durable side effect.
        if kind=='full' and message_id is not None and (type(message_id) is not int or not 0<message_id<2**63):
            return
        with self._transaction() as (db, now):
            if kind=='threshold':
                db.execute('UPDATE mogi_thresholds SET delivered=1 WHERE queue_id=? AND needed=?',
                           (state['id'],state['needed']))
            elif kind=='inactive':
                db.execute('UPDATE mogi_inactive_removals SET delivered=1 WHERE id=?', (state['removal_id'],))
            elif kind=='reminder':
                db.execute('''INSERT INTO mogi_inactivity_reminders(queue_id,user_id,touched_at,sent_at)
                              SELECT m.queue_id,m.user_id,m.touched_at,? FROM mogi_players m
                              JOIN mogi_queues q ON q.id=m.queue_id
                              WHERE m.queue_id=? AND m.user_id=? AND m.touched_at=? AND m.touched_at<=?
                                AND q.state='open' AND q.season=?
                              ON CONFLICT(queue_id,user_id) DO UPDATE SET
                                  touched_at=excluded.touched_at,sent_at=excluded.sent_at
                              WHERE mogi_inactivity_reminders.sent_at IS NULL
                                 OR mogi_inactivity_reminders.touched_at!=excluded.touched_at''',
                           (math.ceil(self.clock()),state['id'],state['user_id'],state['touched_at'],
                            now-WARN_AFTER_SECONDS,self._season(db)))
            elif kind=='closed':
                db.execute('UPDATE mogi_auto_closures SET delivered=1 WHERE queue_id=?',(state['id'],))
            elif kind=='full':
                # An old or duplicate acknowledgement must not relink a round.
                db.execute('''UPDATE mogi_queues SET full_sent=?,vote_message_id=COALESCE(vote_message_id,?)
                              WHERE id=? AND vote_round=? AND season=? AND state='full' AND vote_deadline>?''',
                           (state['vote_round'],message_id,state['id'],state['vote_round'],self._season(db),now))
            elif kind=='teams':
                db.execute('UPDATE mogi_queues SET teams_sent=? WHERE id=? AND team_revision=?',
                           (state['team_revision'],state['id'],state['team_revision']))
            else:
                raise KeyError(kind)
