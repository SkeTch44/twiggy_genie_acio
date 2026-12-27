"""Initial relational schema and database initialization (Phase 1)."""
import os
from pathlib import Path

from sqlalchemy import (Boolean, CheckConstraint, Column, Float, ForeignKey,
                        Integer, JSON, MetaData, String, Table, Text,
                        create_engine, event, select, inspect)

metadata = MetaData()
restaurants = Table('restaurants', metadata,
    Column('id', String, primary_key=True), Column('name', String, nullable=False),
    Column('city', String, nullable=False, index=True), Column('cuisine', String, nullable=False),
    Column('description', Text, nullable=False), Column('lat', Float, nullable=False),
    Column('lng', Float, nullable=False), Column('rating', Float, nullable=False),
    Column('open_hours', String, nullable=False), Column('is_open', Boolean, nullable=False),
    Column('price_band', Integer, nullable=False), Column('prep_time_min', Integer, nullable=False),
    Column('distance_km', Float, nullable=False))
dishes = Table('dishes', metadata,
    Column('id', String, primary_key=True),
    Column('restaurant_id', ForeignKey('restaurants.id'), nullable=False, index=True),
    Column('name', String, nullable=False), Column('description', Text, nullable=False),
    Column('price', Integer, nullable=False), Column('veg_type', String, nullable=False),
    Column('is_veg', Boolean, nullable=False), Column('contains_egg', Boolean, nullable=False),
    Column('jain_friendly', Boolean, nullable=False), Column('spice_level', String, nullable=False),
    Column('spice_level_num', Integer, nullable=False), Column('allergens', JSON, nullable=False),
    Column('prep_minutes', Integer, nullable=False), Column('rating', Float, nullable=False),
    Column('search_text', Text, nullable=False),
    CheckConstraint('price > 0'), CheckConstraint('spice_level_num BETWEEN 0 AND 5'),
    CheckConstraint("veg_type IN ('veg', 'egg', 'nonveg')"))
users = Table('users', metadata,
    Column('id', String, primary_key=True), Column('token_hash', String(64), nullable=False, unique=True),
    Column('profile', JSON, nullable=False),
    Column('token_expires_at', Float, nullable=True),
    Column('budget_override_until', Float, nullable=True),
    Column('mcp_token_hash', String(64), nullable=True, unique=True))
accounts = Table('accounts', metadata,
    Column('email', String(254), primary_key=True),
    Column('user_id', ForeignKey('users.id'), nullable=False, unique=True),
    Column('password_hash', Text, nullable=False))
carts = Table('carts', metadata,
    Column('user_id', ForeignKey('users.id'), primary_key=True),
    Column('restaurant_id', ForeignKey('restaurants.id'), nullable=True),
    Column('items', JSON, nullable=False), Column('version', Integer, nullable=False))
confirmations = Table('confirmations', metadata,
    Column('id', String, primary_key=True), Column('user_id', ForeignKey('users.id'), nullable=False, index=True),
    Column('cart_version', Integer, nullable=False), Column('total', Integer, nullable=False),
    Column('expires_at', Float, nullable=False),
    Column('snapshot_hash', String(64), nullable=True),
    Column('delivery_address', JSON, nullable=True),
    Column('payment_method', String(16), nullable=True))
orders = Table('orders', metadata,
    Column('id', String, primary_key=True), Column('user_id', ForeignKey('users.id'), nullable=False, index=True),
    Column('items', JSON, nullable=False), Column('total', Integer, nullable=False),
    Column('status', String, nullable=False), Column('placed_at', Float, nullable=False),
    Column('delivery_address', JSON, nullable=True),
    Column('payment_method', String(16), nullable=True),
    CheckConstraint('total >= 0'))

# Saved delivery addresses: order for yourself or someone else. The order
# keeps its own snapshot, so editing/deleting a saved address later can
# never rewrite where a placed order was delivered.
addresses = Table('addresses', metadata,
    Column('id', String, primary_key=True),
    Column('user_id', ForeignKey('users.id'), nullable=False, index=True),
    Column('recipient_type', String, nullable=False),  # self | other
    Column('recipient_name', String, nullable=False),
    Column('phone', String, nullable=False),
    Column('address_line', Text, nullable=False),
    Column('landmark', Text, nullable=False, default=''),
    Column('city', String, nullable=False),
    Column('lat', Float, nullable=True), Column('lng', Float, nullable=True),
    Column('created_at', Float, nullable=False),
    # Human-in-the-loop review: an address extracted from chat (or saved
    # via the fallback form) must be confirmed by the user before a UI
    # order can be placed to it. Editing resets this to NULL.
    Column('confirmed_at', Float, nullable=True),
    CheckConstraint("recipient_type IN ('self', 'other')"))

# Genie-only persistent approval and last successful MCP receipt.
genie_approvals = Table('genie_approvals', metadata,
    Column('user_id', ForeignKey('users.id'), primary_key=True),
    Column('confirmation_id', String, nullable=False),
    Column('preview', JSON, nullable=False), Column('expires_at', Float, nullable=False))
genie_memory = Table('genie_memory', metadata,
    Column('user_id', ForeignKey('users.id'), primary_key=True),
    Column('receipt', JSON, nullable=False))

# LLM Ops tracing: one row per agent run, no message text/PII/secrets.
run_traces = Table('run_traces', metadata,
    Column('id', String, primary_key=True),
    Column('user_id', String, nullable=False, index=True),
    Column('created_at', Float, nullable=False),
    Column('intent_source', String, nullable=False),
    Column('provider', String, nullable=False),
    Column('latency_ms', Integer, nullable=False),
    Column('tokens', Integer, nullable=True),
    Column('tools', JSON, nullable=False),
    Column('guardrail', String, nullable=False),
    Column('error', String, nullable=True))
# Semantic memory: durable facts distilled from episodic chats by a small
# LLM. Explicit taste/allergens live in users.profile and always win.
semantic_facts = Table('semantic_facts', metadata,
    Column('user_id', ForeignKey('users.id'), primary_key=True),
    Column('facts', JSON, nullable=False),
    Column('chat_count', Integer, nullable=False, default=0),
    Column('updated_at', Float, nullable=False))

# Query-understanding learning (Rohan, 27 Dec): unclear queries the
# light LLM improved are cached so repeats never call the LLM again,
# every improvement is logged (PII-stripped, no user id — this learns
# how queries are phrased, never who the user is), and repeated typo
# corrections become promotion candidates for the deterministic
# dictionary. Scoped to query understanding only.
query_improvements = Table('query_improvements', metadata,
    Column('cache_key', String(64), primary_key=True),
    Column('normalized_query', Text, nullable=False),
    Column('improved_query', Text, nullable=False),
    Column('route_intent', String, nullable=False),
    Column('route_kind', String, nullable=False),
    Column('provider', String, nullable=False),
    Column('version', String, nullable=False),
    Column('hits', Integer, nullable=False, default=0),
    Column('created_at', Float, nullable=False),
    Column('updated_at', Float, nullable=False))
query_learning_log = Table('query_learning_log', metadata,
    Column('id', String, primary_key=True),
    Column('created_at', Float, nullable=False),
    Column('normalized_original', Text, nullable=False),
    Column('improved_query', Text, nullable=True),
    Column('provider', String, nullable=False),
    Column('latency_ms', Integer, nullable=False, default=0),
    # pending | cards | reply | clarify | corrected | order_placed
    Column('outcome', String, nullable=False, default='pending'),
    Column('route_kind', String, nullable=True),
    Column('mined_pairs', JSON, nullable=False, default=list))
learned_mappings = Table('learned_mappings', metadata,
    Column('typo', String, primary_key=True),
    Column('canonical', String, nullable=False),
    Column('kind', String, nullable=False),  # dish | city | category
    Column('evidence_count', Integer, nullable=False, default=0),
    Column('success_count', Integer, nullable=False, default=0),
    Column('failure_count', Integer, nullable=False, default=0),
    # candidate | promoted | rejected
    Column('status', String, nullable=False, default='candidate'),
    Column('created_at', Float, nullable=False),
    Column('updated_at', Float, nullable=False))
query_counters = Table('query_counters', metadata,
    Column('name', String, primary_key=True),
    Column('value', Integer, nullable=False, default=0))

# Deletable chat history shown in the sidebar. Messages are display
# history; deleting a row also clears the runtime context for the user.
chat_sessions = Table('chat_sessions', metadata,
    Column('id', String, primary_key=True),
    Column('user_id', ForeignKey('users.id'), nullable=False, index=True),
    Column('title', String, nullable=False, default='New chat'),
    Column('messages', JSON, nullable=False),
    Column('created_at', Float, nullable=False),
    Column('updated_at', Float, nullable=False))


def make_engine(url=None):
    url = url or os.environ.get('DATABASE_URL') or 'sqlite:///' + str(Path(__file__).resolve().parents[2] / 'twiggy.db')
    if url.startswith(('postgres://', 'postgresql://')):
        url = 'postgresql+psycopg://' + url.split('://', 1)[1]
    if url.startswith('postgresql'):
        # pool_pre_ping costs a database round trip on every checkout,
        # and one MCP call checks out several connections. Recycle
        # pooled connections instead so stale ones are replaced.
        engine = create_engine(url, pool_pre_ping=False, pool_recycle=280,
                               pool_size=5, max_overflow=5, pool_timeout=10)
    else:
        engine = create_engine(url, pool_pre_ping=True)
    if engine.dialect.name == 'sqlite':
        @event.listens_for(engine, 'connect')
        def sqlite_setup(connection, _):
            connection.execute('PRAGMA foreign_keys=ON')
            connection.execute('PRAGMA busy_timeout=10000')
    return engine


def initialize(engine, restaurant_rows, dish_rows):
    # Initial schema only; use explicit versioned migrations for later changes.
    with engine.begin() as conn:
        if engine.dialect.name == 'postgresql':
            conn.exec_driver_sql('SELECT pg_advisory_xact_lock(726419)')
        elif engine.dialect.name == 'sqlite':
            conn.exec_driver_sql('BEGIN IMMEDIATE')
        metadata.create_all(conn)
        # Phase 2 additive migration for Phase 1 databases. Old preview IDs
        # lack a snapshot and are deliberately rejected on placement.
        if 'snapshot_hash' not in {c['name'] for c in inspect(conn).get_columns('confirmations')}:
            conn.exec_driver_sql('ALTER TABLE confirmations ADD COLUMN snapshot_hash VARCHAR(64)')
        # Versioned additive migrations (v2): session expiry + budget override.
        user_cols = {c['name'] for c in inspect(conn).get_columns('users')}
        for col in ('token_expires_at', 'budget_override_until', 'mcp_token_hash'):
            if col=='mcp_token_hash' and col not in user_cols:
                conn.exec_driver_sql('ALTER TABLE users ADD COLUMN mcp_token_hash VARCHAR(64)')
                continue
            if col not in user_cols:
                conn.exec_driver_sql(f'ALTER TABLE users ADD COLUMN {col} FLOAT')
        # v3: delivery-address snapshot on orders (addresses table itself is
        # created by create_all above on old databases too).
        if 'delivery_address' not in {c['name'] for c in inspect(conn).get_columns('orders')}:
            conn.exec_driver_sql('ALTER TABLE orders ADD COLUMN delivery_address JSON')
        # v4: optional pinned coordinates on saved addresses, so delivery
        # distance/ETA can be computed from the actual drop point.
        addr_cols = {c['name'] for c in inspect(conn).get_columns('addresses')}
        for col in ('lat', 'lng'):
            if col not in addr_cols:
                conn.exec_driver_sql(f'ALTER TABLE addresses ADD COLUMN {col} FLOAT')
        # v6: address bound into the preview confirmation snapshot.
        if 'delivery_address' not in {c['name'] for c in inspect(conn).get_columns('confirmations')}:
            conn.exec_driver_sql('ALTER TABLE confirmations ADD COLUMN delivery_address JSON')
        # v5: human-review confirmation timestamp on addresses.
        if 'confirmed_at' not in addr_cols:
            conn.exec_driver_sql(
                'ALTER TABLE addresses ADD COLUMN confirmed_at FLOAT')
        # v7: payment method bound to preview + order (MCP checkout gate).
        for _t in ('confirmations', 'orders'):
            if 'payment_method' not in {c['name'] for c in inspect(conn).get_columns(_t)}:
                conn.exec_driver_sql(f'ALTER TABLE {_t} ADD COLUMN payment_method VARCHAR(16)')
        for table, rows in ((restaurants, restaurant_rows), (dishes, dish_rows)):
            existing = set(conn.execute(select(table.c.id)).scalars())
            missing = [row for row in rows if row['id'] not in existing]
            if missing:
                conn.execute(table.insert(), missing)


# Bonus: group orders — friends add items from a shared link/code.
group_orders = Table('group_orders', metadata,
    Column('code', String(16), primary_key=True),
    Column('host_user_id', ForeignKey('users.id'), nullable=False),
    Column('restaurant_id', ForeignKey('restaurants.id'), nullable=True),
    Column('status', String, nullable=False),  # open | checked_out | closed
    Column('created_at', Float, nullable=False))
group_items = Table('group_items', metadata,
    Column('id', String, primary_key=True),
    Column('group_code', ForeignKey('group_orders.code'), nullable=False, index=True),
    Column('user_id', ForeignKey('users.id'), nullable=False),
    Column('dish_id', ForeignKey('dishes.id'), nullable=False),
    Column('qty', Integer, nullable=False))
