"""Persistent 12-player tier queues. This module never writes to the ratings ledger."""
from contextlib import contextmanager
import json
import random
import time

from v2.lab_store import LabError

STARTERS = 12
CAPACITY = 15
FORMATS = (1, 2, 3, 4)
VOTE_SECONDS = 60
WAIT_SECONDS = 30 * 60
PLAYER_END_SECONDS = 40 * 60


class MogiQueues:
    def __init__(self, store, *, clock=time.time, shuffle=None):
        self.store = store
        self.clock = clock
        self.shuffle = shuffle or random.SystemRandom().shuffle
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
                    team_size INTEGER, teams TEXT,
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
                    PRIMARY KEY(queue_id,user_id),
                    FOREIGN KEY(queue_id,user_id) REFERENCES mogi_players(queue_id,user_id) ON DELETE CASCADE
                );
            """)

    @contextmanager
    def _transaction(self):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            yield db, int(self.clock())

    @staticmethod
    def _season(db):
        return db.execute("SELECT value FROM lab_settings WHERE key='current_season'").fetchone()[0]

    def _queue(self, db, channel, *, active=True):
        sql = 'SELECT * FROM mogi_queues WHERE season=? AND channel_id=?'
        if active:
            sql += " AND state!='closed'"
        row = db.execute(sql+' ORDER BY id DESC LIMIT 1', (self._season(db), channel)).fetchone()
        if row is None:
            raise LabError('No active mogi in this channel. Use /mogi start to open one.')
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
            SELECT p.user_id,p.name,r.mmr FROM mogi_players m
            JOIN players p ON p.user_id=m.user_id
            LEFT JOIN season_ratings r ON r.user_id=p.user_id AND r.season=?
            WHERE m.queue_id=? ORDER BY m.position
        """, (queue['season'],queue_id))]
        queue['teams'] = json.loads(queue['teams']) if queue['teams'] else None
        queue['vote_counts'] = dict.fromkeys(FORMATS, 0)
        queue['vote_counts'].update(dict(db.execute(
            'SELECT format_size,count(*) FROM mogi_votes WHERE queue_id=? GROUP BY format_size',
            (queue_id,))))
        return dict(queue, **extra)

    @staticmethod
    def _check_format(size):
        if type(size) is not int or size not in FORMATS:
            raise LabError('Choose FFA, 2v2, 3v3 or 4v4.')

    def start(self, channel_id, user_id, format_size=2):
        self._check_format(format_size)
        with self._transaction() as (db, now):
            self._registered(db, user_id)
            season = self._season(db)
            if db.execute("SELECT 1 FROM mogi_queues WHERE season=? AND channel_id=? AND state!='closed'",
                          (season,channel_id)).fetchone():
                raise LabError('This channel already has an active mogi. Use /mogi lineup.')
            queue_id = db.execute("""
                INSERT INTO mogi_queues(season,channel_id,created_by,created_at,activity,format_size,state)
                VALUES (?,?,?,?,?,?,'open')
            """, (season,channel_id,user_id,now,now,format_size)).lastrowid
            return self._state(db,queue_id)

    @staticmethod
    def _start_vote(db, queue_id, now):
        db.execute('DELETE FROM mogi_votes WHERE queue_id=?', (queue_id,))
        db.execute("""UPDATE mogi_queues SET state='full',full_at=?,vote_deadline=?,vote_round=vote_round+1,
                      team_size=NULL,teams=NULL,activity=? WHERE id=?""",
                   (now,now+VOTE_SECONDS,now,queue_id))

    def join(self, channel_id, user_id):
        with self._transaction() as (db, now):
            self._registered(db,user_id)
            q = self._queue(db,channel_id)
            db.execute("""DELETE FROM mogi_players WHERE user_id=? AND touched_at<=? AND queue_id IN (
                            SELECT id FROM mogi_queues WHERE season=? AND state='open')""",
                       (user_id,now-WAIT_SECONDS,q['season']))
            if db.execute("""SELECT 1 FROM mogi_players p JOIN mogi_queues q ON q.id=p.queue_id
                             WHERE p.user_id=? AND q.season=? AND q.state!='closed'""",
                          (user_id,q['season'])).fetchone():
                raise LabError('You are already in an active mogi or standby list. Drop from it first.')
            if q['state']=='open':
                self._expire_entries(db,q['id'],now)
            ordered = self._ordered(db,q['id'])
            if len(ordered) >= CAPACITY:
                raise LabError('The 12 starter and 3 standby slots are all filled.')
            position = ordered[-1]['position']+1 if ordered else 1
            db.execute('INSERT INTO mogi_players VALUES (?,?,?,?)', (q['id'],user_id,position,now))
            db.execute('UPDATE mogi_queues SET activity=? WHERE id=?',(now,q['id']))
            full_now = len(ordered)==STARTERS-1
            if full_now:
                self._start_vote(db,q['id'],now)
            return self._state(db,q['id'],full_now=full_now)

    def drop(self, channel_id, user_id):
        return self._remove(channel_id,user_id,False)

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

    def _remove(self, channel_id, user_id, operator):
        with self._transaction() as (db, now):
            return self._remove_player(db, now, self._queue(db,channel_id), user_id, operator)

    def _remove_player(self, db, now, q, user_id, operator):
        ordered = self._ordered(db,q['id'])
        roster = [r['user_id'] for r in ordered]
        if user_id not in roster:
            raise LabError('That player is not in this queue.')
        starter = roster.index(user_id)<STARTERS
        if starter and q['teams']:
            if not operator:
                raise LabError('Teams are set. Ask a Reporter or staff member to arrange a substitute.')
            if len(roster)==STARTERS:
                raise LabError('No standby is available. Have a substitute join the queue first, or close the mogi.')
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
                    db.execute('UPDATE mogi_queues SET teams=?,team_revision=team_revision+1 WHERE id=?',
                               (json.dumps(teams),q['id']))
                    teams_changed = True
                else:
                    self._start_vote(db,q['id'],now)
                    full_now = True
            else:
                db.execute('DELETE FROM mogi_votes WHERE queue_id=?',(q['id'],))
                db.execute("""UPDATE mogi_queues SET state='open',full_at=NULL,vote_deadline=NULL,
                              team_size=NULL,teams=NULL WHERE id=?""",(q['id'],))
                db.execute('UPDATE mogi_players SET touched_at=? WHERE queue_id=?',(now,q['id']))
                reopened = True
        return self._state(db,q['id'],promoted=promoted,reopened=reopened,full_now=full_now,
                           teams_changed=teams_changed)

    def touch(self, channel_id, user_id):
        with self._transaction() as (db, now):
            self._registered(db,user_id)
            q = self._queue(db,channel_id)
            if q['state']!='open':
                raise LabError('This mogi already has its starters. Active rooms do not need a check-in.')
            if not db.execute('UPDATE mogi_players SET touched_at=? WHERE queue_id=? AND user_id=? AND touched_at>?',
                              (now,q['id'],user_id,now-WAIT_SECONDS)).rowcount:
                raise LabError('You are not waiting in this queue, or your slot expired. Use /mogi join.')
            db.execute('UPDATE mogi_queues SET activity=? WHERE id=?',(now,q['id']))
            return self._state(db,q['id'])

    def end(self, channel_id, user_id, privileged=False):
        with self._transaction() as (db, now):
            q = self._queue(db,channel_id)
            roster = self._ordered(db,q['id'])
            if not privileged and not (
                q['full_at'] is not None and now-q['full_at']>=PLAYER_END_SECONDS
                and user_id in [r['user_id'] for r in roster[:STARTERS]]
            ):
                raise LabError('Staff/Reporters can end a mogi; a starter can end it after it has been full for 40 minutes.')
            db.execute("UPDATE mogi_queues SET state='closed',close_reason='ended' WHERE id=?",(q['id'],))
            return self._state(db,q['id'])

    def lineup(self, channel_id):
        with self.store.connect() as db:
            db.execute('BEGIN')
            q = self._queue(db,channel_id,active=False)
            return self._state(db,q['id'])

    def active(self, channel_ids):
        channels = set(channel_ids)
        with self.store.connect() as db:
            db.execute('BEGIN')
            return [self._state(db,r['id']) for r in db.execute(
                "SELECT id,channel_id FROM mogi_queues WHERE state!='closed' AND season=? ORDER BY id",
                (self._season(db),)) if r['channel_id'] in channels]

    def notify(self, channel_id):
        with self._transaction() as (db, now):
            q = self._queue(db,channel_id)
            if q['state']!='full':
                raise LabError('A full lineup is required to notify starters.')
            if q['last_notify'] is not None and now-q['last_notify']<120:
                raise LabError('Starters were notified recently. Wait two minutes between notifications.')
            db.execute('UPDATE mogi_queues SET last_notify=? WHERE id=?',(now,q['id']))
            return self._state(db,q['id'])

    def vote(self, channel_id, user_id, format_size, *, queue_id=None, vote_round=None):
        self._check_format(format_size)
        with self._transaction() as (db, now):
            q = self._queue(db,channel_id)
            if (q['state']!='full' or q['vote_deadline'] is None or now>=q['vote_deadline']
                    or (queue_id is not None and q['id']!=queue_id)
                    or (vote_round is not None and q['vote_round']!=vote_round)):
                raise LabError('This format vote is no longer open.')
            if user_id not in [r['user_id'] for r in self._ordered(db,q['id'])[:STARTERS]]:
                raise LabError('Only the first 12 players can vote on the format.')
            db.execute("""INSERT INTO mogi_votes VALUES (?,?,?)
                          ON CONFLICT(queue_id,user_id) DO UPDATE SET format_size=excluded.format_size""",
                       (q['id'],user_id,format_size))
            return self._state(db,q['id'])

    def teams(self, channel_id):
        state = self.lineup(channel_id)
        if not state['teams']:
            raise LabError('Teams are drawn once a full lineup completes its format vote.')
        return state

    @staticmethod
    def _expire_entries(db, queue_id, now):
        db.execute('DELETE FROM mogi_players WHERE queue_id=? AND touched_at<=?', (queue_id,now-WAIT_SECONDS))

    def finalize_due(self, channel_ids):
        """Expire open seats and finalize votes. Pending notices survive crashes and restarts."""
        channels = set(channel_ids)
        with self._transaction() as (db, now):
            rows = db.execute("SELECT * FROM mogi_queues WHERE season=? AND state!='closed'",
                              (self._season(db),)).fetchall()
            for q in rows:
                if q['channel_id'] not in channels:
                    continue
                if q['state']=='open':
                    self._expire_entries(db,q['id'],now)
                    if now-q['activity']>=WAIT_SECONDS and not self._ordered(db,q['id']):
                        db.execute("UPDATE mogi_queues SET state='closed',close_reason='inactive' WHERE id=?",(q['id'],))
                elif q['vote_deadline'] is not None and now>=q['vote_deadline']:
                    roster = [r['user_id'] for r in self._ordered(db,q['id'])[:STARTERS]]
                    counts = self._state(db,q['id'])['vote_counts']
                    tied = [size for size in FORMATS if counts[size]==max(counts.values())]
                    winner = q['format_size'] if q['format_size'] in tied else tied[0]
                    self.shuffle(roster)
                    teams = [roster[i:i+winner] for i in range(0,STARTERS,winner)]
                    db.execute("""UPDATE mogi_queues SET vote_deadline=NULL,team_size=?,teams=?,
                                  team_revision=team_revision+1 WHERE id=?""",
                               (winner,json.dumps(teams),q['id']))
            pending = []
            for q in db.execute("SELECT * FROM mogi_queues WHERE season=? AND state='full' ORDER BY id",
                                (self._season(db),)):
                if q['channel_id'] not in channels:
                    continue
                if q['vote_deadline'] is not None and q['full_sent'] < q['vote_round']:
                    pending.append(('full',self._state(db,q['id'])))
                if q['teams'] and q['teams_sent'] < q['team_revision']:
                    pending.append(('teams',self._state(db,q['id'])))
            return pending

    def mark_delivered(self, state, kind):
        fields = {'full':('full_sent','vote_round'), 'teams':('teams_sent','team_revision')}
        column, revision = fields[kind]
        with self._transaction() as (db, _):
            db.execute(f'UPDATE mogi_queues SET {column}=? WHERE id=? AND {revision}=?',
                       (state[revision],state['id'],state[revision]))
