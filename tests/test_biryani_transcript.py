"""Biryani transcript: bare dish, city+dish, dedupe, sweet at-cap.

Bare "biryani" fell to generic search with unrelated cards;
"me delhi me hu biryanni milegi" was hijacked as an address with a
garbage name; Egg Biryani repeated x3; sweets at exactly ₹100 were
called "under ₹100" though the dataset has nothing below ₹100.
"""
import asyncio
from pathlib import Path

from backend.app import address_chat, auth, langgraph_runtime, service
from backend.app.profiles import Profile


def test_bare_and_city_dish_evidence():
    named = service.dish_availability('biryani')
    assert named['available'] and named['query'] == 'biryani'
    named = service.dish_availability('me delhi me hu biryanni milegi')
    assert named['available'] and named['query'] == 'biryani'
    assert service.city_in_message(
        'me delhi me hu biryanni milegi') == 'Delhi'
    # Never an address, never a garbage recipient name.
    assert address_chat.parse_address(
        'me delhi me hu biryanni milegi',
        {'name': 'Rohan', 'city': 'Hyderabad'}) is None


def test_exact_flow():
    token = auth.signup(
        service.store, 'biryani-tester@example.com',
        'test-password-123',
        Profile(name='Biryani Tester').model_dump())
    user = service.store.user_for_token(token)

    async def model_turn(*args, **kwargs):
        raise AssertionError('deterministic path must not call LLM')

    async def scenario():
        runtime = langgraph_runtime.GenieRuntime(
            checkpointer=object(), run_turn=model_turn)
        await runtime.chat(token, user['id'],
                           'change my taste to hyderabad city')
        out = await runtime.chat(token, user['id'], 'biryani')
        assert out['suggestions'], out['reply']
        assert all('biryani' in s['name'].casefold()
                   for s in out['suggestions'])
        bases = [s['name'].split(' (')[0] for s in out['suggestions']]
        assert len(bases) == len(set(bases)), bases  # no Egg x3
        # City mention vs taste: conflict ask, no address/phone flow.
        out = await runtime.chat(
            token, user['id'], 'me delhi me hu biryanni milegi')
        assert out.get('city_conflict'), out['reply']
        assert 'phone' not in out['reply'].casefold()
        assert 'Noted' not in out['reply']
        # Yes: Delhi has no biryani in the dataset, honest answer.
        out = await runtime.chat(token, user['id'], 'yes')
        assert 'not available in Delhi' in out['reply'], out['reply']
        assert out['suggestions'] == []
        # Sweets start at exactly ₹100: "at", never "under".
        out = await runtime.chat(token, user['id'], 'sweet under 100')
        assert out['suggestions'], out['reply']
        assert all(s['price'] == 100 for s in out['suggestions'])
        assert 'at ₹100 (nothing below ₹100)' in out['reply']
        assert 'under ₹100' not in out['reply']

    asyncio.run(scenario())


def test_ui_mirror_strings():
    html = (Path(__file__).resolve().parents[1] / 'genie-web'
            / 'index.html').read_text()
    assert 'birya+nni' in html
    assert 'const k=base;' in html  # dedupe by base dish always
    assert "nothing below" in html
