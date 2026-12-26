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


def _user(email, name, diet, allergens):
    token = auth.signup(service.store, email, 'test-password-123',
                        Profile(name=name, diet=diet,
                                allergens=allergens).model_dump())
    return token, service.store.user_for_token(token)


def test_group_checkout_per_member_guardrails():
    _, host = _user('group-host@example.com', 'Host', 'veg', ['peanut'])
    _, guest = _user('group-guest@example.com', 'Guest', 'nonveg', [])
    code = service.create_group(host)['code']
    # Host peanut dish blocked by host's own allergy.
    blocked = service.add_to_group(host, code, 'D2754')
    assert blocked.get('error') == 'guardrail_blocked', blocked
    assert 'items' in service.add_to_group(host, code, 'D2752')
    assert 'items' in service.add_to_group(guest, code, 'D2751')
    view = service.view_group(host, code)
    assert view['total'] == 302 and len(view['items']) == 2
    checkout = service.checkout_group(
        service.store.user_for_token(
            auth.login(service.store, 'group-host@example.com',
                       'test-password-123')), code)
    assert checkout.get('total') == 302, checkout
    host_now = service.store.profile_by_id(host['id'])
    preview = service.preview_order(host_now)
    assert preview.get('confirmation_id'), preview
    assert preview['total'] == 302


def test_someone_else_taste_does_not_rewrite_saved():
    token, user = _user('veg-user@example.com', 'Veg', 'veg', [])
    parsed = service.parse_order_restrictions(
        'ordering for someone else, nonveg, biryani')
    service.store.set_order_restrictions(user, parsed)
    effective = service.store.user_for_token(token)
    assert effective['diet'] == 'nonveg'  # this order only
    assert effective['_saved_diet'] == 'veg'  # saved taste intact
