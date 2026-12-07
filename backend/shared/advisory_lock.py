"""Session-level PostgreSQL locks held on dedicated connections."""


def try_session_lock(engine, key: int):
    """Return the lock connection, or None if the lock is already held.

    Close the returned connection to release the lock. Detaching it ensures
    that close ends the PostgreSQL session instead of returning it to the pool.
    """
    connection = engine.raw_connection()
    keep = False
    try:
        connection.detach()
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_lock(%s)", (key,))
            acquired = bool(cursor.fetchone()[0])
        connection.commit()
        keep = acquired
        return connection if acquired else None
    finally:
        if not keep:
            connection.close()
