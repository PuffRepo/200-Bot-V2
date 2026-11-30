"""Amend applied teammate points only when the original MMR ledger stays valid."""
from datetime import datetime, timezone
import hashlib
import json

from v2.correction_policy import flagged
from v2.lab_store import LabError, parse_scores, player_name
from v2.rating import calculate_table


class ScoreSwaps:
    def __init__(self, store):
        self.store = store
        with store.connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS table_score_swaps (
                id INTEGER PRIMARY KEY, table_id INTEGER NOT NULL REFERENCES tables(id),
                actor_id INTEGER NOT NULL, player1_id INTEGER NOT NULL, player2_id INTEGER NOT NULL,
                old_scores TEXT NOT NULL, new_scores TEXT NOT NULL, reason TEXT NOT NULL,
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            )""")
            db.execute('CREATE INDEX IF NOT EXISTS score_swap_history ON table_score_swaps(table_id)')

    def _preview(self, db, table_id, actor_id, player1, player2, reason, allow_other):
        player1, player2 = player_name(player1), player_name(player2)
        if player1 == player2:
            raise LabError('Choose two different players.')
        reason = reason.strip()
        if not 1 <= len(reason) <= 200:
            raise LabError('Enter a score-swap reason of 1–200 characters.')
        table = db.execute('SELECT * FROM tables WHERE id=?', (table_id,)).fetchone()
        current = db.execute("SELECT value FROM lab_settings WHERE key='current_season'").fetchone()[0]
        if not table or table['season'] != current or table['status'] != 'applied':
            raise LabError('Choose an applied table in the current season.')
        if table['reporter_id'] != actor_id and not allow_other:
            raise LabError('Only the submitting Reporter or staff can swap scores on this table.')
        if flagged(db, table_id) or db.execute(
            "SELECT 1 FROM table_reversal_requests WHERE table_id=? AND status='pending'", (table_id,)
        ).fetchone():
            raise LabError('This table has an open dispute or correction. Use the staff correction workflow.')
        size = table['format_size']
        if size not in (2,3,4):
            raise LabError('Score swaps require teammates in a supported team format.')
        pairs = parse_scores(table['scores'], size)
        names = [name for name,_ in pairs]
        if player1 not in names or player2 not in names:
            raise LabError('Use both exact player names as recorded on the result, including case and spaces.')
        first, second = names.index(player1), names.index(player2)
        if first//size != second//size:
            raise LabError('Both players must be on the same team. Use the staff correction workflow for other changes.')
        old1, old2 = pairs[first][1], pairs[second][1]
        if old1 == old2:
            raise LabError('Those two players already have the same score.')
        publication = db.execute('SELECT * FROM table_publications WHERE table_id=?', (table_id,)).fetchone()
        if not publication or not publication['results_id'] or publication['results_state']!='sent':
            raise LabError('The results post must be published first. Staff can use the publication retry command.')
        application = db.execute('SELECT policy_json FROM rating_applications WHERE table_id=? AND season=?',
                                 (table_id,current)).fetchone()
        events = {row['user_id']:row for row in db.execute(
            'SELECT * FROM rating_events WHERE table_id=?',(table_id,))}
        try:
            users = json.loads(table['participant_ids'])
            if not application or len(users)!=12 or set(users)!=set(events):
                raise ValueError('Incomplete ledger')
            if any(events[uid]['name']!=name for uid,(name,_) in zip(users,pairs)):
                raise ValueError('Ledger identity mismatch')
            amended = pairs.copy()
            amended[first], amended[second] = (player1,old2), (player2,old1)
            policy = json.loads(application['policy_json'])
            after_swap = calculate_table(policy, [
                dict(user_id=uid,name=name,score=score,mmr=events[uid]['before_mmr'])
                for uid,(name,score) in zip(users,amended)
            ],size,table['tier'])
        except (ValueError, TypeError, KeyError, StopIteration, LabError) as error:
            raise LabError('The original rating ledger cannot be validated. Use the staff correction workflow.') from error
        for row in after_swap:
            event = events[row['user_id']]
            if any(row[key]!=event[column] for key,column in (
                ('after','after_mmr'),('raw_delta','raw_delta'),('applied_delta','applied_delta'),('kind','kind')
            )):
                if event['kind']=='placement':
                    raise LabError('This swap would change placement MMR. Use the staff correction workflow.')
                raise LabError('This swap would change recorded ratings. Use the staff correction workflow.')
        changes = [dict(user_id=users[first],name=player1,before=old1,after=old2),
                   dict(user_id=users[second],name=player2,before=old2,after=old1)]
        scores = json.dumps(amended,ensure_ascii=False,separators=(',',':'))
        snapshot = [table_id,current,actor_id,reason,table['scores'],scores,changes,
                    publication['channel_id'],publication['results_id'],publication['results_started']]
        digest = hashlib.sha256(json.dumps(snapshot,ensure_ascii=False).encode()).hexdigest()
        return dict(digest=digest,tier=table['tier'],changes=changes,old_scores=table['scores'],scores=scores,reason=reason)

    def preview(self, table_id, actor_id, player1, player2, reason, *, allow_other=False):
        with self.store.connect() as db:
            db.execute('BEGIN')
            return self._preview(db,table_id,actor_id,player1,player2,reason,allow_other)

    def apply(self, table_id, actor_id, player1, player2, reason, digest, *, allow_other=False, tier=None):
        with self.store.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            preview = self._preview(db,table_id,actor_id,player1,player2,reason,allow_other)
            if digest != preview['digest'] or (tier is not None and tier!=preview['tier']):
                raise LabError('The score swap changed since preview. Review the current scores before approving.')
            revision = datetime.now(timezone.utc).isoformat(timespec='microseconds')
            db.execute("""INSERT INTO table_score_swaps
                (table_id,actor_id,player1_id,player2_id,old_scores,new_scores,reason)
                VALUES (?,?,?,?,?,?,?)""",
                (table_id,actor_id,*(change['user_id'] for change in preview['changes']),
                 preview['old_scores'],preview['scores'],preview['reason']))
            db.execute('UPDATE tables SET scores=? WHERE id=?',(preview['scores'],table_id))
            db.execute("UPDATE table_publications SET results_state='refresh',results_started=? WHERE table_id=?",
                       (revision,table_id))
            return preview
