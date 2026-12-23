import sys, time
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from backend.app import service, guardrails
from sqlalchemy import update
from backend.app import db


def make_user(budget=100):
    token = service.store.create_user({'diet': 'veg', 'allergens': [], 'city': 'Delhi', 'budget': budget})
    return token, service.store.user_for_token(token)


def test_token_expiry_and_revocation():
    token, user = make_user()
    assert user
    with service.store.engine.begin() as conn:
        conn.execute(update(db.users).where(db.users.c.id == user['id']).values(token_expires_at=time.time() - 1))
    assert service.store.user_for_token(token) is None
    token2, user2 = make_user()
    service.store.revoke_token(user2)
    assert service.store.user_for_token(token2) is None


def test_budget_override_explicit_and_temporary():
    token, user = make_user(budget=100)
    assert not guardrails.check_budget(user, 500)[0]
    service.store.set_budget_override(user, minutes=10)
    refreshed = service.store.user_for_token(token)
    assert refreshed['_budget_override'] is True
    assert guardrails.check_budget(refreshed, 500)[0]
