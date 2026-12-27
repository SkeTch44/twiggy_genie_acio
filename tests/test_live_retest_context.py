"""Live retest failures, 27 Dec 2026 evening.

On Rohan's used account, in a new chat, "nahi chahiye spicy" and
"protein wala khana chahiye, 500 calorie ke andar" both got the
absent-dish reply ("... is not on the menu here. Closest
available: ...") even though fresh local sequences passed.
Negation and nutrition sentences must never reach the
dish-availability/closest-dish fallback, whatever stale session
context the account carries, and a new chat must not inherit the
previous chat's conversational context.
"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from test_negative_correction import _runtime  # noqa: E402

from backend.app import service  # noqa: E402

NOT_ON_MENU = 'not on the menu'
SEQUENCE = [
    'spicy kuch hai?',
    'nahi chahiye spicy',
    'no peanut, sweet dikhao',
    'protein wala khana chahiye, 500 calorie ke andar',
]


def test_availability_never_claims_negation_or_nutrition():
    # The absent-dish detector itself must refuse these sentences:
    # a negation or a nutrition/category ask is not a named dish,
    # so no caller ordering can produce "not on the menu" for them.
    for message in (
            'nahi chahiye spicy', 'spicy nahi chahiye',
            'spicy mat do', 'no spicy food', 'nahi chahiye sweet',
            "I don't want biryani", 'bina onion kuch hai?',
            'protein wala khana chahiye, 500 calorie ke andar',
            'high protein under 400 kcal',
            'low calorie khana chahiye'):
        assert service.dish_availability(message) is None, message
    # Real absent dishes still get honest availability.
    assert service.dish_availability('pizza milega?')['available'] \
        is False


def test_live_sequence_with_dirty_persistent_session():
    runtime, token, user, calls = _runtime('Delhi')
    # A used account: stale ask/budget/city/friend/exclusions/step
    # from earlier chats, keyed by user as production does.
    runtime.session_state[user['id']] = {
        'recent_turns': [{'role': 'user', 'text': 'methai'}],
        'last_search': None, 'cart': None, 'language': 'english',
        'last_category': 'spicy',
        'last_ask': {'query': 'spicy', 'budget': 100,
                     'city': 'Delhi', 'cheaper': False},
        'blocked_sweets': [], 'budget': 100,
        'chat_city': 'Bengaluru',
        'pending_friend_order': {'city': 'Pune'},
        'pending_city_request': None,
        'exclusions': ['peanut'], 'turn': 40,
        'step': 'cards_shown', 'clarify_turn': 2,
        'chat_id': 'old-chat',
    }

    async def scenario():
        replies = []
        for message in SEQUENCE:
            out = await runtime.chat(
                token, user['id'], message, chat_id='new-chat')
            replies.append(out)
            assert NOT_ON_MENU not in out['reply'], (message, out)
            assert 'menu me nahi' not in out['reply'], (message, out)
        # Negation: non-spicy alternatives, refused set not re-served.
        neg = replies[1]
        assert 'spicy nahi' in neg['reply'], neg
        assert all(s['name'].split(' (')[0] not in service.SPICY_BASES
                   for s in neg['suggestions']), neg
        # Nutrition: protein options inside the calorie cap.
        protein = replies[3]
        assert 'protein' in protein['reply'].casefold(), protein
        assert protein['suggestions'], protein
        assert all((s.get('calories_kcal') or 0) <= 500
                   for s in protein['suggestions']), protein
        assert calls == []

    asyncio.run(scenario())


def test_new_chat_resets_conversational_context():
    runtime, token, user, calls = _runtime('Delhi')

    async def scenario():
        out = await runtime.chat(
            token, user['id'], 'methai under 100', chat_id='chat-a')
        assert out['suggestions'], out
        # Switching chats must drop chat-a's budget/ask: a protein
        # ask in chat-b is not silently capped at chat-a's ₹100.
        out = await runtime.chat(
            token, user['id'],
            'protein wala khana chahiye, 500 calorie ke andar',
            chat_id='chat-b')
        assert NOT_ON_MENU not in out['reply'], out
        assert '₹100' not in out['reply'], out
        assert out['suggestions'], out
        session = runtime.session_state[user['id']]
        assert session.get('budget') is None, session
        assert session.get('chat_id') == 'chat-b', session

    asyncio.run(scenario())
