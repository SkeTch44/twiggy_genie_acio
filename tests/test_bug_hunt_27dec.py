"""Live bug-hunt 27 Dec 19:18 IST (submission night).

1. "nahi chahiye spicy" in-context re-served spicy / dish fallback.
2. "protein wala khana chahiye, 500 calorie ke andar" named-dish
   fallback + calorie cap read as rupee budget.
3. Cart drawer stale empty + "add from Claude" copy.
4. "sabse sasta khana dikhao" cards unsorted vs text top-3.
5. Session budget dropped on later turns.
"""
import asyncio
from pathlib import Path

from backend.app import service
from test_negative_correction import _runtime

HTML = (Path(__file__).resolve().parents[1]
        / 'genie-web' / 'index.html').read_text()


def _run(messages, city='Delhi'):
    runtime, token, user, calls = _runtime(city)
    outs = []

    async def scenario():
        for message in messages:
            outs.append(await runtime.chat(token, user['id'], message))

    asyncio.run(scenario())
    return outs, calls


def test_negation_both_orders_never_dish_fallback():
    for message in ('nahi chahiye spicy', 'spicy nahi chahiye',
                    'mujhe spicy nahi chahiye', 'spicy mat do',
                    'spicy mat chahiye', 'bina spicy',
                    'nahi chahiye biryani', 'biryani mat do'):
        route = service.classify_intent(message)
        assert route['intent'] == 'negative', (message, route)
    # Compound: negative clause + positive ask serves the positive.
    assert service.negative_query('no peanut, sweet dikhao') is None
    assert service.negative_query('no peanut sweet dikhao') is None


def test_in_context_nahi_chahiye_spicy_excludes_spicy():
    outs, _ = _run(['spicy kuch hai?', 'nahi chahiye spicy'])
    assert outs[0]['suggestions']
    reply = outs[1]['reply']
    assert 'on-menu nahi' not in reply and 'menu me nahi' not in reply
    assert 'spicy nahi' in reply or 'no spicy' in reply
    bases = {(s['name'] or '').split(' (')[0]
             for s in outs[1]['suggestions']}
    assert not (bases & service.SPICY_BASES), bases


def test_protein_calorie_cap_routes_category_not_named_dish():
    message = 'protein wala khana chahiye, 500 calorie ke andar'
    assert service.dish_availability(message) is None
    assert service.calorie_cap_from_message(message) == 500
    assert service.budget_from_message(message) is None
    outs, _ = _run([message])
    assert 'menu me nahi' not in outs[0]['reply']
    assert '500 calorie' in outs[0]['reply']
    assert outs[0]['suggestions']
    assert all(s['calories_kcal'] <= 500
               for s in outs[0]['suggestions'])


def test_cheapest_cards_sorted_and_text_aligned():
    outs, calls = _run(['sabse sasta khana dikhao'])
    cards = outs[0]['suggestions']
    assert cards and calls == []  # deterministic, no LLM gallery
    prices = [c['price'] for c in cards]
    assert prices == sorted(prices), prices
    for card in cards[:3]:
        base = card['name'].split(' (')[0]
        assert base in outs[0]['reply']
        assert f"₹{card['price']}" in outs[0]['reply']


def test_session_budget_kept_across_turns():
    outs, _ = _run(['methai under 100', 'no peanut, sweet dikhao'])
    assert outs[1]['suggestions']
    assert all(s['price'] <= 100 for s in outs[1]['suggestions'])
    assert all('peanut' not in s['name'].casefold()
               for s in outs[1]['suggestions'])
    # At-cap wording stays honest: at ₹100, never under ₹100.
    assert 'at ₹100 (nothing below ₹100)' in outs[1]['reply']

    outs, _ = _run(['paneer under 300',
                    'protein wala khana chahiye'])
    assert outs[1]['suggestions']
    assert all(s['price'] <= 300 for s in outs[1]['suggestions'])


def test_cart_drawer_paints_before_fetch_and_copy_is_genie():
    assert 'add from Claude' not in HTML
    assert 'Tell Genie what you are craving' in HTML
    drawer = HTML.split('async function renderDrawer()')[1]
    paint_at = drawer.index('Paint immediately on open')
    fetch_at = drawer.index('await refreshCart()')
    assert paint_at < fetch_at
    assert 'skeletonRows(2)' in drawer[:fetch_at]
