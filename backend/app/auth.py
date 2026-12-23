"""Password authentication, one active opaque bearer token per account."""
import hashlib
import secrets
import time
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from . import db

hasher = PasswordHasher()
# Avoid a quick no-user path that leaks registered email addresses by timing.
_dummy_hash = hasher.hash(secrets.token_urlsafe(32))


def token_hash(token):
    return hashlib.sha256(token.encode()).hexdigest()


def login(store, email, password):
    email = email.strip().lower()
    with store.engine.connect() as conn:
        account = conn.execute(select(db.accounts).where(db.accounts.c.email == email)).mappings().one_or_none()
    try:
        verified = hasher.verify(account['password_hash'] if account else _dummy_hash, password)
    except VerificationError:
        verified = False
    if not account or not verified:
        return None
    token = secrets.token_urlsafe(32)
    with store.engine.begin() as conn:
        conn.execute(db.users.update().where(db.users.c.id == account['user_id']).values(token_hash=token_hash(token), token_expires_at=time.time() + 7 * 24 * 3600))
    return token


def signup(store, email, password, profile):
    try:
        return store.create_user(profile, account=(email.strip().lower(), hasher.hash(password)))
    except IntegrityError:
        return None
