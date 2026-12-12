"""Move an existing Lounge player to a replacement Discord ID."""

import hashlib
import json

from v2.account_identity import is_retired, same_player
from v2.lab_store import LabError


# These columns identify the player whose record this is. Keep the separate
# reporter, issuer, reviewer, and actor fields as original audit evidence.
PLAYER_COLUMNS = (
    ('requests', 'user_id'),
    ('strikes', 'user_id'),
    ('mmr_adjustments', 'user_id'),
    ('season_ratings', 'user_id'),
    ('rating_events', 'user_id'),
    ('loss_reductions', 'user_id'),
    ('balance_adjustments', 'user_id'),
    ('member_restrictions', 'user_id'),
    ('player_countries', 'user_id'),
    ('player_country_audit', 'user_id'),
    ('flag_requests', 'user_id'),
    ('table_score_swaps', 'player1_id'),
    ('table_score_swaps', 'player2_id'),
    ('registry_import_audit', 'user_id'),
    ('mogi_players', 'user_id'),
    ('mogi_votes', 'user_id'),
    ('mogi_inactivity_reminders', 'user_id'),
    ('mogi_rejoin_delays', 'user_id'),
)


def _json(raw, expected_type):
    try:
        value = json.loads(raw)
    except (TypeError, ValueError) as error:
        raise LabError('A saved participant record needs repair before moving this account.') from error
    if not isinstance(value, expected_type):
        raise LabError('A saved participant record needs repair before moving this account.')
    return value


class AccountTransfers:
    def __init__(self, store):
        self.store = store
        with store.connect() as db:
            db.execute('''CREATE TABLE IF NOT EXISTS account_transfers (
                              id INTEGER PRIMARY KEY,
                              old_user_id INTEGER NOT NULL UNIQUE,
                              new_user_id INTEGER NOT NULL,
                              actor_id INTEGER NOT NULL,
                              reason TEXT NOT NULL,
                              created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                              cleanup_pending INTEGER NOT NULL DEFAULT 1 CHECK (cleanup_pending IN (0,1)),
                              cleanup_error TEXT,
                              CHECK (old_user_id!=new_user_id)
                          )''')

    def _plan(self, db, old, new, actor, reason):
        if any(type(uid) is not int or not 0<uid<2**63 for uid in (old,new,actor)):
            raise LabError('Use valid positive Discord user IDs.')
        if old==new:
            raise LabError('Choose two different Discord accounts.')
        reason=reason.strip()
        if not 1<=len(reason)<=200:
            raise LabError('Enter a staff transfer reason of 1–200 characters.')
        if same_player(db,actor,old) or same_player(db,actor,new):
            raise LabError('Another staff member must handle your own account transfer.')

        player=db.execute('SELECT name,mkc_id FROM players WHERE user_id=?',(old,)).fetchone()
        if not player:
            raise LabError('The old Discord account is not currently registered.')
        if db.execute('SELECT 1 FROM players WHERE user_id=?',(new,)).fetchone():
            raise LabError('The new account already has a Lounge profile; profiles cannot be merged.')
        if is_retired(db,new):
            raise LabError('The new account was previously retired by a transfer.')
        if db.execute('SELECT 1 FROM account_transfers WHERE new_user_id=? AND cleanup_pending=1',(old,)).fetchone():
            raise LabError('Finish the previous transfer’s Discord role cleanup first.')

        tables={row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table in ('requests','flag_requests'):
            if table in tables and db.execute(
                f"SELECT 1 FROM {table} WHERE user_id IN (?,?) AND status='pending'",(old,new)
            ).fetchone():
                raise LabError('Resolve pending verification, name, or flag requests for these accounts first.')
        for table,column in PLAYER_COLUMNS:
            # Completed/rejected verification attempts are allowed on a fresh
            # replacement account; they cannot grant access or collide.
            if table not in tables or table=='requests':
                continue
            if db.execute(f'SELECT 1 FROM {table} WHERE {column}=?',(new,)).fetchone():
                raise LabError('The new account already has Lounge history; staff must review it before transferring.')

        season=db.execute("SELECT value FROM lab_settings WHERE key='current_season'").fetchone()[0]
        if 'mogi_players' in tables:
            if db.execute("""SELECT 1 FROM mogi_players p JOIN mogi_queues q ON q.id=p.queue_id
                             LEFT JOIN mogi_room_handoffs h ON h.queue_id=q.id
                             WHERE p.user_id IN (?,?) AND q.season=? AND
                                   (q.state!='closed' OR (h.queue_id IS NOT NULL AND h.finished_at IS NULL))""",
                          (old,new,season)).fetchone():
                raise LabError('Wait for the active Mogi queue or room to finish before transferring.')

        if 'table_reversal_requests' in tables and (
            db.execute("""SELECT 1 FROM table_reversal_requests r JOIN tables t ON t.id=r.table_id
                          WHERE t.season=? AND r.status='pending'""",(season,)).fetchone()
            or db.execute("""SELECT 1 FROM tables t WHERE t.season=? AND t.status='reversed'
                             AND NOT EXISTS (SELECT 1 FROM tables c WHERE c.replaces_table_id=t.id
                                             AND c.status IN ('applied','reversed'))""",(season,)).fetchone()
        ):
            raise LabError('Finish the pending table correction or replay before transferring.')
        if db.execute("""SELECT 1 FROM table_flags f JOIN tables t ON t.id=f.table_id
                         WHERE t.season=? AND t.status='applied' AND f.status IN ('open','upheld')""",
                      (season,)).fetchone():
            raise LabError('Resolve the open result dispute before transferring.')

        participant_updates=[]
        for row in db.execute('SELECT id,season,status,reporter_id,participant_ids FROM tables'):
            ids=_json(row['participant_ids'],list) if row['participant_ids'] is not None else []
            if new in ids:
                raise LabError('The new account already appears in a saved table.')
            if (row['season']==season and row['status'] in ('pending','validated')
                    and (old in ids or row['reporter_id'] in (old,new))):
                raise LabError('Finish or cancel the pending table for these accounts first.')
            if old in ids:
                participant_updates.append((json.dumps([new if uid==old else uid for uid in ids]),row['id']))

        team_updates=[]
        if 'mogi_queues' in tables:
            for row in db.execute('SELECT id,teams,team_ratings FROM mogi_queues WHERE teams IS NOT NULL'):
                teams=_json(row['teams'],list)
                if not all(isinstance(team,list) for team in teams):
                    raise LabError('A saved Mogi roster needs repair before moving this account.')
                ratings=_json(row['team_ratings'],dict) if row['team_ratings'] is not None else None
                ratings_by_id=ratings.get('mmr') if ratings is not None else {}
                if not isinstance(ratings_by_id,dict):
                    raise LabError('A saved Mogi rating snapshot needs repair before moving this account.')
                if any(new in team for team in teams) or str(new) in ratings_by_id:
                    raise LabError('The new account already appears in a saved Mogi room.')
                if any(old in team for team in teams) or str(old) in ratings_by_id:
                    updated=[[new if uid==old else uid for uid in team] for team in teams]
                    if str(old) in ratings_by_id:
                        ratings_by_id[str(new)]=ratings_by_id.pop(str(old))
                    team_updates.append((json.dumps(updated),json.dumps(ratings) if ratings is not None else None,row['id']))

        restriction=db.execute(
            """SELECT season=? AND until_at>datetime('now') AS active
               FROM member_restrictions WHERE user_id=?""",(season,old)
        ).fetchone() if 'member_restrictions' in tables else None
        snapshot=dict(old_user_id=old,new_user_id=new,actor_id=actor,reason=reason,
                      name=player['name'],mkc_id=player['mkc_id'],
                      managed_loungeless=restriction is not None,
                      requires_loungeless=bool(restriction and restriction['active']))
        snapshot['digest']=hashlib.sha256(json.dumps(snapshot,sort_keys=True).encode()).hexdigest()
        return snapshot,tables,participant_updates,team_updates

    def preview(self, old_user_id, new_user_id, actor_id, reason):
        with self.store.connect() as db:
            db.execute('BEGIN')
            preview,_,_,_=self._plan(db,old_user_id,new_user_id,actor_id,reason)
            return preview

    def apply(self, old_user_id, new_user_id, actor_id, reason, digest):
        old,new=old_user_id,new_user_id
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            preview,tables,participant_updates,team_updates=self._plan(db,old,new,actor_id,reason)
            if preview['digest']!=digest:
                raise LabError('The player or restrictions changed; open a fresh transfer preview.')

            db.execute('PRAGMA defer_foreign_keys=ON')
            db.execute('UPDATE players SET user_id=? WHERE user_id=?',(new,old))
            for table,column in PLAYER_COLUMNS:
                if table in tables:
                    db.execute(f'UPDATE {table} SET {column}=? WHERE {column}=?',(new,old))
            db.executemany('UPDATE tables SET participant_ids=? WHERE id=?',participant_updates)
            if team_updates:
                db.executemany('UPDATE mogi_queues SET teams=?,team_ratings=? WHERE id=?',team_updates)
            if 'mogi_inactive_removals' in tables:
                # Don't mention the replacement account about the previous seat.
                db.execute('DELETE FROM mogi_inactive_removals WHERE user_id=? AND delivered=0',(old,))
            if 'member_sync_jobs' in tables:
                db.execute('DELETE FROM member_sync_jobs WHERE user_id=?',(old,))
                db.execute("""INSERT INTO member_sync_jobs(user_id) VALUES (?)
                              ON CONFLICT(user_id) DO UPDATE SET pending=1,last_error=NULL,
                                  generation=member_sync_jobs.generation+1,updated_at=CURRENT_TIMESTAMP""",(new,))
            transfer=db.execute('''INSERT INTO account_transfers(old_user_id,new_user_id,actor_id,reason,cleanup_pending)
                                   VALUES (?,?,?,?,?)''',(old,new,actor_id,preview['reason'],int('member_sync_jobs' in tables)))
            if db.execute('PRAGMA foreign_key_check').fetchone():
                raise LabError('The transfer failed database validation; no changes were made.')
            return transfer.lastrowid
