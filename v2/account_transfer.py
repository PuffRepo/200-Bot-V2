"""Move an existing Lounge player to a replacement Discord ID."""

import hashlib
import json
import time

from v2.account_identity import is_retired, same_player
from v2.countries import country_code, player_countries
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
ROOM_HISTORY_TABLES = ('mogi_players', 'mogi_votes', 'mogi_inactivity_reminders')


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
            db.execute('BEGIN IMMEDIATE')
            db.execute('''CREATE TABLE IF NOT EXISTS account_transfers (
                              id INTEGER PRIMARY KEY,
                              old_user_id INTEGER NOT NULL UNIQUE,
                              new_user_id INTEGER NOT NULL,
                              actor_id INTEGER NOT NULL,
                              reason TEXT NOT NULL,
                              created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                              cleanup_pending INTEGER NOT NULL DEFAULT 1 CHECK (cleanup_pending IN (0,1)),
                              cleanup_error TEXT,
                              replaced_registration_json TEXT,
                              CHECK (old_user_id!=new_user_id)
                          )''')
            if 'replaced_registration_json' not in {row['name'] for row in db.execute('PRAGMA table_info(account_transfers)')}:
                db.execute('ALTER TABLE account_transfers ADD COLUMN replaced_registration_json TEXT')

    @staticmethod
    def _replacement_registration(db, player, review_flag_history):
        """Check verification and archive the replacement's flag provenance."""
        user_id, mkc_id = player['user_id'], player['mkc_id']
        requests = [dict(row) for row in db.execute(
            'SELECT * FROM requests WHERE user_id=? ORDER BY id', (user_id,))]
        if any(row['kind'] != 'verify' for row in requests):
            raise LabError('The new account has name change history; staff must review it before transferring.')
        reviewer = player['verified_by']
        if mkc_id is not None and (type(mkc_id) is not int or mkc_id <= 0 or not any(
                row['status'] == 'approved' and row['value'] == str(mkc_id)
                and row['reviewer_id'] == reviewer for row in requests)):
            raise LabError('The new account’s MKCentral link has no matching approval. Staff must verify it before transferring.')

        country = db.execute('SELECT * FROM player_countries WHERE user_id=?', (user_id,)).fetchone()
        country_audit = [dict(row) for row in db.execute(
            'SELECT * FROM player_country_audit WHERE user_id=? ORDER BY id', (user_id,))]
        reviewed_flag_history = False
        if country is not None or country_audit:
            reason = f'MKCentral verification: https://mkcentral.com/registry/players/profile?id={mkc_id}'
            code = country['country_code'] if country is not None else ''
            if (country is None or not code or code != country_code(code) or mkc_id is None
                    or country['actor_id'] != reviewer or country['reason'] != reason
                    or len(country_audit) != 1 or country_audit[0]['before_code'] != ''
                    or country_audit[0]['after_code'] != code or country_audit[0]['actor_id'] != reviewer
                    or country_audit[0]['reason'] != reason):
                if review_flag_history is not True:
                    raise LabError('The new account has flag history beyond its initial verification; staff must review it before transferring. '
                                   'Use “review_flag_history” to review it in the transfer preview.')
                reviewed_flag_history = True

        return dict(player, verification_requests=requests,
                    country=dict(country) if country is not None else None, country_audit=country_audit,
                    reviewed_flag_history=reviewed_flag_history)

    @staticmethod
    def _reviewed_country(db, old, replacement):
        source = db.execute('SELECT * FROM player_countries WHERE user_id=?', (old,)).fetchone()
        source_audit = [dict(row) for row in db.execute(
            'SELECT * FROM player_country_audit WHERE user_id=? ORDER BY id', (old,))]
        source_code = country_code(source['country_code']) if source is not None else player_countries(db).get(old,'')
        source_country_fingerprint = hashlib.sha256(json.dumps([
            dict(source) if source is not None else None, source_audit, source_code
        ], sort_keys=True).encode()).hexdigest()
        if source is not None or source_audit or source_code:
            return 'source', source_code, source_country_fingerprint

        country = replacement['country']
        code = country['country_code'] if country is not None else None
        if code is not None and code == country_code(code):
            # A saved blank is an explicit clear. An invalid code or an audit
            # without an authoritative current row cannot supply a flag.
            return 'replacement', code, source_country_fingerprint
        return 'none', '', source_country_fingerprint

    @staticmethod
    def _reversed_rating_history(db, tables, old, new, season):
        if 'rating_events' not in tables:
            return None, None
        events = [dict(row) for row in db.execute(
            'SELECT * FROM rating_events WHERE user_id=? ORDER BY table_id', (new,))]
        if not events:
            return None, None

        ratings = [dict(row) for row in db.execute(
            'SELECT * FROM season_ratings WHERE user_id=? ORDER BY season', (new,))]
        if len(ratings) != 1 or ratings[0]['season'] != season or ratings[0]['mmr'] is not None:
            raise LabError('The new account has a rating or unexplained season history. It cannot replace an unused registration.')

        nodes = {}
        children = {}
        for row in db.execute('''SELECT t.id,t.status,t.replaces_table_id,a.season AS application_season,
                                       s.sequence,v.request_id,r.status AS reversal_status,r.table_id AS reversed_table_id
                                FROM tables t LEFT JOIN rating_applications a ON a.table_id=t.id
                                LEFT JOIN application_sequence s ON s.table_id=t.id
                                LEFT JOIN table_reversals v ON v.table_id=t.id
                                LEFT JOIN table_reversal_requests r ON r.id=v.request_id
                                WHERE t.season=? AND t.status IN ('applied','reversed')''', (season,)):
            nodes[row['id']] = dict(row)
            children.setdefault(row['replaces_table_id'], []).append(row['id'])

        chains = {}
        for event in events:
            table_id = event['table_id']
            node = nodes.get(table_id)
            if not node or node['status'] != 'reversed':
                raise LabError('The new account has table history outside completed reversals in the current season.')
            if db.execute('SELECT 1 FROM rating_events WHERE table_id=? AND user_id=?', (table_id,old)).fetchone():
                raise LabError('Both accounts appear on the same saved table. Staff must review it before transferring.')
            while True:
                if (node['sequence'] is None or node['application_season'] != season
                        or (node['status'] == 'reversed' and (node['reversal_status'] != 'approved'
                            or node['reversed_table_id'] != node['id']))):
                    raise LabError('The new account has an incomplete table correction record. Staff must review it before transferring.')
                if node['id'] in chains:
                    break  # This suffix has already been checked through to an applied table.
                chains[node['id']] = node
                if node['status'] == 'applied':
                    break
                successors = children.get(node['id'], [])
                if len(successors) != 1:
                    raise LabError('Finish the pending table correction or replay before transferring.')
                successor = nodes[successors[0]]
                # Each real replacement was applied after its predecessor. This
                # also rules out a cycle in a malformed correction chain.
                if successor['sequence'] is None or successor['sequence'] <= node['sequence']:
                    raise LabError('The new account has an invalid table correction chain. Staff must review it before transferring.')
                node = successor

        earliest = min(events, key=lambda event: nodes[event['table_id']]['sequence'])
        if earliest['before_mmr'] is not None:
            raise LabError('The new account had a rating before its reversed results. Staff must review it before transferring.')
        return (dict(table_ids=[event['table_id'] for event in events], queue_ids=[], season_ratings=ratings),
                dict(events=events, correction_chain=[chains[table_id] for table_id in sorted(chains)]))

    @staticmethod
    def _cancelled_routine_table(db, row, season):
        if row['season']!=season or row['status']!='rejected' or row['replaces_table_id'] is not None:
            return None
        cancellation=db.execute('''SELECT c.* FROM table_cancellations c WHERE c.table_id=?
                                   AND NOT EXISTS (SELECT 1 FROM tables t WHERE t.replaces_table_id=c.table_id)
                                   AND NOT EXISTS (SELECT 1 FROM rating_applications a WHERE a.table_id=c.table_id)
                                   AND NOT EXISTS (SELECT 1 FROM rating_events e WHERE e.table_id=c.table_id)''',
                                (row['id'],)).fetchone()
        if cancellation is None:
            return None
        # Preserve the original submission and cancellation; only fingerprint
        # the full saved evidence so a changed row must be reviewed again.
        table=db.execute('SELECT * FROM tables WHERE id=?',(row['id'],)).fetchone()
        return dict(table=dict(table),cancellation=dict(cancellation))

    def _plan(self, db, old, new, actor, reason, replace_unused_profile, review_flag_history):
        if any(type(uid) is not int or not 0<uid<2**63 for uid in (old,new,actor)):
            raise LabError('Use valid positive Discord user IDs.')
        if old==new:
            raise LabError('Choose two different Discord accounts.')
        reason=reason.strip()
        if not 1<=len(reason)<=200:
            raise LabError('Enter a staff transfer reason of 1–200 characters.')
        if review_flag_history is True and replace_unused_profile is not True:
            raise LabError('Reviewing flag history also requires “replace_unused_profile”.')
        if same_player(db,actor,old) or same_player(db,actor,new):
            raise LabError('Another staff member must handle your own account transfer.')

        player=db.execute('SELECT name,mkc_id FROM players WHERE user_id=?',(old,)).fetchone()
        if not player:
            raise LabError('The old Discord account is not currently registered.')
        destination=db.execute('SELECT * FROM players WHERE user_id=?',(new,)).fetchone()
        if destination is not None and replace_unused_profile is not True:
            raise LabError('The new account already has a Lounge profile. Use “replace_unused_profile” only for an unused registration.')
        if is_retired(db,new):
            raise LabError('The new account was previously retired by a transfer.')
        if destination is not None and db.execute('SELECT 1 FROM account_transfers WHERE new_user_id=?',(new,)).fetchone():
            raise LabError('The new account already received a transfer; staff must review its history first.')
        if db.execute('SELECT 1 FROM account_transfers WHERE new_user_id=? AND cleanup_pending=1',(old,)).fetchone():
            raise LabError('Finish the previous transfer’s Discord role cleanup first.')

        tables={row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table in ('requests','flag_requests'):
            if table in tables and db.execute(
                f"SELECT 1 FROM {table} WHERE user_id IN (?,?) AND status='pending'",(old,new)
            ).fetchone():
                raise LabError('Resolve pending verification, name, or flag requests for these accounts first.')
        season=db.execute("SELECT value FROM lab_settings WHERE key='current_season'").fetchone()[0]
        reversed_history, history_evidence = self._reversed_rating_history(db,tables,old,new,season) if destination is not None else (None,None)
        for table,column in PLAYER_COLUMNS:
            # Completed/rejected verification attempts are allowed on a fresh
            # replacement account; they cannot grant access or collide.
            if table not in tables or table=='requests':
                continue
            if destination is not None and table in ('player_countries','player_country_audit'):
                continue  # Examined below with the original verification evidence.
            if reversed_history is not None and table in ('season_ratings','rating_events',*ROOM_HISTORY_TABLES,'mogi_rejoin_delays'):
                continue  # Reviewed reversals, saved rooms and expired cooldowns are checked below.
            if db.execute(f'SELECT 1 FROM {table} WHERE {column}=?',(new,)).fetchone():
                raise LabError('The new account already has Lounge history; staff must review it before transferring.')

        replacement=None
        result_mkc_id=player['mkc_id']
        carry_replacement_country=False
        result_country=None
        source_country_fingerprint=None
        if destination is not None:
            if (reversed_history is None and 'mogi_inactive_removals' in tables and db.execute(
                    'SELECT 1 FROM mogi_inactive_removals WHERE user_id=?', (new,)).fetchone()):
                raise LabError('The new account already has Mogi queue history; staff must review it before transferring.')
            if (result_mkc_id is not None and destination['mkc_id'] is not None
                    and result_mkc_id != destination['mkc_id']):
                raise LabError('These accounts have different MKCentral profile IDs. Staff must resolve that identity conflict first.')
            replacement=self._replacement_registration(db,destination,review_flag_history)
            replacement['reversed_history']=reversed_history
            if result_mkc_id is None:
                result_mkc_id=destination['mkc_id']
            if replacement['reviewed_flag_history']:
                retained_from,result_country,source_country_fingerprint=self._reviewed_country(db,old,replacement)
                replacement['retained_country_from']=retained_from
                replacement['retained_country_code']=result_country
                carry_replacement_country=retained_from=='replacement'
            elif replacement['country'] is not None:
                # An imported flag, explicit clear, or other source flag history
                # must take precedence over the replacement's automatic flag.
                carry_replacement_country=(
                    not db.execute('SELECT 1 FROM player_countries WHERE user_id=?',(old,)).fetchone()
                    and not db.execute('SELECT 1 FROM player_country_audit WHERE user_id=?',(old,)).fetchone()
                    and not player_countries(db).get(old))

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
        reversed_ids=set(reversed_history['table_ids']) if reversed_history is not None else set()
        reversed_participants={}
        cancelled_tables={}
        for row in db.execute('SELECT id,season,status,reporter_id,participant_ids,replaces_table_id FROM tables'):
            ids=_json(row['participant_ids'],list) if row['participant_ids'] is not None else []
            if new in ids:
                if row['id'] not in reversed_ids:
                    if reversed_history is None:
                        raise LabError('The new account already appears in a saved table.')
                    cancellation=self._cancelled_routine_table(db,row,season)
                    if cancellation is None:
                        raise LabError('The new account already appears in a saved table outside the reviewed reversals. '
                                       f'Staff must review table #{row["id"]} before transferring.')
                    cancelled_tables[row['id']]=cancellation
                else:
                    reversed_participants[row['id']]=ids
                if old in ids or ids.count(new)!=1:
                    raise LabError('The saved table would repeat a player after transfer. Staff must review it first.')
            if (row['season']==season and row['status'] in ('pending','validated')
                    and (old in ids or row['reporter_id'] in (old,new))):
                raise LabError('Finish or cancel the pending table for these accounts first.')
            if destination is not None and row['reporter_id']==new:
                raise LabError('The new account already has table reporting history; staff must review it before transferring.')
            if old in ids:
                participant_updates.append((json.dumps([new if uid==old else uid for uid in ids]),row['id']))
        if reversed_ids!=reversed_participants.keys():
            raise LabError('A reversed table has inconsistent participation records. Staff must review it before transferring.')

        team_updates=[]
        rooms={old:set(),new:set()}
        room_evidence={}
        if reversed_history is not None:
            for table in ROOM_HISTORY_TABLES:
                if table in tables:
                    room_evidence[table]=[dict(row) for row in db.execute(
                        f'SELECT * FROM {table} WHERE user_id IN (?,?) ORDER BY queue_id,user_id', (old,new))]
                    for row in room_evidence[table]:
                        rooms[row['user_id']].add(row['queue_id'])
        saved_rosters=[]
        if 'mogi_queues' in tables:
            roster_filter = ('teams IS NOT NULL OR team_ratings IS NOT NULL'
                             if reversed_history is not None else 'teams IS NOT NULL')
            for row in db.execute(f'SELECT id,teams,team_ratings FROM mogi_queues WHERE {roster_filter} ORDER BY id'):
                teams=_json(row['teams'],list)
                if not all(isinstance(team,list) for team in teams):
                    raise LabError('A saved Mogi roster needs repair before moving this account.')
                ratings=_json(row['team_ratings'],dict) if row['team_ratings'] is not None else None
                ratings_by_id=ratings.get('mmr') if ratings is not None else {}
                if not isinstance(ratings_by_id,dict):
                    raise LabError('A saved Mogi rating snapshot needs repair before moving this account.')
                has_new=any(new in team for team in teams) or str(new) in ratings_by_id
                has_old=any(old in team for team in teams) or str(old) in ratings_by_id
                if has_new:
                    if reversed_history is None:
                        raise LabError('The new account already appears in a saved Mogi room.')
                    rooms[new].add(row['id'])
                    saved_rosters.append(dict(row))
                if has_old:
                    rooms[old].add(row['id'])
                    if has_new:
                        raise LabError('Both accounts appear in the same saved Mogi room. Staff must review it before transferring.')
                    updated=[[new if uid==old else uid for uid in team] for team in teams]
                    if str(old) in ratings_by_id:
                        ratings_by_id[str(new)]=ratings_by_id.pop(str(old))
                    team_updates.append((json.dumps(updated),json.dumps(ratings) if ratings is not None else None,row['id']))

        if reversed_history is not None:
            if rooms[old]&rooms[new]:
                raise LabError('Both accounts appear in the same saved Mogi room. Staff must review it before transferring.')
            # A removal notice is not a roster seat and can outlive that seat in
            # an open queue. Keep its recipient and let the worker deliver it.
            removals=[]
            if 'mogi_inactive_removals' in tables:
                removals=[dict(row) for row in db.execute(
                    'SELECT id,queue_id,user_id FROM mogi_inactive_removals WHERE user_id=? ORDER BY id', (new,))]
            queue_ids=sorted(rooms[new])
            closed_rooms=[]
            for queue_id in queue_ids:
                room=db.execute('''SELECT q.id,q.season,q.state,h.queue_id AS handoff,h.finished_at
                                   FROM mogi_queues q LEFT JOIN mogi_room_handoffs h ON q.id=h.queue_id
                                   WHERE q.id=?''', (queue_id,)).fetchone()
                if room is None or room['state']!='closed' or (room['handoff'] is not None and room['finished_at'] is None):
                    raise LabError('Wait for the active Mogi queue or room to finish before transferring.')
                closed_rooms.append(dict(room))
            expired_rejoin_delays=[]
            if 'mogi_rejoin_delays' in tables:
                expired_rejoin_delays=[dict(row) for row in db.execute(
                    'SELECT season,user_id,rejoin_after FROM mogi_rejoin_delays WHERE user_id=? ORDER BY season', (new,))]
                now=time.time()
                if any(type(row['rejoin_after']) not in (int,float) or not 0<=row['rejoin_after']<=now
                       for row in expired_rejoin_delays):
                    raise LabError('Wait for the new account’s Mogi rejoin cooldown to expire before transferring.')
            reversed_history['queue_ids']=queue_ids
            reversed_history['inactive_removal_ids']=[row['id'] for row in removals]
            reversed_history['expired_rejoin_delays']=expired_rejoin_delays
            reversed_history['cancelled_table_ids']=sorted(cancelled_tables)
            history_evidence.update(participants=reversed_participants, room_rows=room_evidence,
                                    saved_rosters=saved_rosters, closed_rooms=closed_rooms,
                                    inactive_removals=removals, expired_rejoin_delays=expired_rejoin_delays,
                                    cancelled_tables=cancelled_tables)
            reversed_history['fingerprint']=hashlib.sha256(json.dumps(history_evidence,sort_keys=True).encode()).hexdigest()

        restriction=db.execute(
            """SELECT season=? AND until_at>datetime('now') AS active
               FROM member_restrictions WHERE user_id=?""",(season,old)
        ).fetchone() if 'member_restrictions' in tables else None
        snapshot=dict(old_user_id=old,new_user_id=new,actor_id=actor,reason=reason,
                      name=player['name'],mkc_id=player['mkc_id'],
                      replacement=replacement,result_mkc_id=result_mkc_id,
                      carry_replacement_country=carry_replacement_country,
                      review_flag_history=review_flag_history is True,result_country=result_country,
                      source_country_fingerprint=source_country_fingerprint,
                      managed_loungeless=restriction is not None,
                      requires_loungeless=bool(restriction and restriction['active']))
        snapshot['digest']=hashlib.sha256(json.dumps(snapshot,sort_keys=True).encode()).hexdigest()
        return snapshot,tables,participant_updates,team_updates

    def preview(self, old_user_id, new_user_id, actor_id, reason, *, replace_unused_profile=False, review_flag_history=False):
        with self.store.connect() as db:
            db.execute('BEGIN')
            preview,_,_,_=self._plan(db,old_user_id,new_user_id,actor_id,reason,replace_unused_profile,review_flag_history)
            return preview

    def apply(self, old_user_id, new_user_id, actor_id, reason, digest, *, replace_unused_profile=False, review_flag_history=False):
        old,new=old_user_id,new_user_id
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            preview,tables,participant_updates,team_updates=self._plan(db,old,new,actor_id,reason,replace_unused_profile,review_flag_history)
            if preview['digest']!=digest:
                raise LabError('The registration or restrictions changed; open a fresh transfer preview.')

            db.execute('PRAGMA defer_foreign_keys=ON')
            replacement=preview['replacement']
            if replacement is not None:
                if (replacement['country'] is not None or replacement['country_audit']) and not preview['carry_replacement_country']:
                    db.execute('DELETE FROM player_country_audit WHERE user_id=?',(new,))
                    db.execute('DELETE FROM player_countries WHERE user_id=?',(new,))
                reversed_history=replacement['reversed_history']
                if reversed_history is not None:
                    # Its reversed result ledger and closed rooms already use the
                    # destination ID. Remove only archived, unused snapshot data.
                    db.execute('DELETE FROM season_ratings WHERE user_id=? AND mmr IS NULL',(new,))
                    if reversed_history['expired_rejoin_delays']:
                        db.executemany('DELETE FROM mogi_rejoin_delays WHERE season=? AND user_id=? AND rejoin_after=?',
                                       [(row['season'],new,row['rejoin_after']) for row in reversed_history['expired_rejoin_delays']])
                # Retain the replacement's completed verification requests.
                # Its registered name and flag evidence also go in the audit.
                db.execute('DELETE FROM players WHERE user_id=?',(new,))
            if preview['result_mkc_id'] != preview['mkc_id']:
                db.execute('UPDATE players SET user_id=?,mkc_id=? WHERE user_id=?',(new,preview['result_mkc_id'],old))
            else:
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
            transfer=db.execute('''INSERT INTO account_transfers(old_user_id,new_user_id,actor_id,reason,
                                                                cleanup_pending,replaced_registration_json)
                                   VALUES (?,?,?,?,?,?)''',(old,new,actor_id,preview['reason'],int('member_sync_jobs' in tables),
                                   json.dumps(replacement,ensure_ascii=False,sort_keys=True) if replacement is not None else None))
            if db.execute('PRAGMA foreign_key_check').fetchone():
                raise LabError('The transfer failed database validation; no changes were made.')
            return transfer.lastrowid
