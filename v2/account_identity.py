"""Private account lineage used only to enforce independence and retirement."""


def _has_transfers(db):
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='account_transfers'"
    ).fetchone() is not None


def is_retired(db, user_id):
    """An old Discord ID must never become a second registered account."""
    return _has_transfers(db) and db.execute(
        'SELECT 1 FROM account_transfers WHERE old_user_id=? LIMIT 1', (user_id,)
    ).fetchone() is not None


def same_player(db, left, right):
    """Whether the two actor IDs belong to the same recorded transfer lineage.

    This comparison may restrict an action; it does not grant access to a
    confirmation or other action bound to a particular Discord account.
    """
    if left is None or right is None:
        return False
    if left == right:
        return True
    if not _has_transfers(db):
        return False
    return db.execute('''
        WITH RECURSIVE lineage(user_id) AS (
            SELECT ?
            UNION SELECT t.new_user_id FROM account_transfers t
                JOIN lineage l ON t.old_user_id=l.user_id
            UNION SELECT t.old_user_id FROM account_transfers t
                JOIN lineage l ON t.new_user_id=l.user_id
        )
        SELECT EXISTS (SELECT 1 FROM lineage WHERE user_id=?)
    ''', (left,right)).fetchone()[0] == 1
