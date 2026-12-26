"""Spicy is a hard category like sweet: "SPIECY UNDER 100" returned
Fruit Custard / Rasmalai / Gulab Jamun. Desserts never surface for
spicy/spiecy/teekha/masaledar; only spicy/chaat/street bases, diverse.
"""
import asyncio
from pathlib import Path

from backend.app import langgraph_runtime, service

PROFILE = {'name': 'Rohan Kumar', 'diet': 'nonveg', 'allergens': [],
           'city': 'Delhi', 'budget': 1000000}
HTML = (Path(__file__).resolve().parents[1]
        / 'genie-web' / 'index.html').read_text()


def test_spiecy_under_100_no_desserts():
    token = service.store.create_user(PROFILE)
    user = service.store.user_for_token(token)
    for query in ('spiecy', 'spicy', 'teekha', 'masaledar'):
        result = service.search_restaurants(user, query, max_price=100,
                                            limit=30)
        bases = [d['name'].split(' (')[0]
                 for r in result['restaurants']
                 for d in r['recommended_dishes']]
        assert bases, query
        assert not set(bases) & service.DESSERT_BASES, (query, bases)
        assert set(bases) <= service.SPICY_BASES, (query, bases)


def test_runtime_spiecy_under_100_cards():
    token = service.store.create_user(PROFILE)
    user = service.store.user_for_token(token)

    async def never(*args, **kwargs):
        raise AssertionError('model must not run for spicy category')
    runtime = langgraph_runtime.GenieRuntime(
        checkpointer=object(), run_turn=never)

    async def scenario():
        out = await runtime.chat(token, user['id'], 'SPIECY UNDER 100')
        assert out['suggestions'], out['reply']
        bases = [d['name'].split(' (')[0] for d in out['suggestions']]
        assert not set(bases) & service.DESSERT_BASES, bases
        assert len(set(bases)) == len(bases)  # diverse, no variants
        assert all(d['price'] <= 100 for d in out['suggestions'])

    asyncio.run(scenario())


def test_spicy_not_named_dish_and_ui_mirror():
    for message in ('SPIECY UNDER 100', 'teekha khana hai',
                    'masaledar kuch batao'):
        assert service.dish_availability(message) is None, message
    assert 'spiecy' in HTML and 'teekha' in HTML and 'ask.spicy' in HTML
