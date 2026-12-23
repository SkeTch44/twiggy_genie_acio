"""Persistent Genie-only state. Commerce mutations still go through MCP."""
import time
import os
from sqlalchemy import delete, select
from sqlalchemy.engine import make_url
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.dialects.postgresql import insert as pg_insert
from . import db


def session_url(engine):
    """ADK DatabaseSessionService requires an async SQLAlchemy driver."""
    url = make_url(os.environ.get("ADK_SESSION_DATABASE_URL") or engine.url)
    drivers = {'sqlite': 'sqlite+aiosqlite', 'postgresql': 'postgresql+asyncpg'}
    return url.set(drivername=drivers[url.get_backend_name()]).render_as_string(hide_password=False)


class GenieState:
    def __init__(self, engine):
        self.engine = engine

    def _upsert(self, conn, table, values):
        insert = sqlite_insert if conn.dialect.name == 'sqlite' else pg_insert
        stmt = insert(table).values(**values)
        conn.execute(stmt.on_conflict_do_update(index_elements=['user_id'],
            set_={k: v for k, v in values.items() if k != 'user_id'}))

    def clear(self, user_id):
        with self.engine.begin() as conn:
            conn.execute(delete(db.genie_approvals).where(db.genie_approvals.c.user_id == user_id))

    def arm(self, user_id, preview, expires_at):
        with self.engine.begin() as conn:
            self._upsert(conn, db.genie_approvals, dict(user_id=user_id,
                confirmation_id=preview['confirmation_id'], preview=preview, expires_at=expires_at))

    def consume(self, user_id, confirmation_id):
        """One atomic claim across connections; never reuse on network failure."""
        t = db.genie_approvals
        with self.engine.begin() as conn:
            return conn.execute(delete(t).where(t.c.user_id == user_id,
                t.c.confirmation_id == confirmation_id, t.c.expires_at > time.time())
                .returning(t.c.preview)).scalar_one_or_none()

    def remember(self, user_id, preview, order):
        # A confirmed MCP receipt only; never infer purchases from model text.
        receipt = {'order_id': order['order_id'], 'restaurant_id': preview['restaurant_id'],
                   'items': [{'dish_id': i['dish_id'], 'name': i['name'], 'qty': i['qty']}
                             for i in preview['items']], 'total': order['total']}
        with self.engine.begin() as conn:
            self._upsert(conn, db.genie_memory, dict(user_id=user_id, receipt=receipt))

    def recall(self, user_id):
        with self.engine.connect() as conn:
            return conn.execute(select(db.genie_memory.c.receipt).where(
                db.genie_memory.c.user_id == user_id)).scalar_one_or_none()
